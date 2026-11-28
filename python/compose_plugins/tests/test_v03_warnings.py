"""Contract 0.3: warning acknowledgement, the consent record's digests and the
host policy hook ([CXC-PC-V03-WARNING-ACK], [CXC-PC-V03-HOST-POLICY-HOOK],
[CXC-PC-V03-T-WARNING-ACK]).
"""
from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path

import pytest

from v03_helpers import (
    AGENT, D, acks_of, consent_lines, do_install, do_upgrade, log_lines, make03, pkg, sha,
    tree_state, web_app, wsgi,
)

PW = {"id": "heads-up", "title": "Heads up", "text": "Take care with this one."}
HW = {"id": "agent-msg", "title": "Agents can message this",
      "text": "This plug-in can send messages to agents."}


def _policy(view):
    from compose_plugins.host import HostPolicy
    return HostPolicy(warnings=(HW,)) if AGENT in view.capabilities else HostPolicy()


def _setup(tmp_path, policy=_policy, **kw):
    host, pm = make03(tmp_path, policy_fn=policy, **kw)
    src = pkg(tmp_path, "wa", capabilities=[AGENT], warnings=[PW])
    return host, pm, src


def _frozen(host, pm):
    return (tree_state(pm), len(consent_lines(pm)), len(log_lines(pm)),
            sorted(p.name for p in host.install_root.iterdir()))


def test_CXC_PC_V03_T_WARNING_ACK_full_mapping_installs_and_records_digests(tmp_path):
    host, pm, src = _setup(tmp_path)
    p = pm.prepare_install(src)
    assert [w.key for w in p.content.warnings] == ["plugin:heads-up", "host:agent-msg"]
    mapping = {"plugin:heads-up": sha(PW["text"]), "host:agent-msg": sha(HW["text"])}
    assert acks_of(p) == mapping
    do_install(pm, src, acknowledged_warnings=mapping)
    (rec,) = consent_lines(pm)
    assert rec["decision"] == "granted"
    assert rec["acknowledged_warnings"] == [        # sorted by id; each the sha256 of its text
        {"id": "host:agent-msg", "sha256": sha(HW["text"])},
        {"id": "plugin:heads-up", "sha256": sha(PW["text"])}]
    assert rec["granted"] == list(p.content.granted)            # a warning is not a grant
    assert not any("agent" in g or "heads-up" in g for g in rec["granted"])
    assert pm.record(D)["warning_digests"] == mapping
    assert pm.record(D)["capabilities"] == [AGENT]


def _bad_mappings():
    good = {"plugin:heads-up": sha(PW["text"]), "host:agent-msg": sha(HW["text"])}
    return {
        "missing-key": ({k: v for k, v in good.items() if k != "host:agent-msg"},
                        "host:agent-msg"),
        "extra-key": ({**good, "plugin:other": sha("x")}, "plugin:other"),
        "wrong-digest": ({**good, "plugin:heads-up": sha("something else")}, "plugin:heads-up"),
        "non-hex-digest": ({**good, "host:agent-msg": "NOTHEX"}, "host:agent-msg"),
        "upper-case-digest": ({**good, "host:agent-msg": sha(HW["text"]).upper()},
                              "host:agent-msg"),
        "none": (None, "host:agent-msg"),
        "empty": ({}, "host:agent-msg"),
        "bare-id-not-key": ({"heads-up": sha(PW["text"]), "agent-msg": sha(HW["text"])},
                            "host:agent-msg"),
    }


@pytest.mark.parametrize("name", list(_bad_mappings()))
def test_CXC_PC_V03_T_WARNING_ACK_bad_mapping_is_refused_before_the_gate(tmp_path, name):
    from compose_plugins.errors import PluginContractRefusal, WarningAckRefused
    host, pm, src = _setup(tmp_path)
    mapping, key = _bad_mappings()[name]
    p = pm.prepare_install(src)
    before = _frozen(host, pm)
    with pytest.raises(WarningAckRefused) as ei:
        pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=True,
                   acknowledged_warnings=mapping)
    assert issubclass(WarningAckRefused, PluginContractRefusal)
    assert key in str(ei.value) and ei.value.key is not None
    assert len(host.gate_calls) == 0                       # refused BEFORE the gate
    assert _frozen(host, pm) == before                     # store, install root and log unchanged


def test_CXC_PC_V03_T_WARNING_ACK_mapping_given_when_no_warning_exists_is_refused(tmp_path):
    from compose_plugins.errors import WarningAckRefused
    host, pm = make03(tmp_path)
    src = pkg(tmp_path, "nowarn")
    p = pm.prepare_install(src)
    with pytest.raises(WarningAckRefused) as ei:
        pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=True,
                   acknowledged_warnings={"plugin:x": sha("x")})
    assert "plugin:x" in str(ei.value) and len(host.gate_calls) == 0
    assert consent_lines(pm) == []
    pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=True,
               acknowledged_warnings={})                 # an empty mapping names nothing
    assert "acknowledged_warnings" not in consent_lines(pm)[0]    # omitted, never null or empty


def test_CXC_PC_V03_T_WARNING_ACK_refusal_writes_a_record_without_the_key(tmp_path):
    from compose_plugins.lifecycle import ConsentDenied
    host, pm, src = _setup(tmp_path)
    p = pm.prepare_install(src)
    with pytest.raises(ConsentDenied):
        pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=False)
    (rec,) = consent_lines(pm)
    assert rec["decision"] == "refused" and "acknowledged_warnings" not in rec


def test_CXC_PC_V03_T_WARNING_ACK_widening_upgrade_with_the_same_warnings(tmp_path):
    from compose_plugins.errors import WarningAckRefused
    host, pm, src = _setup(tmp_path)
    do_install(pm, src, acknowledged_warnings=acks_of(pm.prepare_install(src)))
    up = pkg(tmp_path, "wa-up", version="v2", capabilities=[AGENT], warnings=[PW])
    p = pm.prepare_upgrade(up)
    assert p.gate and p.content.widens
    with pytest.raises(WarningAckRefused):                  # the gate runs, so they are asked
        pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="op", accepted=True)
    pm.upgrade(up, consented_sha256=p.manifest_sha256, operator="op", accepted=True,
               acknowledged_warnings=acks_of(p))
    assert len(consent_lines(pm)) == 2
    assert [a["id"] for a in consent_lines(pm)[1]["acknowledged_warnings"]] == [
        "host:agent-msg", "plugin:heads-up"]


def test_CXC_PC_V03_T_WARNING_ACK_host_warning_edited_between_prepare_and_install(tmp_path):
    from compose_plugins.errors import WarningAckRefused
    from compose_plugins.host import HostPolicy
    text = [HW["text"]]
    host, pm, src = _setup(tmp_path, policy=lambda v: HostPolicy(
        warnings=({**HW, "text": text[0]},)))
    p = pm.prepare_install(src)
    text[0] = "The host changed this wording after the operator saw it."
    with pytest.raises(WarningAckRefused) as ei:
        pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=True,
                   acknowledged_warnings=acks_of(p))
    assert "host:agent-msg" in str(ei.value)
    assert consent_lines(pm) == [] and pm.state(D) == "available"


def test_CXC_PC_V03_T_WARNING_ACK_a_host_and_a_plugin_warning_may_share_an_id(tmp_path):
    from compose_plugins.host import HostPolicy
    host, pm = make03(tmp_path, policy_fn=lambda v: HostPolicy(warnings=(
        {"id": "same", "title": "Host one", "text": "host text"},)))
    src = pkg(tmp_path, "same", warnings=[{"id": "same", "title": "Plugin one", "text": "plug text"}])
    p = pm.prepare_install(src)
    assert [w.key for w in p.content.warnings] == ["plugin:same", "host:same"]
    do_install(pm, src, acknowledged_warnings=acks_of(p))
    assert [a["id"] for a in consent_lines(pm)[0]["acknowledged_warnings"]] == [
        "host:same", "plugin:same"]


# ---- the web manager ------------------------------------------------------- #
class _Form(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.hidden, self.boxes = {}, []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("type") == "hidden":
            self.hidden.setdefault(a["name"], a.get("value", ""))
        if tag == "input" and a.get("type") == "checkbox":
            self.boxes.append((a["name"], a["value"]))


def _web(tmp_path):
    from compose_plugins.web import PluginManagerApp
    host, pm, src = _setup(tmp_path, auth=lambda env: env.get("_ident"))
    return host, pm, src, PluginManagerApp(pm)


def test_CXC_PC_V03_T_WARNING_ACK_web_every_box_set_installs(tmp_path):
    host, pm, src, app = _web(tmp_path)
    st, hd, page = wsgi(app, "/m", "/install/prepare", "POST", {"source": str(src)})
    assert st == "200 OK", page
    f = _Form(page)
    assert f.boxes == [("ack", "plugin:heads-up"), ("ack", "host:agent-msg")]
    assert "declared by the plug-in; not verified" in page and "required by this host" in page
    assert page.index("Heads up") < page.index("Agents can message this")  # plugin's, then host's
    form = {k: v for k, v in f.hidden.items() if k != "decision"}
    st, hd, page = wsgi(app, "/m", "/install/decide", "POST", form,
                        pairs=[("decision", "accept"), ("ack", "plugin:heads-up"),
                               ("ack", "host:agent-msg")])
    assert st == "303 See Other", page
    assert pm.state(D) == "installed"
    assert [a["id"] for a in consent_lines(pm)[0]["acknowledged_warnings"]] == [
        "host:agent-msg", "plugin:heads-up"]
    assert len(host.policy_calls) >= 2          # the web prepare, and again at install


def test_CXC_PC_V03_T_WARNING_ACK_web_one_box_clear_is_refused_naming_the_key(tmp_path):
    host, pm, src, app = _web(tmp_path)
    st, hd, page = wsgi(app, "", "/install/prepare", "POST", {"source": str(src)})
    form = {k: v for k, v in _Form(page).hidden.items() if k != "decision"}
    before = _frozen(host, pm)
    st, hd, page = wsgi(app, "", "/install/decide", "POST", form,
                        pairs=[("decision", "accept"), ("ack", "plugin:heads-up")])
    assert st == "409 Conflict" and "host:agent-msg" in page
    assert len(host.gate_calls) == 0 and _frozen(host, pm) == before


def test_CXC_PC_V03_T_WARNING_ACK_web_refuse_with_every_box_clear(tmp_path):
    host, pm, src, app = _web(tmp_path)
    st, hd, page = wsgi(app, "", "/install/prepare", "POST", {"source": str(src)})
    form = {k: v for k, v in _Form(page).hidden.items() if k != "decision"}
    st, hd, page = wsgi(app, "", "/install/decide", "POST", form,
                        pairs=[("decision", "refuse")])
    assert pm.state(D) == "available"
    (rec,) = consent_lines(pm)
    assert rec["decision"] == "refused" and "acknowledged_warnings" not in rec


def test_CXC_PC_V03_T_WARNING_ACK_web_refuse_with_some_boxes_set_still_refuses(tmp_path):
    host, pm, src, app = _web(tmp_path)
    st, hd, page = wsgi(app, "", "/install/prepare", "POST", {"source": str(src)})
    form = {k: v for k, v in _Form(page).hidden.items() if k != "decision"}
    st, hd, page = wsgi(app, "", "/install/decide", "POST", form,
                        pairs=[("decision", "refuse"), ("ack", "plugin:heads-up")])
    assert pm.state(D) == "available"
    assert consent_lines(pm)[0]["decision"] == "refused"
    assert "acknowledged_warnings" not in consent_lines(pm)[0]


def test_CXC_PC_V03_T_WARNING_ACK_web_repeated_decision_is_not_accepted(tmp_path):
    host, pm, src, app = _web(tmp_path)
    st, hd, page = wsgi(app, "", "/install/prepare", "POST", {"source": str(src)})
    form = {k: v for k, v in _Form(page).hidden.items() if k != "decision"}
    wsgi(app, "", "/install/decide", "POST", form,
         pairs=[("decision", "accept"), ("decision", "accept"), ("ack", "plugin:heads-up"),
                ("ack", "host:agent-msg")])
    assert pm.state(D) == "available"
    assert consent_lines(pm)[0]["decision"] == "refused"


# ---- the host policy hook --------------------------------------------------- #
def test_CXC_PC_V03_T_WARNING_ACK_policy_is_called_at_prepare_and_again_at_install(tmp_path):
    host, pm, src = _setup(tmp_path)
    p = pm.prepare_install(src)
    assert len(host.policy_calls) == 1
    view = host.policy_calls[0]
    assert view.domain == D and view.version == "1.0.0" and view.capabilities == (AGENT,)
    view.manifest["name"] = "mutated"                     # a deep copy: no effect on the plug-in
    assert pm.prepare_install(src).manifest.data["name"] != "mutated"
    host.policy_calls.clear()
    pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=True,
               acknowledged_warnings=acks_of(p))
    assert len(host.policy_calls) >= 1                    # asked afresh inside install


def test_CXC_PC_V03_T_WARNING_ACK_policy_refuse_raises_PolicyRefused(tmp_path):
    from compose_plugins.errors import PluginContractRefusal, PolicyRefused
    from compose_plugins.host import HostPolicy
    host, pm, src = _setup(tmp_path, policy=lambda v: HostPolicy(refuse="no agents here"))
    before = _frozen(host, pm)
    with pytest.raises(PolicyRefused) as ei:
        pm.prepare_install(src)
    assert issubclass(PolicyRefused, PluginContractRefusal) and ei.value.text == "no agents here"
    assert "no agents here" in str(ei.value)
    p_before_refusal = None
    # at install the same: no consent line, no log entry, nothing placed
    host.policy_fn = lambda v: HostPolicy()
    p = pm.prepare_install(src)
    host.policy_fn = lambda v: HostPolicy(refuse="no agents here")
    with pytest.raises(PolicyRefused):
        pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=True,
                   acknowledged_warnings=acks_of(p))
    assert _frozen(host, pm) == before and len(host.gate_calls) == 0


def test_CXC_PC_V03_T_WARNING_ACK_policy_refuse_at_an_upgrade_changes_nothing(tmp_path):
    from compose_plugins.errors import PolicyRefused
    from compose_plugins.host import HostPolicy
    host, pm = make03(tmp_path)
    do_install(pm, pkg(tmp_path, "pu"))
    before = _frozen(host, pm)
    host.policy_fn = lambda v: HostPolicy(refuse="not now")
    up = pkg(tmp_path, "pu2", version_str="1.0.1")
    with pytest.raises(PolicyRefused):
        pm.prepare_upgrade(up)
    assert _frozen(host, pm) == before


def test_CXC_PC_V03_T_WARNING_ACK_a_raising_policy_refuses_naming_the_class_only(tmp_path):
    from compose_plugins.errors import PolicyRefused
    class Odd(Exception):
        pass

    def boom(view):
        raise Odd("SECRET-TEXT-OF-THE-ERROR")
    host, pm, src = _setup(tmp_path, policy=boom)
    with pytest.raises(PolicyRefused) as ei:
        pm.prepare_install(src)
    assert "Odd" in str(ei.value) and "SECRET-TEXT-OF-THE-ERROR" not in str(ei.value)
    assert consent_lines(pm) == [] and log_lines(pm) == []


@pytest.mark.parametrize("warning,named", [
    ({"id": "Bad Id", "title": "t", "text": "x"}, "Bad Id"),
    ({"id": "ok", "title": "", "text": "x"}, "ok"),
    ({"id": "ok", "title": "t", "text": "  "}, "ok"),
    ({"id": "ok", "title": "t", "text": "x" * 2001}, "ok"),
    ({"id": "ok", "title": "t"}, "ok"),
    ({"id": "ok", "title": "t", "text": "x", "extra": 1}, "ok"),
], ids=["bad-id", "blank-title", "blank-text", "long-text", "missing-key", "extra-key"])
def test_CXC_PC_V03_T_WARNING_ACK_host_warning_that_breaks_the_grammar(tmp_path, warning, named):
    from compose_plugins.errors import PolicyRefused
    from compose_plugins.host import HostPolicy
    host, pm = make03(tmp_path, policy_fn=lambda v: HostPolicy(warnings=(warning,)))
    with pytest.raises(PolicyRefused) as ei:
        pm.prepare_install(pkg(tmp_path, "bw"))
    assert named in str(ei.value)
    assert consent_lines(pm) == [] and log_lines(pm) == []


def test_CXC_PC_V03_T_WARNING_ACK_host_policy_is_not_asked_to_refuse_a_removed_plugin(tmp_path):
    """The hook is called only when preparing an install or upgrade."""
    host, pm = make03(tmp_path, policy_fn=_policy)
    do_install(pm, pkg(tmp_path, "np"))
    host.policy_calls.clear()
    pm.enable(D, operator="o")
    pm.disable(D, operator="o")
    pm.configure(D, {}, operator="o")
    pm.uninstall(D, operator="o")
    assert host.policy_calls == []


def test_CXC_PC_V03_T_WARNING_ACK_a_0_2_stub_host_without_policy_installs_unchanged(tmp_path):
    """A Host written against 0.2 (no policy, no data_dir) runs unchanged."""
    from compose_plugins.host import Host, HostPolicy
    from compose_plugins.lifecycle import PluginManager
    from test_v02_install_log import StubHost
    assert "policy" not in vars(StubHost) and "data_dir" not in vars(StubHost)
    host = StubHost(tmp_path / "stub", "inprocess")
    pm = PluginManager(host)
    from wave2_helpers import MADE, fixture_copy
    MADE.append(pm)
    src = fixture_copy(tmp_path, "v1", name="stubpkg",
                       edit=lambda d: d["hosts"].setdefault("composeio", {}))
    p = pm.prepare_install(src)
    assert p.content.warnings == () and host.policy(None) == HostPolicy()
    pm.install(src, consented_sha256=p.manifest_sha256, operator="op", accepted=True)
    assert pm.state(D) == "installed"
    assert host.data_dir(D) == Path(host.state_root) / "data" / D


# ---- the consent record's reader ([CXC-PC-V03-STORES-COMPAT] (c), (d)) -------- #
def test_CXC_PC_V03_WARNING_ACK_record_reader_refuses_bad_acknowledged_warnings(tmp_path):
    from compose_plugins.consent import ConsentStore
    from compose_plugins.errors import ConsentRefused
    host, pm, src = _setup(tmp_path)
    do_install(pm, src, acknowledged_warnings=acks_of(pm.prepare_install(src)))
    good = consent_lines(pm)[0]
    cases = {
        "unknown key": ({**good, "kind": "install"}, "kind"),
        "non-hex": ({**good, "acknowledged_warnings": [
            {"id": "host:agent-msg", "sha256": "nothex"}]}, "host:agent-msg"),
        "null": ({**good, "acknowledged_warnings": None}, "acknowledged_warnings"),
        "empty": ({**good, "acknowledged_warnings": []}, "acknowledged_warnings"),
        "unsorted": ({**good, "acknowledged_warnings": list(reversed(
            good["acknowledged_warnings"]))}, "sorted"),
        "bad-source": ({**good, "acknowledged_warnings": [
            {"id": "other:x", "sha256": "a" * 64}]}, "other:x"),
        "extra-entry-key": ({**good, "acknowledged_warnings": [
            {"id": "host:a", "sha256": "a" * 64, "z": 1}]}, "exactly the keys"),
        "on-a-refusal": ({**good, "decision": "refused"}, "granted"),
    }
    for name, (bad, word) in cases.items():
        p = tmp_path / f"c-{name.replace(' ', '_')}.jsonl"
        p.write_text(json.dumps(good) + "\n" + json.dumps(bad) + "\n")
        with pytest.raises(ConsentRefused) as ei:
            ConsentStore(p).records()
        assert word in str(ei.value) and "line 2" in str(ei.value), (name, str(ei.value))
    # the good line round-trips byte for byte
    p = tmp_path / "ok.jsonl"
    p.write_text(json.dumps(good, sort_keys=True, ensure_ascii=False) + "\n")
    (r,) = ConsentStore(p).records()
    assert json.dumps(r.to_json(), sort_keys=True, ensure_ascii=False) == \
        json.dumps(good, sort_keys=True, ensure_ascii=False)
