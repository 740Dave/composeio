"""render_consent: the exact consent text, line by line and byte by byte.

A person reads this text before agreeing to install a plug-in, so these tests
pin what test_consent.py leaves open: the whole text of a manifest that uses
every part, the re-consent marks, every "absent" and "(none)" reading, odd and
empty values, the order in which the inputs are read, and which exception
leaves the function first. All data here is synthetic.
"""
from __future__ import annotations

import copy

import pytest

from compose_plugins.consent import (
    ABSENT, NONE_DECLARED, ConsentContent, ConsentEula, ConsentLine, ConsentWarning,
    HostPermission, render_consent,
)
from compose_plugins.errors import ConsentRefused, HostNameRefused
from compose_plugins.manifest import NO_PACKAGE, Advisory, Manifest, validate_manifest

HOST = "testhost"
EULA = ConsentEula(path="EULA.txt", text="Terms.\n  Indented.\n", sha256="e" * 64)
ADVISORY = Advisory("config-grant-bearing", "config_schema/properties/target_host", "why")
HOST_WARNING = {"id": "h1", "title": "Host says", "text": "Host text."}
OWNERS_SUFFIX = " (as declared by the package; not a verified publisher identity)"
NOT_VERIFIED = " (declared by the plug-in; not verified)"


def full_data() -> dict:
    """A manifest that uses every part the consent text can show."""
    return {
        "contract": "0.5", "domain": "sample_plugin", "name": "Sample Plug-in",
        "version": "2.3.4",
        "description": "Shows every part of the consent text.",
        "documentation": "https://example.invalid/sample",
        "codeowners": ["@example-user", "@example-org/team"],
        "license": "MIT",
        "requirements": ["Example_Pkg==1.0", "other.lib==2.5.1"],
        "run": {"form": "python", "entry": "sample.plugin:Sample"},
        "isolation_floor": "inprocess",
        "bus": {"publishes": [{"namespace": "plugins/sample_plugin/out", "type": "STATE"}],
                "subscribes": [{"namespace": "plugins/sample_plugin/in", "type": "EVENT"}]},
        "permissions": {
            "network": [{"direction": "outbound", "target": "example.invalid:443",
                         "purpose": "fetches the sample feed"}],
            "filesystem": [{"path": "/var/sample", "access": "read",
                            "purpose": "reads its samples"},
                           {"path": "/var/sample/out", "access": "read-write",
                            "purpose": "keeps its results"}]},
        "capabilities": ["agent-messaging", "sample-cap"],
        "warnings": [{"id": "w1", "title": "First warning", "text": "Line one.\nLine two."}],
        "ui": {"port_arg": "--port {port}", "ui_path": "/ui"},
        "hosts": {HOST: {"mode": "x"}},
    }


def minimal_data() -> dict:
    """Only the keys render_consent cannot do without."""
    return {"domain": "tiny", "name": "Tiny", "version": "0.0.1", "description": "d",
            "documentation": "https://example.invalid/tiny", "requirements": [],
            "run": {"form": "python"}, "hosts": {HOST: {}}}


def panel(section):
    return [HostPermission("may open the sample panel", f"{HOST}:panel")]


def no_perms(section):
    return []


def render(data, **kw) -> ConsentContent:
    kw.setdefault("host", HOST)
    kw.setdefault("runs_as", "subprocess")
    kw.setdefault("render_host_section", no_perms)
    advisories = kw.pop("advisories", ())
    return render_consent(Manifest(data=data, advisories=advisories), **kw)


def rows(c: ConsentContent) -> list:
    return [(ln.label, ln.value, ln.grant, ln.added, ln.kind) for ln in c.lines]


def values(c: ConsentContent, label: str) -> list:
    return [ln.value for ln in c.lines if ln.label == label]


FULL_TEXT = """\
Sample Plug-in 2.3.4  Manifest: Declared by its Developer
name: Sample Plug-in
version: 2.3.4
description: Shows every part of the consent text.
code owners: @example-user, @example-org/team (as declared by the package; not a verified publisher identity)
documentation: https://example.invalid/sample
license: MIT (declared by the plug-in; not verified)
run form: python
runs as: subprocess
code this installs: Example_Pkg==1.0
code this installs: other.lib==2.5.1
publishes: plugins/sample_plugin/out STATE
subscribes: plugins/sample_plugin/in EVENT
Declared by the plug-in; not checked
outbound example.invalid:443: fetches the sample feed
read /var/sample: reads its samples
read-write /var/sample/out: keeps its results
testhost permissions: may open the sample panel
capabilities: agent-messaging, sample-cap (declared by the plug-in; not verified)
ui: port_arg: "--port {port}"; ui_path: "/ui"; health_path: none declared
config field config_schema/properties/target_host looks grant-bearing (structural check; not verified)
License agreement (EULA) declared by the plug-in:
Terms.
  Indented.

EULA sha256: eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee
Warning: First warning (declared by the plug-in; not verified)
Line one.
Line two.
Warning: Host says (required by this host)
Host text."""

FULL_GRANTED = (
    "bus.publish:plugins/sample_plugin/out:STATE",
    "bus.subscribe:plugins/sample_plugin/in:EVENT",
    "code:example-pkg==1.0",
    "code:other-lib==2.5.1",
    "permission.filesystem:read-write:/var/sample/out",
    "permission.filesystem:read:/var/sample",
    "permission.network:outbound:example.invalid:443",
    "testhost:panel",
)


def full(**kw) -> ConsentContent:
    kw.setdefault("render_host_section", panel)
    kw.setdefault("eula", EULA)
    kw.setdefault("host_warnings", [dict(HOST_WARNING)])
    kw.setdefault("ui_exposure", "beyond-loopback")
    return render(full_data(), advisories=(ADVISORY,), **kw)


# --------------------------------------------------------------------------- #
# The whole text: a first install and a re-consent.
# --------------------------------------------------------------------------- #
def test_first_install_of_a_full_manifest_is_exactly_this_text():
    c = full()
    assert c.text() == FULL_TEXT
    assert c.title == "Sample Plug-in 2.3.4  Manifest: Declared by its Developer"
    assert (c.domain, c.version, c.host, c.runs_as) == ("sample_plugin", "2.3.4", HOST,
                                                        "subprocess")
    assert c.granted == FULL_GRANTED
    assert c.added == () and c.widens is False
    assert c.eula is EULA and c.eula_changed is False
    assert c.capabilities == ("agent-messaging", "sample-cap")
    assert c.warnings == (
        ConsentWarning("plugin", "w1", "First warning", "Line one.\nLine two."),
        ConsentWarning("host", "h1", "Host says", "Host text."))
    assert isinstance(c.lines, tuple) and isinstance(c.granted, tuple)
    assert isinstance(c.added, tuple) and isinstance(c.warnings, tuple)


def test_first_install_lines_carry_exactly_these_grants_and_kinds():
    assert rows(full()) == [
        ("name", "Sample Plug-in", None, False, "field"),
        ("version", "2.3.4", None, False, "field"),
        ("description", "Shows every part of the consent text.", None, False, "field"),
        ("code owners", "@example-user, @example-org/team" + OWNERS_SUFFIX, None, False,
         "field"),
        ("documentation", "https://example.invalid/sample", None, False, "field"),
        ("license", "MIT" + NOT_VERIFIED, None, False, "field"),
        ("run form", "python", None, False, "field"),
        ("runs as", "subprocess", None, False, "field"),
        ("code this installs", "Example_Pkg==1.0", "code:example-pkg==1.0", False, "field"),
        ("code this installs", "other.lib==2.5.1", "code:other-lib==2.5.1", False, "field"),
        ("publishes", "plugins/sample_plugin/out STATE",
         "bus.publish:plugins/sample_plugin/out:STATE", False, "field"),
        ("subscribes", "plugins/sample_plugin/in EVENT",
         "bus.subscribe:plugins/sample_plugin/in:EVENT", False, "field"),
        ("permissions", "Declared by the plug-in; not checked", None, False, "heading"),
        ("permission", "outbound example.invalid:443: fetches the sample feed",
         "permission.network:outbound:example.invalid:443", False, "permission"),
        ("permission", "read /var/sample: reads its samples",
         "permission.filesystem:read:/var/sample", False, "permission"),
        ("permission", "read-write /var/sample/out: keeps its results",
         "permission.filesystem:read-write:/var/sample/out", False, "permission"),
        ("testhost permissions", "may open the sample panel", "testhost:panel", False,
         "field"),
        ("capabilities", "agent-messaging, sample-cap" + NOT_VERIFIED, None, False, "field"),
        ("ui", 'port_arg: "--port {port}"; ui_path: "/ui"; health_path: none declared',
         None, False, "field"),
        ("advisory", "config field config_schema/properties/target_host looks "
                     "grant-bearing (structural check; not verified)", None, False,
         "advisory"),
    ]
    assert all(type(ln) is ConsentLine for ln in full().lines)


UPGRADE_PREVIOUS = ["bus.publish:plugins/sample_plugin/out:STATE", "code:example-pkg==1.0",
                    "permission.filesystem:read-write:/var/sample", "testhost:panel"]

UPGRADE_TEXT = """\
Sample Plug-in 2.3.4  Manifest: Declared by its Developer
name: Sample Plug-in
version: 2.3.4
description: Shows every part of the consent text.
code owners: @example-user, @example-org/team (as declared by the package; not a verified publisher identity)
documentation: https://example.invalid/sample
license: MIT (declared by the plug-in; not verified)
run form: python
[ADDED] runs as: inprocess (was subprocess: LESS isolation than before)
code this installs: Example_Pkg==1.0
[ADDED] code this installs: other.lib==2.5.1
publishes: plugins/sample_plugin/out STATE
[ADDED] subscribes: plugins/sample_plugin/in EVENT
Declared by the plug-in; not checked
[ADDED] outbound example.invalid:443: fetches the sample feed
read /var/sample: reads its samples
[ADDED] read-write /var/sample/out: keeps its results
testhost permissions: may open the sample panel
capabilities: agent-messaging, sample-cap (declared by the plug-in; not verified)
ui: port_arg: "--port {port}"; ui_path: "/ui"; health_path: none declared
config field config_schema/properties/target_host looks grant-bearing (structural check; not verified)
[ADDED] EULA changed
License agreement (EULA) declared by the plug-in:
Terms.
  Indented.

EULA sha256: eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee
Warning: First warning (declared by the plug-in; not verified)
Line one.
Line two.
Warning: Host says (required by this host)
Host text."""


def test_re_consent_marks_exactly_the_added_lines():
    c = full(runs_as="inprocess", previous_granted=list(UPGRADE_PREVIOUS),
             previous_runs_as="subprocess", eula_changed=True)
    assert c.text() == UPGRADE_TEXT
    assert c.added == (
        "bus.subscribe:plugins/sample_plugin/in:EVENT",
        "code:other-lib==2.5.1",
        "permission.filesystem:read-write:/var/sample/out",
        "permission.network:outbound:example.invalid:443",
    )
    assert c.granted == FULL_GRANTED
    assert c.widens is True and c.eula_changed is True and c.runs_as == "inprocess"
    assert [ln.added for ln in c.lines] == [
        False, False, False, False, False, False, False, True, False, True, False, True,
        False, True, False, True, False, False, False, False]
    assert all(ln.added is True or ln.added is False for ln in c.lines)


def test_minimal_manifest_is_exactly_this_text():
    c = render(minimal_data())
    assert c.text() == (
        "Tiny 0.0.1  Manifest: Declared by its Developer\n"
        "name: Tiny\n"
        "version: 0.0.1\n"
        "description: d\n"
        "code owners: (absent — not declared in the manifest)\n"
        "documentation: https://example.invalid/tiny\n"
        "run form: python\n"
        "runs as: subprocess\n"
        "code this installs: (none)\n"
        "publishes: (absent — not declared in the manifest) — no bus needed\n"
        "subscribes: (absent — not declared in the manifest) — no bus needed\n"
        "testhost permissions: (none)")
    assert c.granted == () and c.added == () and c.widens is False
    assert c.eula is None and c.eula_changed is False
    assert c.capabilities == () and c.warnings == ()
    assert all(ln.grant is None and ln.added is False and ln.kind == "field"
               for ln in c.lines)


def test_a_validated_manifest_of_each_early_contract_renders_the_same_lines():
    """The contract number is not part of the text: the same fields give the
    same lines whichever contract the manifest states."""
    texts = set()
    for contract in ("0.1", "0.2", "0.3", "0.4", "0.5"):
        data = minimal_data()
        data.update(contract=contract, run={"form": "python", "entry": "tiny.plugin:Tiny"},
                    config_schema={"type": "object", "properties": {}})
        m = validate_manifest(data, host=HOST, section_validator=lambda s: [],
                              package=NO_PACKAGE)
        texts.add(render_consent(m, host=HOST, runs_as="inprocess",
                                 render_host_section=no_perms).text())
    assert len(texts) == 1 and "runs as: inprocess\n" in texts.pop()


# --------------------------------------------------------------------------- #
# First install against re-consent: None is not an empty set.
# --------------------------------------------------------------------------- #
def test_no_previous_grants_marks_nothing_but_an_empty_previous_set_marks_all():
    first = full(previous_granted=None, previous_runs_as="subprocess", runs_as="inprocess")
    assert first.added == () and first.widens is False
    assert not any(ln.added for ln in first.lines)
    assert values(first, "runs as") == ["inprocess"]        # no drop without a previous set
    for empty in ([], (), set(), iter(())):
        again = full(previous_granted=empty)
        assert again.added == FULL_GRANTED and again.widens is True
        assert [ln.added for ln in again.lines] == [ln.grant is not None
                                                    for ln in again.lines]


def test_empty_previous_set_and_nothing_granted_does_not_widen():
    c = render(minimal_data(), previous_granted=[])
    assert c.added == () and c.widens is False and not any(ln.added for ln in c.lines)
    same = render(minimal_data(), previous_granted=[], previous_runs_as="subprocess")
    assert same.widens is False and values(same, "runs as") == ["subprocess"]


def test_a_drop_in_isolation_alone_widens_and_marks_only_the_runs_as_line():
    c = render(minimal_data(), runs_as="inprocess", previous_granted=[],
               previous_runs_as="subprocess")
    assert c.widens is True and c.added == ()
    assert [(ln.label, ln.value, ln.grant, ln.kind) for ln in c.lines if ln.added] == [
        ("runs as", "inprocess (was subprocess: LESS isolation than before)", None, "field")]
    raised = render(minimal_data(), runs_as="subprocess", previous_granted=[],
                    previous_runs_as="inprocess")
    assert raised.widens is False and values(raised, "runs as") == ["subprocess"]
    unknown_before = render(minimal_data(), runs_as="inprocess", previous_granted=[],
                            previous_runs_as=None)
    assert unknown_before.widens is False and values(unknown_before, "runs as") == ["inprocess"]


def test_previous_read_write_covers_read_but_not_the_other_way_round():
    data = minimal_data()
    data["permissions"] = {"filesystem": [
        {"path": "/a", "access": "read", "purpose": "p"},
        {"path": "/b", "access": "read-write", "purpose": "q"}]}
    c = render(data, previous_granted=["permission.filesystem:read-write:/a",
                                       "permission.filesystem:read:/b"])
    assert c.added == ("permission.filesystem:read-write:/b",) and c.widens is True
    assert [(ln.value, ln.added) for ln in c.lines if ln.kind == "permission"] == [
        ("read /a: p", False), ("read-write /b: q", True)]


def test_previous_grants_no_longer_declared_are_not_shown_and_do_not_widen():
    c = render(minimal_data(), previous_granted=["code:gone==1.0", "testhost:old"])
    assert c.granted == () and c.added == () and c.widens is False


def test_eula_changed_is_a_bool_and_needs_a_eula():
    assert render(minimal_data(), eula=None, eula_changed=True).eula_changed is False
    assert render(minimal_data(), eula=EULA, eula_changed=1).eula_changed is True
    assert render(minimal_data(), eula=EULA, eula_changed=0).eula_changed is False
    assert render(minimal_data(), eula=EULA, eula_changed="").eula_changed is False
    assert render(minimal_data(), eula=EULA).eula is EULA


# --------------------------------------------------------------------------- #
# Absent, empty and odd values, part by part.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("owners,shown", [
    (None, ABSENT), ([], NONE_DECLARED), ((), NONE_DECLARED), ("", NONE_DECLARED),
    (["@one"], "@one" + OWNERS_SUFFIX),
    (["@one", "@two/three", "@four"], "@one, @two/three, @four" + OWNERS_SUFFIX),
    ("ab", "a, b" + OWNERS_SUFFIX),
])
def test_code_owners_line(owners, shown):
    data = minimal_data()
    data["codeowners"] = owners
    assert values(render(data), "code owners") == [shown]
    assert ABSENT == "(absent — not declared in the manifest)" and NONE_DECLARED == "(none)"


@pytest.mark.parametrize("value", ["", " ", "MIT OR Apache-2.0", "<b>&amp;</b>"])
def test_license_line_is_shown_whenever_the_key_is_present(value):
    data = minimal_data()
    data["license"] = value
    c = render(data)
    assert values(c, "license") == [value + NOT_VERIFIED]
    assert [ln.label for ln in c.lines][4:7] == ["documentation", "license", "run form"]


def test_license_none_is_an_error_not_a_missing_line():
    data = minimal_data()
    data["license"] = None
    with pytest.raises(TypeError):
        render(data)


def test_requirements_one_line_each_in_declared_order_duplicates_kept():
    data = minimal_data()
    data["requirements"] = ["b_pkg==2", "A.pkg==1", "b_pkg==2"]
    c = render(data)
    assert [(ln.value, ln.grant) for ln in c.lines if ln.label == "code this installs"] == [
        ("b_pkg==2", "code:b-pkg==2"), ("A.pkg==1", "code:a-pkg==1"),
        ("b_pkg==2", "code:b-pkg==2")]
    assert c.granted == ("code:a-pkg==1", "code:b-pkg==2")


def test_a_long_requirements_list_keeps_every_line():
    data = minimal_data()
    data["requirements"] = [f"pkg{i}=={i}" for i in range(300)]
    c = render(data, previous_granted=["code:pkg7==7"])
    lines = [ln for ln in c.lines if ln.label == "code this installs"]
    assert [ln.value for ln in lines] == data["requirements"]
    assert [ln.added for ln in lines] == [i != 7 for i in range(300)]
    assert len(c.granted) == 300 and len(c.added) == 299 and len(c.lines) == 310


@pytest.mark.parametrize("bus,publishes,subscribes", [
    ({}, [NONE_DECLARED], [NONE_DECLARED]),
    ({"publishes": [], "subscribes": []}, [NONE_DECLARED], [NONE_DECLARED]),
    ({"publishes": [{"namespace": "plugins/tiny/a", "type": "STATE"}]},
     ["plugins/tiny/a STATE"], [NONE_DECLARED]),
    ({"subscribes": [{"namespace": "plugins/tiny/b", "type": "EVENT"},
                     {"namespace": "plugins/tiny/a", "type": "EVENT"}]},
     [NONE_DECLARED], ["plugins/tiny/b EVENT", "plugins/tiny/a EVENT"]),
])
def test_bus_lines_when_the_bus_is_declared(bus, publishes, subscribes):
    data = minimal_data()
    data["bus"] = bus
    c = render(data)
    assert values(c, "publishes") == publishes and values(c, "subscribes") == subscribes
    labels = [ln.label for ln in c.lines if ln.label in ("publishes", "subscribes")]
    assert labels == ["publishes"] * len(publishes) + ["subscribes"] * len(subscribes)
    assert all((ln.grant is None) == (ln.value == NONE_DECLARED)
               for ln in c.lines if ln.label in ("publishes", "subscribes"))


def test_bus_lines_when_no_bus_is_declared():
    c = render(minimal_data())
    assert values(c, "publishes") == [ABSENT + " — no bus needed"]
    assert values(c, "subscribes") == [ABSENT + " — no bus needed"]


def test_the_same_topic_published_and_subscribed_is_two_grants():
    data = minimal_data()
    entry = {"namespace": "plugins/tiny/t", "type": "EVENT"}
    data["bus"] = {"publishes": [entry, dict(entry)], "subscribes": [dict(entry)]}
    c = render(data, previous_granted=["bus.publish:plugins/tiny/t:EVENT"])
    assert c.granted == ("bus.publish:plugins/tiny/t:EVENT",
                         "bus.subscribe:plugins/tiny/t:EVENT")
    assert [(ln.label, ln.added) for ln in c.lines if ln.grant] == [
        ("publishes", False), ("publishes", False), ("subscribes", True)]


NET = {"direction": "inbound", "target": "any", "purpose": "serves: its page"}
FS = {"path": "/", "access": "read", "purpose": "looks"}


@pytest.mark.parametrize("permissions,shown", [
    (None, []),
    ({}, []),
    ({"network": [], "filesystem": []}, []),
    ({"network": [NET]}, ["Declared by the plug-in; not checked",
                          "inbound any: serves: its page"]),
    ({"filesystem": [FS]}, ["Declared by the plug-in; not checked", "read /: looks"]),
    ({"filesystem": [FS], "network": [NET, NET]},
     ["Declared by the plug-in; not checked", "inbound any: serves: its page",
      "inbound any: serves: its page", "read /: looks"]),
])
def test_permission_lines_and_their_one_heading(permissions, shown):
    data = minimal_data()
    if permissions is not None:
        data["permissions"] = permissions
    c = render(data)
    assert [ln.value for ln in c.lines if ln.kind in ("heading", "permission")] == shown
    assert [ln.label for ln in c.lines if ln.kind == "heading"] == ["permissions"] * bool(shown)
    assert [ln.grant for ln in c.lines if ln.kind == "heading"] == [None] * bool(shown)
    # the block sits between the bus lines and the host's own lines
    labels = [ln.label for ln in c.lines]
    assert labels[-1] == "testhost permissions"
    assert labels[labels.index("subscribes") + 1] in ("permissions", "testhost permissions")


def test_host_lines_use_the_host_name_as_given_and_keep_the_renderers_order():
    def two(section):
        return (p for p in [HostPermission("second thing", "otherhost:b"),
                            HostPermission("first thing", "otherhost:a"),
                            HostPermission("", "otherhost:c")])
    data = minimal_data()
    data["hosts"] = {"otherhost": {}}
    c = render(data, host="otherhost", render_host_section=two,
               previous_granted=["otherhost:a"])
    assert c.host == "otherhost"
    assert rows(c)[-3:] == [
        ("otherhost permissions", "second thing", "otherhost:b", True, "field"),
        ("otherhost permissions", "first thing", "otherhost:a", False, "field"),
        ("otherhost permissions", "", "otherhost:c", True, "field")]
    assert c.text().endswith("[ADDED] otherhost permissions: second thing\n"
                             "otherhost permissions: first thing\n"
                             "[ADDED] otherhost permissions: ")
    assert rows(render(data, host="otherhost"))[-1] == (
        "otherhost permissions", "(none)", None, False, "field")


@pytest.mark.parametrize("caps,shown", [
    (None, []), ([], []),
    (["one"], ["one" + NOT_VERIFIED]),
    (["b-cap", "a-cap", "b-cap"], ["b-cap, a-cap, b-cap" + NOT_VERIFIED]),
])
def test_capabilities_line(caps, shown):
    data = minimal_data()
    if caps is not None:
        data["capabilities"] = caps
    c = render(data, previous_granted=[])
    assert values(c, "capabilities") == shown
    assert c.capabilities == tuple(caps or ())
    assert not any(ln.added or ln.grant for ln in c.lines if ln.label == "capabilities")


NO_UI = object()


@pytest.mark.parametrize("ui,shown", [
    (NO_UI, "none declared"),
    (None, "none declared"),
    ({}, "port_arg: none declared; ui_path: none declared; health_path: none declared"),
    ({"port_arg": ["--port", "{port}"], "ui_path": "/", "health_path": "/h"},
     'port_arg: ["--port", "{port}"]; ui_path: "/"; health_path: "/h"'),
    ({"health_path": None, "ui_path": "", "extra": 1},
     'port_arg: none declared; ui_path: ""; health_path: null'),
    ({"port_arg": "--p={port} \"q\" é", "ui_path": "/ü"},
     'port_arg: "--p={port} \\"q\\" \\u00e9"; ui_path: "/\\u00fc"; health_path: none declared'),
])
def test_ui_line_only_beyond_loopback(ui, shown):
    data = minimal_data()
    if ui is not NO_UI:
        data["ui"] = ui
    before = copy.deepcopy(data)
    c = render(data, ui_exposure="beyond-loopback", previous_granted=[])
    assert rows(c)[-1] == ("ui", shown, None, False, "field")
    for other in ("loopback", "", None, "Beyond-Loopback", "beyond-loopback ", True):
        assert values(render(data, ui_exposure=other), "ui") == []
    assert values(render(data), "ui") == []                 # the default is loopback
    assert data == before


def test_capabilities_then_ui_then_advisories_close_the_lines():
    data = minimal_data()
    data["capabilities"] = ["cap"]
    two = (Advisory("c", "config_schema/properties/a_host", "m"),
           Advisory("c", "config_schema/properties/{b}", "m"))
    c = render(data, advisories=two, ui_exposure="beyond-loopback", render_host_section=panel,
               previous_granted=[])
    assert rows(c)[-5:] == [
        ("testhost permissions", "may open the sample panel", "testhost:panel", True, "field"),
        ("capabilities", "cap" + NOT_VERIFIED, None, False, "field"),
        ("ui", "none declared", None, False, "field"),
        ("advisory", "config field config_schema/properties/a_host looks grant-bearing "
                     "(structural check; not verified)", None, False, "advisory"),
        ("advisory", "config field config_schema/properties/{b} looks grant-bearing "
                     "(structural check; not verified)", None, False, "advisory")]
    plain = render(data, advisories=two)
    assert [ln.label for ln in plain.lines][-3:] == ["capabilities", "advisory", "advisory"]


@pytest.mark.parametrize("host_warnings", [None, [], (), iter(())])
def test_no_host_warnings_leaves_the_plug_ins_own(host_warnings):
    c = full(host_warnings=host_warnings)
    assert c.warnings == (ConsentWarning("plugin", "w1", "First warning",
                                         "Line one.\nLine two."),)
    assert render(minimal_data(), host_warnings=host_warnings).warnings == ()


def test_warnings_are_the_plug_ins_in_order_then_the_hosts_in_order():
    data = minimal_data()
    data["warnings"] = [{"id": "b", "title": "B", "text": "tb", "more": 1},
                        {"id": "a", "title": "A", "text": "ta"}]
    hosts = ({"id": i, "title": f"H{i}", "text": f"th{i}"} for i in ("z", "b"))
    c = render(data, host_warnings=hosts)
    assert [(w.source, w.id, w.title, w.text) for w in c.warnings] == [
        ("plugin", "b", "B", "tb"), ("plugin", "a", "A", "ta"),
        ("host", "z", "Hz", "thz"), ("host", "b", "Hb", "thb")]
    assert all(type(w) is ConsentWarning for w in c.warnings)
    assert c.text().endswith("\nWarning: B (declared by the plug-in; not verified)\ntb"
                             "\nWarning: A (declared by the plug-in; not verified)\nta"
                             "\nWarning: Hz (required by this host)\nthz"
                             "\nWarning: Hb (required by this host)\nthb")
    assert not any(ln.label.startswith("Warning") for ln in c.lines)


ODD = "  <b>&\"'</b>\ttab\\né日本‮{0}%s\r\n second line  "


def test_odd_characters_pass_through_unchanged():
    data = minimal_data()
    data.update(name=ODD, version=ODD, description=ODD, documentation=ODD, license=ODD,
                codeowners=[ODD, ODD], capabilities=[ODD],
                warnings=[{"id": ODD, "title": ODD, "text": ODD}])
    data["run"]["form"] = ODD
    data["bus"] = {"publishes": [{"namespace": ODD, "type": ODD}]}
    data["permissions"] = {"network": [{"direction": ODD, "target": ODD, "purpose": ODD}],
                           "filesystem": [{"access": ODD, "path": ODD, "purpose": ODD}]}
    c = render(data, advisories=(Advisory("c", ODD, "m"),),
               render_host_section=lambda s: [HostPermission(ODD, f"{HOST}:{ODD}")],
               host_warnings=[{"id": ODD, "title": ODD, "text": ODD}])
    assert c.title == f"{ODD} {ODD}  Manifest: Declared by its Developer"
    assert rows(c) == [
        ("name", ODD, None, False, "field"),
        ("version", ODD, None, False, "field"),
        ("description", ODD, None, False, "field"),
        ("code owners", f"{ODD}, {ODD}" + OWNERS_SUFFIX, None, False, "field"),
        ("documentation", ODD, None, False, "field"),
        ("license", ODD + NOT_VERIFIED, None, False, "field"),
        ("run form", ODD, None, False, "field"),
        ("runs as", "subprocess", None, False, "field"),
        ("code this installs", "(none)", None, False, "field"),
        ("publishes", f"{ODD} {ODD}", f"bus.publish:{ODD}:{ODD}", False, "field"),
        ("subscribes", "(none)", None, False, "field"),
        ("permissions", "Declared by the plug-in; not checked", None, False, "heading"),
        ("permission", f"{ODD} {ODD}: {ODD}", f"permission.network:{ODD}:{ODD}", False,
         "permission"),
        ("permission", f"{ODD} {ODD}: {ODD}", f"permission.filesystem:{ODD}:{ODD}", False,
         "permission"),
        ("testhost permissions", ODD, f"testhost:{ODD}", False, "field"),
        ("capabilities", ODD + NOT_VERIFIED, None, False, "field"),
        ("advisory", "config field " + ODD + " looks grant-bearing (structural check; "
                     "not verified)", None, False, "advisory"),
    ]
    assert c.warnings == (ConsentWarning("plugin", ODD, ODD, ODD),
                          ConsentWarning("host", ODD, ODD, ODD))
    assert c.text().count(ODD) == 25


def test_nothing_passed_in_is_changed():
    data, previous, hosts = full_data(), list(UPGRADE_PREVIOUS), [dict(HOST_WARNING)]
    before = copy.deepcopy((data, previous, hosts))
    m = Manifest(data=data, advisories=(ADVISORY,))
    one = render_consent(m, host=HOST, runs_as="inprocess", render_host_section=panel,
                         previous_granted=previous, previous_runs_as="subprocess",
                         eula=EULA, eula_changed=True, host_warnings=hosts,
                         ui_exposure="beyond-loopback")
    two = render_consent(m, host=HOST, runs_as="inprocess", render_host_section=panel,
                         previous_granted=previous, previous_runs_as="subprocess",
                         eula=EULA, eula_changed=True, host_warnings=hosts,
                         ui_exposure="beyond-loopback")
    assert (data, previous, hosts) == before
    assert one == two and one.text() == UPGRADE_TEXT


# --------------------------------------------------------------------------- #
# The order in which the inputs are read.
# --------------------------------------------------------------------------- #
class SpyManifest(Manifest):
    """A Manifest that notes each read of a derived property."""

    def _note(self, name):
        EVENTS.append(name)

    @property
    def isolation_floor(self):
        self._note("isolation_floor")
        return Manifest.isolation_floor.fget(self)

    @property
    def publishes(self):
        self._note("publishes")
        return Manifest.publishes.fget(self)

    @property
    def subscribes(self):
        self._note("subscribes")
        return Manifest.subscribes.fget(self)

    @property
    def network_permissions(self):
        self._note("network_permissions")
        return Manifest.network_permissions.fget(self)

    @property
    def filesystem_permissions(self):
        self._note("filesystem_permissions")
        return Manifest.filesystem_permissions.fget(self)

    @property
    def capabilities(self):
        self._note("capabilities")
        return Manifest.capabilities.fget(self)

    @property
    def ui(self):
        self._note("ui")
        return Manifest.ui.fget(self)

    @property
    def warnings(self):
        self._note("warnings")
        return Manifest.warnings.fget(self)

    @property
    def domain(self):
        self._note("domain")
        return Manifest.domain.fget(self)

    @property
    def version(self):
        self._note("version")
        return Manifest.version.fget(self)

    def host_section(self, host):
        self._note(f"host_section {host}")
        return Manifest.host_section(self, host)


EVENTS: list = []


def spy_render(data, **kw):
    """Render with every input noting when it is read; returns (events, result
    or the exception that left)."""
    EVENTS.clear()
    permissions = kw.pop("_permissions", [])

    def previous():
        EVENTS.append("previous_granted")
        yield from UPGRADE_PREVIOUS

    def renderer(section):
        EVENTS.append(f"render_host_section {section!r}")
        return permissions

    def hosts():
        EVENTS.append("host_warnings")
        yield dict(HOST_WARNING)

    kw.setdefault("host", HOST)
    kw.setdefault("runs_as", "subprocess")
    kw.setdefault("render_host_section", renderer)
    kw.setdefault("previous_granted", previous())
    kw.setdefault("host_warnings", hosts())
    try:
        result = render_consent(SpyManifest(data=data), **kw)
    except Exception as exc:     # noqa: BLE001 - the test looks at what left
        result = exc
    return list(EVENTS), result


FULL_ORDER = [
    "isolation_floor", "previous_granted", "publishes", "publishes", "subscribes",
    "subscribes", "network_permissions", "filesystem_permissions", "host_section testhost",
    "render_host_section {'mode': 'x'}", "capabilities", "ui", "warnings", "host_warnings",
    "domain", "version", "version",
]


def test_inputs_are_read_once_each_in_this_order():
    events, c = spy_render(full_data(), ui_exposure="beyond-loopback")
    assert isinstance(c, ConsentContent)
    assert events == FULL_ORDER
    events, c = spy_render(full_data())                    # loopback: ui is never read
    assert events == [e for e in FULL_ORDER if e != "ui"]


def test_no_bus_reads_no_bus_property():
    events, c = spy_render(minimal_data())
    assert isinstance(c, ConsentContent)
    assert events == [
        "isolation_floor", "previous_granted", "network_permissions",
        "filesystem_permissions", "host_section testhost", "render_host_section {}",
        "capabilities", "warnings", "host_warnings", "domain", "version", "version"]


def test_not_a_manifest_is_refused_before_anything_is_read():
    for not_a_manifest in (full_data(), None, "manifest"):
        with pytest.raises(TypeError) as err:
            render_consent(not_a_manifest, host=HOST, runs_as="no-such-level",
                           render_host_section=None, previous_granted=3)
        assert str(err.value) == "render_consent takes a validated Manifest"


@pytest.mark.parametrize("runs_as", ["container", "", None, "Subprocess", 1])
def test_unknown_runs_as_is_refused_before_anything_is_read(runs_as):
    events, exc = spy_render(full_data(), runs_as=runs_as)
    assert type(exc) is ConsentRefused
    assert str(exc) == (f"runs_as {runs_as!r} REFUSED: must be one of "
                        "['inprocess', 'subprocess']")
    assert events == []


def test_runs_as_below_the_floor_is_refused_after_the_floor_alone_is_read():
    data = full_data()
    data["isolation_floor"] = "subprocess"
    events, exc = spy_render(data, runs_as="inprocess")
    assert type(exc) is ConsentRefused
    assert str(exc) == ("runs_as 'inprocess' REFUSED: below the plug-in's isolation "
                        "floor 'subprocess'")
    assert events == ["isolation_floor"]
    events, ok = spy_render(data, runs_as="subprocess")
    assert isinstance(ok, ConsentContent) and ok.runs_as == "subprocess"


def test_an_unknown_floor_leaves_as_the_lookup_error():
    data = minimal_data()
    data["isolation_floor"] = "container"
    events, exc = spy_render(data)
    assert type(exc) is ValueError and events == ["isolation_floor"]


def test_previous_grants_that_cannot_be_iterated_fail_before_the_manifest_is_read():
    events, exc = spy_render({}, previous_granted=3)
    assert type(exc) is TypeError and "int" in str(exc)
    assert events == ["isolation_floor"]


@pytest.mark.parametrize("missing", ["name", "version", "description", "documentation",
                                     "run", "requirements"])
def test_a_missing_required_part_leaves_as_a_key_error_before_the_host_is_asked(missing):
    data = full_data()
    del data[missing]
    events, exc = spy_render(data)
    assert type(exc) is KeyError and exc.args == (missing,)
    assert events == ["isolation_floor", "previous_granted"]


def test_missing_parts_are_reported_in_text_order():
    data = full_data()
    for key in ("name", "version", "description", "documentation", "run", "requirements"):
        partial = {k: v for k, v in data.items() if k != key}
        del partial["hosts"]
        events, exc = spy_render(partial)
        assert exc.args == (key,), key
    empty_order = []
    data = {}
    for _ in range(6):
        events, exc = spy_render(dict(data))
        empty_order.append(exc.args[0])
        data[exc.args[0]] = {"form": "f"} if exc.args[0] == "run" else []
    assert empty_order == ["name", "version", "description", "documentation", "run",
                           "requirements"]


def test_run_without_a_form_is_a_key_error():
    data = minimal_data()
    data["run"] = {}
    events, exc = spy_render(data)
    assert type(exc) is KeyError and exc.args == ("form",)


def test_a_previous_level_that_is_not_a_level_fails_only_on_a_re_consent():
    events, exc = spy_render(full_data(), previous_runs_as="container")
    assert type(exc) is ValueError
    assert events == ["isolation_floor", "previous_granted"]
    first = render(full_data(), previous_granted=None, previous_runs_as="container")
    assert values(first, "runs as") == ["subprocess"] and first.widens is False


def test_a_bad_pin_fails_before_the_bus_and_the_host_are_read():
    data = full_data()
    data["requirements"] = ["good==1", "not a pin", "also bad"]
    events, exc = spy_render(data)
    assert type(exc) is ValueError and str(exc) == "not an exact pin: 'not a pin'"
    assert events == ["isolation_floor", "previous_granted"]


def test_a_bad_host_name_fails_after_the_declared_permissions_are_read():
    events, exc = spy_render(full_data(), host="Bad Host")
    assert type(exc) is HostNameRefused
    assert events == FULL_ORDER[:8]
    events, exc = spy_render(full_data(), host="otherhost")     # no such section
    assert type(exc) is KeyError and exc.args == ("otherhost",)
    assert events == FULL_ORDER[:8] + ["host_section otherhost"]


@pytest.mark.parametrize("permissions,message", [
    (["text"], "host section renderer for 'testhost' returned 'text', not a HostPermission"),
    ([HostPermission("t", "other:x")],
     "host-section grant 'other:x' REFUSED: a 'testhost' grant must be "
     "'testhost:<permission>'"),
])
def test_a_refused_host_line_leaves_before_capabilities_and_warnings_are_read(permissions,
                                                                             message):
    events, exc = spy_render(full_data(), ui_exposure="beyond-loopback",
                             _permissions=permissions)
    assert type(exc) is ConsentRefused and str(exc) == message
    assert events == FULL_ORDER[:10]


def test_a_renderer_that_raises_is_not_caught():
    class Boom(Exception):
        pass

    def renderer(section):
        EVENTS.append("render_host_section")
        raise Boom("from the host")

    events, exc = spy_render(full_data(), render_host_section=renderer)
    assert type(exc) is Boom and str(exc) == "from the host"
    assert events == FULL_ORDER[:9] + ["render_host_section"]


@pytest.mark.parametrize("key", ["id", "title", "text"])
def test_a_warning_without_a_key_is_a_key_error(key):
    data = full_data()
    del data["warnings"][0][key]
    events, exc = spy_render(data)
    assert type(exc) is KeyError and exc.args == (key,)
    assert events[-1] == "warnings"                        # the host's are not reached
    broken = dict(HOST_WARNING)
    del broken[key]
    events, exc = spy_render(full_data(), host_warnings=[broken])
    assert type(exc) is KeyError and exc.args == (key,)
    assert events[-1] == "warnings" and "domain" not in events
