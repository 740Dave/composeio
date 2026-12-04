"""Characterization of two readers of the append-only install log in
``compose_plugins.store``: ``_event_problem`` (the FIRST problem of one event
object, so the order of its checks is behaviour) and ``install_log_findings``
(an ordered tuple of findings; kinds, fields, texts and order are behaviour,
and nothing is ever written or repaired).

These tests pin what the code does today, including odd inputs. Synthetic data
only.
"""
from __future__ import annotations

import copy
import json
import os

import pytest

from compose_plugins import store
from compose_plugins.store import InstallLogFinding as F
from compose_plugins.store import _event_problem, install_log_findings

SHA = "a" * 64
SHB = "b" * 64
AT = "2026-11-27T00:00:00Z"


def consent() -> dict:
    return {"domain": "hello_world", "version": "1.0.0", "manifest_sha256": SHA,
            "granted": [], "decided_by": "operator", "decided_at": AT,
            "host": "testhost", "decision": "granted"}


def ev02(**kw) -> dict:
    """A valid 0.2 event."""
    base = {"seq": 1, "at": AT, "host": "testhost", "event": "install",
            "domain": "hello_world", "from_state": "available", "to_state": "installed",
            "version": "1.0.0", "manifest_sha256": SHA, "consent": None,
            "consent_basis": "none"}
    base.update(kw)
    return base


def abort02(**kw) -> dict:
    return ev02(**{"event": "abort", "aborts_seq": 1, "reason": "ValueError", **kw})


def ev03(**kw) -> dict:
    """A valid 0.3 entry."""
    return ev02(**{"operator": None, "result": "ok", "consent_id": None, **kw})


def without(d: dict, *keys: str) -> dict:
    return {k: v for k, v in d.items() if k not in keys}


class Spy:
    """Records the ordered calls to the two collaborators of _event_problem."""

    def __init__(self, monkeypatch, *, consent_raises=None):
        from compose_plugins import consent as consent_mod
        self.calls: list = []
        real_from_json = consent_mod.ConsentRecord.from_json
        real_operator_problem = store.operator_problem

        def from_json(d):
            self.calls.append(("from_json", copy.deepcopy(d)))
            if consent_raises is not None:
                raise consent_raises
            return real_from_json(d)

        def operator_problem(operator):
            self.calls.append(("operator_problem", operator))
            return real_operator_problem(operator)

        monkeypatch.setattr(consent_mod.ConsentRecord, "from_json", staticmethod(from_json))
        monkeypatch.setattr(store, "operator_problem", operator_problem)

    @property
    def names(self) -> list:
        return [c[0] for c in self.calls]


# =========================================================================== #
# _event_problem: not an object, key sets
# =========================================================================== #
@pytest.mark.parametrize("obj", [None, [], [ev02()], "x", "", 0, 1, 1.5, True, (), b"{}"],
                         ids=repr)
def test_event_problem_not_an_object(obj):
    assert _event_problem(obj) == "not-an-object"


def test_event_problem_valid_shapes():
    for name in ("install", "upgrade", "enable", "disable", "uninstall"):
        assert _event_problem(ev02(event=name)) is None, name
    assert _event_problem(abort02()) is None
    for name in ("install", "upgrade", "enable", "disable", "configure"):
        assert _event_problem(ev03(event=name)) is None, name
    assert _event_problem(ev03(event="decline", result="declined")) is None
    assert _event_problem(ev03(event="uninstall", data="kept")) is None
    assert _event_problem(abort02(operator=None, result="aborted", consent_id=None)) is None
    with_consent = ev02(consent=consent(), consent_basis="recorded")
    assert _event_problem(with_consent) is None
    assert _event_problem({**with_consent, "consent_basis": "carried"}) is None
    assert _event_problem(ev03(consent=consent(), consent_basis="recorded",
                               consent_id=SHB, operator="someone")) is None


def test_event_problem_a_dict_subclass_is_an_object():
    class D(dict):
        pass
    assert _event_problem(D(ev02())) is None
    assert _event_problem(D()) == "bad-keys"


@pytest.mark.parametrize("key", store.EVENT_KEYS)
def test_event_problem_each_missing_key_is_bad_keys(key):
    assert _event_problem(without(ev02(), key)) == "bad-keys"
    assert _event_problem(without(ev03(), key)) == "bad-keys"
    assert _event_problem(without(abort02(), key)) == "bad-keys"


def test_event_problem_key_sets():
    bad = "bad-keys"
    assert _event_problem({}) == bad
    assert _event_problem({**ev02(), "extra": 1}) == bad
    assert _event_problem({**ev03(), "extra": 1}) == bad
    assert _event_problem({**ev02(), 1: 1}) == bad
    assert _event_problem({**ev02(), None: 1}) == bad
    # abort keys belong to an abort event only, and both are needed
    assert _event_problem(ev02(aborts_seq=1, reason="ValueError")) == bad
    assert _event_problem(without(abort02(), "aborts_seq")) == bad
    assert _event_problem(without(abort02(), "reason")) == bad
    assert _event_problem(without(abort02(operator=None, result="aborted", consent_id=None),
                                  "reason")) == bad
    # a mixture of 0.2 and 0.3 keys is neither
    for missing in (("operator",), ("result",), ("consent_id",), ("operator", "result"),
                    ("operator", "consent_id"), ("result", "consent_id")):
        assert _event_problem(without(ev03(), *missing)) == bad, missing
    # ``data`` is a key of a 0.3 uninstall, and of nothing else
    assert _event_problem(ev03(event="uninstall")) == bad
    assert _event_problem(ev03(data="kept")) == bad
    assert _event_problem(ev02(event="uninstall", data="kept")) == bad
    assert _event_problem(ev02(data="kept")) == bad
    assert _event_problem(abort02(operator=None, result="aborted", consent_id=None,
                                  data="kept")) == bad
    # an event name that is not a string, or unhashable, only decides the key set
    assert _event_problem(ev02(event=None)) == "bad-value"
    assert _event_problem(ev02(event=["abort"])) == "bad-value"
    assert _event_problem(ev02(event={"a": 1})) == "bad-value"
    assert _event_problem(without(ev02(), "event")) == bad


def test_event_problem_bad_keys_is_named_before_any_bad_value(monkeypatch):
    spy = Spy(monkeypatch)
    all_bad = {k: object() for k in store.EVENT_KEYS if k != "seq"}
    assert _event_problem(all_bad) == "bad-keys"
    assert _event_problem({**ev02(seq=0, at=5, consent=consent(), consent_basis="recorded"),
                           "extra": 1}) == "bad-keys"
    assert spy.calls == []


def test_event_problem_event_names_of_each_version():
    for name in ("configure", "decline"):
        assert _event_problem(ev02(event=name)) == "bad-value", name
    for name in ("", "Install", "install ", "installed", "abort ", None, 1, True, []):
        assert _event_problem(ev02(event=name)) == "bad-value", name
        assert _event_problem(ev03(event=name)) == "bad-value", name


# =========================================================================== #
# _event_problem: the values every event has
# =========================================================================== #
GOOD_VALUES = [
    ("seq", 1), ("seq", 2), ("seq", 10 ** 30),
    ("at", "2026-11-27T00:00:00.5Z"), ("at", "0000-00-00T00:00:00Z"),
    ("at", "9999-99-99T99:99:99.000000000001Z"),
    ("host", "a"), ("host", "a0_"), ("host", "bus"),
    ("domain", "a"), ("domain", "z9_z"),
    ("from_state", "available"), ("from_state", "installed"), ("from_state", "enabled"),
    ("from_state", "disabled"), ("from_state", "uninstalled"),
    ("to_state", "available"), ("to_state", "installed"), ("to_state", "enabled"),
    ("to_state", "disabled"), ("to_state", "uninstalled"),
    ("version", "1"), ("version", " "), ("version", "x\ny"), ("version", "0" * 5000),
    ("manifest_sha256", "0123456789abcdef" * 4),
]
BAD_VALUES = [
    ("seq", 0), ("seq", -1), ("seq", True), ("seq", False), ("seq", 1.0), ("seq", "1"),
    ("seq", None), ("seq", [1]), ("seq", float("nan")),
    ("at", None), ("at", 0), ("at", ""), ("at", "2026-11-27T00:00:00"),
    ("at", "2026-11-27T00:00:00z"), ("at", "2026-11-27 00:00:00Z"),
    ("at", "2026-11-27T00:00:00.Z"), ("at", "2026-11-27T00:00:00Z\n"),
    ("at", " 2026-11-27T00:00:00Z"), ("at", "2026-11-27T00:00:00+00:00"),
    ("at", "26-11-27T00:00:00Z"), ("at", ["2026-11-27T00:00:00Z"]),
    ("host", None), ("host", 1), ("host", ""), ("host", "Host"), ("host", "0a"),
    ("host", "_a"), ("host", "a-b"), ("host", "a b"), ("host", "a\n"), ("host", ["a"]),
    ("domain", None), ("domain", 1), ("domain", ""), ("domain", "Hello"), ("domain", "0a"),
    ("domain", "a.b"), ("domain", "a\n"), ("domain", True),
    ("from_state", None), ("from_state", ""), ("from_state", "Installed"),
    ("from_state", "removed"), ("from_state", 0), ("from_state", ["installed"]),
    ("from_state", {"a": 1}),
    ("to_state", None), ("to_state", ""), ("to_state", "ENABLED"), ("to_state", "gone"),
    ("to_state", 1), ("to_state", ["enabled"]),
    ("version", ""), ("version", None), ("version", 1), ("version", 1.0),
    ("version", ["1.0.0"]), ("version", True),
    ("manifest_sha256", None), ("manifest_sha256", ""), ("manifest_sha256", "a" * 63),
    ("manifest_sha256", "a" * 65), ("manifest_sha256", "A" * 64),
    ("manifest_sha256", "g" * 64), ("manifest_sha256", "a" * 64 + "\n"),
    ("manifest_sha256", 0), ("manifest_sha256", ["a" * 64]),
    ("consent_basis", None), ("consent_basis", ""), ("consent_basis", "None"),
    ("consent_basis", "recorded"), ("consent_basis", "carried"), ("consent_basis", 0),
    ("consent_basis", ["none"]),
    ("consent", consent()), ("consent", {}), ("consent", 0), ("consent", ""),
    ("consent", False), ("consent", []),
]


@pytest.mark.parametrize("key,value", GOOD_VALUES, ids=repr)
def test_event_problem_good_values(key, value):
    assert _event_problem(ev02(**{key: value})) is None
    assert _event_problem(ev03(**{key: value})) is None


@pytest.mark.parametrize("key,value", BAD_VALUES, ids=repr)
def test_event_problem_bad_values(key, value, monkeypatch):
    spy = Spy(monkeypatch)
    for make in (ev02, ev03, abort02):
        obj = make(**{key: value})
        before = copy.deepcopy(obj)
        assert _event_problem(obj) == "bad-value"
        assert repr(obj) == repr(before)
    # the first problem ends the judgement: no collaborator is asked
    assert spy.calls == []


# =========================================================================== #
# _event_problem: consent, and the order of the collaborators
# =========================================================================== #
def test_event_problem_consent_and_basis_go_together():
    for basis in ("recorded", "carried"):
        assert _event_problem(ev02(consent=None, consent_basis=basis)) == "bad-value"
        assert _event_problem(ev02(consent=consent(), consent_basis=basis)) is None
    assert _event_problem(ev02(consent=consent(), consent_basis="none")) == "bad-value"
    # a consent that is present does not excuse a basis that is not a basis
    for basis in ("", "bogus", "Recorded", None, 0, ["recorded"]):
        assert _event_problem(ev02(consent=consent(), consent_basis=basis)) == "bad-value"
        assert _event_problem(ev03(consent=consent(), consent_basis=basis,
                                   consent_id=SHB)) == "bad-value"
    # falsy values that are not None count as a consent that is present
    for falsy in ({}, [], "", 0, False):
        assert _event_problem(ev02(consent=falsy, consent_basis="recorded")) == "bad-value"
        assert _event_problem(ev02(consent=falsy, consent_basis="none")) == "bad-value"


@pytest.mark.parametrize("bad", [
    {}, [], "", 0, False, "text", without(consent(), "host"), {**consent(), "extra": 1},
    {**consent(), "decision": "maybe"}, {**consent(), "manifest_sha256": "A" * 64},
    {**consent(), "granted": ["b", "a"]}, {**consent(), "granted": "ab"},
    {**consent(), "eula_sha256": None}, {**consent(), "ui_exposure": None},
    {**consent(), "host": "Bad Host"}], ids=repr)
def test_event_problem_a_refused_consent_record_is_a_bad_value(bad, monkeypatch):
    spy = Spy(monkeypatch)
    obj = ev03(consent=bad, consent_basis="recorded", consent_id=SHB, operator="someone")
    before = copy.deepcopy(obj)
    assert _event_problem(obj) == "bad-value"
    assert obj == before
    # the record was read once, and the 0.3 values were never judged
    assert spy.calls == [("from_json", bad)]


@pytest.mark.parametrize("exc", [ValueError("v"), KeyError("k"), TypeError("t"),
                                 RecursionError("r"), RuntimeError("x"), OSError("o"),
                                 Exception()], ids=repr)
def test_event_problem_any_exception_from_the_consent_record_is_a_bad_value(exc, monkeypatch):
    spy = Spy(monkeypatch, consent_raises=exc)
    obj = ev03(consent=consent(), consent_basis="recorded", consent_id=SHB)
    assert _event_problem(obj) == "bad-value"
    assert spy.names == ["from_json"]


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), SystemExit(3), GeneratorExit()],
                         ids=repr)
def test_event_problem_a_base_exception_from_the_consent_record_leaves(exc, monkeypatch):
    Spy(monkeypatch, consent_raises=exc)
    with pytest.raises(type(exc)) as got:
        _event_problem(ev02(consent=consent(), consent_basis="recorded"))
    assert got.value is exc


def test_event_problem_order_of_collaborators(monkeypatch):
    spy = Spy(monkeypatch)
    c = consent()

    def calls(obj):
        spy.calls.clear()
        return _event_problem(obj), list(spy.names)

    # no consent: the record parser is not asked; a 0.2 event has no operator
    assert calls(ev02()) == (None, [])
    assert calls(abort02()) == (None, [])
    assert calls(ev03()) == (None, ["operator_problem"])
    # consent: the record is read exactly once, before the operator is judged
    assert calls(ev02(consent=c, consent_basis="recorded")) == (None, ["from_json"])
    assert calls(ev03(consent=c, consent_basis="recorded", consent_id=SHB)) == \
        (None, ["from_json", "operator_problem"])
    assert spy.calls == [("from_json", c), ("operator_problem", None)]
    # the abort values are judged after the consent record and before the operator
    bad_abort = abort02(consent=c, consent_basis="recorded", aborts_seq=0, operator="",
                        result="aborted", consent_id=SHB)
    assert calls(bad_abort) == ("bad-value", ["from_json"])
    bad_reason = abort02(reason="not a class", operator=None, result="aborted",
                         consent_id=None)
    assert calls(bad_reason) == ("bad-value", [])
    good_abort = abort02(consent=c, consent_basis="recorded", operator="someone",
                         result="aborted", consent_id=SHB)
    assert calls(good_abort) == (None, ["from_json", "operator_problem"])
    assert spy.calls[-1] == ("operator_problem", "someone")
    # the operator is judged first among the 0.3 values, whatever the others are
    assert calls(ev03(result="nope", consent_id=5)) == ("bad-value", ["operator_problem"])
    assert calls(ev03(event="uninstall", data="nope")) == ("bad-value", ["operator_problem"])
    # a bad operator is the problem even when every other 0.3 value is good
    assert calls(ev03(operator="")) == ("bad-value", ["operator_problem"])


class ReadsRecorded(dict):
    """A dict that records which keys are read, in order."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.reads: list = []

    def __getitem__(self, key):
        self.reads.append(key)
        return super().__getitem__(key)


def test_event_problem_reads_the_values_in_a_fixed_order():
    common = ["seq", "seq", "at", "at", "host", "host", "event", "domain", "domain",
              "from_state", "to_state", "version", "version", "manifest_sha256",
              "manifest_sha256", "consent_basis", "consent", "consent_basis", "consent"]
    abort = ["aborts_seq", "aborts_seq", "reason", "reason", "reason"]
    new = ["consent_id", "operator", "result", "consent"]

    def reads(obj, want):
        d = ReadsRecorded(obj)
        assert _event_problem(d) == want
        return d.reads

    assert reads(ev02(), None) == common
    assert reads(abort02(), None) == common + abort
    assert reads(ev03(), None) == common + new
    assert reads(ev03(event="uninstall", data="kept"), None) == common + new + ["data"]
    assert reads(abort02(operator=None, result="aborted", consent_id=None), None) == \
        common + abort + new
    c = {"consent": consent(), "consent_basis": "recorded"}
    assert reads(ev02(**c), None) == common + ["consent"]
    assert reads(abort02(operator=None, result="aborted", consent_id=SHB, **c), None) == \
        common + ["consent"] + abort + new
    # the first value that is bad is the last one read
    assert reads(ev02(seq=0), "bad-value") == ["seq", "seq"]
    assert reads(ev02(seq="1"), "bad-value") == ["seq"]
    assert reads(ev02(at="x"), "bad-value") == common[:4]
    assert reads(ev02(host=None), "bad-value") == common[:5]
    assert reads(ev02(event="x"), "bad-value") == common[:7]
    assert reads(ev02(to_state="x"), "bad-value") == common[:11]
    assert reads(ev02(version=""), "bad-value") == common[:13]
    assert reads(ev02(consent_basis="x"), "bad-value") == common[:16]
    assert reads(abort02(reason="A" * 201), "bad-value") == common + abort[:4]
    assert reads(ev03(operator=""), "bad-value") == common + new[:2]
    assert reads(ev03(result="x"), "bad-value") == common + new[:3]
    assert reads({**ev02(), "extra": 1}, "bad-keys") == []


def test_event_problem_uses_the_operator_problem_of_the_module(monkeypatch):
    seen = []
    monkeypatch.setattr(store, "operator_problem", lambda op: seen.append(op) or "refused")
    assert _event_problem(ev03(operator="fine")) == "bad-value"
    monkeypatch.setattr(store, "operator_problem", lambda op: seen.append(op))
    assert _event_problem(ev03(operator="")) is None
    assert seen == ["fine", ""]


# =========================================================================== #
# _event_problem: the abort values
# =========================================================================== #
@pytest.mark.parametrize("key,value,want", [
    ("aborts_seq", 1, None), ("aborts_seq", 7, None), ("aborts_seq", 10 ** 30, None),
    ("aborts_seq", 0, "bad-value"), ("aborts_seq", -1, "bad-value"),
    ("aborts_seq", True, "bad-value"), ("aborts_seq", 1.0, "bad-value"),
    ("aborts_seq", "1", "bad-value"), ("aborts_seq", None, "bad-value"),
    ("aborts_seq", [1], "bad-value"),
    ("reason", "X", None), ("reason", "_", None), ("reason", "_a1", None),
    ("reason", "A" * 200, None), ("reason", "A" * 201, "bad-value"),
    ("reason", "", "bad-value"), ("reason", "1a", "bad-value"), ("reason", "a b", "bad-value"),
    ("reason", "a.b", "bad-value"), ("reason", "A\n", "bad-value"),
    ("reason", "é", "bad-value"), ("reason", None, "bad-value"), ("reason", 5, "bad-value"),
    ("reason", ["A"], "bad-value"), ("reason", b"A", "bad-value"),
], ids=repr)
def test_event_problem_abort_values(key, value, want):
    assert _event_problem(abort02(**{key: value})) == want
    assert _event_problem(abort02(operator=None, result="aborted", consent_id=None,
                                  **{key: value})) == want


def test_event_problem_abort_values_are_judged_only_on_an_abort():
    # the two abort keys on another event are a key-set problem, never a value problem
    assert _event_problem(ev02(aborts_seq=0, reason="")) == "bad-keys"


# =========================================================================== #
# _event_problem: the 0.3 values
# =========================================================================== #
@pytest.mark.parametrize("operator,want", [
    (None, None), ("x", None), ("a b", None), ("x" * 200, None), ("é" * 200, None),
    ("x" * 201, "bad-value"), ("", "bad-value"), (" ", "bad-value"), ("\t", "bad-value"),
    ("a\nb", "bad-value"), ("a\rb", "bad-value"), ("a b", "bad-value"),
    (5, "bad-value"), (0, "bad-value"), (False, "bad-value"), (["x"], "bad-value"),
    ({}, "bad-value"), (b"x", "bad-value"),
], ids=repr)
def test_event_problem_operator(operator, want):
    assert _event_problem(ev03(operator=operator)) == want
    # a 0.2 event has no operator key at all
    assert _event_problem(ev02(operator=operator)) == "bad-keys"


RESULT_OF = {"install": "ok", "upgrade": "ok", "enable": "ok", "disable": "ok",
             "configure": "ok", "uninstall": "ok", "decline": "declined", "abort": "aborted"}


@pytest.mark.parametrize("event", sorted(RESULT_OF))
def test_event_problem_result_follows_the_event(event):
    extra = {"data": "none"} if event == "uninstall" else {}
    make = abort02 if event == "abort" else ev02
    for result in ("ok", "declined", "aborted", "", "OK", None, 0, True, ["ok"]):
        obj = make(event=event, operator=None, result=result, consent_id=None, **extra)
        want = None if result == RESULT_OF[event] else "bad-value"
        assert _event_problem(obj) == want, result


@pytest.mark.parametrize("cid,with_consent,want", [
    (None, False, None), (SHB, True, None), ("0123456789abcdef" * 4, True, None),
    (SHB, False, "bad-value"), (None, True, "bad-value"),
    ("", False, "bad-value"), ("", True, "bad-value"), (0, False, "bad-value"),
    (False, False, "bad-value"), ("b" * 63, True, "bad-value"), ("b" * 65, True, "bad-value"),
    ("B" * 64, True, "bad-value"), ("b" * 64 + "\n", True, "bad-value"),
    (5, True, "bad-value"), ([SHB], True, "bad-value"), (True, True, "bad-value"),
], ids=repr)
def test_event_problem_consent_id_goes_with_consent(cid, with_consent, want):
    kw = {"consent": consent(), "consent_basis": "recorded"} if with_consent else {}
    assert _event_problem(ev03(consent_id=cid, **kw)) == want


@pytest.mark.parametrize("data,want", [
    ("kept", None), ("deleted", None), ("none", None),
    ("", "bad-value"), ("Kept", "bad-value"), ("kept ", "bad-value"), (None, "bad-value"),
    (0, "bad-value"), (False, "bad-value"), (["kept"], "bad-value"), ({}, "bad-value"),
], ids=repr)
def test_event_problem_data_choice_of_an_uninstall(data, want):
    assert _event_problem(ev03(event="uninstall", data=data)) == want


def test_event_problem_never_changes_its_argument():
    for obj in (ev02(), abort02(), ev03(event="uninstall", data="kept"),
                ev03(consent=consent(), consent_basis="recorded", consent_id=SHB),
                ev02(seq=0), {**ev02(), "extra": [1, {"a": 2}]},
                ev02(consent={"granted": [1, 2]}, consent_basis="recorded")):
        before = copy.deepcopy(obj)
        order = list(obj)
        _event_problem(obj)
        assert obj == before and list(obj) == order


# =========================================================================== #
# install_log_findings
# =========================================================================== #
def jl(*events: dict) -> bytes:
    return b"".join((json.dumps(e, sort_keys=True) + "\n").encode() for e in events)


def tree(root) -> dict:
    """Every path under root with its kind, bytes, mode and modification time."""
    seen = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in sorted(dirnames + filenames):
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            body = None
            if os.path.islink(p):
                body = os.readlink(p)
            elif os.path.isfile(p):
                try:
                    with open(p, "rb") as fh:
                        body = fh.read()
                except OSError:
                    body = "unreadable"
            seen[os.path.relpath(p, root)] = (st.st_mode, st.st_mtime_ns, st.st_size, body)
    return seen


def run(tmp_path, log=None, installs=None):
    """Write the two files (bytes, or an object dumped as JSON; None = absent),
    call install_log_findings, and show that nothing on disk changed."""
    log_path, installs_path = tmp_path / "installs.jsonl", tmp_path / "installs.json"
    if log is not None:
        log_path.write_bytes(log)
    if installs is not None:
        installs_path.write_bytes(installs if isinstance(installs, bytes)
                                  else json.dumps(installs).encode())
    before = tree(tmp_path)
    got = install_log_findings(log_path, installs_path)
    assert tree(tmp_path) == before
    assert isinstance(got, tuple)
    return got


def rec(seq, state="installed", version="1.0.0", **kw) -> dict:
    return {"state": state, "version": version, "manifest_sha256": SHA,
            "event_seq": seq, **kw}


UNREFLECTED = ("installs.jsonl event {seq} ({event} of {domain} {version}) is not "
               "reflected in installs.json (record is at event {at})")
CHANGED = ("installs.json record for {domain} is at event {at} ({event}) but differs "
           "from it in {fields}; installs.json changed without an installs.jsonl event")
AHEAD = ("installs.json record for {domain} is at event {at}, beyond the last event "
         "{last} of installs.jsonl")
STAGED = ("data/{name} is a data folder staged for deletion by an uninstall that "
          "succeeded but could not remove it; a host cleanup may remove it")


def test_findings_none_when_nothing_exists_or_all_agrees(tmp_path):
    assert run(tmp_path) == ()
    (tmp_path / "a").mkdir()
    assert run(tmp_path / "a", log=b"", installs={}) == ()
    (tmp_path / "b").mkdir()
    assert run(tmp_path / "b", log=jl(ev02()), installs={"hello_world": rec(1)}) == ()
    assert install_log_findings(tmp_path / "no" / "x.jsonl", tmp_path / "no" / "x.json") == ()


def test_findings_malformed_lines_and_seq_gaps(tmp_path):
    log = (b"not json\n" + jl(ev02(seq=2)) + b"[]\n" + jl({"seq": 3})
           + jl(ev02(seq=3, host="BAD")) + jl(ev02(seq=2)) + b"\xff\xfe\n" + b"\n"
           + jl(ev02(seq=5)) + jl(ev02(seq=9))[:-1])
    got = run(tmp_path, log=log, installs={"hello_world": rec(9)})

    def bad(n, code):
        return F("malformed-line", None, None, n, code,
                 f"installs.jsonl line {n} is malformed ({code}) and is skipped")
    assert got == (
        bad(1, "not-json"), bad(3, "not-an-object"), bad(4, "bad-keys"), bad(5, "bad-value"),
        bad(6, "seq-not-increasing"), bad(7, "not-json"), bad(8, "not-json"),
        F("seq-gap", None, 2, 2, None, "installs.jsonl seq jumps to 2 at line 2"),
        F("seq-gap", None, 5, 9, None, "installs.jsonl seq jumps to 5 at line 9"),
        F("seq-gap", None, 9, 10, None, "installs.jsonl seq jumps to 9 at line 10"),
    )


def test_findings_half_line_at_the_end(tmp_path):
    whole = jl(ev02(seq=1), ev02(seq=2))
    got = run(tmp_path, log=whole[:-40], installs={"hello_world": rec(1)})
    assert got == (F("malformed-line", None, None, 2, "torn-last-line",
                     "installs.jsonl line 2 is malformed (torn-last-line) and is skipped"),)
    # a whole event with no line feed after it is valid, and is compared
    (tmp_path / "b").mkdir()
    got = run(tmp_path / "b", log=whole[:-1], installs={"hello_world": rec(1)})
    assert got == (F("unreflected-event", "hello_world", 2, None, None, UNREFLECTED.format(
        seq=2, event="install", domain="hello_world", version="1.0.0", at=1)),)


def test_findings_unreadable_log(tmp_path):
    def unreadable(name, cls):
        return F("unreadable", None, None, None, None, f"{name} cannot be read ({cls})")
    # the log is a folder: read_bytes refuses
    a = tmp_path / "a"
    (a / "installs.jsonl").mkdir(parents=True)
    (a / "data" / ".deleting-hello_world-3").mkdir(parents=True)
    (a / "installs.json").write_text(json.dumps({"hello_world": rec(4)}))
    before = tree(a)
    # with no log there is nothing to compare: not the staged folder, not the snapshot
    assert install_log_findings(a / "installs.jsonl", a / "installs.json") == (
        unreadable("installs.jsonl", "IsADirectoryError"),)
    # ... and installs.json is still read, its finding after the log's
    (a / "installs.json").write_text("[]")
    assert install_log_findings(a / "installs.jsonl", a / "installs.json") == (
        unreadable("installs.jsonl", "IsADirectoryError"),
        unreadable("installs.json", "ValueError"))
    (a / "installs.json").write_text(json.dumps({"hello_world": rec(4)}))
    os.utime(a / "installs.json", ns=(before["installs.json"][1],) * 2)
    assert tree(a) == before
    # the log is a link to nothing: it does not exist, but it is still read
    b = tmp_path / "b"
    b.mkdir()
    os.symlink(b / "nowhere", b / "installs.jsonl")
    assert run(b, installs={"hello_world": rec(4)}) == (
        unreadable("installs.jsonl", "FileNotFoundError"),)
    # a link to a real log is read through
    c = tmp_path / "c"
    c.mkdir()
    (c / "real").write_bytes(jl(ev02()))
    os.symlink(c / "real", c / "installs.jsonl")
    assert run(c, installs={}) == (F("unreflected-event", "hello_world", 1, None, None,
                                     UNREFLECTED.format(seq=1, event="install",
                                                        domain="hello_world",
                                                        version="1.0.0", at=0)),)


@pytest.mark.parametrize("body,cls", [
    (b"[]", "ValueError"), (b"null", "ValueError"), (b"3", "ValueError"),
    (b'"text"', "ValueError"), (b"", "JSONDecodeError"), (b"{", "JSONDecodeError"),
    (b"\xff", "UnicodeDecodeError"), (b"[" * 100000, "RecursionError"),
], ids=repr)
def test_findings_unreadable_snapshot_still_reports_the_log(tmp_path, body, cls):
    (tmp_path / "data" / ".deleting-hello_world-2").mkdir(parents=True)
    got = run(tmp_path, log=b"x\n" + jl(ev02(seq=2)), installs=body)
    # the log's own findings and the staged folder, and no comparison at all
    assert got == (
        F("malformed-line", None, None, 1, "not-json",
          "installs.jsonl line 1 is malformed (not-json) and is skipped"),
        F("seq-gap", None, 2, 2, None, "installs.jsonl seq jumps to 2 at line 2"),
        F("staged-data-left", "hello_world", 2, None, None,
          STAGED.format(name=".deleting-hello_world-2")),
        F("unreadable", None, None, None, None, f"installs.json cannot be read ({cls})"),
    )


def test_findings_snapshot_is_a_folder(tmp_path):
    (tmp_path / "installs.json").mkdir()
    assert run(tmp_path, log=jl(ev02())) == (
        F("unreadable", None, None, None, None,
          "installs.json cannot be read (IsADirectoryError)"),)


def test_findings_paths_given_as_text(tmp_path):
    # the paths are used as Path objects; plain text is answered, not raised
    (tmp_path / "installs.jsonl").write_bytes(jl(ev02()))
    (tmp_path / "installs.json").write_text("{}")
    got = install_log_findings(str(tmp_path / "installs.jsonl"),
                               str(tmp_path / "installs.json"))
    assert got == (
        F("unreadable", None, None, None, None,
          "installs.jsonl cannot be read (AttributeError)"),
        F("unreadable", None, None, None, None,
          "installs.json cannot be read (AttributeError)"))
    # a readable log and a text snapshot path: the staged-folder look is skipped too
    got = install_log_findings(tmp_path / "installs.jsonl", str(tmp_path / "installs.json"))
    assert got == (F("unreadable", None, None, None, None,
                     "installs.json cannot be read (AttributeError)"),)


def test_findings_staged_data_left(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    names = [".deleting-hello_world-3", ".deleting-b-12", ".deleting-b-2", ".deleting-",
             ".deleting-Upper-1", ".deleting-b-x", ".deleting-b-1-2", ".deleting-b-007"]
    for name in names:
        (data / name).mkdir()
    (data / ".deleting-file_not_folder-5").write_text("x")
    for ignored in ("deleting-b-1", ".Deleting-b-1", "hello_world", ".deletin-b-1",
                    ".deletingx-b-1", ".deleting", "x.deleting-b-1"):
        (data / ignored).mkdir()
    (data / "hello_world" / ".deleting-nested-1").mkdir()
    got = run(tmp_path, log=jl(ev02()), installs={"hello_world": rec(1)})

    # no domain and no seq when the name is not <domain>-<digits>; then by domain, seq
    assert [(f.domain, f.seq, f.message) for f in got] == [
        (None, None, STAGED.format(name=".deleting-")),
        (None, None, STAGED.format(name=".deleting-Upper-1")),
        (None, None, STAGED.format(name=".deleting-b-1-2")),
        (None, None, STAGED.format(name=".deleting-b-x")),
        ("b", 2, STAGED.format(name=".deleting-b-2")),
        ("b", 7, STAGED.format(name=".deleting-b-007")),
        ("b", 12, STAGED.format(name=".deleting-b-12")),
        ("file_not_folder", 5, STAGED.format(name=".deleting-file_not_folder-5")),
        ("hello_world", 3, STAGED.format(name=".deleting-hello_world-3")),
    ]
    assert {(f.kind, f.line, f.code) for f in got} == {("staged-data-left", None, None)}


def test_findings_staged_data_needs_a_data_folder_that_can_be_listed(tmp_path):
    a = tmp_path / "a"
    a.mkdir()
    (a / "data").write_text(".deleting-b-1")          # a file named data: nothing to list
    assert run(a, log=b"", installs={}) == ()
    b = tmp_path / "b"
    (b / "data" / ".deleting-b-1").mkdir(parents=True)
    os.chmod(b / "data", 0)
    try:
        if os.access(b / "data", os.R_OK):
            pytest.skip("this user can list a folder with mode 0")
        assert run(b, log=b"", installs={}) == ()
    finally:
        os.chmod(b / "data", 0o700)
    # staged folders are reported when there is no log and no snapshot at all
    c = tmp_path / "c"
    (c / "data" / ".deleting-b-1").mkdir(parents=True)
    assert [(f.kind, f.domain, f.seq) for f in run(c)] == [("staged-data-left", "b", 1)]


def test_findings_unreflected_event(tmp_path):
    log = jl(
        ev02(seq=1, domain="aa"),
        ev02(seq=2, domain="bb"),
        ev02(seq=3, domain="cc", version="2.0.0"),
        ev02(seq=4, domain="dd"),
        ev02(seq=5, domain="ee"),
        ev02(seq=6, domain="ff"),
        ev02(seq=7, domain="gg"),
        ev02(seq=8, domain="aa", event="enable", from_state="installed", to_state="enabled"),
        ev02(seq=9, domain="hh"),
        ev02(seq=10, domain="ii"),
    )
    installs = {
        "aa": rec(1),                              # behind: its last event is 8
        # "bb" has no record at all
        "cc": rec(2, version="2.0.0"),             # behind
        "dd": "installed",                         # not an object
        "ee": rec(True),                           # a bool is no seq: read as 0
        "ff": rec("6"),                            # text is no seq: read as 0
        "gg": rec(7.0),                            # a float is no seq: read as 0
        "hh": without(rec(9), "event_seq"),        # a 0.1 record: read as 0
        "ii": rec(10),                             # reflected
    }
    got = run(tmp_path, log=log, installs=installs)

    def un(domain, seq, at, event="install", version="1.0.0"):
        return F("unreflected-event", domain, seq, None, None, UNREFLECTED.format(
            seq=seq, event=event, domain=domain, version=version, at=at))
    assert got == (un("aa", 8, 1, event="enable"), un("bb", 2, 0),
                   un("cc", 3, 2, version="2.0.0"), un("dd", 4, 0), un("ee", 5, 0),
                   un("ff", 6, 0), un("gg", 7, 0), un("hh", 9, 0))


def test_findings_record_ahead_of_its_last_event_is_not_unreflected(tmp_path):
    # a record that names a later seq than the domain's last event (but not beyond the log)
    log = jl(ev02(seq=1, domain="aa"), ev02(seq=2, domain="bb"))
    assert run(tmp_path, log=log, installs={"aa": rec(2), "bb": rec(2)}) == ()


def test_findings_aborted_and_non_snapshot_events_are_not_expected(tmp_path):
    c = consent()
    log = jl(
        ev03(seq=1, domain="aa"),
        ev03(seq=2, domain="aa", event="enable", from_state="installed", to_state="enabled"),
        abort02(seq=3, domain="aa", aborts_seq=2, operator=None, result="aborted",
                consent_id=None),
        ev03(seq=4, domain="aa", event="configure"),
        ev03(seq=5, domain="aa", event="decline", result="declined"),
        ev03(seq=6, domain="bb", event="configure"),
        ev03(seq=7, domain="cc", consent=c, consent_basis="recorded", consent_id=SHB),
        abort02(seq=8, domain="cc", aborts_seq=7),
        ev02(seq=9, domain="dd"),
        abort02(seq=10, domain="zz", aborts_seq=9),     # an abort from another domain counts
        abort02(seq=11, domain="ee", aborts_seq=99),    # an abort of nothing
    )
    # aa is expected at 1 (2 was aborted; 3, 4, 5 write no snapshot); bb, cc, dd, ee at nothing
    assert run(tmp_path, log=log, installs={"aa": rec(1)}) == ()
    (tmp_path / "b").mkdir()
    got = run(tmp_path / "b", log=log, installs={})
    assert got == (F("unreflected-event", "aa", 1, None, None, UNREFLECTED.format(
        seq=1, event="install", domain="aa", version="1.0.0", at=0)),)
    # an abort names a seq whatever its place: an abort BEFORE the event it names counts too
    (tmp_path / "c").mkdir()
    early = jl(abort02(seq=1, domain="aa", aborts_seq=2), ev02(seq=2, domain="aa"))
    assert run(tmp_path / "c", log=early, installs={}) == ()


def test_findings_snapshot_changed_without_event(tmp_path):
    log = jl(
        ev02(seq=1, domain="aa"),
        ev02(seq=2, domain="bb"),
        ev02(seq=3, domain="cc"),
        ev02(seq=4, domain="dd", event="uninstall", from_state="installed",
             to_state="uninstalled"),
        ev02(seq=5, domain="ee"),
        ev02(seq=6, domain="ff"),
        ev02(seq=7, domain="gg"),
        abort02(seq=8, domain="hh", aborts_seq=7),
        ev03(seq=9, domain="ii", event="configure"),
        ev02(seq=10, domain="jj"),
        ev02(seq=11, domain="kk"),
        ev02(seq=12, domain="ll"),
        ev02(seq=13, domain="mm"),
    )
    installs = {
        "aa": rec(1, state="disabled"),
        "bb": rec(2, version="9.9.9"),
        "cc": rec(3, manifest_sha256=SHB),
        # uninstalled: version is gone and last_version is compared; no sha is no difference
        "dd": {"state": "uninstalled", "last_version": "1.0.0", "event_seq": 4},
        "ee": {"state": "enabled", "last_version": "3", "manifest_sha256": None,
               "event_seq": 5},
        # ``version`` wins over ``last_version``, even when it is null
        "ff": {"state": "installed", "version": None, "last_version": "1.0.0",
               "manifest_sha256": SHA, "event_seq": 6},
        "gg": rec(7, state="other"),               # its event was aborted, yet still compared
        "hh": rec(8, state="other"),               # names an abort: never compared
        "ii": rec(9, state="other"),               # names a configure: never compared
        "jj": rec(11, state="other"),              # names another domain's event
        "kk": {"event_seq": 11},                   # nothing but the seq
        "ll": rec(12),                             # agrees
        "mm": rec(13, version="1.0.0", last_version="other"),   # agrees
        "nn": rec(0, state="other"),               # at 0: names no event
        "oo": rec(-1, state="other"),
        "pp": "text",
    }
    got = run(tmp_path, log=log, installs=installs)

    def ch(domain, at, fields, event="install"):
        return F("snapshot-changed-without-event", domain, at, None, None, CHANGED.format(
            domain=domain, at=at, event=event, fields=fields))
    assert got == (
        ch("aa", 1, "state"), ch("bb", 2, "version"), ch("cc", 3, "manifest_sha256"),
        ch("ee", 5, "state, version, manifest_sha256"), ch("ff", 6, "version"),
        ch("gg", 7, "state"), ch("kk", 11, "state, version"),
        # gg's install was aborted, so nothing is expected of gg; hh..jj are not behind
    )


def test_findings_snapshot_ahead(tmp_path):
    log = jl(ev02(seq=1, domain="aa"), ev02(seq=2, domain="bb"), ev02(seq=3))
    installs = {"aa": rec(4), "bb": rec(3), "zz": rec(10 ** 20), "yy": rec(True),
                "xx": [9], "hello_world": rec(3)}
    got = run(tmp_path, log=log, installs=installs)
    assert got == (
        F("snapshot-ahead", "aa", None, None, None, AHEAD.format(domain="aa", at=4, last=3)),
        F("snapshot-ahead", "zz", None, None, None,
          AHEAD.format(domain="zz", at=10 ** 20, last=3)),
        # bb is at 3, which is hello_world's event: another domain's, so no comparison
    )
    # no log, an empty log and a log of malformed lines only all end at event 0
    for i, body in enumerate((None, b"", b"junk\n")):
        d = tmp_path / str(i)
        d.mkdir()
        got = run(d, log=body, installs={"aa": rec(1), "bb": rec(0)})
        assert [f for f in got if f.kind != "malformed-line"] == [
            F("snapshot-ahead", "aa", None, None, None,
              AHEAD.format(domain="aa", at=1, last=0))]
    # the last VALID event counts, even when an abort or a configure
    d = tmp_path / "last"
    d.mkdir()
    log = jl(ev02(seq=1, domain="aa"), abort02(seq=5, domain="aa", aborts_seq=1))
    got = run(d, log=log, installs={"aa": rec(5), "bb": rec(6)})
    assert [(f.kind, f.domain, f.seq, f.line) for f in got] == [
        ("seq-gap", None, 5, 2), ("snapshot-ahead", "bb", None, None)]


def test_findings_order_by_kind_domain_line_seq(tmp_path):
    (tmp_path / "data" / ".deleting-mm-4").mkdir(parents=True)
    (tmp_path / "data" / ".deleting-bb-9").mkdir()
    (tmp_path / "data" / ".deleting-?").mkdir()
    log = (b"junk\n" + jl(ev02(seq=2, domain="zz"), ev02(seq=3, domain="bb"),
                          ev02(seq=5, domain="mm")) + b"{}\n" + jl(ev02(seq=8, domain="cc")))
    installs = {"zz": rec(2, state="x"), "mm": rec(77), "cc": rec(8, version="x"),
                "aa": rec(50), "bb": rec(1)}
    got = run(tmp_path, log=log, installs=installs)
    assert [(f.kind, f.domain, f.seq, f.line, f.code) for f in got] == [
        ("malformed-line", None, None, 1, "not-json"),
        ("malformed-line", None, None, 5, "bad-keys"),
        ("seq-gap", None, 2, 2, None),
        ("seq-gap", None, 5, 4, None),
        ("seq-gap", None, 8, 6, None),
        ("snapshot-ahead", "aa", None, None, None),
        ("snapshot-ahead", "mm", None, None, None),
        ("snapshot-changed-without-event", "cc", 8, None, None),
        ("snapshot-changed-without-event", "zz", 2, None, None),
        ("staged-data-left", None, None, None, None),
        ("staged-data-left", "bb", 9, None, None),
        ("staged-data-left", "mm", 4, None, None),
        ("unreflected-event", "bb", 3, None, None),
    ]


def test_findings_equal_sort_keys_keep_the_order_they_were_found_in(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    for name in (".deleting-b", ".deleting-a", ".deleting-c-", ".deleting--1"):
        (data / name).mkdir()
    got = run(tmp_path, log=b"", installs={})
    assert [f.message for f in got] == [STAGED.format(name=n) for n in (
        ".deleting--1", ".deleting-a", ".deleting-b", ".deleting-c-")]


def test_findings_result_is_a_fresh_tuple_of_frozen_findings(tmp_path):
    (tmp_path / "installs.jsonl").write_bytes(b"junk\n")
    one = install_log_findings(tmp_path / "installs.jsonl", tmp_path / "installs.json")
    two = install_log_findings(tmp_path / "installs.jsonl", tmp_path / "installs.json")
    assert one == two and one is not two and type(one) is tuple and len(one) == 1
    assert type(one[0]) is F
    with pytest.raises(Exception):
        one[0].kind = "other"
    # the files are read afresh at every call
    (tmp_path / "installs.jsonl").write_bytes(b"")
    assert install_log_findings(tmp_path / "installs.jsonl", tmp_path / "installs.json") == ()


def test_findings_reads_each_file_in_a_fixed_order(tmp_path, monkeypatch):
    from pathlib import Path
    (tmp_path / "data" / ".deleting-b-1").mkdir(parents=True)
    (tmp_path / "installs.jsonl").write_bytes(jl(ev02()))
    (tmp_path / "installs.json").write_text("{}")
    calls = []
    for name in ("exists", "is_symlink", "read_bytes", "read_text", "is_dir", "iterdir"):
        real = getattr(Path, name)

        def spy(self, *a, _real=real, _name=name, **kw):
            calls.append((_name, self.name))
            return _real(self, *a, **kw)
        monkeypatch.setattr(Path, name, spy)
    got = install_log_findings(tmp_path / "installs.jsonl", tmp_path / "installs.json")
    monkeypatch.undo()
    seen = [c for c in calls if c[1] in ("installs.jsonl", "installs.json", "data")]
    first_of = {c: seen.index(c) for c in seen}
    order = sorted(first_of, key=first_of.get)
    wanted = [("exists", "installs.jsonl"), ("read_bytes", "installs.jsonl"),
              ("exists", "installs.json"), ("read_text", "installs.json"),
              ("is_dir", "data"), ("iterdir", "data")]
    assert [c for c in order if c in wanted] == wanted
    assert ("is_symlink", "installs.jsonl") not in seen   # asked only when it does not exist
    assert [f.kind for f in got] == ["staged-data-left", "unreflected-event"]
    # a log that does not exist: asked whether it is a link, then not read
    calls.clear()
    for name in ("exists", "is_symlink", "read_bytes"):
        real = getattr(Path, name)

        def spy2(self, *a, _real=real, _name=name, **kw):
            calls.append((_name, self.name))
            return _real(self, *a, **kw)
        monkeypatch.setattr(Path, name, spy2)
    install_log_findings(tmp_path / "absent.jsonl", tmp_path / "absent.json")
    monkeypatch.undo()
    mine = [c for c in calls if c[1].startswith("absent")]
    assert ("exists", "absent.jsonl") in mine and ("is_symlink", "absent.jsonl") in mine
    assert ("read_bytes", "absent.jsonl") not in mine
    assert mine.index(("exists", "absent.jsonl")) < mine.index(("is_symlink", "absent.jsonl"))
    assert mine.index(("is_symlink", "absent.jsonl")) < mine.index(("exists", "absent.json"))
