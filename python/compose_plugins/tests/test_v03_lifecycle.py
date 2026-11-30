"""Contract 0.3: consent triggers, the declaration-change predicate, refuse
always stops, and the operator-attributed lifecycle record
([CXC-PC-V03-CONSENT-TRIGGERS], [CXC-PC-V03-DECLARATION-CHANGE-PREDICATE],
[CXC-PC-V03-REFUSE-ALWAYS-STOPS], [CXC-PC-V03-LIFECYCLE-RECORD] and their tests).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from v03_helpers import (
    AGENT, D, Host03, acks_of, consent_lines, do_install, do_upgrade, log_lines, make03,
    pkg, read_jsonl, sha, tree_state, web_app, wsgi,
)
from v02_helpers import eula_package

PKG_ROOT = Path(__file__).resolve().parents[1]
W1 = {"id": "heads-up", "title": "Heads up", "text": "Take care with this one."}


def _host_warning_policy(view):
    from compose_plugins.host import HostPolicy
    if AGENT in view.capabilities:
        return HostPolicy(warnings=({"id": "agent-msg", "title": "Agents can message this",
                                     "text": "This plug-in can send messages to agents."},))
    return HostPolicy()


# =========================================================================== #
# [CXC-PC-V03-DECLARATION-CHANGE-PREDICATE]
# =========================================================================== #
H = lambda t: sha(t)  # noqa: E731


@pytest.mark.parametrize("old,new,want", [
    ({}, {}, False),
    (None, None, False),
    ({}, {"capabilities": [AGENT]}, True),
    ({"capabilities": [AGENT]}, {"capabilities": [AGENT]}, False),
    ({"capabilities": [AGENT, "x-a"]}, {"capabilities": [AGENT]}, False),       # removed
    ({"capabilities": [AGENT]}, {"capabilities": [AGENT, "x-a"]}, True),        # added
    ({}, {"warning_digests": {"plugin:w": H("a")}}, True),                      # new
    ({"warning_digests": {"plugin:w": H("a")}}, {"warning_digests": {"plugin:w": H("b")}}, True),
    ({"warning_digests": {"plugin:w": H("a")}}, {"warning_digests": {"plugin:w": H("a")}}, False),
    ({"warning_digests": {"plugin:w": H("a")}}, {}, False),                      # removed
    ({"warning_digests": {"plugin:w": H("a")}},
     {"warning_digests": {"plugin:w": H("a"), "host:h": H("z")}}, True),         # a host one
    ({"warning_digests": {"plugin:w": H("a")}},
     {"warning_digests": {"host:w": H("a")}}, True),                             # key differs
    ({"capabilities": None, "warning_digests": None}, {"capabilities": [], "warning_digests": {}},
     False),
])
def test_CXC_PC_V03_DECLARATION_CHANGE_PREDICATE_table(old, new, want):
    from compose_plugins.consent import declarations_change
    assert declarations_change(old, new) is want


# =========================================================================== #
# [CXC-PC-V03-T-GATE-CALLS]
# =========================================================================== #
def test_CXC_PC_V03_T_GATE_CALLS(tmp_path):
    host, pm = make03(tmp_path, policy_fn=None)
    spy = host.gate_calls
    counts, n_consent = [], [0]

    def step(name, fn, want):
        before, c0 = len(spy), len(consent_lines(pm))
        fn()
        got = len(spy) - before
        assert got == want, f"{name}: gate called {got} times, want {want}"
        assert len(consent_lines(pm)) - c0 == want, f"{name}: consent lines != gate calls"
        counts.append((name, got))

    v1 = pkg(tmp_path, "g-v1")
    step("install", lambda: do_install(pm, v1), 1)
    step("configure", lambda: pm.configure(D, {"greeting": "hi"}, operator="o"), 0)
    step("enable", lambda: pm.enable(D, operator="o"), 0)
    step("disable", lambda: pm.disable(D, operator="o"), 0)
    step("enable-again", lambda: pm.enable(D, operator="o"), 0)
    nonwiden = pkg(tmp_path, "g-nonwidening", version_str="1.0.1")
    step("upgrade-nonwidening", lambda: do_upgrade(pm, nonwiden), 0)
    v2 = pkg(tmp_path, "g-v2", version="v2")                            # adds a subscribe
    step("upgrade-widening", lambda: do_upgrade(pm, v2), 1)
    eula = eula_package(tmp_path, contract="0.3", version="v2", name="g-eula")
    step("upgrade-eula-only", lambda: do_upgrade(pm, eula), 1)
    cap = eula_package(tmp_path, contract="0.3", version="v2", name="g-cap",
                       edit=lambda d: d.update(capabilities=[AGENT]))
    step("upgrade-adds-capability", lambda: do_upgrade(
        pm, cap, acknowledged_warnings=None), 1)
    warn = eula_package(tmp_path, contract="0.3", version="v2", name="g-warn",
                        edit=lambda d: d.update(capabilities=[AGENT], warnings=[W1]))
    step("upgrade-adds-warning", lambda: do_upgrade(
        pm, warn, acknowledged_warnings={"plugin:heads-up": sha(W1["text"])}), 1)
    changed = eula_package(tmp_path, contract="0.3", version="v2", name="g-changed", edit=lambda d:
                           d.update(capabilities=[AGENT],
                                    warnings=[{**W1, "text": "Take MORE care."}]))
    step("upgrade-changes-warning-text", lambda: do_upgrade(
        pm, changed, acknowledged_warnings={"plugin:heads-up": sha("Take MORE care.")}), 1)
    retitled = eula_package(tmp_path, contract="0.3", version="v2", name="g-retitled", edit=lambda d:
                            d.update(capabilities=[AGENT],
                                     warnings=[{**W1, "title": "Other title",
                                                "text": "Take MORE care."}]))
    step("upgrade-changes-title-only", lambda: do_upgrade(pm, retitled), 0)
    removed = eula_package(tmp_path, contract="0.3", version="v2", name="g-removed",
                           edit=lambda d: d.update(capabilities=[AGENT]))
    step("upgrade-removes-warning", lambda: do_upgrade(pm, removed), 0)
    nocap = eula_package(tmp_path, contract="0.3", version="v2", name="g-nocap")
    step("upgrade-removes-capability", lambda: do_upgrade(pm, nocap), 0)
    step("uninstall", lambda: pm.uninstall(D, operator="o"), 0)
    print(counts)
    # one consent line per gate call and no other line
    assert len(consent_lines(pm)) == len(spy) == 6


def test_CXC_PC_V03_CONSENT_TRIGGERS_license_and_purpose_alone_are_not_triggers(tmp_path):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "t1"))
    n = len(host.gate_calls)
    do_upgrade(pm, pkg(tmp_path, "t2", version_str="1.0.2", license="MIT"))
    assert len(host.gate_calls) == n


# =========================================================================== #
# [CXC-PC-V03-T-UPGRADE-ADDS-AGENT-MESSAGING]
# =========================================================================== #
def _agent_setup(tmp_path, gate=None):
    host, pm = make03(tmp_path, policy_fn=_host_warning_policy, gate=gate)
    do_install(pm, pkg(tmp_path, "am-v1"))
    host.gate_calls.clear()
    up = pkg(tmp_path, "am-up", capabilities=[AGENT])
    return host, pm, up


def _digest():
    return sha("This plug-in can send messages to agents.")


def test_CXC_PC_V03_T_UPGRADE_ADDS_AGENT_MESSAGING_a_library_full_mapping(tmp_path):
    host, pm, up = _agent_setup(tmp_path)
    p = pm.prepare_upgrade(up)
    assert p.gate is True
    assert [w.key for w in p.content.warnings] == ["host:agent-msg"]
    assert "required by this host" in p.content.text()
    n_log = len(log_lines(pm))
    do_upgrade(pm, up, acknowledged_warnings={"host:agent-msg": _digest()})
    assert len(host.gate_calls) == 1
    rec = consent_lines(pm)[-1]
    assert rec["decision"] == "granted"
    assert rec["acknowledged_warnings"] == [{"id": "host:agent-msg", "sha256": _digest()}]
    entry = log_lines(pm)[n_log]
    assert entry["event"] == "upgrade" and entry["consent_basis"] == "recorded"
    assert pm.record(D)["capabilities"] == [AGENT]
    assert pm.record(D)["warning_digests"] == {"host:agent-msg": _digest()}
    # a second upgrade that adds nothing calls no gate
    do_upgrade(pm, pkg(tmp_path, "am-up2", capabilities=[AGENT], version_str="1.0.2"))
    assert len(host.gate_calls) == 1


def test_CXC_PC_V03_T_UPGRADE_ADDS_AGENT_MESSAGING_b_web_accept(tmp_path):
    host, pm, up = _agent_setup(tmp_path)
    from compose_plugins.web import PluginManagerApp
    host.auth_hook = lambda env: env.get("_ident")
    app = PluginManagerApp(pm)
    st, hd, page = wsgi(app, "/pm", f"/plugin/{D}/upgrade/prepare", "POST",
                        {"source": str(up)})
    assert st == "200 OK", page
    assert "required by this host" in page and "name='ack'" in page
    assert len(host.gate_calls) == 0                       # prepare asks nothing
    from html.parser import HTMLParser
    class P(HTMLParser):
        def __init__(self):
            super().__init__(); self.hidden = {}; self.boxes = []
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "input" and a.get("type") == "hidden":
                self.hidden.setdefault(a["name"], a.get("value"))
            if tag == "input" and a.get("type") == "checkbox":
                self.boxes.append((a["name"], a["value"]))
    pp = P(); pp.feed(page)
    assert pp.boxes == [("ack", "host:agent-msg")]
    form = {k: v for k, v in pp.hidden.items() if k != "decision"}
    st, hd, page = wsgi(app, "/pm", f"/plugin/{D}/upgrade/decide", "POST", form,
                        pairs=[("decision", "accept"), ("ack", "host:agent-msg")])
    assert st == "303 See Other", page
    assert len(host.gate_calls) == 1
    rec = consent_lines(pm)[-1]
    assert rec["acknowledged_warnings"] == [{"id": "host:agent-msg", "sha256": _digest()}]
    assert log_lines(pm)[-1]["consent_basis"] == "recorded" and log_lines(pm)[-1]["event"] in (
        "upgrade", "enable")


def _decline_runs(tmp_path, how):
    host, pm, up = _agent_setup(
        tmp_path, gate=(lambda r, CD: CD("refused" if r.kind == "upgrade" else "granted", "gate"))
        if how == "gate-refuses" else None)
    before = tree_state(pm)
    n_consent, n_log = len(consent_lines(pm)), len(log_lines(pm))
    if how == "library-refuse":
        with pytest.raises(Exception) as ei:
            do_upgrade(pm, up, accepted=False)
    elif how == "gate-refuses":
        with pytest.raises(Exception) as ei:
            do_upgrade(pm, up, accepted=True, acknowledged_warnings={"host:agent-msg": _digest()})
    else:
        from compose_plugins.web import PluginManagerApp
        host.auth_hook = lambda env: env.get("_ident")
        app = PluginManagerApp(pm)
        st, hd, page = wsgi(app, "", f"/plugin/{D}/upgrade/prepare", "POST", {"source": str(up)})
        p = pm.prepare_upgrade(up)
        form = {"source": str(up), "sha256": p.manifest_sha256}
        st, hd, page = wsgi(app, "", f"/plugin/{D}/upgrade/decide", "POST", form,
                            pairs=[("decision", "refuse")])
        ei = None
    return host, pm, before, n_consent, n_log


@pytest.mark.parametrize("how", ["library-refuse", "web-refuse", "gate-refuses"])
def test_CXC_PC_V03_T_UPGRADE_ADDS_AGENT_MESSAGING_c_d_decline_stops(tmp_path, how):
    from compose_plugins.lifecycle import ConsentDenied
    host, pm, before, n_consent, n_log = _decline_runs(tmp_path, how)
    # [CXC-PC-V03-RULING-REFUSE-BEFORE-GATE]: a refuse (accepted=False) never reaches the
    # gate; a gate that itself refuses is asked exactly once
    assert len(host.gate_calls) == (1 if how == "gate-refuses" else 0)
    assert tree_state(pm) == before                        # v1 untouched, byte for byte
    assert pm.record(D)["version"] == "1.0.0" and "capabilities" not in pm.record(D)
    new_consent = consent_lines(pm)[n_consent:]
    assert len(new_consent) == 1 and new_consent[0]["decision"] == "refused"
    assert "acknowledged_warnings" not in new_consent[0]
    new_log = log_lines(pm)[n_log:]
    if how == "web-refuse":
        # [CXC-PC-V03-RULING-REFUSE-BEFORE-GATE], clarified: the web's gated refuse is record_decline: one `refused`
        # consent line and NO lifecycle entry (RULING-RECORD-DECLINE-UNCHANGED)
        assert new_log == []
        return
    assert [e["event"] for e in new_log] == ["decline"]
    assert new_log[0]["result"] == "declined" and new_log[0]["consent_basis"] == "recorded"
    assert new_log[0]["consent_id"] == sha(json.dumps(new_consent[0], sort_keys=True,
                                                      ensure_ascii=False))


# =========================================================================== #
# [CXC-PC-V03-NC-UPGRADE-DECLINED] and [CXC-PC-V03-REFUSE-ALWAYS-STOPS]
# =========================================================================== #
def _nonwidening(tmp_path):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "d-v1"))
    pm.configure(D, {"greeting": "hi"}, operator="cfg")
    pm.enable(D, operator="en")
    assert pm.status(D) == "running"
    return host, pm, pkg(tmp_path, "d-v1b", version_str="1.0.1")


def test_CXC_PC_V03_NC_UPGRADE_DECLINED_library(tmp_path):
    from compose_plugins.errors import OperatorDeclined, PluginContractRefusal
    host, pm, up = _nonwidening(tmp_path)
    before = tree_state(pm)
    n_consent, n_log, gate0 = len(consent_lines(pm)), len(log_lines(pm)), len(host.gate_calls)
    stopped = []
    real_stop = pm._stop
    pm._stop = lambda d: (stopped.append(d), real_stop(d))[1]
    p = pm.prepare_upgrade(up)
    assert p.gate is False
    with pytest.raises(OperatorDeclined) as ei:
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="alice", accepted=False)
    assert issubclass(OperatorDeclined, PluginContractRefusal)
    assert str(ei.value) == f"upgrade of '{D}' 1.0.1 DECLINED by the operator; nothing changed"
    assert tree_state(pm) == before
    assert stopped == [] and pm.status(D) == "running"      # the running plug-in was not stopped
    assert len(host.gate_calls) == gate0 and len(consent_lines(pm)) == n_consent
    (entry,) = log_lines(pm)[n_log:]
    assert entry["event"] == "decline" and entry["result"] == "declined"
    assert entry["consent"] is None and entry["consent_basis"] == "none"
    assert entry["consent_id"] is None and entry["operator"] == "alice"
    assert entry["version"] == "1.0.1" and entry["manifest_sha256"] == p.manifest_sha256
    assert entry["from_state"] == entry["to_state"] == "enabled"
    # a second run with accepted=True upgrades and writes no consent line
    pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="alice", accepted=True)
    assert pm.record(D)["version"] == "1.0.1" and len(consent_lines(pm)) == n_consent
    assert len(host.gate_calls) == gate0


def test_CXC_PC_V03_NC_UPGRADE_DECLINED_web(tmp_path):
    host, pm, up = _nonwidening(tmp_path)
    from compose_plugins.web import PluginManagerApp
    host.auth_hook = lambda env: env.get("_ident")
    app = PluginManagerApp(pm)
    st, hd, page = wsgi(app, "/pm", f"/plugin/{D}/upgrade/prepare", "POST", {"source": str(up)})
    assert st == "200 OK"
    assert ">Upgrade<" in page and ">Cancel<" in page
    assert ">accept<" not in page and ">refuse<" not in page and ">Accept<" not in page
    assert "value='upgrade'" in page and "value='cancel'" in page
    p = pm.prepare_upgrade(up)
    form = {"source": str(up), "sha256": p.manifest_sha256}
    before = tree_state(pm)
    n_consent, n_log = len(consent_lines(pm)), len(log_lines(pm))
    for pairs in ([("decision", "cancel")], [("decision", "refuse")], [], [("decision", "yes")],
                  [("decision", "upgrade"), ("decision", "upgrade")],
                  [("decision", "upgrade"), ("decision", "cancel")]):
        st, hd, page = wsgi(app, "/pm", f"/plugin/{D}/upgrade/decide", "POST", form,
                            pairs=pairs)
        assert st == "303 See Other", (pairs, st, page)
        assert hd["Location"] == f"/pm/plugin/{D}"
        assert tree_state(pm) == before
    assert len(consent_lines(pm)) == n_consent
    entries = log_lines(pm)[n_log:]
    assert [e["event"] for e in entries] == ["decline"] * 6
    st, hd, page = wsgi(app, "/pm", f"/plugin/{D}/upgrade/decide", "POST", form,
                        pairs=[("decision", "upgrade")])
    assert st == "303 See Other" and pm.record(D)["version"] == "1.0.1"
    assert len(consent_lines(pm)) == n_consent


def test_CXC_PC_V03_REFUSE_ALWAYS_STOPS_gated_screen_keeps_accept_and_refuse(tmp_path):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "g-v1"))
    host2, pm2, app = web_app(tmp_path / "w")
    st, hd, page = wsgi(app, "", "/install/prepare", "POST",
                        {"source": str(pkg(tmp_path, "g-other"))})
    assert ">Accept<" in page and ">Refuse<" in page and ">Upgrade<" not in page
    up = pkg(tmp_path, "g-v2", version="v2")
    do_install(pm2, pkg(tmp_path, "g-v1b"))
    st, hd, page = wsgi(app, "", f"/plugin/{D}/upgrade/prepare", "POST", {"source": str(up)})
    assert ">Accept<" in page and ">Refuse<" in page and ">Cancel<" not in page


def test_CXC_PC_V03_REFUSE_ALWAYS_STOPS_accepted_stays_a_required_keyword(tmp_path):
    host, pm, up = _nonwidening(tmp_path)
    p = pm.prepare_upgrade(up)
    with pytest.raises(TypeError):
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o")


def test_CXC_PC_V03_REFUSE_ALWAYS_STOPS_decline_append_failure_is_swallowed(tmp_path,
                                                                           monkeypatch):
    from compose_plugins.errors import OperatorDeclined
    host, pm, up = _nonwidening(tmp_path)
    p = pm.prepare_upgrade(up)

    def boom(event):
        raise OSError("disk full")
    monkeypatch.setattr(pm.install_log, "append", boom)
    with pytest.raises(OperatorDeclined):               # the caller's exception, unchanged
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o", accepted=False)


def test_CXC_PC_V03_NC_UPGRADE_DECLINED_mutation_removes_the_accepted_check(tmp_path):
    """The mutation check of CXC-PC-NEGATIVE-CONTROLS: remove the accepted check in
    a scratch copy and the control FAILS; it passes on the unmutated copy."""
    from test_v03_manifest import _mutated_copy, _run_control
    node = "test_CXC_PC_V03_NC_UPGRADE_DECLINED_library"
    here = str(Path(__file__).resolve()) + "::" + node
    import os
    mut = _mutated_copy(tmp_path, "lifecycle.py", "            elif not accepted:\n",
                        "            elif False:\n")

    def run(root, bt):
        env = dict(os.environ)
        env["PYTHONPATH"] = f"{root}{os.pathsep}{PKG_ROOT.parent / 'composebus'}"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                               "-x", "--rootdir", str(PKG_ROOT), "--basetemp", str(bt), here],
                              capture_output=True, text=True, env=env, timeout=300,
                              cwd=str(root))
    bad = run(mut, tmp_path / "bt1")
    print(bad.stdout[-1000:])
    assert bad.returncode != 0 and "1 failed" in bad.stdout and "DID NOT RAISE" in bad.stdout
    good = run(PKG_ROOT, tmp_path / "bt2")
    assert good.returncode == 0 and "1 passed" in good.stdout


# =========================================================================== #
# [CXC-PC-V03-T-LIFECYCLE-RECORD]
# =========================================================================== #
def _lifecycle_run(tmp_path):
    host, pm = make03(tmp_path)
    data = host.data_dir(D)
    data.mkdir(parents=True)
    (data / "x.txt").write_text("data")
    do_install(pm, pkg(tmp_path, "l-v1"), operator="op-install")
    pm.configure(D, {"greeting": "CANARY-CONFIG-7"}, operator="op-config")
    pm.enable(D, operator="op-enable")
    pm.disable(D, operator="op-disable")
    pm.enable(D, operator="op-enable2")
    from compose_plugins.errors import OperatorDeclined
    nonw = pkg(tmp_path, "l-v1b", version_str="1.0.1")
    with pytest.raises(OperatorDeclined):
        do_upgrade(pm, nonw, operator="op-decline", accepted=False)
    do_upgrade(pm, pkg(tmp_path, "l-v2", version="v2"), operator="op-upgrade")   # widening
    pm.uninstall(D, delete_data=True, operator="op-uninstall")
    return host, pm


def test_CXC_PC_V03_T_LIFECYCLE_RECORD(tmp_path):
    host, pm = _lifecycle_run(tmp_path)
    log = log_lines(pm)
    got = [(e["seq"], e["event"], e["operator"], e["result"]) for e in log]
    print(got)
    assert [e["seq"] for e in log] == list(range(1, len(log) + 1))
    assert [(e["event"], e["operator"]) for e in log] == [
        ("install", "op-install"), ("configure", "op-config"), ("enable", "op-enable"),
        ("disable", "op-disable"), ("enable", "op-enable2"), ("decline", "op-decline"),
        ("upgrade", "op-upgrade"), ("enable", "op-upgrade"), ("uninstall", "op-uninstall")]
    for e in log:
        base = {"seq", "at", "host", "event", "domain", "from_state", "to_state", "version",
                "manifest_sha256", "consent", "consent_basis", "operator", "result",
                "consent_id"}
        assert set(e) == base | ({"data"} if e["event"] == "uninstall" else set()), e
        assert e["result"] == ("declined" if e["event"] == "decline" else "ok")
        assert (e["consent_id"] is None) == (e["consent"] is None)
        if e["event"] in ("configure", "decline"):
            assert e["from_state"] == e["to_state"]
    assert log[-1]["data"] == "deleted"
    # each non-null consent_id is the sha256 of the matching consent LINE
    raw = (Path(host.state_root) / "consent.jsonl").read_text().splitlines()
    digests = {hashlib.sha256(x.encode("utf-8")).hexdigest() for x in raw}
    ids = [e["consent_id"] for e in log if e["consent_id"] is not None]
    assert ids and all(i in digests for i in ids)
    assert "CANARY-CONFIG-7" not in (Path(host.state_root) / "installs.jsonl").read_text()
    # the divergence check never treats configure or decline as an unreflected event
    assert pm.install_log_findings() == ()


def test_CXC_PC_V03_T_LIFECYCLE_RECORD_install_log_has_no_new_public_method():
    from compose_plugins.store import InstallLog
    public = sorted(n for n in vars(InstallLog) if not n.startswith("_"))
    assert public == ["append", "events", "last_seq", "scan"]


def test_CXC_PC_V03_T_LIFECYCLE_RECORD_fault_append_raises_on_configure(tmp_path, monkeypatch):
    from compose_plugins.errors import InstallLogRefused
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "f1"))
    pm.configure(D, {"greeting": "before"}, operator="o")
    cfg = Path(host.state_root) / "config" / f"{D}.json"
    before = (cfg.read_bytes(), tree_state(pm))
    n = len(log_lines(pm))
    puts = []
    real_put = pm.configs.put
    pm.configs.put = lambda *a, **k: (puts.append(a), real_put(*a, **k))[1]

    def boom(event):
        raise OSError("boom")
    monkeypatch.setattr(pm.install_log, "append", boom)
    with pytest.raises(InstallLogRefused) as ei:
        pm.configure(D, {"greeting": "after"}, operator="o")
    assert str(pm.install_log.path) in str(ei.value) and "OSError" in str(ei.value)
    assert "boom" not in str(ei.value)
    assert puts == [] and (cfg.read_bytes(), tree_state(pm)) == before
    assert len(log_lines(pm)) == n


def test_CXC_PC_V03_T_LIFECYCLE_RECORD_fault_config_write_fails_leaves_an_abort(tmp_path,
                                                                                monkeypatch):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "f1b"))
    n = len(log_lines(pm))

    def boom(*a, **k):
        raise PermissionError("no")
    monkeypatch.setattr(pm.configs, "put", boom)
    with pytest.raises(PermissionError):
        pm.configure(D, {"greeting": "x"}, operator="o")
    new = log_lines(pm)[n:]
    assert [e["event"] for e in new] == ["configure", "abort"]
    assert new[1]["aborts_seq"] == new[0]["seq"] and new[1]["reason"] == "PermissionError"
    assert new[1]["result"] == "aborted" and new[1]["operator"] == "o"
    assert new[1]["consent_id"] is None


def test_CXC_PC_V03_T_LIFECYCLE_RECORD_fault_snapshot_write_fails_after_disable(tmp_path,
                                                                                monkeypatch):
    import compose_plugins.store as store
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "f2"))
    pm.enable(D, operator="o")
    ij = Path(host.state_root) / "installs.json"
    before = ij.read_bytes()
    n = len(log_lines(pm))
    real = store._atomic_write

    def failing(path, data):
        raise OSError("replace failed")
    monkeypatch.setattr(store, "_atomic_write", failing)
    with pytest.raises(OSError):
        pm.disable(D, operator="op-d")
    monkeypatch.setattr(store, "_atomic_write", real)
    new = log_lines(pm)[n:]
    assert [e["event"] for e in new] == ["disable", "abort"]
    assert new[1]["aborts_seq"] == new[0]["seq"] and new[1]["operator"] == "op-d"
    assert ij.read_bytes() == before


def test_CXC_PC_V03_T_LIFECYCLE_RECORD_fault_decline_append_fails(tmp_path, monkeypatch):
    from compose_plugins.lifecycle import ConsentDenied
    host, pm = make03(tmp_path)
    f3 = pkg(tmp_path, "f3")
    p = pm.prepare_install(f3)
    n = len(consent_lines(pm))

    def boom(event):
        raise OSError("boom")
    monkeypatch.setattr(pm.install_log, "append", boom)
    with pytest.raises(ConsentDenied):                   # the original exception, unchanged
        pm.install(f3, consented_sha256=p.manifest_sha256, operator="o",
                   accepted=False)
    assert len(consent_lines(pm)) == n + 1               # the refused consent record stays


def test_CXC_PC_V03_LIFECYCLE_RECORD_decline_at_a_gate_that_refused(tmp_path):
    from compose_plugins.lifecycle import ConsentDenied
    host, pm = make03(tmp_path)
    src = pkg(tmp_path, "gd")
    p = pm.prepare_install(src)
    with pytest.raises(ConsentDenied):
        pm.install(src, consented_sha256=p.manifest_sha256, operator="op-no", accepted=False)
    (e,) = log_lines(pm)
    rec = consent_lines(pm)[-1]
    assert e["event"] == "decline" and e["result"] == "declined" and e["operator"] == "op-no"
    assert e["from_state"] == e["to_state"] == "available"
    assert e["consent"] == rec and e["consent_basis"] == "recorded"
    assert e["consent_id"] == sha(json.dumps(rec, sort_keys=True, ensure_ascii=False))
    assert e["version"] == "1.0.0" and e["manifest_sha256"] == p.manifest_sha256
    assert pm.state(D) == "available"


@pytest.mark.parametrize("bad", ["", "   ", "a\nb", "a b", "x" * 201, 7])
def test_CXC_PC_V03_LIFECYCLE_RECORD_bad_operator_is_not_written(tmp_path, bad):
    from compose_plugins.errors import InstallLogRefused
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "op1"), operator="ok")
    before, n = tree_state(pm), len(log_lines(pm))
    for call in (lambda: pm.configure(D, {}, operator=bad), lambda: pm.enable(D, operator=bad),
                 lambda: pm.uninstall(D, operator=bad)):
        with pytest.raises(InstallLogRefused):
            call()
    up = pkg(tmp_path, "op2", version_str="1.0.3")
    p = pm.prepare_upgrade(up)
    with pytest.raises(InstallLogRefused):
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator=bad, accepted=True)
    assert tree_state(pm) == before and len(log_lines(pm)) == n


def test_CXC_PC_V03_LIFECYCLE_RECORD_operator_null_when_none_supplied(tmp_path):
    """[CXC-PC-V03-RULING-OPERATOR-NULL] and a 200 code point operator is allowed."""
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "on"), operator="x" * 200)
    pm.configure(D, {})
    pm.enable(D)
    assert [e["operator"] for e in log_lines(pm)] == ["x" * 200, None, None]


def test_CXC_PC_V03_LIFECYCLE_RECORD_carried_consent_id_for_enable(tmp_path):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "cc"))
    pm.enable(D, operator="o")
    e = log_lines(pm)[-1]
    rec = consent_lines(pm)[0]
    assert e["consent_basis"] == "carried"
    assert e["consent_id"] == sha(json.dumps(rec, sort_keys=True, ensure_ascii=False))


def test_CXC_PC_V03_RULING_RECORD_DECLINE_UNCHANGED(tmp_path):
    """record_decline still writes one consent line and no lifecycle entry."""
    host, pm = make03(tmp_path)
    p = pm.prepare_install(pkg(tmp_path, "rd"))
    n_log, n_consent = len(log_lines(pm)), len(consent_lines(pm))
    pm.record_decline(p, decided_by="nobody")
    assert len(consent_lines(pm)) == n_consent + 1 and len(log_lines(pm)) == n_log


# =========================================================================== #
# [CXC-PC-V03-LIFECYCLE-RECORD-COMPAT]: the 0.3 reader
# =========================================================================== #
def _entry(**kw):
    base = {"at": "2026-11-28T00:00:00Z", "host": "testhost", "event": "enable", "domain": D,
            "from_state": "installed", "to_state": "enabled", "version": "1.0.0",
            "manifest_sha256": "a" * 64, "consent": None, "consent_basis": "none",
            "operator": "op", "result": "ok", "consent_id": None}
    base.update(kw)
    return base


def _line(seq, e, drop=()):
    d = {**e, "seq": seq}
    for k in drop:
        d.pop(k)
    return (json.dumps(d, sort_keys=True) + "\n").encode()


def test_CXC_PC_V03_LIFECYCLE_RECORD_COMPAT_reader(tmp_path):
    from compose_plugins.store import InstallLog
    v02 = _entry()
    for k in ("operator", "result", "consent_id"):
        v02.pop(k)
    p = tmp_path / "installs.jsonl"
    # a mixed file of 0.2 and 0.3 lines reads with no finding
    p.write_bytes(_line(1, v02) + _line(2, _entry()) + _line(3, _entry(event="configure",
                 from_state="enabled", to_state="enabled")))
    evs, problems = InstallLog(p).scan()
    assert [e["seq"] for e in evs] == [1, 2, 3] and problems == []
    # only some of the three new keys, an unknown key, data on a non-uninstall: bad-keys
    cases = {
        "some-new-keys": _line(4, _entry(), drop=("result",)),
        "unknown-key": _line(4, {**_entry(), "zzz": 1}),
        "data-on-enable": _line(4, {**_entry(), "data": "kept"}),
        "uninstall-without-data": _line(4, _entry(event="uninstall", to_state="uninstalled")),
    }
    for name, bad in cases.items():
        p.write_bytes(_line(1, v02) + bad)
        evs, problems = InstallLog(p).scan()
        assert [e["seq"] for e in evs] == [1] and problems == [(2, "bad-keys")], name
    # bad values: consent_id not hex, null while consent is not, wrong result, bad data
    rec = {"domain": D, "version": "1.0.0", "manifest_sha256": "a" * 64, "granted": [],
           "decided_by": "x", "decided_at": "2026-11-28T00:00:00Z", "host": "testhost",
           "decision": "granted"}
    bad_values = [
        _entry(consent=rec, consent_basis="recorded", consent_id="nothex"),
        _entry(consent=rec, consent_basis="recorded", consent_id=None),
        _entry(consent_id="a" * 64),
        _entry(result="declined"),
        _entry(event="decline", result="ok"),
        _entry(operator="a\nb"),
        {**_entry(event="uninstall", to_state="uninstalled"), "data": "gone"},
    ]
    for i, e in enumerate(bad_values):
        p.write_bytes(_line(1, v02) + _line(2, e))
        assert InstallLog(p).scan()[1] == [(2, "bad-value")], i
    # the new event names exist only in the 0.3 shape
    v02_decline = {k: v for k, v in _entry(event="decline").items()
                   if k not in ("operator", "result", "consent_id")}
    p.write_bytes(_line(1, v02_decline))
    assert InstallLog(p).scan()[1] == [(1, "bad-value")]


MEASURE_020 = r"""
import json, sys
print("compose_plugins", __import__("compose_plugins").__version__,
      __import__("compose_plugins").__file__)
from compose_plugins.store import InstallLog, install_log_findings
from pathlib import Path
root = Path(sys.argv[1])
log = InstallLog(root / "installs.jsonl")
evs, problems = log.scan()
print("valid events:", [(e["seq"], e["event"]) for e in evs])
print("problems:", problems)
f = install_log_findings(root / "installs.jsonl", root / "installs.json")
print("findings:", [(x.kind, x.line, x.code) for x in f])
print("last_seq:", log.last_seq())
"""


def test_CXC_PC_V03_T_READS_0_2_e_a_0_2_reader_reports_0_3_lines_as_bad_keys(tmp_path):
    """STORES-COMPAT (e): the released 0.2.0 library, named by
    COMPOSE_PLUGINS_V020_PYTHON (a python with compose-plugins==0.2.0 installed),
    reports each 0.3 line of a state root written by this library as malformed
    ``bad-keys`` and nothing blocks."""
    py = __import__("os").environ.get("COMPOSE_PLUGINS_V020_PYTHON")
    if not py:
        pytest.skip("COMPOSE_PLUGINS_V020_PYTHON is not set: the released 0.2.0 reader "
                    "check (STORES-COMPAT e) was NOT exercised here")
    host, pm = _lifecycle_run(tmp_path)
    n_lines = len(log_lines(pm))
    r = subprocess.run([py, "-I", "-c", MEASURE_020, str(host.state_root)],
                       capture_output=True, text=True, timeout=120)
    print(r.stdout, r.stderr)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "compose_plugins 0.2.0" in r.stdout
    assert "valid events: []" in r.stdout
    assert r.stdout.count("bad-keys") >= n_lines * 2 - 2        # problems + findings lists
    assert "last_seq: 0" in r.stdout


def test_CXC_PC_V03_T_READS_0_2_a_a_0_2_state_root_loads_and_takes_the_next_seq(tmp_path):
    from compose_plugins.lifecycle import PluginManager
    host, pm = make03(tmp_path)
    root = Path(host.state_root)
    v02 = _entry(event="install", from_state="available", to_state="installed")
    for k in ("operator", "result", "consent_id"):
        v02.pop(k)
    (root / "installs.jsonl").write_bytes(_line(1, v02))
    (root / "installs.json").write_text(json.dumps({D: {
        "domain": D, "state": "installed", "version": "1.0.0", "manifest_sha256": "a" * 64,
        "manifest": {}, "granted": [], "runs_as": "inprocess", "consented_runs_as": "inprocess",
        "path": str(root / "installed" / D), "installed_at": "x", "event_seq": 1}}))
    pm2 = PluginManager(host)
    assert pm2.install_log_findings() == ()               # a 0.2 root reads without a finding
    # the first 0.3 entry takes the next seq
    seq = pm2._event("configure", D, "installed", "installed", "1.0.0", "a" * 64, operator="o")
    assert seq == 2
    assert pm2.install_log.events()[-1]["operator"] == "o"
