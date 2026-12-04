"""
Characterization tests for ``flowpanel.build_graph`` — the pure
projection of a document (+ optional discovery) into (nodes, wires).

These pin what the Flow compliance suites do not: the order of both
lists, every field of every node and wire, which object each wire's
``detail`` points at, the handling of missing / empty / odd rows and
properties, and how often and when the collaborators are called.

Synthetic data only; no app, window or bus is started.
"""

from __future__ import annotations

import copy
import os
import sys
from types import SimpleNamespace

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PY_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir))
if PY_ROOT not in sys.path:
    sys.path.insert(0, PY_ROOT)

from composeio.composer import flowpanel
from composeio.composer.document import (CompositeDocument, LayerDef,
                                         NamespaceDef)
from composeio.composer.flowpanel import FlowNode, FlowWire, build_graph
from composeio.render.engine import headless as headless_mod


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _doc(layers=(), namespaces=()):
    doc = CompositeDocument(name="t")
    for ns in namespaces:
        doc.namespaces.append(ns)
    for layer in layers:
        doc.layers.append(layer)
    return doc


def _layer(wid, wtype="label", namespace="", **props):
    return LayerDef(widget_id=wid, widget_type=wtype, namespace=namespace,
                    properties=dict(props))


def _entry(name, live=True, value=None, engine="", first_seen=1.0):
    return SimpleNamespace(name=name, live=live, value=value, engine=engine,
                           first_seen=first_seen)


class _Disc:
    """A discovery stand-in: counts snapshot() calls; ``script`` may be a
    list (the same entries every call) or a callable(call_number)."""

    def __init__(self, script=()):
        self.script = script
        self.calls = 0

    def snapshot(self):
        self.calls += 1
        if callable(self.script):
            return self.script(self.calls)
        return list(self.script)


def _core(doc, disc="absent"):
    if disc == "absent":
        return SimpleNamespace(document=doc)
    return SimpleNamespace(document=doc, discovery=disc)


class _StubDoc:
    """A duck-typed document whose binding rows are given verbatim, for
    the row shapes the real document never produces."""

    def __init__(self, rows, layers=(), namespaces=()):
        self._rows = rows
        self.layers = list(layers)
        self.namespaces = list(namespaces)
        self.calls = []

    def bindings(self):
        self.calls.append(("bindings",))
        return self._rows

    def get_layer(self, widget_id):
        self.calls.append(("get_layer", widget_id))
        for layer in self.layers:
            if layer.widget_id == widget_id:
                return layer
        return None

    def get_namespace(self, name):
        self.calls.append(("get_namespace", name))
        for ns in self.namespaces:
            if ns.name == name:
                return ns
        return None


def _wire_tuples(wires):
    return [(w.namespace, w.widget_id, w.attr, w.kind, w.detail, w.live)
            for w in wires]


def _by_id(nodes, node_id):
    found = [n for n in nodes if n.node_id == node_id]
    assert len(found) == 1, (node_id, [n.node_id for n in nodes])
    return found[0]


LOGIC_PROPS = {
    "headless": {"schedule": {"mode": "bus_triggered",
                              "trigger": ["trig/a"]}},
    "outputs": [{"namespace": "out/x", "expr": "ns('in/a') + 1"},
                {"namespace": "out/y", "attr": "level",
                 "expression": "ns('in/b')"}],
}


# ---------------------------------------------------------------------------
# empty documents, discovery absent / None / empty
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("disc", ["absent", None])
def test_empty_document_gives_two_new_empty_lists(disc):
    nodes, wires = build_graph(_core(_doc(), disc))
    assert nodes == [] and wires == []
    assert type(nodes) is list and type(wires) is list


def test_empty_document_never_asks_discovery():
    disc = _Disc([_entry("a/b")])
    assert build_graph(_core(_doc(), disc)) == ([], [])
    assert disc.calls == 0


def test_core_is_read_document_first_then_discovery():
    seen = []

    class Core:
        def __getattr__(self, name):
            seen.append(name)
            if name == "document":
                return _doc()
            raise AttributeError(name)

    assert build_graph(Core()) == ([], [])
    assert seen == ["document", "discovery"]


def test_layers_only_no_bindings():
    doc = _doc([_layer("a", "label"), _layer("b", "image")])
    nodes, wires = build_graph(_core(doc))
    assert wires == []
    assert nodes == [
        FlowNode(node_id="w:a", kind="widget", title="a",
                 subtitle="label widget", ports=[]),
        FlowNode(node_id="w:b", kind="widget", title="b",
                 subtitle="image widget", ports=[]),
    ]


# ---------------------------------------------------------------------------
# wires from a visual widget: every binding kind, order, identity
# ---------------------------------------------------------------------------

def _visual_doc():
    opacity = {"namespace": "sig/opacity", "scale": 2}
    text = {"expr": "ns('sig/a') + ns('sig/b')"}
    layer = _layer(
        "w1", "label", namespace="sig/main",
        publish_namespace="sig/pub",
        opacity=opacity, text=text, visible="sig/vis",
        outputs=[{"namespace": "sig/out", "expr": "ns('sig/c')"}],
        behaviors=[
            {"when": {"namespace": "sig/beh", "is": "on"},
             "do": {"behavior": "rotate", "target": "rotation"}},
            {"when": {"is": "on"}, "do": {"behavior": "pulse"}},
        ])
    return _doc([layer]), layer


def test_visual_widget_wires_fields_and_order():
    doc, layer = _visual_doc()
    nodes, wires = build_graph(_core(doc))
    assert _wire_tuples(wires) == [
        ("sig/pub", "w1", "publish", "publish", None, False),
        ("sig/main", "w1", "value", "subscribe", None, False),
        ("sig/opacity", "w1", "opacity", "attr",
         {"namespace": "sig/opacity", "scale": 2}, False),
        ("sig/a", "w1", "text", "expr",
         {"expr": "ns('sig/a') + ns('sig/b')"}, False),
        ("sig/b", "w1", "text", "expr",
         {"expr": "ns('sig/a') + ns('sig/b')"}, False),
        ("sig/vis", "w1", "visible", "attr", "sig/vis", False),
        ("sig/out", "w1", "publish", "publish", None, False),
        ("sig/c", "w1", "value", "expr", None, False),
        ("sig/beh", "w1", "» rotate", "behavior",
         {"behavior": "rotate", "target": "rotation"}, False),
    ]
    # hubs in first-wired order, then the widget
    assert [n.node_id for n in nodes] == [
        "ns:sig/pub", "ns:sig/main", "ns:sig/opacity", "ns:sig/a",
        "ns:sig/b", "ns:sig/vis", "ns:sig/out", "ns:sig/c", "ns:sig/beh",
        "w:w1"]
    widget = nodes[-1]
    assert widget == FlowNode(
        node_id="w:w1", kind="widget", title="w1", subtitle="label widget",
        ports=["value", "opacity", "text", "visible", "value", "» rotate"])


def test_attr_and_expr_wire_detail_is_the_documents_own_object():
    doc, layer = _visual_doc()
    _nodes, wires = build_graph(_core(doc))
    by_key = {w.key: w for w in wires}
    assert by_key[("sig/opacity", "w1", "opacity", "attr")].detail \
        is layer.properties["opacity"]
    assert by_key[("sig/a", "w1", "text", "expr")].detail \
        is layer.properties["text"]
    assert by_key[("sig/b", "w1", "text", "expr")].detail \
        is layer.properties["text"]


def test_wire_key_is_namespace_widget_attr_kind():
    w = FlowWire(namespace="n", widget_id="w", attr="a", kind="k",
                 detail={"x": 1}, live=True)
    assert w.key == ("n", "w", "a", "k")


def test_document_is_not_mutated():
    doc, _layer_ = _visual_doc()
    doc.layers.append(_layer("pump", "logic", **copy.deepcopy(LOGIC_PROPS)))
    doc.namespaces.append(NamespaceDef(name="sig/main",
                                       state_engine={"type": "enum"}))
    before = copy.deepcopy(doc.__dict__)
    ids_before = [id(l.properties) for l in doc.layers]
    build_graph(_core(doc, _Disc([_entry("sig/main", value=3)])))
    assert doc.__dict__ == before
    assert [id(l.properties) for l in doc.layers] == ids_before


def test_each_call_returns_fresh_objects():
    doc, _layer_ = _visual_doc()
    core = _core(doc)
    n1, w1 = build_graph(core)
    n2, w2 = build_graph(core)
    assert n1 == n2 and w1 == w2
    assert n1 is not n2 and w1 is not w2
    assert all(a is not b for a, b in zip(n1, n2))
    assert all(a is not b for a, b in zip(w1, w2))


# ---------------------------------------------------------------------------
# odd binding rows (a stub document supplies them verbatim)
# ---------------------------------------------------------------------------

def test_rows_without_a_namespace_are_skipped_before_kind_is_read():
    # no "kind"/"widget" keys: skipped rows must not raise
    doc = _StubDoc([{}, {"namespace": ""}, {"namespace": "always"}])
    assert build_graph(_core(doc)) == ([], [])
    assert doc.calls == [("bindings",)]


def test_namespace_is_stringified_not_truth_tested():
    rows = [{"namespace": 0, "kind": "subscribe", "widget": "w"},
            {"namespace": None, "kind": "subscribe", "widget": "w"},
            {"namespace": 5.5, "kind": "subscribe", "widget": "w"}]
    nodes, wires = build_graph(_core(_StubDoc(rows)))
    assert [w.namespace for w in wires] == ["0", "None", "5.5"]
    assert [n.node_id for n in nodes] == ["ns:0", "ns:None", "ns:5.5"]
    assert [n.title for n in nodes] == ["0", "None", "5.5"]


def test_missing_kind_raises_keyerror_kind():
    with pytest.raises(KeyError) as ei:
        build_graph(_core(_StubDoc([{"namespace": "a", "widget": "w"}])))
    assert ei.value.args == ("kind",)


def test_missing_widget_raises_keyerror_widget():
    with pytest.raises(KeyError) as ei:
        build_graph(_core(_StubDoc([{"namespace": "a",
                                     "kind": "subscribe"}])))
    assert ei.value.args == ("widget",)


def test_kind_is_read_before_widget():
    with pytest.raises(KeyError) as ei:
        build_graph(_core(_StubDoc([{"namespace": "a"}])))
    assert ei.value.args == ("kind",)


def test_widget_id_is_stringified_but_layer_lookup_uses_the_raw_value():
    prop = {"namespace": "a"}
    layer = SimpleNamespace(widget_id=7, widget_type="label",
                            properties={"opacity": prop})
    doc = _StubDoc([{"namespace": "a", "kind": "attr", "attr": "opacity",
                     "widget": 7}], layers=[layer])
    nodes, wires = build_graph(_core(doc))
    assert wires[0].widget_id == "7" and type(wires[0].widget_id) is str
    assert wires[0].detail is prop
    assert ("get_layer", 7) in doc.calls
    # the widget node keeps the layer's raw id as its title, and the
    # str wire id does not equal it: no ports
    wnode = nodes[-1]
    assert wnode.node_id == "w:7" and wnode.title == 7
    assert wnode.ports == []


def test_behavior_row_defaults_and_odd_values():
    rows = [
        {"namespace": "a", "kind": "behavior", "widget": "w"},
        {"namespace": "b", "kind": "behavior", "widget": "w",
         "behavior": None, "target": None},
        {"namespace": "c", "kind": "behavior", "widget": "w",
         "behavior": "", "target": ""},
    ]
    _nodes, wires = build_graph(_core(_StubDoc(rows)))
    assert _wire_tuples(wires) == [
        ("a", "w", "» ?", "behavior",
         {"behavior": None, "target": None}, False),
        ("b", "w", "» None", "behavior",
         {"behavior": None, "target": None}, False),
        ("c", "w", "» ", "behavior", {"behavior": "", "target": ""}, False),
    ]


def test_unknown_kind_projects_onto_the_attr_with_defaults():
    layer = SimpleNamespace(widget_id="w", widget_type="label",
                            properties={"?": "q-detail", "None": "n-detail",
                                        "": "empty-detail", "3": "three"})
    rows = [
        {"namespace": "a", "kind": "weird", "widget": "w"},
        {"namespace": "b", "kind": "weird", "widget": "w", "attr": None},
        {"namespace": "c", "kind": "weird", "widget": "w", "attr": ""},
        {"namespace": "d", "kind": "weird", "widget": "w", "attr": 3},
        {"namespace": "e", "kind": "weird", "widget": "ghost",
         "attr": "opacity"},
        {"namespace": "f", "kind": None, "widget": "w", "attr": "zzz"},
    ]
    doc = _StubDoc(rows, layers=[layer])
    nodes, wires = build_graph(_core(doc))
    assert _wire_tuples(wires) == [
        ("a", "w", "?", "weird", "q-detail", False),
        ("b", "w", "None", "weird", "n-detail", False),
        ("c", "w", "", "weird", "empty-detail", False),
        ("d", "w", "3", "weird", "three", False),
        ("e", "ghost", "opacity", "weird", None, False),
        ("f", "w", "zzz", None, None, False),
    ]
    # only attr / expr / subscribe / behavior wires become ports
    assert nodes[-1].ports == []


def test_falsy_layer_gives_no_detail():
    class FalsyLayer:
        widget_id = "w"
        widget_type = "label"
        properties = {"opacity": "would-be-detail"}

        def __bool__(self):
            return False

    doc = _StubDoc([{"namespace": "a", "kind": "attr", "widget": "w",
                     "attr": "opacity"}], layers=[FalsyLayer()])
    _nodes, wires = build_graph(_core(doc))
    assert wires[0].detail is None


def test_subscribe_and_publish_rows_do_not_look_up_the_layer():
    doc = _StubDoc([
        {"namespace": "a", "kind": "subscribe", "widget": "w", "attr": "x"},
        {"namespace": "b", "kind": "publish", "widget": "w", "attr": "x",
         "expr": "1"},
        {"namespace": "c", "kind": "behavior", "widget": "w"},
        {"namespace": "d", "kind": "trigger", "widget": "w"},
    ])
    nodes, wires = build_graph(_core(doc))
    assert _wire_tuples(wires) == [
        ("a", "w", "value", "subscribe", None, False),
        ("b", "w", "publish", "publish", None, False),
        ("c", "w", "» ?", "behavior",
         {"behavior": None, "target": None}, False),
    ]
    assert not any(c[0] == "get_layer" for c in doc.calls)
    # a trigger row on a non-logic widget makes no wire and no hub
    assert [n.node_id for n in nodes] == ["ns:a", "ns:b", "ns:c"]


def test_duplicate_wire_keys_keep_the_first_wire():
    layer = SimpleNamespace(widget_id="w", widget_type="label",
                            properties={"opacity": "first"})
    rows = [
        {"namespace": "a", "kind": "attr", "widget": "w",
         "attr": "opacity"},
        {"namespace": "a", "kind": "behavior", "widget": "w",
         "behavior": "spin", "target": "t1"},
        {"namespace": "a", "kind": "behavior", "widget": "w",
         "behavior": "spin", "target": "t2"},
        {"namespace": "a", "kind": "attr", "widget": "w",
         "attr": "opacity"},
        {"namespace": "a", "kind": "expr", "widget": "w",
         "attr": "opacity"},
    ]
    doc = _StubDoc(rows, layers=[layer])
    _nodes, wires = build_graph(_core(doc))
    assert _wire_tuples(wires) == [
        ("a", "w", "opacity", "attr", "first", False),
        ("a", "w", "» spin", "behavior",
         {"behavior": "spin", "target": "t1"}, False),
        ("a", "w", "opacity", "expr", "first", False),
    ]
    # the duplicate attr row still looked its layer up
    assert doc.calls.count(("get_layer", "w")) == 3


def test_unhashable_kind_raises_typeerror():
    doc = _StubDoc([{"namespace": "a", "kind": ["x"], "widget": "w"}])
    with pytest.raises(TypeError) as ei:
        build_graph(_core(doc))
    assert "unhashable" in str(ei.value)


def test_bindings_is_called_once_and_rows_are_not_changed():
    rows = [{"namespace": "a", "kind": "subscribe", "widget": "w"},
            {"namespace": "always", "kind": "behavior", "widget": "w"}]
    snapshot = copy.deepcopy(rows)
    doc = _StubDoc(rows)
    build_graph(_core(doc))
    assert doc.calls.count(("bindings",)) == 1
    assert rows == snapshot


# ---------------------------------------------------------------------------
# widget node ports
# ---------------------------------------------------------------------------

def test_widget_ports_value_first_then_attrs_then_behaviors():
    rows = [
        {"namespace": "b1", "kind": "behavior", "widget": "w",
         "behavior": "spin"},
        {"namespace": "e1", "kind": "expr", "widget": "w", "attr": "text"},
        {"namespace": "a1", "kind": "attr", "widget": "w", "attr": "color"},
        {"namespace": "a2", "kind": "attr", "widget": "w", "attr": "text"},
        {"namespace": "b2", "kind": "behavior", "widget": "w",
         "behavior": "spin"},
        {"namespace": "s1", "kind": "subscribe", "widget": "w"},
        {"namespace": "p1", "kind": "publish", "widget": "w"},
        {"namespace": "a3", "kind": "attr", "widget": "other",
         "attr": "glow"},
    ]
    layers = [SimpleNamespace(widget_id="w", widget_type="label",
                              properties={}),
              SimpleNamespace(widget_id="other", widget_type="image",
                              properties={}),
              SimpleNamespace(widget_id="idle", widget_type="rect",
                              properties={})]
    nodes, _wires = build_graph(_core(_StubDoc(rows, layers=layers)))
    # attr/expr ports deduplicated; behavior ports are not
    assert _by_id(nodes, "w:w").ports == ["value", "text", "color",
                                          "» spin", "» spin"]
    assert _by_id(nodes, "w:other").ports == ["glow"]
    assert _by_id(nodes, "w:idle").ports == []
    assert _by_id(nodes, "w:other").subtitle == "image widget"


def test_widget_without_subscribe_has_no_value_port():
    rows = [{"namespace": "a1", "kind": "attr", "widget": "w",
             "attr": "color"},
            {"namespace": "s", "kind": "subscribe", "widget": "other"}]
    layers = [SimpleNamespace(widget_id="w", widget_type="label",
                              properties={})]
    nodes, _wires = build_graph(_core(_StubDoc(rows, layers=layers)))
    assert _by_id(nodes, "w:w").ports == ["color"]


def test_widget_node_is_never_live_and_carries_defaults():
    doc = _doc([_layer("w", "label", namespace="a/b")])
    disc = _Disc([_entry("a/b", live=True, value=9, engine="json",
                         first_seen=4.0)])
    nodes, wires = build_graph(_core(doc, disc))
    w = _by_id(nodes, "w:w")
    assert w == FlowNode(node_id="w:w", kind="widget", title="w",
                         subtitle="label widget", ports=["value"])
    assert w.live is False and w.external is False and w.pattern is False
    assert w.value is None and w.engine == "" and w.first_seen == 0.0
    assert w.in_ports == [] and w.out_ports == [] and w.schedule is None
    assert w.port_values == {} and w.rect is None
    assert wires[0].live is True


def test_duplicate_layer_ids_give_duplicate_widget_nodes():
    doc = _doc([_layer("w", "label", namespace="a"),
                _layer("w", "image")])
    nodes, _wires = build_graph(_core(doc))
    assert [(n.node_id, n.subtitle, n.ports) for n in nodes] == [
        ("ns:a", "namespace · undeclared", []),
        ("w:w", "label widget", ["value"]),
        ("w:w", "image widget", ["value"])]


# ---------------------------------------------------------------------------
# namespace hub nodes
# ---------------------------------------------------------------------------

def test_hub_order_is_wired_first_then_declared():
    doc = _doc([_layer("w1", namespace="z/wired"),
                _layer("w2", namespace="a/wired")],
               [NamespaceDef(name="m/declared"),
                NamespaceDef(name="a/wired"),
                NamespaceDef(name="b/declared")])
    nodes, _wires = build_graph(_core(doc))
    assert [n.node_id for n in nodes] == [
        "ns:z/wired", "ns:a/wired", "ns:m/declared", "ns:b/declared",
        "w:w1", "w:w2"]


@pytest.mark.parametrize("decl,expect_sub,expect_engine,expect_ext", [
    (None, "namespace · undeclared", "", True),
    (NamespaceDef(name="a/b", state_engine="binary"),
     "namespace · binary", "binary", False),
    (NamespaceDef(name="a/b", state_engine="binary", external=True),
     "namespace · binary · external", "binary", True),
    (NamespaceDef(name="a/b", state_engine={"type": "enum", "x": 1}),
     "namespace · enum", "enum", False),
    (NamespaceDef(name="a/b", state_engine={"states": []}),
     "namespace · enum", "enum", False),
    (NamespaceDef(name="a/b", state_engine={"type": ""}),
     "namespace", "", False),
    (NamespaceDef(name="a/b", state_engine={"type": None}),
     "namespace", "None", False),
    (NamespaceDef(name="a/b", state_engine={"type": 7}),
     "namespace · 7", "7", False),
    (NamespaceDef(name="a/b", state_engine=""),
     "namespace", "", False),
    (NamespaceDef(name="a/b", state_engine="", external=True),
     "namespace · external", "", True),
])
def test_hub_subtitle_engine_and_external_without_discovery(
        decl, expect_sub, expect_engine, expect_ext):
    doc = _doc([_layer("w", namespace="a/b")],
               [decl] if decl is not None else [])
    for disc in ("absent", None, _Disc([])):
        nodes, _wires = build_graph(_core(doc, disc))
        hub = _by_id(nodes, "ns:a/b")
        assert hub.subtitle == expect_sub
        assert hub.engine == expect_engine and type(hub.engine) is str
        assert hub.external is expect_ext
        assert hub.kind == "namespace" and hub.title == "a/b"
        assert hub.live is False and hub.value is None
        assert hub.first_seen == 0.0 and hub.pattern is False
        assert hub.ports == [] and hub.in_ports == []


def test_hub_external_is_coerced_to_bool():
    doc = _doc([], [NamespaceDef(name="a/b", external=1),
                    NamespaceDef(name="c/d", external=0),
                    NamespaceDef(name="e/f", external="yes")])
    nodes, _wires = build_graph(_core(doc))
    assert [n.external for n in nodes] == [True, False, True]
    assert all(type(n.external) is bool for n in nodes)
    assert [n.subtitle for n in nodes] == [
        "namespace · json · external", "namespace · json",
        "namespace · json · external"]


@pytest.mark.parametrize("bad", [None, 5, ["enum"]])
def test_hub_state_engine_neither_str_nor_mapping_raises(bad):
    doc = _doc([], [NamespaceDef(name="a/b", state_engine=bad)])
    with pytest.raises(AttributeError) as ei:
        build_graph(_core(doc))
    assert "has no attribute 'get'" in str(ei.value)


def test_bad_state_engine_is_not_read_when_discovery_names_an_engine():
    doc = _doc([], [NamespaceDef(name="a/b", state_engine=None)])
    disc = _Disc([_entry("a/b", engine="~json")])
    nodes, _wires = build_graph(_core(doc, disc))
    assert nodes[0].engine == "~json"
    assert nodes[0].subtitle == "namespace · ~json"


def test_discovery_engine_wins_and_empty_engine_falls_back():
    doc = _doc([], [NamespaceDef(name="a/b", state_engine="binary"),
                    NamespaceDef(name="c/d", state_engine="binary"),
                    NamespaceDef(name="e/f", state_engine="binary")])
    disc = _Disc([_entry("a/b", live=True, value={"v": 1}, engine="~json",
                         first_seen=12.5),
                  _entry("c/d", live=False, value="x", engine="",
                         first_seen=0.0)])
    nodes, _wires = build_graph(_core(doc, disc))
    a, c, e = nodes
    assert (a.subtitle, a.engine, a.live, a.value, a.first_seen) == (
        "namespace · ~json", "~json", True, {"v": 1}, 12.5)
    assert (c.subtitle, c.engine, c.live, c.value, c.first_seen) == (
        "namespace · binary", "binary", False, "x", 0.0)
    assert (e.subtitle, e.engine, e.live, e.value, e.first_seen) == (
        "namespace · binary", "binary", False, None, 0.0)


def test_discovery_values_pass_through_unconverted():
    value = {"deep": [1, 2]}
    doc = _doc([_layer("w", namespace="a/b")])
    disc = _Disc([_entry("a/b", live=1, value=value, engine=42,
                         first_seen="early")])
    nodes, wires = build_graph(_core(doc, disc))
    hub = nodes[0]
    assert hub.live == 1 and type(hub.live) is int
    assert hub.value is value
    assert hub.engine == "42" and type(hub.engine) is str
    assert hub.subtitle == "namespace · 42 · undeclared"
    assert hub.first_seen == "early"
    assert wires[0].live == 1 and type(wires[0].live) is int


def test_undeclared_hub_uses_discovery_engine():
    doc = _doc([_layer("w", namespace="a/b")])
    disc = _Disc([_entry("a/b", engine="counter")])
    nodes, _wires = build_graph(_core(doc, disc))
    assert nodes[0].subtitle == "namespace · counter · undeclared"
    assert nodes[0].external is True


@pytest.mark.parametrize("decl,entries,expect_sub,expect_engine", [
    (None, [], "family · glob · undeclared", ""),
    (NamespaceDef(name="fam/*", state_engine="json", external=True),
     [], "family · json · external", "json"),
    (NamespaceDef(name="fam/*", state_engine=""), [],
     "family · glob", ""),
    (None, [("fam/one", "~binary")],
     "family · ~binary · undeclared", "~binary"),
    (None, [("fam/one", "")], "family · glob · undeclared", ""),
])
def test_pattern_hub_subtitle(decl, entries, expect_sub, expect_engine):
    doc = _doc([_layer("w", namespace="fam/*")],
               [decl] if decl is not None else [])
    disc = _Disc([_entry(n, engine=e) for n, e in entries])
    nodes, _wires = build_graph(_core(doc, disc))
    hub = _by_id(nodes, "ns:fam/*")
    assert hub.pattern is True
    assert hub.subtitle == expect_sub
    assert hub.engine == expect_engine


def test_pattern_hub_takes_the_first_matching_entry_in_snapshot_order():
    doc = _doc([_layer("w", namespace="fam/*"),
                _layer("v", namespace="fam/two")])
    disc = _Disc([_entry("other/x", value="no"),
                  _entry("fam/one", live=False, value="first",
                         first_seen=0.0),
                  _entry("fam/two", live=True, value="second",
                         first_seen=2.0),
                  _entry("fam/*", live=True, value="exact",
                         first_seen=3.0)])
    nodes, wires = build_graph(_core(doc, disc))
    fam = _by_id(nodes, "ns:fam/*")
    assert (fam.value, fam.live, fam.first_seen) == ("first", False, 0.0)
    two = _by_id(nodes, "ns:fam/two")
    assert (two.value, two.live, two.first_seen) == ("second", True, 2.0)
    assert [w.live for w in wires] == [False, True]


def test_plain_name_matches_only_its_exact_entry():
    doc = _doc([_layer("w", namespace="fam/one")])
    disc = _Disc([_entry("fam/*", value="glob-entry"),
                  _entry("fam/one/deeper", value="deeper"),
                  _entry("fam/one", value="exact")])
    nodes, _wires = build_graph(_core(doc, disc))
    assert nodes[0].value == "exact"
    disc2 = _Disc([_entry("fam/*", value="glob-entry")])
    nodes, _wires = build_graph(_core(doc, disc2))
    assert (nodes[0].live, nodes[0].value, nodes[0].engine,
            nodes[0].first_seen) == (False, None, "", 0.0)


def test_wire_liveness_copies_its_hub():
    doc = _doc([_layer("w1", namespace="a/live"),
                _layer("w2", namespace="a/dead"),
                _layer("w3", "label", opacity={"namespace": "a/live"})])
    disc = _Disc([_entry("a/live", live=True),
                  _entry("a/dead", live=False, first_seen=0.0)])
    _nodes, wires = build_graph(_core(doc, disc))
    assert [(w.namespace, w.widget_id, w.live) for w in wires] == [
        ("a/live", "w1", True), ("a/dead", "w2", False),
        ("a/live", "w3", True)]


def test_wire_liveness_is_not_taken_from_a_widget_named_like_a_hub():
    # a layer id cannot collide with a hub id: "w:" + id never equals
    # "ns:" + namespace, even when the id itself starts with "ns:"
    doc = _doc([_layer("ns:a/b", namespace="a/b")])
    nodes, wires = build_graph(_core(doc, _Disc([_entry("a/b")])))
    assert [n.node_id for n in nodes] == ["ns:a/b", "w:ns:a/b"]
    assert wires[0].live is True


# ---------------------------------------------------------------------------
# discovery: how often and when snapshot() is called
# ---------------------------------------------------------------------------

def test_snapshot_called_once_per_hub_then_once_per_logic_port_in_order():
    doc = _doc([
        _layer("w1", "label", namespace="hub/one"),
        _layer("pump", "logic", **copy.deepcopy(LOGIC_PROPS)),
        _layer("w2", "label", namespace="hub/two"),
    ], [NamespaceDef(name="hub/declared")])

    names = ["hub/one", "out/x", "in/a", "out/y", "in/b", "trig/a",
             "hub/two", "hub/declared"]

    def script(call_number):
        # a live discovery: every namespace reports the call number
        return [_entry(n, live=True, value=call_number,
                       first_seen=float(call_number)) for n in names]

    disc = _Disc(script)
    nodes, wires = build_graph(_core(doc, disc))
    hubs = [n for n in nodes if n.kind == "namespace"]
    assert [(n.title, n.value) for n in hubs] == [
        ("hub/one", 1), ("out/x", 2), ("in/a", 3), ("out/y", 4),
        ("in/b", 5), ("trig/a", 6), ("hub/two", 7), ("hub/declared", 8)]
    assert [n.first_seen for n in hubs] == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0,
                                            7.0, 8.0]
    pump = _by_id(nodes, "w:pump")
    # inputs first (declaration order), then outputs
    assert pump.in_ports == ["in/a", "in/b", "trig/a"]
    assert pump.out_ports == ["out/x", "out/y"]
    assert pump.port_values == {
        "in/a": (True, 9), "in/b": (True, 10), "trig/a": (True, 11),
        "out/x": (True, 12), "out/y": (True, 13)}
    assert list(pump.port_values) == ["in/a", "in/b", "trig/a",
                                      "out/x", "out/y"]
    assert disc.calls == 13


def test_snapshot_is_asked_again_for_a_port_listed_twice():
    doc = _doc([_layer("pump", "logic", namespace="loop/x",
                       headless={},
                       outputs=[{"namespace": "loop/x"}])])
    disc = _Disc(lambda n: [_entry("loop/x", live=(n != 3), value=n)])
    nodes, _wires = build_graph(_core(doc, disc))
    pump = _by_id(nodes, "w:pump")
    assert pump.in_ports == ["loop/x"] and pump.out_ports == ["loop/x"]
    # call 1 = the hub, call 2 = the input port, call 3 = the output
    # port, whose reading replaces the input port's
    assert pump.port_values == {"loop/x": (False, 3)}
    assert pump.live is False
    assert disc.calls == 3


def test_none_discovery_reads_as_not_live():
    doc = _doc([_layer("pump", "logic", **copy.deepcopy(LOGIC_PROPS))])
    nodes, wires = build_graph(_core(doc, None))
    pump = _by_id(nodes, "w:pump")
    assert pump.port_values == {
        "in/a": (False, None), "in/b": (False, None),
        "trig/a": (False, None), "out/x": (False, None),
        "out/y": (False, None)}
    assert pump.live is False
    assert all(w.live is False for w in wires)


# ---------------------------------------------------------------------------
# logic nodes
# ---------------------------------------------------------------------------

def test_logic_node_wires_collapse_to_namespace_ports():
    doc = _doc([_layer(
        "pump", "logic", namespace="in/sub",
        publish_namespace="out/pub",
        opacity={"namespace": "in/attr"},
        text={"expr": "ns('in/expr')"},
        behaviors=[{"when": {"namespace": "in/beh"},
                    "do": {"behavior": "rotate"}}],
        **copy.deepcopy(LOGIC_PROPS))])
    nodes, wires = build_graph(_core(doc))
    assert _wire_tuples(wires) == [
        ("out/pub", "pump", "out/pub", "publish",
         {"attr": None, "expr": None}, False),
        ("in/sub", "pump", "in/sub", "subscribe",
         {"via": "subscribe"}, False),
        ("in/attr", "pump", "in/attr", "subscribe", {"via": "attr"}, False),
        ("in/expr", "pump", "in/expr", "subscribe", {"via": "expr"}, False),
        ("out/x", "pump", "out/x", "publish",
         {"attr": "value", "expr": "ns('in/a') + 1"}, False),
        ("in/a", "pump", "in/a", "subscribe", {"via": "expr"}, False),
        ("out/y", "pump", "out/y", "publish",
         {"attr": "level", "expr": "ns('in/b')"}, False),
        ("in/b", "pump", "in/b", "subscribe", {"via": "expr"}, False),
        ("in/beh", "pump", "in/beh", "subscribe",
         {"via": "behavior"}, False),
        ("trig/a", "pump", "trig/a", "subscribe", {"via": "trigger"},
         False),
    ]
    pump = _by_id(nodes, "w:pump")
    assert pump.kind == "logic" and pump.title == "pump"
    assert pump.subtitle == "logic · on trig/a"
    assert pump.in_ports == ["in/sub", "in/attr", "in/expr", "in/a",
                             "in/b", "in/beh", "trig/a"]
    assert pump.out_ports == ["out/x", "out/y"]
    assert pump.ports == pump.in_ports and pump.ports is not pump.in_ports
    assert pump.schedule == {"mode": "bus_triggered", "interval_s": 0.1,
                             "triggers": ["trig/a"]}
    assert pump.external is False and pump.pattern is False
    assert pump.value is None and pump.engine == ""
    assert pump.first_seen == 0.0 and pump.rect is None


def test_logic_wire_first_via_wins_and_same_ns_can_be_read_and_written():
    rows = [
        {"namespace": "x", "kind": "trigger", "widget": "pump"},
        {"namespace": "x", "kind": "expr", "widget": "pump", "attr": "a"},
        {"namespace": "x", "kind": "publish", "widget": "pump"},
        {"namespace": "x", "kind": "publish", "widget": "pump",
         "attr": "value", "expr": "1"},
        {"namespace": "y", "kind": None, "widget": "pump"},
        {"namespace": "z", "kind": ["odd"], "widget": "pump"},
    ]
    layer = SimpleNamespace(widget_id="pump", widget_type="logic",
                            properties={"headless": {}},
                            to_spec=lambda: {"headless": {}})
    doc = _StubDoc(rows, layers=[layer])
    _nodes, wires = build_graph(_core(doc))
    assert _wire_tuples(wires) == [
        ("x", "pump", "x", "subscribe", {"via": "trigger"}, False),
        ("x", "pump", "x", "publish", {"attr": None, "expr": None}, False),
        ("y", "pump", "y", "subscribe", {"via": None}, False),
        ("z", "pump", "z", "subscribe", {"via": ["odd"]}, False),
    ]
    assert not any(c[0] == "get_layer" for c in doc.calls)


def test_logic_node_live_follows_output_ports_only():
    doc = _doc([_layer("pump", "logic", **copy.deepcopy(LOGIC_PROPS))])
    in_live = _Disc([_entry("in/a", live=True, value=1),
                     _entry("trig/a", live=True, value=2)])
    nodes, _wires = build_graph(_core(doc, in_live))
    pump = _by_id(nodes, "w:pump")
    assert pump.live is False
    assert pump.port_values["in/a"] == (True, 1)
    out_live = _Disc([_entry("out/y", live=1, value="flow")])
    nodes, _wires = build_graph(_core(doc, out_live))
    pump = _by_id(nodes, "w:pump")
    assert pump.live is True
    assert pump.port_values["out/y"] == (1, "flow")
    # the port's liveness is the discovery's own value, not a bool of it
    assert type(pump.port_values["out/y"][0]) is int
    assert pump.port_values["out/x"] == (False, None)


@pytest.mark.parametrize("headless", [True, "yes", 1, ["x"], None])
def test_headless_marker_that_is_not_a_mapping_stays_a_widget(headless):
    doc = _doc([_layer("w", "label", namespace="a", headless=headless)])
    nodes, wires = build_graph(_core(doc))
    assert _by_id(nodes, "w:w").kind == "widget"
    assert _wire_tuples(wires) == [("a", "w", "value", "subscribe", None,
                                    False)]


def test_empty_headless_mapping_is_a_logic_node():
    doc = _doc([_layer("w", "label", headless={})])
    nodes, wires = build_graph(_core(doc))
    assert wires == []
    assert nodes == [FlowNode(
        node_id="w:w", kind="logic", title="w",
        subtitle="logic · continuous · 10 Hz", ports=[], in_ports=[],
        out_ports=[],
        schedule={"mode": "continuous", "interval_s": 0.1, "triggers": []},
        port_values={}, live=False)]


def test_introspection_is_looked_up_at_call_time_once_per_logic_layer(
        monkeypatch):
    calls = []
    schedule = {"mode": "periodic", "interval_s": 5.0, "triggers": []}
    in_row, out_row = {"namespace": "t/in"}, {"namespace": "t/out"}

    def fake(spec, where="widget"):
        calls.append((spec, where))
        return {"inputs": [in_row], "outputs": [out_row],
                "schedule": schedule}

    doc = _doc([_layer("plain", "label"),
                _layer("pump", "logic", headless={}, opacity=0.5),
                _layer("valve", "logic", headless={"schedule": {}})])
    core = _core(doc)
    build_graph(core)                      # real table first
    monkeypatch.setattr(headless_mod, "introspect_ports", fake)
    nodes, wires = build_graph(core)
    assert [where for _spec, where in calls] == ["pump", "valve"]
    assert calls[0][0] == doc.layers[1].to_spec()
    assert calls[0][0] is not doc.layers[1].properties
    pump = _by_id(nodes, "w:pump")
    assert pump.in_ports == ["t/in"] and pump.out_ports == ["t/out"]
    assert pump.ports == ["t/in"]
    assert pump.schedule is schedule
    assert pump.subtitle == "logic · periodic · every 5s"
    assert pump.port_values == {"t/in": (False, None),
                                "t/out": (False, None)}
    # ports come from the table, wires from the document's rows
    assert wires == []
    assert [n.node_id for n in nodes] == ["w:plain", "w:pump", "w:valve"]


@pytest.mark.parametrize("table,missing,snapshots", [
    ({}, "inputs", 0),
    ({"inputs": [{"namespace": "p/in"}]}, "outputs", 0),
    ({"inputs": [{"namespace": "p/in"}],
      "outputs": [{"namespace": "p/out"}]}, "schedule", 2),
    ({"inputs": [{}], "outputs": [], "schedule": {}}, "namespace", 0),
])
def test_incomplete_introspection_table_raises_keyerror(
        monkeypatch, table, missing, snapshots):
    monkeypatch.setattr(headless_mod, "introspect_ports",
                        lambda spec, where="widget": table)
    disc = _Disc([])
    doc = _doc([_layer("pump", "logic", headless={})])
    with pytest.raises(KeyError) as ei:
        build_graph(_core(doc, disc))
    assert ei.value.args == (missing,)
    assert disc.calls == snapshots


def test_logic_and_widget_nodes_keep_layer_order():
    doc = _doc([_layer("a", "label"),
                _layer("b", "logic", headless={}),
                _layer("c", "image"),
                _layer("d", "logic", headless={"schedule": {
                    "mode": "periodic", "interval_s": 2.5}})])
    nodes, _wires = build_graph(_core(doc))
    assert [(n.node_id, n.kind, n.subtitle) for n in nodes] == [
        ("w:a", "widget", "label widget"),
        ("w:b", "logic", "logic · continuous · 10 Hz"),
        ("w:c", "widget", "image widget"),
        ("w:d", "logic", "logic · periodic · every 2.5s")]


def test_several_writers_and_readers_of_one_namespace():
    doc = _doc([
        _layer("btn", "button", publish_namespace="shared/x"),
        _layer("pump", "logic", headless={},
               outputs=[{"namespace": "shared/x", "expr": "1"}]),
        _layer("lbl", "label", namespace="shared/x"),
        _layer("img", "image", opacity={"namespace": "shared/x"}),
        _layer("calc", "logic", namespace="shared/x", headless={}),
    ], [NamespaceDef(name="shared/x", state_engine="json")])
    disc = _Disc([_entry("shared/x", live=True, value=5, engine="json",
                         first_seen=1.0)])
    nodes, wires = build_graph(_core(doc, disc))
    assert _wire_tuples(wires) == [
        ("shared/x", "btn", "publish", "publish", None, True),
        ("shared/x", "pump", "shared/x", "publish",
         {"attr": "value", "expr": "1"}, True),
        ("shared/x", "lbl", "value", "subscribe", None, True),
        ("shared/x", "img", "opacity", "attr", {"namespace": "shared/x"},
         True),
        ("shared/x", "calc", "shared/x", "subscribe",
         {"via": "subscribe"}, True),
    ]
    assert [n.node_id for n in nodes] == [
        "ns:shared/x", "w:btn", "w:pump", "w:lbl", "w:img", "w:calc"]
    assert nodes[0].subtitle == "namespace · json"
    assert _by_id(nodes, "w:btn").ports == []
    assert _by_id(nodes, "w:pump").live is True
    assert _by_id(nodes, "w:calc").live is False
    assert _by_id(nodes, "w:calc").port_values == {"shared/x": (True, 5)}


def test_pattern_helpers_are_looked_up_on_the_module_at_call_time(
        monkeypatch):
    seen = []

    def fake_is_pattern(name):
        seen.append(("is_pattern", name))
        return name == "odd"

    def fake_matches(pattern, name):
        seen.append(("pattern_matches", pattern, name))
        return name == "second"

    monkeypatch.setattr(flowpanel, "is_pattern", fake_is_pattern)
    monkeypatch.setattr(flowpanel, "pattern_matches", fake_matches)
    doc = _doc([_layer("w", namespace="odd")])
    disc = _Disc([_entry("first", value=1), _entry("second", value=2),
                  _entry("third", value=3)])
    nodes, _wires = build_graph(_core(doc, disc))
    hub = nodes[0]
    assert hub.value == 2 and hub.pattern is True
    assert hub.subtitle == "family · glob · undeclared"
    assert seen == [
        ("is_pattern", "odd"), ("pattern_matches", "odd", "first"),
        ("is_pattern", "odd"), ("pattern_matches", "odd", "second"),
        ("is_pattern", "odd"),            # the subtitle
        ("is_pattern", "odd"),            # the node's pattern flag
    ]


def test_exact_name_match_does_not_ask_the_pattern_helpers(monkeypatch):
    seen = []
    monkeypatch.setattr(flowpanel, "is_pattern",
                        lambda n: seen.append(n) or False)
    doc = _doc([_layer("w", namespace="a/b")])
    build_graph(_core(doc, _Disc([_entry("a/b")])))
    # twice only: the subtitle and the pattern flag
    assert seen == ["a/b", "a/b"]


def test_widget_whose_id_equals_a_namespace_does_not_set_wire_liveness():
    # the widget node's title equals the hub's title; only the hub counts
    doc = _doc([_layer("a/b", namespace="a/b")])
    nodes, wires = build_graph(_core(doc, _Disc([_entry("a/b")])))
    assert [(n.node_id, n.title, n.live) for n in nodes] == [
        ("ns:a/b", "a/b", True), ("w:a/b", "a/b", False)]
    assert wires[0].live is True


def test_a_falsy_discovery_object_is_still_asked():
    class EmptyLookingDisc(_Disc):
        def __len__(self):
            return 0

    disc = EmptyLookingDisc([_entry("a/b", value=3)])
    assert not disc
    doc = _doc([_layer("w", namespace="a/b")])
    nodes, _wires = build_graph(_core(doc, disc))
    assert nodes[0].value == 3 and nodes[0].live is True
    assert disc.calls == 1


def test_hub_declaration_is_looked_up_before_discovery_is_asked():
    doc = _StubDoc([{"namespace": "a", "kind": "subscribe", "widget": "w"},
                    {"namespace": "b", "kind": "subscribe", "widget": "w"}])

    class Disc:
        # logs into the same list as the document, so the two interleave
        def snapshot(self):
            doc.calls.append(("snapshot",))
            return []

    build_graph(_core(doc, Disc()))
    assert doc.calls == [
        ("bindings",),
        ("get_namespace", "a"), ("snapshot",),
        ("get_namespace", "b"), ("snapshot",)]


def test_wire_rows_are_read_namespace_then_kind_then_widget():
    reads = []

    class Row(dict):
        def get(self, key, default=None):
            reads.append(("get", key))
            return dict.get(self, key, default)

        def __getitem__(self, key):
            reads.append(("item", key))
            return dict.__getitem__(self, key)

    rows = [Row(namespace="a", kind="attr", widget="w", attr="opacity"),
            Row(namespace="b", kind="behavior", widget="w"),
            Row(namespace="c", kind="publish", widget="pump")]
    layer = SimpleNamespace(widget_id="pump", widget_type="logic",
                            properties={"headless": {}},
                            to_spec=lambda: {"headless": {}})
    build_graph(_core(_StubDoc(rows, layers=[layer])))
    assert reads == [
        ("get", "namespace"), ("item", "kind"), ("item", "widget"),
        ("get", "attr"), ("item", "widget"),
        ("get", "namespace"), ("item", "kind"), ("item", "widget"),
        ("get", "behavior"), ("get", "behavior"), ("get", "target"),
        ("get", "namespace"), ("item", "kind"), ("item", "widget"),
        ("get", "attr"), ("get", "expr"),
    ]
