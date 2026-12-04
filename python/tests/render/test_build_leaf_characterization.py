"""Characterization tests for ``parser.build_leaf`` -- what each scene ``type:`` token builds.

``build_leaf`` turns one leaf spec into one widget.  Besides returning the widget it has
effects a caller can see: it pops keys from the spec, appends to ``comp.subscriptions`` (the
order is the delivery order) and to ``comp.asset_uris``, and it runs the shared steps
(code-field stripping, state/gesture lifting, binding extraction, common wiring) around the
per-type construction.

The golden file beside this module (``build_leaf_golden.json``) holds, for every type token
the factory accepts and for a set of unknown and malformed ones, a spec and what was observed
for it:

  * the widgets the parser constructed, with the exact constructor arguments;
  * the subscriptions and asset URIs appended, in order;
  * which spec keys were removed or rewritten;
  * the log lines the parser emitted, and the exception type if it raised.

The remaining tests pin the rules that hold across types: token reduction, generated ids,
the unknown-type placeholder, the registry ``build`` hook taking precedence, the order of the
shared steps, and which module-level names are looked up at call time.

After a DELIBERATE behaviour change, rebuild the expectations (the specs are kept) with:

    python tests/render/test_build_leaf_characterization.py --regen
"""

from __future__ import annotations

import contextlib
import copy
import importlib
import json
import logging
import os
import pkgutil
import sys

import pytest

import composeio.render.engine.parser as parser_mod
import composeio.render.widgets as widgets_pkg
from composeio.render.engine.layout import FlexContainer
from composeio.render.engine.parser import Composition, build_leaf
from composeio.render.engine.widget_registry import (WIDGET_REGISTRY,
                                                     get_descriptor)
from composeio.render.widget import Widget
from composeio.render.widgets import (GaugeWidget, LabelWidget, LEDWidget,
                                      PlaceholderWidget)

GOLDEN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "build_leaf_golden.json")


# ---------------------------------------------------------------------------
# Observation: everything a caller of build_leaf can see, as plain JSON data
# ---------------------------------------------------------------------------

def _enc(value):
    """JSON-able copy of *value* that keeps tuple/list apart and names objects by type."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return {"__float__": repr(value)}
        return value
    if isinstance(value, tuple):
        return {"__tuple__": [_enc(v) for v in value]}
    if isinstance(value, list):
        return [_enc(v) for v in value]
    if isinstance(value, dict):
        return {"__dict__": [[_enc(k), _enc(v)] for k, v in value.items()]}
    if isinstance(value, Widget):
        return {"__widget__": [type(value).__name__,
                               _enc(getattr(value, "widget_id", None))]}
    return {"__object__": type(value).__name__}


def _all_widget_classes():
    """Every Widget subclass, including the ones the parser imports lazily."""
    for info in pkgutil.walk_packages(widgets_pkg.__path__,
                                      widgets_pkg.__name__ + "."):
        importlib.import_module(info.name)
    seen, todo = [], [Widget]
    while todo:
        for sub in todo.pop().__subclasses__():
            if sub not in seen:
                seen.append(sub)
                todo.append(sub)
    return seen


@contextlib.contextmanager
def _recording_constructions(log):
    """Append ``[class name, args, kwargs]`` to *log* for each widget constructed DIRECTLY
    by the parser module (a widget built inside another widget's constructor is that
    widget's business, not the parser's)."""
    parser_globals = vars(parser_mod)
    patched = []

    def wrap(original):
        def __init__(self, *args, **kwargs):
            if sys._getframe(1).f_globals is parser_globals:
                log.append([type(self).__name__, _enc(list(args)), _enc(kwargs)])
            return original(self, *args, **kwargs)
        return __init__

    for cls in _all_widget_classes():
        original = cls.__dict__.get("__init__")
        if original is not None:
            patched.append((cls, original))
            cls.__init__ = wrap(original)
    try:
        yield
    finally:
        for cls, original in patched:
            cls.__init__ = original


class _ParserLog(logging.Handler):
    def __init__(self, lines):
        super().__init__(level=logging.DEBUG)
        self._lines = lines

    def emit(self, record):
        self._lines.append([record.levelname, record.getMessage()])


def _spec_delta(before, after):
    removed = sorted(k for k in before if k not in after)
    rewritten = {k: _enc(v) for k, v in after.items()
                 if k not in before or _enc(before[k]) != _enc(v)}
    return {"removed": removed, "set": rewritten}


def _new_comp():
    comp = Composition(root=FlexContainer("root"))
    # one earlier entry each, so "appended after what was there" is part of the pin
    comp.subscriptions.append(("earlier/topic", None))
    comp.asset_uris.append("earlier.svg")
    return comp


def observe(spec):
    """Build *spec* (a private copy) on a fresh Composition and report what happened."""
    spec = copy.deepcopy(spec)
    before = copy.deepcopy(spec)
    comp = _new_comp()
    built, log_lines = [], []
    handler = _ParserLog(log_lines)
    saved_uid = parser_mod._uid_counter[0]
    saved_level = parser_mod.logger.level
    parser_mod._uid_counter[0] = 0
    parser_mod.logger.addHandler(handler)
    parser_mod.logger.setLevel(logging.DEBUG)
    widget, raised = None, None
    try:
        with _recording_constructions(built):
            try:
                widget = build_leaf(spec, comp)
            except Exception as exc:            # the TYPE is the pin; texts vary by Python
                raised = type(exc).__name__
        ids_generated = parser_mod._uid_counter[0]
    finally:
        parser_mod.logger.removeHandler(handler)
        parser_mod.logger.setLevel(saved_level)
        parser_mod._uid_counter[0] = saved_uid
    assert comp.subscriptions[0] == ("earlier/topic", None)
    assert comp.asset_uris[0] == "earlier.svg"
    return {
        "raised": raised,
        "widget": _enc(widget),
        "constructed": built,
        "subscriptions": [[_enc(ns), _enc(target)]
                          for ns, target in comp.subscriptions[1:]],
        "asset_uris": _enc(comp.asset_uris[1:]),
        "spec": _spec_delta(before, spec),
        "log": log_lines,
        "ids_generated": ids_generated,
    }


def uses_module_level_class(type_token):
    """True when the widget built for *type_token* is constructed from a class name that
    the parser module looks up in its own globals AT CALL TIME (so replacing the name in the
    module replaces what is built); False when the class is reached some other way."""
    names = [n for n, v in vars(parser_mod).items()
             if isinstance(v, type) and issubclass(v, Widget) and v is not Widget]
    saved = {n: getattr(parser_mod, n) for n in names}
    try:
        for n in names:
            setattr(parser_mod, n, type(n + "__probe", (saved[n],), {}))
        widget = build_leaf({"type": type_token, "id": "probe"}, _new_comp())
    finally:
        for n, v in saved.items():
            setattr(parser_mod, n, v)
    return type(widget).__name__.endswith("__probe")


def _load_golden():
    with open(GOLDEN_PATH, encoding="utf-8") as f:
        return json.load(f)


_GOLDEN = _load_golden()
_CASES = _GOLDEN["cases"]


# ---------------------------------------------------------------------------
# The golden cases
# ---------------------------------------------------------------------------

def test_golden_file_is_not_trivial():
    """A golden that lost its cases would pass everything below by running nothing."""
    kinds = {}
    for name in _CASES:
        kinds[name.split(":")[0]] = kinds.get(name.split(":")[0], 0) + 1
    assert kinds.get("empty", 0) >= 108
    assert kinds.get("full", 0) >= 62
    assert kinds.get("bad", 0) >= 50
    assert kinds.get("odd", 0) >= 10
    built = {c["expect"]["widget"]["__widget__"][0]
             for n, c in _CASES.items() if n.startswith("empty:")}
    assert len(built) >= 60, "the empty-spec cases should build ~one class per type"


@pytest.mark.parametrize("name", sorted(_CASES))
def test_golden_case(name):
    case = _CASES[name]
    seen = observe(case["spec"])
    expect = case["expect"]
    for part in sorted(expect):
        assert seen[part] == expect[part], f"{name}: {part} differs"
    assert sorted(seen) == sorted(expect)


@pytest.mark.parametrize("name", sorted(n for n in _CASES if n.startswith("bad:")))
def test_bad_cases_do_raise(name):
    """The malformed-spec cases are only worth having while they still raise."""
    assert _CASES[name]["expect"]["raised"] is not None


@pytest.mark.parametrize("token", sorted(_GOLDEN["module_level_class"]))
def test_module_level_class_lookup(token):
    """Which types follow a class name replaced in the parser module, and which do not."""
    assert uses_module_level_class(token) is _GOLDEN["module_level_class"][token]


def test_registry_build_hooks_are_where_they_were():
    """A descriptor's ``build`` is visible to callers (it decides hook vs bespoke
    construction): the set of keys carrying one, among the keys the golden knows, is pinned."""
    known = _GOLDEN["registry_keys"]
    for key in known:
        assert key in WIDGET_REGISTRY, key
    hooked = sorted(k for k in known if WIDGET_REGISTRY[k].build is not None)
    assert hooked == _GOLDEN["registry_keys_with_build_hook"]


# ---------------------------------------------------------------------------
# Rules that hold across types
# ---------------------------------------------------------------------------

def test_unknown_type_is_a_placeholder_keeping_the_original_spelling():
    comp = _new_comp()
    w = build_leaf({"type": "NoSuch_Thing", "id": "u1", "label": "L",
                    "width": 33, "height": 44}, comp)
    assert type(w) is PlaceholderWidget
    assert w.original_type == "NoSuch_Thing"
    assert w.widget_id == "u1"
    assert comp.subscriptions == [("earlier/topic", None)]


def test_missing_type_is_the_unknown_placeholder_with_a_generated_id():
    saved = parser_mod._uid_counter[0]
    try:
        parser_mod._uid_counter[0] = 41
        w = build_leaf({}, _new_comp())
    finally:
        parser_mod._uid_counter[0] = saved
    assert type(w) is PlaceholderWidget
    assert w.original_type == "unknown"
    assert w.widget_id == "unknown_42"


def test_generated_id_uses_the_lowercased_type_token_as_written():
    saved = parser_mod._uid_counter[0]
    try:
        parser_mod._uid_counter[0] = 6
        w = build_leaf({"type": "GaugeWidget"}, _new_comp())
        w2 = build_leaf({"type": "LED", "id": ""}, _new_comp())
    finally:
        parser_mod._uid_counter[0] = saved
    assert type(w) is GaugeWidget and w.widget_id == "gaugewidget_7"
    assert type(w2) is LEDWidget and w2.widget_id == "led_8"   # an empty id is generated


@pytest.mark.parametrize("token", ["label", "LABEL", "Label", "LabelWidget",
                                   "labelwidget", "widgetlabel", "WIDGETLabel"])
def test_type_token_is_case_insensitive_and_drops_the_word_widget(token):
    assert type(build_leaf({"type": token, "id": "x"}, _new_comp())) is LabelWidget


@pytest.mark.parametrize("token", [" label", "label ", "labels", "la bel"])
def test_type_token_is_not_trimmed_or_prefix_matched(token):
    assert type(build_leaf({"type": token, "id": "x"}, _new_comp())) is PlaceholderWidget


def test_registry_alias_without_a_construction_path_is_a_placeholder():
    """``emitbutton`` resolves to the Emit Button descriptor in the registry, but the leaf
    factory only constructs the ``emit_button`` spelling.  Pinned as it behaves today."""
    assert get_descriptor("emitbutton") is get_descriptor("emit_button")
    assert type(build_leaf({"type": "emitbutton", "id": "x"},
                           _new_comp())) is PlaceholderWidget
    assert type(build_leaf({"type": "emit_button", "id": "x"},
                           _new_comp())).__name__ == "EmitButtonWidget"


def _spy(monkeypatch, order, name):
    original = getattr(parser_mod, name)

    def spy(*args, **kwargs):
        order.append(name)
        return original(*args, **kwargs)
    monkeypatch.setattr(parser_mod, name, spy)


_SHARED_BEFORE = ["strip_code_fields", "_pop_state_gesture", "extract_bindings",
                  "get_descriptor"]


@pytest.mark.parametrize("spec, middle", [
    ({"type": "gauge", "id": "g"}, []),
    ({"type": "no_such_type", "id": "n"}, []),
    ({"type": "tab", "id": "t"}, ["_build_tab"]),
    ({"type": "console_tabs", "id": "c"}, ["_build_tab"]),
    ({"type": "master_detail", "id": "m"}, ["_build_master_detail"]),
    ({"type": "dashboard", "id": "d"}, ["_build_dashboard"]),
])
def test_shared_steps_run_in_order_around_construction(monkeypatch, spec, middle):
    """strip -> lift states/gestures -> extract bindings -> registry lookup -> construct
    -> common wiring; each exactly once, and looked up in the module at call time."""
    order = []
    for name in _SHARED_BEFORE + ["_build_tab", "_build_master_detail",
                                  "_build_dashboard", "_wire_common"]:
        _spy(monkeypatch, order, name)
    build_leaf(dict(spec), _new_comp())
    assert order == _SHARED_BEFORE + middle + ["_wire_common"]


def test_color_helpers_are_looked_up_in_the_module_at_call_time(monkeypatch):
    calls = []
    monkeypatch.setattr(parser_mod, "_color_tuple",
                        lambda *a, **k: calls.append("color") or (1, 2, 3))
    monkeypatch.setattr(parser_mod, "_rgba",
                        lambda *a, **k: calls.append("rgba") or (1, 2, 3, 4))
    build_leaf({"type": "led", "id": "l"}, _new_comp())
    rect = build_leaf({"type": "rect", "id": "r"}, _new_comp())
    assert rect.fill_color == (1, 2, 3, 4)
    assert rect.stroke_color == (1, 2, 3, 4)
    assert calls == ["color", "rgba", "rgba"]


def test_code_fields_never_reach_a_constructor(monkeypatch):
    """The stripping step runs BEFORE construction: what it removes, the constructor
    cannot have seen."""
    seen = {}

    def fake_strip(spec, wid):
        seen["wid"] = wid
        spec.pop("label", None)
    monkeypatch.setattr(parser_mod, "strip_code_fields", fake_strip)
    w = build_leaf({"type": "label", "id": "c1", "label": "gone"}, _new_comp())
    assert seen == {"wid": "c1"}
    assert w.text == ""


def test_lottie_camel_case_names_are_normalized_before_binding_extraction():
    comp = _new_comp()
    spec = {"type": "lottie", "id": "lo", "setSpeed": {"namespace": "anim/speed"},
            "goToAndStop": 3, "segments": [1, 2]}
    build_leaf(spec, comp)
    assert "setSpeed" not in spec and "goToAndStop" not in spec
    assert "segments" not in spec
    assert spec["go_to_and_stop"] == 3 and spec["play_segments"] == [1, 2]
    assert [(b.attr, b.namespace) for b in comp.attr_bindings] == [
        ("speed", "anim/speed")]


def test_lottie_alias_never_overwrites_the_canonical_name():
    spec = {"type": "lottie", "id": "lo", "setSpeed": 2, "speed": 1}
    w = build_leaf(spec, _new_comp())
    assert spec["speed"] == 1 and spec["setSpeed"] == 2
    assert w.speed == 1


def test_lottie_aliases_apply_to_lottie_only():
    spec = {"type": "svg", "id": "s", "setSpeed": 2}
    build_leaf(spec, _new_comp())
    assert spec["setSpeed"] == 2 and "speed" not in spec


def test_a_descriptor_build_hook_wins_over_the_bespoke_construction():
    """The hook runs INSTEAD of the bespoke construction and still gets the shared steps
    on both sides (bindings lifted before it, common wiring after it)."""
    desc = get_descriptor("label")
    assert desc.build is None
    calls = []

    def hook(spec, wid, comp):
        calls.append((dict(spec), wid, comp))
        return LEDWidget(wid)
    comp = _new_comp()
    desc.build = hook
    try:
        w = build_leaf({"type": "LabelWidget", "id": "h1", "namespace": "hook/ns",
                        "opacity": {"namespace": "hook/opacity", "default": 0.5},
                        "gestures": {"tap": {"publish": {"g/ns": "x"}}}}, comp)
    finally:
        desc.build = None
    assert type(w) is LEDWidget
    assert len(calls) == 1
    seen_spec, seen_wid, seen_comp = calls[0]
    assert seen_wid == "h1" and seen_comp is comp
    assert "gestures" not in seen_spec                 # lifted before the hook
    assert not isinstance(seen_spec.get("opacity"), dict)   # binding lifted too
    assert comp.subscriptions[1:] == [("hook/ns", w)]  # common wiring after
    assert [b.namespace for b in comp.attr_bindings] == ["hook/opacity"]
    assert all(b.widget is w for b in comp.attr_bindings)


def test_a_failed_construction_leaves_nothing_wired():
    comp = _new_comp()
    with pytest.raises(ValueError):
        build_leaf({"type": "gauge", "id": "g", "min_val": "not-a-number",
                    "namespace": "g/ns"}, comp)
    assert comp.subscriptions == [("earlier/topic", None)]
    assert comp.attr_bindings == [] and comp.behaviors == []


def test_spec_argument_is_mutated_in_place_not_copied():
    spec = {"type": "mermaid", "id": "m"}
    comp = _new_comp()
    w = build_leaf(spec, comp)
    assert spec["namespace"] == "thread/diagram"       # defaulted INTO the caller's dict
    assert comp.subscriptions[1:] == [("thread/diagram", w)]


# ---------------------------------------------------------------------------
# Per-type conditions the golden specs do not reach on both sides
# ---------------------------------------------------------------------------

def _subscribed(seen):
    return [ns for ns, _target in seen["subscriptions"]]


def test_emit_button_subscribes_each_namespace_bound_inside_its_payload():
    seen = observe({"type": "emit_button", "id": "e", "emits": [
        {"namespace": "out/topic",
         "value": {"a": {"namespace": "live/a", "default": 1},
                   "b": {"namespace": "live/b", "default": 2}}}]})
    assert seen["raised"] is None
    assert _subscribed(seen) == ["live/a", "live/b"]


def test_text_input_keeps_its_namespace_unless_it_clears_on_commit():
    kept = observe({"type": "textinput", "id": "t", "namespace": "in/text"})
    assert _subscribed(kept) == ["in/text"]
    assert kept["spec"] == {"removed": [], "set": {}}
    send_only = observe({"type": "textinput", "id": "t", "namespace": "in/text",
                         "clear_on_commit": True})
    assert _subscribed(send_only) == []
    assert send_only["spec"]["removed"] == ["namespace"]
    unbound = observe({"type": "textinput", "id": "t", "clear_on_commit": True,
                       "commit_namespace": "in/send"})
    assert _subscribed(unbound) == ["in/send"]
    assert unbound["spec"] == {"removed": [], "set": {}}


@pytest.mark.parametrize("prefix, family", [
    ("self/arch/", "self/arch"), ("self/arch", "self/arch"),
    ("/", "self"), ("", "self"),
])
def test_intelligence_card_subscribes_the_prefixed_family(prefix, family):
    seen = observe({"type": "intelligence_card", "id": "i", "self_prefix": prefix})
    assert _subscribed(seen) == [
        f"{family}/context_pct", f"{family}/compactions", f"{family}/effort",
        f"{family}/registered", f"{family}/output_tokens", f"{family}/subagents",
        f"{family}/memory"]


def test_link_health_fill_colour_is_overridden_only_when_given():
    default = build_leaf({"type": "link_health", "id": "a"}, _new_comp())
    assert default.fill_color is not None
    given = build_leaf({"type": "link_health", "id": "b",
                        "fill_color": [1, 2, 3, 4]}, _new_comp())
    assert tuple(given.fill_color) == (1, 2, 3, 4)
    assert tuple(given.fill_color) != tuple(default.fill_color)


@pytest.mark.parametrize("src, prefetched", [
    ("clips/a.mp4", True), ("file://clips/a.mp4", True),
    ("camera://0", False), ("rtsp://host.invalid/x", False), ("", False),
])
def test_media_prefetches_only_bundled_or_file_sources(src, prefetched):
    seen = observe({"type": "media", "id": "m", "src": src, "autoplay": False})
    assert seen["raised"] is None
    assert seen["asset_uris"] == ([src] if prefetched else [])


def test_dashboard_subscribes_itself_then_each_placed_child_namespace():
    comp = _new_comp()
    w = build_leaf({"type": "dashboard", "id": "d", "dashboard_ns": "dash/state",
                    "placements": [{"widget": "powertoggle", "row": 0, "col": 0}]},
                   comp)
    assert w.child_subs, "the placed widget should declare a namespace"
    assert comp.subscriptions[1] == ("dash/state", w)
    assert comp.subscriptions[2:] == list(w.child_subs)
    assert all(child is not w for _ns, child in w.child_subs)


@pytest.mark.parametrize("roots, passed", [
    (["r1", 2], ["r1", "2"]), ([], []), ("r1", None), ({"a": 1}, None), (None, None),
])
def test_store_browser_roots_must_be_a_list(roots, passed):
    seen = observe({"type": "store_browser", "id": "s", "roots": roots})
    kwargs = dict(seen["constructed"][0][2]["__dict__"])
    assert kwargs["roots"] == passed


# ---------------------------------------------------------------------------
# Regeneration (never run by pytest)
# ---------------------------------------------------------------------------

def _regenerate():
    golden = _load_golden()
    for case in golden["cases"].values():
        # spec first, key order untouched: the order of a spec's keys is part of the input
        case["expect"] = observe(case["spec"])
    golden["module_level_class"] = {
        token: uses_module_level_class(token)
        for token in sorted(golden["module_level_class"])}
    golden["registry_keys_with_build_hook"] = sorted(
        k for k in golden["registry_keys"]
        if WIDGET_REGISTRY[k].build is not None)
    with open(GOLDEN_PATH, "w", encoding="utf-8") as f:
        f.write("{\n")
        for key in ("module_level_class", "registry_keys",
                    "registry_keys_with_build_hook"):
            f.write(f" {json.dumps(key)}: {json.dumps(golden[key])},\n")
        f.write(' "cases": {\n')
        names = sorted(golden["cases"])
        for i, name in enumerate(names):
            comma = "," if i + 1 < len(names) else ""
            f.write(f"  {json.dumps(name)}: "
                    f"{json.dumps(golden['cases'][name])}{comma}\n")
        f.write(" }\n}\n")
    print(f"rewrote {len(names)} cases in {GOLDEN_PATH}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--regen"]:
        _regenerate()
    else:
        sys.exit("usage: test_build_leaf_characterization.py --regen")
