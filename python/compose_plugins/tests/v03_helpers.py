"""Shared helpers for the contract 0.3 tests (spec 95 section 18,
[CXC-PC-V03-BASIS]).

Every public name of the 0.3 library is imported INSIDE a test, never at module
level, so each test fails on its own against the 0.2 base (red) rather than the
whole file failing at collection.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from wave2_helpers import MADE, TestHost, fixture_copy
from v02_helpers import consent_lines, eula_package, log_lines, snapshot, web_app, wsgi  # noqa: F401

D = "hello_world"
AGENT = "agent-messaging"


def sha(data: "bytes | str") -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


class Host03(TestHost):
    """The shared test host with a configurable 0.3 ``policy`` hook and a
    counting consent gate (``gate_calls``, from TestHost). ``policy_fn`` is
    ``view -> HostPolicy`` (imported lazily so a 0.2 library fails per test)."""

    __test__ = False

    def __init__(self, root, level="inprocess", auth=None, panels=(), policy_fn=None,
                 gate=None, data_dir_fn=None):
        super().__init__(root, level, auth, panels)
        self.policy_fn = policy_fn
        self.policy_calls = []
        self._gate = gate
        self.data_dir_fn = data_dir_fn

    def policy(self, view):
        self.policy_calls.append(view)
        if self.policy_fn is None:
            from compose_plugins.host import HostPolicy
            return HostPolicy()
        return self.policy_fn(view)

    def data_dir(self, domain):
        if self.data_dir_fn is not None:
            return self.data_dir_fn(self, domain)
        return super().data_dir(domain)

    def consent_gate(self, request):
        if self._gate is not None:
            self.gate_calls.append(request)
            from compose_plugins.host import ConsentDecision
            return self._gate(request, ConsentDecision)
        return super().consent_gate(request)


def make03(tmp_path, level="inprocess", **kw):
    from compose_plugins.lifecycle import PluginManager
    host = Host03(Path(tmp_path) / f"state-{level}", level, **kw)
    pm = PluginManager(host)
    MADE.append(pm)
    return host, pm


def pkg(tmp_path, name, *, version="v1", contract="0.3", **edits):
    """A hello-world copy stating ``contract``; ``edits`` are top-level manifest
    keys to set (``version_str`` sets the manifest ``version``; ``None`` deletes)."""
    def edit(d):
        d["contract"] = contract
        vs = edits.pop("version_str", None)
        if vs is not None:
            d["version"] = vs
        for k, v in edits.items():
            if v is None:
                d.pop(k, None)
            else:
                d[k] = v
    return fixture_copy(Path(tmp_path), version, edit=edit, name=name)


def do_install(pm, src, *, operator="op", accepted=True, **kw):
    p = pm.prepare_install(src)
    e = p.content.eula
    if e is not None:
        kw.setdefault("consented_eula_sha256", e.sha256)
    if p.content.warnings:                      # the operator ticks every box unless told not to
        kw.setdefault("acknowledged_warnings", acks_of(p))
    pm.install(src, consented_sha256=p.manifest_sha256, operator=operator, accepted=accepted,
               **kw)
    return p


def do_upgrade(pm, src, *, operator="op", accepted=True, **kw):
    p = pm.prepare_upgrade(src)
    e = p.content.eula
    if e is not None:
        kw.setdefault("consented_eula_sha256", e.sha256)
    if p.gate and p.content.warnings:
        kw.setdefault("acknowledged_warnings", acks_of(p))
    pm.upgrade(src, consented_sha256=p.manifest_sha256, operator=operator, accepted=accepted,
               **kw)
    return p


def acks_of(prompt) -> dict:
    """The full ``acknowledged_warnings`` mapping for a prompt."""
    return {w.key: w.sha256 for w in prompt.content.warnings}


def tree_state(pm) -> tuple:
    """What an aborted operation must leave byte-identical: installs.json, the
    config store, the installed code tree (and its content)."""
    root = Path(pm.host.state_root)
    out = {}
    for p in sorted((root / "installed").rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = sha(p.read_bytes())
    cfg = {p.name: p.read_bytes() for p in sorted((root / "config").glob("*"))}
    ij = (root / "installs.json")
    return (ij.read_bytes() if ij.exists() else b"", cfg, out)


def read_jsonl(path) -> "list[dict]":
    p = Path(path)
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []
