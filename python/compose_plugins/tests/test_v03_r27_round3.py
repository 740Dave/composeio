"""Further spec 95 r27 checks, added after an independent QA run on ac28c6a0 failed: a library
upgrade refuse raises OperatorDeclined, NC9 drives the web manager, and four checks on the
decline record and the data folder. Test names keep the labels they were written with."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from v03_helpers import (
    D, consent_lines, do_install, log_lines, make03, pkg, sha, tree_state,
)
from v02_helpers import eula_package

MSG = "upgrade of 'hello_world' {v} DECLINED by the operator; nothing changed"


# --------------------------------------------------------------------------- #
# A library UPGRADE with accepted=False raises OperatorDeclined (spec message)
# --------------------------------------------------------------------------- #
def _upgrade_cases(tmp_path):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "f1-v1"))
    return host, pm, {
        "no-gate": pkg(tmp_path, "f1-a", version_str="1.0.1"),
        "widening": pkg(tmp_path, "f1-b", version="v2"),
        "eula-change": eula_package(tmp_path, contract="0.3", name="f1-c"),
        "capability-added": pkg(tmp_path, "f1-d", capabilities=["agent-messaging"]),
        "warning-added": pkg(tmp_path, "f1-e", warnings=[{"id": "w", "title": "t", "text": "x"}]),
    }


@pytest.mark.parametrize("case", ["no-gate", "widening", "eula-change", "capability-added",
                                  "warning-added"])
def test_CXC_PC_V03_ROUND3_F1_library_upgrade_refuse_raises_OperatorDeclined(tmp_path, case):
    from compose_plugins.errors import OperatorDeclined
    host, pm, ups = _upgrade_cases(tmp_path)
    up = ups[case]
    p = pm.prepare_upgrade(up)
    assert p.gate is (case != "no-gate")
    before, n_log = tree_state(pm), len(log_lines(pm))
    with pytest.raises(OperatorDeclined) as ei:
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o", accepted=False)
    assert str(ei.value) == MSG.format(v=p.manifest.version)
    assert tree_state(pm) == before and len(host.gate_calls) == 1       # the install's only
    assert [e["event"] for e in log_lines(pm)[n_log:]] == ["decline"]


def test_CXC_PC_V03_ROUND3_F1_library_install_refuse_keeps_ConsentDenied(tmp_path):
    from compose_plugins.errors import OperatorDeclined
    from compose_plugins.lifecycle import ConsentDenied
    host, pm = make03(tmp_path)
    src = pkg(tmp_path, "f1i")
    p = pm.prepare_install(src)
    with pytest.raises(ConsentDenied) as ei:
        pm.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=False)
    assert not isinstance(ei.value, OperatorDeclined)


def test_CXC_PC_V03_ROUND3_F1_a_0_2_caller_catching_ConsentDenied_still_catches_the_upgrade_refuse(
        tmp_path):
    from compose_plugins.errors import OperatorDeclined, PluginContractRefusal
    from compose_plugins.lifecycle import ConsentDenied
    assert issubclass(OperatorDeclined, ConsentDenied)
    assert issubclass(OperatorDeclined, PluginContractRefusal)


# --------------------------------------------------------------------------- #
# NC9 drives the web manager's no-gate upgrade with Cancel and Refuse
# --------------------------------------------------------------------------- #
def _run_nc9(tmp_path, monkeypatch, mutate=None):
    from compose_plugins import conformance
    from test_v02_install_log import Target
    if mutate:
        mutate(monkeypatch)
    monkeypatch.setattr(conformance, "STEPS", tuple(s for s in conformance.STEPS if s.sid == "NC9"))
    out = io.StringIO()
    rc = conformance.run(Target, "inprocess", out=out, workdir=tmp_path / "conf")
    return rc, out.getvalue()


def test_CXC_PC_V03_ROUND3_F2_nc9_runs_the_web_half(tmp_path, monkeypatch):
    rc, text = _run_nc9(tmp_path, monkeypatch)
    assert rc == 0, text
    assert "web decision=cancel: 303 See Other -> /plugin/hello_world" in text
    assert "web decision=refuse: 303 See Other -> /plugin/hello_world" in text


def test_CXC_PC_V03_ROUND3_F2_nc9_fails_when_the_web_cancel_upgrades(tmp_path, monkeypatch):
    def mutate(mp):
        from compose_plugins.web import PluginManagerApp
        mp.setattr(PluginManagerApp, "_accepted", staticmethod(lambda lists: True))
    rc, text = _run_nc9(tmp_path, monkeypatch, mutate)
    assert rc == 1 and "web cancel" in text, text


def test_CXC_PC_V03_ROUND3_F2_nc9_fails_when_the_web_cancel_does_not_redirect(tmp_path,
                                                                              monkeypatch):
    def mutate(mp):
        from compose_plugins.web import PluginManagerApp
        mp.setattr(PluginManagerApp, "_redirect", staticmethod(
            lambda prefix, path: (_ for _ in ()).throw(
                __import__("compose_plugins.web", fromlist=["_Response"])._Response(
                    "200 OK", "x"))))
    rc, text = _run_nc9(tmp_path, monkeypatch, mutate)
    assert rc == 1 and "not a 303" in text, text


def test_CXC_PC_V03_ROUND3_F2_the_targets_own_auth_hook_is_put_back(tmp_path, monkeypatch):
    from compose_plugins import conformance
    from compose_plugins.host import Host
    from test_v02_install_log import Target
    marker = lambda environ: "x"          # noqa: E731
    seen = []
    real = conformance._web_decide

    def spy(t, *a, **k):
        t.host.auth_hook = marker
        r = real(t, *a, **k)
        seen.append(t.host.auth_hook is marker)
        return r
    monkeypatch.setattr(conformance, "_web_decide", spy)
    rc, text = _run_nc9(tmp_path, monkeypatch)
    assert rc == 0 and seen == [True, True], text


# --------------------------------------------------------------------------- #
# The decline entry's consent_id
# --------------------------------------------------------------------------- #
def test_CXC_PC_V03_ROUND3_A1_decline_consent_id_after_a_refused_gated_call(tmp_path):
    from compose_plugins.errors import OperatorDeclined
    from compose_plugins.lifecycle import ConsentDenied
    host, pm, ups = _upgrade_cases(tmp_path)
    for kind in ("upgrade", "install"):
        n = len(log_lines(pm))
        if kind == "upgrade":
            up = ups["widening"]
            p = pm.prepare_upgrade(up)
            with pytest.raises(OperatorDeclined):
                pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o", accepted=False)
        else:
            h2, pm2 = make03(tmp_path / "i")
            src = pkg(tmp_path, "a1i")
            p = pm2.prepare_install(src)
            with pytest.raises(ConsentDenied):
                pm2.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=False)
            pm, n = pm2, 0
        line = (Path(pm.host.state_root) / "consent.jsonl").read_text().splitlines()[-1]
        assert json.loads(line)["decision"] == "refused"
        e = log_lines(pm)[n:][-1]
        assert e["event"] == "decline" and e["consent"] == json.loads(line)
        assert e["consent_id"] == sha(line)            # the sha256 of the refused line as written
        assert e["consent_basis"] == "recorded"


def test_CXC_PC_V03_ROUND3_A1_the_no_gate_decline_carries_null(tmp_path):
    from compose_plugins.errors import OperatorDeclined
    host, pm, ups = _upgrade_cases(tmp_path)
    up = ups["no-gate"]
    p = pm.prepare_upgrade(up)
    with pytest.raises(OperatorDeclined):
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o", accepted=False)
    e = log_lines(pm)[-1]
    assert e["event"] == "decline" and e["consent"] is None and e["consent_id"] is None
    assert e["consent_basis"] == "none"


# --------------------------------------------------------------------------- #
# With accepted=False, neither consented_eula_sha256 nor acknowledgements is checked
# --------------------------------------------------------------------------- #
def test_CXC_PC_V03_ROUND3_A2_a_refuse_checks_no_eula_sha(tmp_path):
    from compose_plugins.lifecycle import ConsentDenied
    host, pm = make03(tmp_path)
    src = eula_package(tmp_path, contract="0.3", name="a2")
    p = pm.prepare_install(src)
    for given in (None, "nothex", "a" * 64):
        with pytest.raises(ConsentDenied):
            pm.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=False,
                       consented_eula_sha256=given)
    assert host.gate_calls == [] and pm.state(D) == "available"
    recs = consent_lines(pm)
    assert len(recs) == 3 and all(r["decision"] == "refused" and
                                  r["eula_sha256"] == p.content.eula.sha256 for r in recs)
    assert [e["event"] for e in log_lines(pm)] == ["decline"] * 3


def test_CXC_PC_V03_ROUND3_A2_a_refuse_of_an_upgrade_checks_no_eula_sha_or_acks(tmp_path):
    from compose_plugins.errors import EulaShaMismatch, OperatorDeclined
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "a2u"))
    up = eula_package(tmp_path, contract="0.3", name="a2u2",
                      edit=lambda d: d.update(warnings=[{"id": "w", "title": "t", "text": "x"}]))
    p = pm.prepare_upgrade(up)
    with pytest.raises(OperatorDeclined):
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o", accepted=False,
                   acknowledged_warnings={"junk": "x"})
    # but a call that is NOT a refuse still validates the EULA sha before the gate
    with pytest.raises(EulaShaMismatch):
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o", accepted=True)
    assert host.gate_calls == [] or len(host.gate_calls) == 1


# --------------------------------------------------------------------------- #
# decided_by "unattributed" and lifecycle operator null (kept)
# --------------------------------------------------------------------------- #
def test_CXC_PC_V03_ROUND3_A3_no_operator_records_unattributed_and_null(tmp_path):
    from compose_plugins.lifecycle import ConsentDenied
    host, pm = make03(tmp_path)
    src = pkg(tmp_path, "a3")
    p = pm.prepare_install(src)
    with pytest.raises(ConsentDenied):
        pm.install(src, consented_sha256=p.manifest_sha256, operator=None, accepted=False)
    assert consent_lines(pm)[0]["decided_by"] == "unattributed"
    assert log_lines(pm)[0]["operator"] is None
    assert set(consent_lines(pm)[0]) == {"domain", "version", "manifest_sha256", "granted",
                                         "decided_by", "decided_at", "host", "decision"}


# --------------------------------------------------------------------------- #
# The default folder is refused when another domain's folder overlaps it (kept)
# --------------------------------------------------------------------------- #
def test_CXC_PC_V03_ROUND3_A4_default_folder_refused_when_another_domains_folder_overlaps(
        tmp_path):
    from compose_plugins.errors import PluginContractRefusal
    host, pm = make03(tmp_path, data_dir_fn=lambda h, d: (Path(h.state_root) / "data")
                      if d == "other" else Path(h.state_root) / "data" / d)
    do_install(pm, pkg(tmp_path, "a4"))
    pm.installs.put("other", {"domain": "other", "state": "uninstalled", "event_seq": 0})
    host.data_dir(D).mkdir(parents=True)
    (host.data_dir(D) / "f").write_text("x")
    with pytest.raises(PluginContractRefusal) as ei:
        pm.uninstall(D, delete_data=True)
    assert "other" in str(ei.value) and (host.data_dir(D) / "f").exists()
