"""The spec 95 r27 rulings of 2026-11-28 (the CXC-PC-V03-RULING-* nodes): each test is
named with the ruling's node id. Every one fails on tip f35268bf and passes on
the tip that implements the ruling.
"""
from __future__ import annotations

import io
import os
import stat
from html.parser import HTMLParser
from pathlib import Path

import pytest

from v03_helpers import (
    AGENT, D, acks_of, consent_lines, do_install, do_upgrade, log_lines, make03, pkg, sha,
    tree_state, web_app, wsgi,
)


def _sr(host) -> Path:
    return Path(host.state_root)


def _fill(d: Path, text="x"):
    d.mkdir(parents=True, exist_ok=True)
    (d / "f.txt").write_text(text)


# =========================================================================== #
# CXC-PC-V03-RULING-DATA-DELETE-SCOPE
# =========================================================================== #
def _scope_host(tmp_path, fn):
    host, pm = make03(tmp_path, data_dir_fn=fn)
    do_install(pm, pkg(tmp_path, "r1"))
    return host, pm


@pytest.mark.parametrize("which", ["parent-of-all-data", "inside-install-root",
                                   "inside-config-store", "install-root-itself"])
def test_CXC_PC_V03_RULING_DATA_DELETE_SCOPE_refuses(tmp_path, which):
    from compose_plugins.errors import PluginContractRefusal
    paths = {"parent-of-all-data": lambda h, d: _sr(h) / "data",
             "inside-install-root": lambda h, d: _sr(h) / "installed" / "other_plugin",
             "inside-config-store": lambda h, d: _sr(h) / "config" / "sub",
             "install-root-itself": lambda h, d: _sr(h) / "installed"}
    host, pm = _scope_host(tmp_path, paths[which])
    sr = _sr(host)
    _fill(sr / "data" / "other_plugin")
    _fill(sr / "installed" / "other_plugin")
    _fill(sr / "config" / "sub")
    def snap():
        return {p.relative_to(sr).as_posix(): (p.read_bytes() if p.is_file() else None)
                for p in sorted(sr.rglob("*"))}
    before = snap()
    with pytest.raises(PluginContractRefusal) as ei:
        pm.uninstall(D, delete_data=True, operator="o")
    assert str(host.data_dir(D)) in str(ei.value)
    assert snap() == before
    assert pm.state(D) == "installed"


@pytest.mark.parametrize("rel", ["equal", "inside", "contains"])
def test_CXC_PC_V03_RULING_DATA_DELETE_SCOPE_another_known_domain(tmp_path, rel):
    """is, contains, or lies inside the data folder of any OTHER domain the host knows."""
    from compose_plugins.errors import PluginContractRefusal
    other_dir = lambda h: _sr(h) / "data" / "shared" / "other"       # noqa: E731
    mine = {"equal": lambda h: other_dir(h), "inside": lambda h: other_dir(h) / "deep",
            "contains": lambda h: other_dir(h).parent}

    def fn(h, domain):
        return other_dir(h) if domain == "other" else mine[rel](h)
    host, pm = _scope_host(tmp_path, fn)
    pm.installs.put("other", {"domain": "other", "state": "uninstalled", "event_seq": 0})
    _fill(other_dir(host)); _fill(other_dir(host) / "deep")
    with pytest.raises(PluginContractRefusal) as ei:
        pm.uninstall(D, delete_data=True)
    assert "other" in str(ei.value) and pm.state(D) == "installed"
    assert (other_dir(host) / "f.txt").exists()


def test_CXC_PC_V03_RULING_DATA_DELETE_SCOPE_known_from_the_install_log_only(tmp_path):
    """A domain known only from the install log counts too."""
    from compose_plugins.errors import PluginContractRefusal
    host, pm = _scope_host(tmp_path, lambda h, d: _sr(h) / "data" if d == D else
                           _sr(h) / "data" / d)
    # no record for "ghost", one log entry only
    pm._event("enable", "ghost", "installed", "enabled", "1.0.0", "a" * 64, operator="o")
    _fill(_sr(host) / "data" / "ghost")
    with pytest.raises(PluginContractRefusal):
        pm.uninstall(D, delete_data=True)


def test_CXC_PC_V03_RULING_DATA_DELETE_SCOPE_the_default_always_passes(tmp_path):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "r1d"))
    pm.installs.put("other", {"domain": "other", "state": "uninstalled", "event_seq": 0})
    _fill(host.data_dir("other"))
    _fill(host.data_dir(D))
    pm.uninstall(D, delete_data=True)
    assert not host.data_dir(D).exists() and (host.data_dir("other") / "f.txt").exists()
    assert log_lines(pm)[-1]["data"] == "deleted"


# =========================================================================== #
# CXC-PC-V03-RULING-DATA-DELETE-ORDER
# =========================================================================== #
def test_CXC_PC_V03_RULING_DATA_DELETE_ORDER_happy_path_leaves_nothing(tmp_path):
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "r3a"))
    _fill(host.data_dir(D))
    pm.uninstall(D, delete_data=True, operator="o")
    data = _sr(host) / "data"
    assert not host.data_dir(D).exists() and [p.name for p in data.iterdir()] == []
    assert pm.install_log_findings() == () and pm.state(D) == "uninstalled"


def test_CXC_PC_V03_RULING_DATA_DELETE_ORDER_step4_failure_is_a_finding(tmp_path, monkeypatch):
    """The staging folder cannot be removed: the uninstall has STILL succeeded and the
    leftover is reported as `staged-data-left`."""
    import compose_plugins.lifecycle as lc
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "r3b"))
    pm.configure(D, {"greeting": "x"}, operator="o")
    _fill(host.data_dir(D), "precious")
    real = lc.shutil.rmtree

    def fail_staging(path, *a, **k):
        if Path(path).name.startswith(".deleting-"):
            raise PermissionError("cannot remove")
        return real(path, *a, **k)
    monkeypatch.setattr(lc.shutil, "rmtree", fail_staging)
    pm.uninstall(D, delete_data=True, operator="o")           # no exception
    monkeypatch.undo()
    seq = log_lines(pm)[-1]["seq"]
    assert pm.state(D) == "uninstalled" and [e["event"] for e in log_lines(pm)][-1] == "uninstall"
    assert not (_sr(host) / "installed" / D).exists() and not pm.configs.exists(D)
    staging = _sr(host) / "data" / f".deleting-{D}-{seq}"
    assert (staging / "f.txt").read_text() == "precious" and not host.data_dir(D).exists()
    (f,) = pm.install_log_findings()
    assert f.kind == "staged-data-left" and f.domain == D and f.seq == seq
    assert f".deleting-{D}-{seq}" in f.message


def test_CXC_PC_V03_RULING_DATA_DELETE_ORDER_qa_probe_rmfail(tmp_path):
    """QA's reproduction (probes/rmfail): an inner directory the process cannot remove
    (chmod 500). Before: abort + half-uninstalled. Now: the uninstall succeeds."""
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "r3c"))
    pm.configure(D, {"greeting": "x"})
    d = host.data_dir(D)
    _fill(d); _fill(d / "locked")
    os.chmod(d / "locked", 0o500)
    try:
        pm.uninstall(D, delete_data=True, operator="o")
        assert pm.state(D) == "uninstalled" and not pm.configs.exists(D)
        assert [e["event"] for e in log_lines(pm)][-1] == "uninstall"          # no abort
        kinds = [f.kind for f in pm.install_log_findings()]
        assert kinds in (["staged-data-left"], [])     # [] only where root can remove it
    finally:
        for p in (_sr(host) / "data").glob(".deleting-*/locked"):
            os.chmod(p, 0o700)


def test_CXC_PC_V03_RULING_DATA_DELETE_ORDER_step2_failure_changes_nothing(tmp_path,
                                                                           monkeypatch):
    """The rename fails: abort entry, and NOTHING else changed (the plug-in is still
    running, the code, config and data are in place)."""
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "r3d"))
    pm.configure(D, {"greeting": "x"})
    pm.enable(D)
    _fill(host.data_dir(D))
    before = tree_state(pm)
    n = len(log_lines(pm))
    real = os.rename

    def boom(a, b, *x, **k):
        if ".deleting-" in str(b):
            raise OSError("cross-device")
        return real(a, b, *x, **k)
    monkeypatch.setattr(os, "rename", boom)
    with pytest.raises(OSError):
        pm.uninstall(D, delete_data=True, operator="o")
    monkeypatch.undo()
    new = log_lines(pm)[n:]
    assert [e["event"] for e in new] == ["uninstall", "abort"] and new[1]["reason"] == "OSError"
    assert tree_state(pm) == before and (host.data_dir(D) / "f.txt").exists()
    assert pm.state(D) == "enabled" and pm.status(D) == "running"


# =========================================================================== #
# CXC-PC-V03-RULING-REFUSE-BEFORE-GATE
# =========================================================================== #
def _grant_anyway(r, CD):
    return CD("granted", "a-person")


def test_CXC_PC_V03_RULING_REFUSE_BEFORE_GATE_accepted_false_calls_no_gate(tmp_path):
    """QA's reproduction: a gate that waits for a person and grants regardless."""
    from compose_plugins.lifecycle import ConsentDenied
    host, pm = make03(tmp_path, gate=_grant_anyway)
    src = pkg(tmp_path, "r4a", warnings=[{"id": "w", "title": "t", "text": "x"}])
    p = pm.prepare_install(src)
    with pytest.raises(ConsentDenied):
        pm.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=False)
    assert host.gate_calls == [] and pm.state(D) == "available"
    (rec,) = consent_lines(pm)
    assert rec["decision"] == "refused" and "acknowledged_warnings" not in rec
    (e,) = log_lines(pm)
    assert e["event"] == "decline" and e["result"] == "declined" and e["consent"] == rec


def test_CXC_PC_V03_RULING_REFUSE_BEFORE_GATE_accepted_false_checks_no_acks(tmp_path):
    from compose_plugins.lifecycle import ConsentDenied
    host, pm = make03(tmp_path)
    src = pkg(tmp_path, "r4b", warnings=[{"id": "w", "title": "t", "text": "x"}])
    p = pm.prepare_install(src)
    with pytest.raises(ConsentDenied):                    # not WarningAckRefused
        pm.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=False,
                   acknowledged_warnings={"bogus": "nothex"})
    assert host.gate_calls == []


@pytest.mark.parametrize("bad", [None, {}, {"plugin:w": "nothex"}, {"plugin:other": "a" * 64}])
def test_CXC_PC_V03_RULING_REFUSE_BEFORE_GATE_bad_mapping_never_reaches_the_gate(tmp_path, bad):
    from compose_plugins.errors import WarningAckRefused
    host, pm = make03(tmp_path, gate=_grant_anyway)
    src = pkg(tmp_path, "r4c", warnings=[{"id": "w", "title": "t", "text": "x"}])
    p = pm.prepare_install(src)
    with pytest.raises(WarningAckRefused):
        pm.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=True,
                   acknowledged_warnings=bad)
    assert host.gate_calls == [] and consent_lines(pm) == [] and log_lines(pm) == []


def test_CXC_PC_V03_RULING_REFUSE_BEFORE_GATE_upgrade(tmp_path):
    from compose_plugins.errors import OperatorDeclined      # (OperatorDeclined, not ConsentDenied)
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "r4d"))
    n_gate = len(host.gate_calls)
    up = pkg(tmp_path, "r4e", version="v2")                 # widens: needs the gate
    p = pm.prepare_upgrade(up)
    assert p.gate
    with pytest.raises(OperatorDeclined) as ei:
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="o", accepted=False)
    assert str(ei.value) == "upgrade of 'hello_world' 2.0.0 DECLINED by the operator; nothing changed"
    assert len(host.gate_calls) == n_gate and pm.record(D)["version"] == "1.0.0"
    assert consent_lines(pm)[-1]["decision"] == "refused"
    assert log_lines(pm)[-1]["event"] == "decline"


# =========================================================================== #
# D2 (folded into the WARNING-ACK ruling): an empty mapping counts as none
# =========================================================================== #
def test_CXC_PC_V03_RULING_WARNING_ACK_D2_empty_mapping_counts_as_none(tmp_path):
    from compose_plugins.errors import WarningAckRefused
    host, pm = make03(tmp_path)
    src = pkg(tmp_path, "d2", warnings=[{"id": "w", "title": "t", "text": "x"}])
    p = pm.prepare_install(src)
    msgs = []
    for given in (None, {}):
        with pytest.raises(WarningAckRefused) as ei:
            pm.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=True,
                       acknowledged_warnings=given)
        msgs.append(str(ei.value))
    assert msgs[0] == msgs[1] and "plugin:w" in msgs[0]
    plain = pkg(tmp_path, "d2b")
    pp = pm.prepare_install(plain)
    pm.install(plain, consented_sha256=pp.manifest_sha256, operator="o", accepted=True,
               acknowledged_warnings={})
    assert pm.state(D) == "installed"


class _Boxes(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.hidden, self.unticked, self._in = {}, [], False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("type") == "hidden":
            self.hidden.setdefault(a["name"], a.get("value", ""))
        if tag == "li" and a.get("class") == "unticked":
            self._in = True
            self.unticked.append("")

    def handle_data(self, d):
        if self._in:
            self.unticked[-1] += d

    def handle_endtag(self, tag):
        if tag == "li":
            self._in = False


def test_CXC_PC_V03_RULING_WARNING_ACK_refused_page_names_each_unticked_warning(tmp_path):
    from compose_plugins.host import HostPolicy
    from compose_plugins.web import PluginManagerApp
    host, pm = make03(tmp_path, auth=lambda env: env.get("_ident"), policy_fn=lambda v:
                      HostPolicy(warnings=({"id": "h1", "title": "Host heading", "text": "ht"},)))
    app = PluginManagerApp(pm)
    ws = [{"id": "w1", "title": "First one", "text": "a"},
          {"id": "w2", "title": "Second one", "text": "b"}]
    src = pkg(tmp_path, "r409", warnings=ws)
    st, hd, page = wsgi(app, "/m", "/install/prepare", "POST", {"source": str(src)})
    form = {k: v for k, v in _Boxes(page).hidden.items() if k != "decision"}
    before = (tree_state(pm), len(consent_lines(pm)), len(log_lines(pm)))
    # nothing ticked: all three are named
    st, hd, page = wsgi(app, "/m", "/install/decide", "POST", form,
                        pairs=[("decision", "accept")])
    assert st == "409 Conflict"
    named = _Boxes(page).unticked
    assert len(named) == 3 and any("First one" in n for n in named) and any(
        "Second one" in n for n in named) and any("Host heading" in n for n in named)
    assert "name='ack'" in page and "href='/m/" in page      # the screen is shown again
    # one ticked: only the other two are named
    st, hd, page = wsgi(app, "/m", "/install/decide", "POST", form,
                        pairs=[("decision", "accept"), ("ack", "plugin:w1")])
    named = _Boxes(page).unticked
    assert st == "409 Conflict" and len(named) == 2 and not any("First one" in n for n in named)
    assert (tree_state(pm), len(consent_lines(pm)), len(log_lines(pm))) == before


# =========================================================================== #
# CXC-PC-V03-RULING-POLICY-SCOPE
# =========================================================================== #
def _warn_all(view):
    from compose_plugins.host import HostPolicy
    return HostPolicy(warnings=({"id": "all", "title": "Everything", "text": "for all"},))


@pytest.mark.parametrize("contract", ["0.1", "0.2"])
def test_CXC_PC_V03_RULING_POLICY_SCOPE_older_manifests_are_not_asked(tmp_path, contract):
    """QA's reproduction (probes/pol02): a hook that warns about every plug-in."""
    host, pm = make03(tmp_path, policy_fn=_warn_all)
    src = pkg(tmp_path, "r5", contract=contract)
    p = pm.prepare_install(src)
    assert p.content.warnings == () and host.policy_calls == []
    pm.install(src, consented_sha256=p.manifest_sha256, operator="o", accepted=True)  # no acks
    assert pm.state(D) == "installed" and host.policy_calls == []
    up = pkg(tmp_path, "r5u", contract=contract, version_str="1.0.1")
    do_upgrade(pm, up)
    assert host.policy_calls == []


def test_CXC_PC_V03_RULING_POLICY_SCOPE_a_0_3_manifest_is_asked(tmp_path):
    host, pm = make03(tmp_path, policy_fn=_warn_all)
    p = pm.prepare_install(pkg(tmp_path, "r5b"))
    assert [w.key for w in p.content.warnings] == ["host:all"] and len(host.policy_calls) == 1


def test_CXC_PC_V03_RULING_POLICY_SCOPE_a_refusing_hook_does_not_refuse_a_0_2_manifest(tmp_path):
    from compose_plugins.host import HostPolicy
    host, pm = make03(tmp_path, policy_fn=lambda v: HostPolicy(refuse="no"))
    do_install(pm, pkg(tmp_path, "r5c", contract="0.2"))
    assert pm.state(D) == "installed"


# =========================================================================== #
# CXC-PC-V03-RULING-TOKENIZER
# =========================================================================== #
@pytest.mark.parametrize("name,tokens", [
    ("IPAddress", ["ip", "address"]), ("URLBase", ["url", "base"]),
    ("baseURL", ["base", "url"]), ("serverIP", ["server", "ip"]),
    ("HTMLParser", ["html", "parser"]), ("target_host", ["target", "host"]),
    ("statePath", ["state", "path"]), ("hostile", ["hostile"]), ("a-B.c d", ["a", "b", "c", "d"]),
])
def test_CXC_PC_V03_RULING_TOKENIZER_tokens(name, tokens):
    from compose_plugins.manifest import name_tokens
    assert name_tokens(name) == tokens


@pytest.mark.parametrize("name", ["IPAddress", "URLBase", "baseURL", "serverIP"])
def test_CXC_PC_V03_RULING_TOKENIZER_acronym_names_draw_an_advisory(name):
    from compose_plugins.manifest import config_advisories
    (a,) = config_advisories({"properties": {name: {"type": "string"}}})
    assert a.field == f"config_schema/properties/{name}"


# =========================================================================== #
# CXC-PC-V03-RULING-BUTTON-LABELS
# =========================================================================== #
def test_CXC_PC_V03_RULING_BUTTON_LABELS(tmp_path):
    host, pm, app = web_app(tmp_path)
    st, hd, page = wsgi(app, "", "/install/prepare", "POST", {"source": str(pkg(tmp_path, "r7"))})
    assert "<button>Accept</button>" in page and "<button>Refuse</button>" in page
    assert "value='accept'" in page and "value='refuse'" in page          # values unchanged
    assert ">accept<" not in page and ">refuse<" not in page
    do_install(pm, pkg(tmp_path, "r7b"))
    st, hd, page = wsgi(app, "", f"/plugin/{D}/upgrade/prepare", "POST",
                        {"source": str(pkg(tmp_path, "r7c", version_str="1.0.1"))})
    assert "<button>Upgrade</button>" in page and "<button>Cancel</button>" in page
    assert "value='upgrade'" in page and "value='cancel'" in page
    st, hd, page = wsgi(app, "", f"/plugin/{D}/upgrade/prepare", "POST",
                        {"source": str(pkg(tmp_path, "r7d", version="v2"))})
    assert "<button>Accept</button>" in page and "<button>Refuse</button>" in page


# =========================================================================== #
# CXC-PC-V03-RULING-CONFORMANCE-NC9
# =========================================================================== #
def _nc9_run(tmp_path, monkeypatch, mutate=None):
    import compose_plugins.lifecycle as lc
    from compose_plugins import conformance
    from test_v02_install_log import Target
    if mutate is not None:
        real = lc.PluginManager._decline

        def mutated(self, prompt, operator, refused):
            mutate(self, prompt)
            return real(self, prompt, operator, refused)
        monkeypatch.setattr(lc.PluginManager, "_decline", mutated)
    monkeypatch.setattr(conformance, "STEPS", tuple(s for s in conformance.STEPS if s.sid == "NC9"))
    out = io.StringIO()
    rc = conformance.run(Target, "inprocess", out=out, workdir=tmp_path / "conf")
    return rc, out.getvalue()


def test_CXC_PC_V03_RULING_CONFORMANCE_NC9_passes_on_the_library(tmp_path, monkeypatch):
    rc, text = _nc9_run(tmp_path, monkeypatch)
    assert rc == 0, text


@pytest.mark.parametrize("what,word", [
    ("config", "stored config changed"), ("status", "not running"),
])
def test_CXC_PC_V03_RULING_CONFORMANCE_NC9_checks_config_and_status(tmp_path, monkeypatch,
                                                                     what, word):
    def mutate(self, prompt):
        d = prompt.manifest.domain
        if what == "config":
            self.configs.put(d, {"greeting": "changed behind the control's back"})
        else:
            self._stop(d)
    rc, text = _nc9_run(tmp_path, monkeypatch, mutate)
    assert rc == 1 and word in text, text


def test_CXC_PC_V03_RULING_CONFORMANCE_NC9_checks_consent_basis_and_id(tmp_path, monkeypatch):
    """A decline entry that carries a consent (basis recorded, an id) is caught."""
    import compose_plugins.lifecycle as lc
    from compose_plugins import conformance
    from test_v02_install_log import Target
    real = lc.PluginManager._decline

    def carrying(self, prompt, operator, refused):
        granted = [r for r in self.consent.records(domain=prompt.manifest.domain)
                   if r.decision == "granted"]
        return real(self, prompt, operator, granted[-1])         # a consent that is not null
    monkeypatch.setattr(lc.PluginManager, "_decline", carrying)
    monkeypatch.setattr(conformance, "STEPS", tuple(s for s in conformance.STEPS if s.sid == "NC9"))
    out = io.StringIO()
    rc = conformance.run(Target, "inprocess", out=out, workdir=tmp_path / "conf")
    assert rc == 1 and "decline entry" in out.getvalue()


# =========================================================================== #
# CXC-PC-V03-RULING-REFUSE-BEFORE-GATE, clarified: the web's gated refuse stays record_decline
# =========================================================================== #
def _hidden(page):
    return {k: v for k, v in _Boxes(page).hidden.items() if k != "decision"}


def test_CXC_PC_V03_RULING_REFUSE_BEFORE_GATE_web_gated_refuse_is_record_decline(tmp_path):
    from compose_plugins.web import PluginManagerApp
    host, pm = make03(tmp_path, auth=lambda env: env.get("_ident"), gate=_grant_anyway)
    app = PluginManagerApp(pm)
    st, hd, page = wsgi(app, "/m", "/install/prepare", "POST", {"source": str(pkg(tmp_path, "w1"))})
    st, hd, _ = wsgi(app, "/m", "/install/decide", "POST", _hidden(page),
                     pairs=[("decision", "refuse")])
    assert st == "409 Conflict" and "REFUSED by the operator" in _
    assert host.gate_calls == [] and pm.state(D) == "available"
    (rec,) = consent_lines(pm)
    assert rec["decision"] == "refused" and rec["decided_by"] == "op"
    assert log_lines(pm) == []                       # no lifecycle entry
    # a gated upgrade refuse: the same
    pm2_host, pm2 = make03(tmp_path / "u", auth=lambda env: env.get("_ident"))
    app2 = PluginManagerApp(pm2)
    do_install(pm2, pkg(tmp_path, "w2"))
    n_log = len(log_lines(pm2))
    st, hd, page = wsgi(app2, "", f"/plugin/{D}/upgrade/prepare", "POST",
                        {"source": str(pkg(tmp_path, "w3", version="v2"))})
    st, hd, _ = wsgi(app2, "", f"/plugin/{D}/upgrade/decide", "POST", _hidden(page),
                     pairs=[("decision", "refuse")])
    assert st == "409 Conflict" and pm2.record(D)["version"] == "1.0.0"
    assert consent_lines(pm2)[-1]["decision"] == "refused" and len(log_lines(pm2)) == n_log
    # the no-gate screen's Cancel writes the `decline` lifecycle entry
    st, hd, page = wsgi(app2, "", f"/plugin/{D}/upgrade/prepare", "POST",
                        {"source": str(pkg(tmp_path, "w4", version_str="1.0.1"))})
    st, hd, _ = wsgi(app2, "", f"/plugin/{D}/upgrade/decide", "POST", _hidden(page),
                     pairs=[("decision", "cancel")])
    assert st == "303 See Other" and log_lines(pm2)[-1]["event"] == "decline"


def test_CXC_PC_V03_RULING_DATA_DELETE_ORDER_staging_seq_is_the_uninstall_entrys_seq(tmp_path,
                                                                                    monkeypatch):
    import compose_plugins.lifecycle as lc
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "sq"))
    _fill(host.data_dir(D))
    seen = []
    real = lc.shutil.rmtree

    def spy(path, *a, **k):
        if Path(path).name.startswith(".deleting-"):
            seen.append(Path(path).name)
            raise PermissionError
        return real(path, *a, **k)
    monkeypatch.setattr(lc.shutil, "rmtree", spy)
    pm.uninstall(D, delete_data=True)
    monkeypatch.undo()
    assert seen == [f".deleting-{D}-{log_lines(pm)[-1]['seq']}"]
