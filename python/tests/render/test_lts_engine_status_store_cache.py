"""The lts_engine_status probe reuses its built engine store within a TTL.

Building the store parses every served corpus (seconds of CPU); the probe used to
rebuild it on every tick, which cost the console about a third of a core at a 10 s
interval. These tests pin the cache: at most one build per TTL window, exactly one
rebuild once the TTL has passed, no caching of a failed build, and freshness still
read from the store on EVERY tick (so a cached store never hides a stale corpus).
"""
from __future__ import annotations

import importlib.util
import os
import sys

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


def _load_tool(name):
    path = os.path.join(REPO_ROOT, "compose_projects", "intelligence", "tools", f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _Fresh:
    def __init__(self, fresh):
        self.fresh = fresh


class _FakeStore:
    """Two corpora; `fresh_by_corpus` is mutable so a test can make one go stale
    between ticks without a rebuild, the way an on-disk edit does."""

    def __init__(self, gen):
        self.gen = gen
        self.fresh_by_corpus = {"a": True, "b": True}
        self.freshness_reads = 0

    def corpus_ids(self):
        return ["a", "b"]

    def get_partition(self, cid):
        return object() if cid in self.fresh_by_corpus else None

    def stats(self, cid):
        return {"total_nodes": 10 * self.gen, "total_edges": 20 * self.gen}

    def freshness(self, cid):
        self.freshness_reads += 1
        return _Fresh(self.fresh_by_corpus[cid])


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def harness(monkeypatch):
    mod = _load_tool("lts_engine_status")
    from composeio.decision_ops import _corpusseat

    builds = []

    def fake_build(_root=""):
        store = _FakeStore(len(builds) + 1)
        builds.append(store)
        return store

    monkeypatch.setattr(mod, "_seat_engine", lambda root="": None)
    monkeypatch.setattr(_corpusseat, "build_engine_store", fake_build)
    clock = _Clock()
    probe = mod.FactlatticeProbe("", None, store_ttl=300.0, clock=clock)
    return mod, probe, clock, builds


def test_store_built_at_most_once_within_ttl_then_rebuilt_once(harness):
    mod, probe, clock, builds = harness
    for _ in range(20):                     # 20 ticks inside the TTL window
        out = probe()
        clock.t += 10.0                     # 190 s total < 300 s
        assert len(out) == 2
    assert len(builds) == 1, f"store rebuilt within the TTL: {len(builds)} builds"

    clock.t = 1000.0 + 300.0                # exactly at the TTL boundary
    probe()
    assert len(builds) == 2, "TTL passed but the store was not rebuilt"
    for _ in range(5):
        clock.t += 1.0
        probe()
    assert len(builds) == 2, "more than one rebuild after the TTL passed"
    # the counts now come from the rebuilt store
    assert probe()[0]["nodes"] == 20


def test_freshness_is_read_every_tick_so_a_stale_corpus_shows(harness):
    mod, probe, clock, builds = harness
    s1 = mod.sample(probe)
    assert s1["fresh"] is True
    builds[0].fresh_by_corpus["b"] = False  # a corpus file changed on disk after the build
    clock.t += 10.0
    s2 = mod.sample(probe)
    assert len(builds) == 1
    assert s2["fresh"] is False, "cached store reported a stale corpus as fresh"
    assert builds[0].freshness_reads == 4   # 2 corpora x 2 ticks


def test_published_value_carries_index_build_time(harness):
    mod, probe, clock, builds = harness
    s = mod.sample(probe)
    assert isinstance(s["index_built_at"], str) and s["index_built_at"]
    assert probe.index_built_at == s["index_built_at"]
    assert mod.unreachable_status()["index_built_at"] is None


def test_failed_build_is_not_cached(harness, monkeypatch):
    mod, probe, clock, builds = harness
    from composeio.decision_ops import _corpusseat
    calls = {"n": 0}

    def boom(_root=""):
        calls["n"] += 1
        raise RuntimeError("engine down")

    monkeypatch.setattr(_corpusseat, "build_engine_store", boom)
    assert mod.sample(probe)["reachable"] is False
    assert mod.sample(probe)["reachable"] is False
    assert calls["n"] == 2, "a failed build must be retried on the next tick"
    assert probe.index_built_at is None


def test_console_registers_source_at_60s():
    import ast
    path = os.path.join(REPO_ROOT, "compose_projects", "intelligence", "console", "data_sources.py")
    src = open(path).read()
    i = src.index('_src("lts_engine_status"')
    call = src[i:src.index("]))", i) + 1]
    argv = ast.literal_eval(call[call.index("["):].replace("mqtt_url", "'M'"))
    assert argv[argv.index("--interval") + 1] == "60"
