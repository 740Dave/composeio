"""
Characterization of the SMIL animation parser (render/svg/smil.py).

These tests pin what a caller of ``parse_animations`` sees for one animation
element: the returned ``Animation`` (values, types, exact floats) and the
ORDERED calls to ``SmilWarnings.warn``.  The order of the checks is
behaviour: an animation with several faults gives the warnings found up to
the first fault that drops it, and no more.

Synthetic data only: every tree is built from ``SvgNode`` by hand.
"""

from __future__ import annotations

import math

import pytest

from composeio.render.svg.model import SvgNode
from composeio.render.svg.smil import (Animation, SmilWarnings,
                                       parse_animations)


class _Recorder(SmilWarnings):
    """A real SmilWarnings that also keeps EVERY call to warn, in order
    (the base class keeps only the first of each feature)."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = []

    def warn(self, feature: str) -> None:
        self.calls.append(feature)
        super().warn(feature)


def _ids():
    return {
        "grad": SvgNode("linearGradient"),
        "rad": SvgNode("radialGradient"),
        "pat": SvgNode("pattern"),
        "box": SvgNode("rect"),
    }


def _parse(tag, attrs, ids=None):
    """Parse ONE animation element under a <rect> parent.  Returns
    (animation or None, ordered warn calls, parent node, ids)."""
    ids = _ids() if ids is None else ids
    el = SvgNode(tag, dict(attrs))
    parent = SvgNode("rect", {}, [el])
    root = SvgNode("svg", {}, [parent])
    w = _Recorder()
    out = parse_animations(root, ids, w)
    assert len(out) <= 1
    return (out[0] if out else None), w.calls, parent, ids


def _opacity(**extra):
    attrs = {"attributeName": "opacity", "values": "0;1", "dur": "1s"}
    attrs.update(extra)
    return attrs


def _fill(**extra):
    attrs = {"attributeName": "fill", "values": "red;blue", "dur": "1s"}
    attrs.update(extra)
    return attrs


def _transform(**extra):
    attrs = {"attributeName": "transform", "values": "0 0;10 10",
             "dur": "1s"}
    attrs.update(extra)
    return attrs


def _same_float(a, b):
    """Exact float identity: same type, same sign of zero, same value."""
    return (type(a) is float and type(b) is float
            and math.copysign(1.0, a) == math.copysign(1.0, b) and a == b)


# ---------------------------------------------------------------------------
# The plain accepted forms: every field and its type
# ---------------------------------------------------------------------------

def test_minimal_opacity_animation_fields_and_types():
    anim, calls, parent, _ = _parse("animate", _opacity())
    assert calls == []
    assert isinstance(anim, Animation)
    assert anim.target is parent
    assert (anim.attr, anim.kind, anim.calc) == ("opacity", "opacity",
                                                 "linear")
    assert anim.values == (0.0, 1.0)
    assert type(anim.values) is tuple
    assert all(type(v) is float for v in anim.values)
    assert anim.key_times == (0.0, 1.0)
    assert type(anim.key_times) is tuple
    assert all(type(k) is float for k in anim.key_times)
    assert _same_float(anim.begin, 0.0)
    assert _same_float(anim.dur, 1.0)
    assert _same_float(anim.repeat, 1.0)
    assert anim.additive == "replace"


def test_minimal_fill_animation_is_discrete_with_string_values():
    anim, calls, _, _ = _parse("animate", _fill())
    assert calls == []
    assert (anim.attr, anim.kind, anim.calc) == ("fill", "fill", "discrete")
    assert anim.values == ("red", "blue")
    assert anim.key_times == (0.0, 0.5)


def test_minimal_transform_animation_defaults_to_translate():
    anim, calls, _, _ = _parse("animateTransform", _transform())
    assert calls == []
    assert (anim.attr, anim.kind, anim.calc) == ("transform", "translate",
                                                 "linear")
    assert anim.values == ((0.0, 0.0), (10.0, 10.0))
    assert all(type(v) is tuple and type(v[0]) is float
               and type(v[1]) is float for v in anim.values)
    assert anim.additive == "replace"


# ---------------------------------------------------------------------------
# Element tag and target
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tag", ["set", "animateMotion", "animateColor",
                                 "mpath"])
def test_unsupported_animation_element_warns_and_is_dropped(tag):
    # every attribute is faulty too: only the element warning is given
    anim, calls, _, _ = _parse(tag, {"href": "#nope", "dur": "0"})
    assert anim is None
    assert calls == [f"element <{tag}>"]


@pytest.mark.parametrize("href", ["#box", "box", "  #box  ", "##box"])
def test_href_forms_that_reach_an_existing_id(href):
    anim, calls, parent, ids = _parse("animate", _opacity(href=href))
    assert calls == []
    assert anim.target is ids["box"]
    assert anim.target is not parent


def test_empty_href_means_the_parent():
    anim, calls, parent, _ = _parse("animate", _opacity(href=""))
    assert calls == []
    assert anim.target is parent


@pytest.mark.parametrize("href", ["#nope", "   ", "#", "#box x", "# box"])
def test_href_to_a_missing_element_is_dropped(href):
    anim, calls, _, _ = _parse("animate", _opacity(href=href))
    assert anim is None
    assert calls == ["href to a missing element"]


def test_href_fault_is_reported_before_the_attribute_name_fault():
    anim, calls, _, _ = _parse(
        "animate", {"href": "#nope", "attributeName": "width"})
    assert anim is None
    assert calls == ["href to a missing element"]


# ---------------------------------------------------------------------------
# What is animated
# ---------------------------------------------------------------------------

def test_attribute_name_is_stripped():
    anim, calls, _, _ = _parse("animate",
                               _opacity(attributeName="  opacity\t"))
    assert calls == []
    assert anim.attr == "opacity"
    anim, calls, _, _ = _parse("animateTransform",
                               _transform(attributeName=" transform "))
    assert calls == []
    assert anim.attr == "transform"


@pytest.mark.parametrize("attrs, warning", [
    ({}, "<animate> of attributeName=''"),
    ({"attributeName": ""}, "<animate> of attributeName=''"),
    ({"attributeName": "   "}, "<animate> of attributeName=''"),
    ({"attributeName": "width"}, "<animate> of attributeName='width'"),
    ({"attributeName": "Opacity"}, "<animate> of attributeName='Opacity'"),
    ({"attributeName": "transform"},
     "<animate> of attributeName='transform'"),
])
def test_animate_of_another_attribute_is_dropped(attrs, warning):
    anim, calls, _, _ = _parse("animate", attrs)
    assert anim is None
    assert calls == [warning]


@pytest.mark.parametrize("attrs, warning", [
    ({}, "<animateTransform> of attributeName=''"),
    ({"attributeName": "opacity"},
     "<animateTransform> of attributeName='opacity'"),
    ({"attributeName": "transform", "type": "rotate"},
     "<animateTransform type='rotate'>"),
    ({"attributeName": "transform", "type": "Scale"},
     "<animateTransform type='Scale'>"),
    ({"attributeName": "transform", "type": "skewX"},
     "<animateTransform type='skewX'>"),
])
def test_animate_transform_outside_the_subset_is_dropped(attrs, warning):
    anim, calls, _, _ = _parse("animateTransform", attrs)
    assert anim is None
    assert calls == [warning]


@pytest.mark.parametrize("type_attr, kind", [
    (None, "translate"), ("", "translate"), ("translate", "translate"),
    ("  scale ", "scale"), ("scale", "scale"),
])
def test_animate_transform_type(type_attr, kind):
    extra = {} if type_attr is None else {"type": type_attr}
    anim, calls, _, _ = _parse("animateTransform", _transform(**extra))
    assert calls == []
    assert anim.kind == kind


def test_blank_type_is_not_the_default():
    anim, calls, _, _ = _parse("animateTransform", _transform(type="   "))
    assert anim is None
    assert calls == ["<animateTransform type=''>"]


# ---------------------------------------------------------------------------
# Ignored attributes: warned in a fixed order, the animation still runs
# ---------------------------------------------------------------------------

_ALL_IGNORED = {"repeatDur": "9s", "restart": "never", "max": "9s",
                "min": "0s", "end": "9s", "keySplines": "0 0 1 1",
                "fill": " freeze ", "accumulate": " sum "}
_ALL_IGNORED_WARNINGS = [
    "timing attribute 'end'", "timing attribute 'min'",
    "timing attribute 'max'", "timing attribute 'restart'",
    "timing attribute 'repeatDur'", "keySplines",
    "fill=freeze (treated as remove)", "accumulate=sum"]


def test_ignored_attributes_warn_in_a_fixed_order_and_keep_the_animation():
    anim, calls, _, _ = _parse("animate", _opacity(**_ALL_IGNORED))
    assert calls == _ALL_IGNORED_WARNINGS
    assert anim is not None and anim.values == (0.0, 1.0)


def test_ignored_attributes_warn_even_when_empty():
    anim, calls, _, _ = _parse(
        "animate", _opacity(end="", keySplines="", fill="", accumulate=""))
    assert calls == ["timing attribute 'end'", "keySplines"]
    assert anim is not None


@pytest.mark.parametrize("extra", [
    {"fill": "remove"}, {"fill": "Freeze"}, {"accumulate": "none"},
    {"accumulate": "SUM"}])
def test_other_fill_and_accumulate_values_do_not_warn(extra):
    anim, calls, _, _ = _parse("animate", _opacity(**extra))
    assert calls == []
    assert anim is not None


def test_ignored_attributes_are_not_warned_when_dropped_earlier():
    attrs = dict(_ALL_IGNORED, attributeName="width")
    anim, calls, _, _ = _parse("animate", attrs)
    assert anim is None
    assert calls == ["<animate> of attributeName='width'"]


@pytest.mark.parametrize("name", ["from", "to", "by"])
def test_from_to_by_without_values_is_dropped_after_the_ignored_warnings(
        name):
    attrs = {"attributeName": "opacity", "dur": "1s", name: "1",
             "end": "2s", "keySplines": "x"}
    anim, calls, _, _ = _parse("animate", attrs)
    assert anim is None
    assert calls == ["timing attribute 'end'", "keySplines",
                     "from/to/by without values"]


def test_from_to_by_beside_values_is_silently_ignored():
    extra = {"from": "0", "to": "1", "by": "1"}
    anim, calls, _, _ = _parse("animate", _opacity(**extra))
    assert calls == []
    assert anim.values == (0.0, 1.0)


def test_from_beside_empty_values_reaches_the_values_check():
    anim, calls, _, _ = _parse(
        "animate", {"attributeName": "opacity", "from": "0", "values": ""})
    assert anim is None
    assert calls == ["animation with fewer than two values"]


# ---------------------------------------------------------------------------
# calcMode
# ---------------------------------------------------------------------------

_FILL_CALC = ("fill animation with a calcMode other than discrete "
              "(dropped; the static fill applies)")


@pytest.mark.parametrize("mode", ["linear", "spline", "paced", "bogus",
                                  "   ", "Discrete"])
def test_fill_with_another_calc_mode_is_dropped(mode):
    anim, calls, _, _ = _parse("animate", _fill(calcMode=mode))
    assert anim is None
    assert calls == [_FILL_CALC]


@pytest.mark.parametrize("mode", ["discrete", " discrete ", ""])
def test_fill_calc_modes_that_are_accepted(mode):
    anim, calls, _, _ = _parse("animate", _fill(calcMode=mode))
    assert calls == []
    assert anim.calc == "discrete"


@pytest.mark.parametrize("tag, base", [("animate", _opacity),
                                       ("animateTransform", _transform)])
@pytest.mark.parametrize("mode, calc, warnings", [
    ("linear", "linear", []),
    (" linear ", "linear", []),
    ("", "linear", []),
    ("discrete", "discrete", []),
    ("\tdiscrete\n", "discrete", []),
    ("spline", "linear", ["calcMode=spline (treated as linear)"]),
    (" paced ", "linear", ["calcMode=paced (treated as linear)"]),
])
def test_calc_mode_of_opacity_and_transforms(tag, base, mode, calc,
                                             warnings):
    anim, calls, _, _ = _parse(tag, base(calcMode=mode))
    assert calls == warnings
    assert anim.calc == calc


@pytest.mark.parametrize("tag, base", [("animate", _opacity),
                                       ("animateTransform", _transform)])
@pytest.mark.parametrize("mode, shown", [("bogus", "'bogus'"),
                                         ("   ", "''"),
                                         ("Linear", "'Linear'")])
def test_unknown_calc_mode_is_dropped(tag, base, mode, shown):
    anim, calls, _, _ = _parse(tag, base(calcMode=mode))
    assert anim is None
    assert calls == [f"calcMode={shown}"]


def test_spline_key_times_are_checked_as_linear():
    # treated as linear, so the last key time must be 1
    anim, calls, _, _ = _parse(
        "animate", _opacity(calcMode="spline", keyTimes="0;0.5"))
    assert anim is None
    assert calls == ["calcMode=spline (treated as linear)",
                     "invalid keyTimes"]


# ---------------------------------------------------------------------------
# values
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("base", [_opacity, _fill])
@pytest.mark.parametrize("values", [None, "", "   ", "1", "1;", ";"])
def test_fewer_than_two_values_is_dropped(base, values):
    attrs = base()
    if values is None:
        del attrs["values"]
    else:
        attrs["values"] = values
    anim, calls, _, _ = _parse("animate", attrs)
    assert anim is None
    assert calls == ["animation with fewer than two values"]


def test_one_trailing_semicolon_is_tolerated_and_items_are_stripped():
    anim, calls, _, _ = _parse("animate", _opacity(values=" 0.25 ; 0.75 ;"))
    assert calls == []
    assert anim.values == (0.25, 0.75)


@pytest.mark.parametrize("values", ["0;1;;", "0;;1", ";0;1", "0;x", "0;1px",
                                    "0;nan", "0;inf", "0;-inf", "0;1e400",
                                    "0;0x10", "0;1 2"])
def test_non_numeric_opacity_value_is_dropped(values):
    anim, calls, _, _ = _parse("animate", _opacity(values=values))
    assert anim is None
    assert calls == ["non-numeric opacity value"]


def test_opacity_values_are_clamped_to_0_1():
    anim, calls, _, _ = _parse(
        "animate", _opacity(values="-3;0;0.5;1;7;1e-3;+.5;1_0"))
    assert calls == []
    assert anim.values == (0.0, 0.0, 0.5, 1.0, 1.0, 0.001, 0.5, 1.0)
    assert all(type(v) is float for v in anim.values)


def test_opacity_just_outside_0_1_is_clamped_to_the_bound():
    anim, calls, _, _ = _parse(
        "animate", _opacity(values="1.5;1.0000000000000002;2;-1e-300"))
    assert calls == []
    assert all(_same_float(v, e)
               for v, e in zip(anim.values, (1.0, 1.0, 1.0, 0.0)))


def test_three_digit_colour_with_a_non_hex_digit_raises():
    # Pinned as found, not as wanted: the static fill parser raises on a
    # three-digit '#' colour that is not hex (the six-digit form is
    # refused cleanly), and the error leaves parse_animations.
    with pytest.raises(ValueError):
        _parse("animate", _fill(values="red;#ggg"))
    anim, calls, _, _ = _parse("animate", _fill(values="red;#gggggg"))
    assert anim is None
    assert calls == [_FILL_VALUE]


def test_opacity_negative_zero_is_kept_as_negative_zero():
    anim, _, _, _ = _parse("animate", _opacity(values="-0.0;1"))
    assert _same_float(anim.values[0], -0.0)


def test_fill_values_colours_urls_and_current_colour():
    anim, calls, _, _ = _parse("animate", _fill(
        values="url(#grad); #fff ;url( '#rad' );currentColor;"
               ' url("#pat") ;CURRENTCOLOR'))
    assert calls == []
    assert anim.values == ("url(#grad)", "#fff", "url(#rad)",
                           "currentColor", "url(#pat)", "CURRENTCOLOR")
    assert all(type(v) is str for v in anim.values)


_FILL_VALUE = ("fill animation value that is neither url(#paint-server) "
               "nor a colour")


@pytest.mark.parametrize("values", [
    "red;url(#nope)",          # missing id
    "red;url(#box)",           # an id that is not a paint server
    "red;not-a-colour",
    "red;;blue",               # an empty item
    "red;url(grad)",           # no '#'
])
def test_fill_value_that_is_neither_paint_server_nor_colour(values):
    anim, calls, _, _ = _parse("animate", _fill(values=values))
    assert anim is None
    assert calls == [_FILL_VALUE]


def test_translate_values_one_component_gets_zero_y():
    anim, calls, _, _ = _parse(
        "animateTransform", _transform(values="5; 1,2 ;-3-4;1e1 .5"))
    assert calls == []
    assert anim.values == ((5.0, 0.0), (1.0, 2.0), (-3.0, -4.0),
                           (10.0, 0.5))


def test_scale_values_one_component_is_uniform():
    anim, calls, _, _ = _parse(
        "animateTransform", _transform(type="scale", values="2;1 3"))
    assert calls == []
    assert anim.values == ((2.0, 2.0), (1.0, 3.0))


@pytest.mark.parametrize("kind", ["translate", "scale"])
@pytest.mark.parametrize("values", ["0 0;1 2 3", "0 0;", "0 0;x", "x;0 0",
                                    "0 0;;1 1"])
def test_transform_value_with_a_wrong_number_of_components(kind, values):
    attrs = _transform(type=kind, values=values)
    anim, calls, _, _ = _parse("animateTransform", attrs)
    assert anim is None
    if values == "0 0;":
        assert calls == ["animation with fewer than two values"]
    else:
        assert calls == [f"{kind} value with a wrong number of components"]


def test_transform_numbers_are_found_inside_other_text():
    # the number scanner takes every number it finds in the item
    anim, calls, _, _ = _parse(
        "animateTransform", _transform(values="x1y2;3px"))
    assert calls == []
    assert anim.values == ((1.0, 2.0), (3.0, 0.0))


def test_first_bad_value_stops_the_scan():
    anim, calls, _, _ = _parse("animate", _fill(values="bogus;url(#nope)"))
    assert anim is None
    assert calls == [_FILL_VALUE]


# ---------------------------------------------------------------------------
# keyTimes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("n", [2, 3, 4, 7, 10])
def test_default_key_times_linear_are_i_over_n_minus_1_exactly(n):
    values = ";".join(["0.5"] * n)
    anim, _, _, _ = _parse("animate", _opacity(values=values))
    assert anim.key_times == tuple(i / (n - 1) for i in range(n))
    assert all(type(k) is float for k in anim.key_times)


@pytest.mark.parametrize("n", [2, 3, 4, 7, 10])
def test_default_key_times_discrete_are_i_over_n_exactly(n):
    values = ";".join(["0.5"] * n)
    anim, _, _, _ = _parse("animate",
                           _opacity(values=values, calcMode="discrete"))
    assert anim.key_times == tuple(i / n for i in range(n))
    anim, _, _, _ = _parse("animate",
                           _fill(values=";".join(["red"] * n)))
    assert anim.key_times == tuple(i / n for i in range(n))


@pytest.mark.parametrize("key_times, expected", [
    ("0;1", (0.0, 1.0)),
    (" 0 ; 1 ;", (0.0, 1.0)),
    ("0.0;1e0", (0.0, 1.0)),
    ("-0.0;1", (-0.0, 1.0)),
])
def test_key_times_accepted_for_linear(key_times, expected):
    anim, calls, _, _ = _parse("animate", _opacity(keyTimes=key_times))
    assert calls == []
    assert anim.key_times == expected
    assert all(_same_float(a, b) for a, b in zip(anim.key_times, expected))


def test_key_times_equal_neighbours_are_accepted():
    anim, calls, _, _ = _parse(
        "animate", _opacity(values="0;1;0;1", keyTimes="0;0.5;0.5;1"))
    assert calls == []
    assert anim.key_times == (0.0, 0.5, 0.5, 1.0)


def test_discrete_key_times_need_not_end_at_1():
    anim, calls, _, _ = _parse(
        "animate", _opacity(calcMode="discrete", keyTimes="0;0.25"))
    assert calls == []
    assert anim.key_times == (0.0, 0.25)
    anim, calls, _, _ = _parse("animate", _fill(keyTimes="0;0"))
    assert calls == []
    assert anim.key_times == (0.0, 0.0)


@pytest.mark.parametrize("key_times", [
    "",                # present but empty
    "   ",
    "0",               # too short
    "0;0.5;1",         # too long
    "0;1;",            # trailing ';' tolerated -> still right, see below
    "0;;1",            # an empty item
    "0;x",
    "0;nan",
    "0;inf",
    "0.1;1",           # does not start at 0
    "1;0",
    "0;1.5",           # above 1
    "0;-0.5",          # below 0
    "0;0.5",           # linear must end at 1
])
def test_invalid_key_times_for_linear(key_times):
    anim, calls, _, _ = _parse("animate", _opacity(keyTimes=key_times))
    if key_times == "0;1;":
        assert calls == [] and anim.key_times == (0.0, 1.0)
        return
    assert anim is None
    assert calls == ["invalid keyTimes"]


@pytest.mark.parametrize("key_times", ["0;0.6;0.5", "0;0.5;0.4", "0;1;0.5",
                                       "0;0.2", "0;0.2;0.4;0.6",
                                       "0.5;0.6;0.7", "0;0.5;1.01"])
def test_invalid_key_times_for_discrete(key_times):
    anim, calls, _, _ = _parse(
        "animate", _fill(values="red;blue;lime", keyTimes=key_times))
    assert anim is None
    assert calls == ["invalid keyTimes"]


# ---------------------------------------------------------------------------
# dur / begin / repeatCount
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dur, expected", [
    ("2", 2.0), ("2s", 2.0), (" 500ms ", 0.5), ("1.5 s", 1.5),
    (".25", 0.25), ("+3s", 3.0), ("1e1ms", 0.01),
])
def test_dur_forms(dur, expected):
    anim, calls, _, _ = _parse("animate", _opacity(dur=dur))
    assert calls == []
    assert _same_float(anim.dur, expected)


def test_dur_too_large_for_a_float_is_infinite_and_accepted():
    anim, calls, _, _ = _parse("animate", _opacity(dur="1e999"))
    assert calls == []
    assert anim.dur == math.inf


_DUR = "dur that is missing, indefinite or not a positive offset"


@pytest.mark.parametrize("dur", [None, "", "  ", "0", "0s", "-1s", "-0.0",
                                 "indefinite", "1min", "00:01", "1 2",
                                 "1S", "nan", "inf"])
def test_dur_missing_or_not_positive_is_dropped(dur):
    attrs = _opacity()
    if dur is None:
        del attrs["dur"]
    else:
        attrs["dur"] = dur
    anim, calls, _, _ = _parse("animate", attrs)
    assert anim is None
    assert calls == [_DUR]


@pytest.mark.parametrize("begin, expected", [
    ("0", 0.0), ("2s", 2.0), ("-2s", -2.0), ("-250ms", -0.25),
    ("+1.5", 1.5), ("-0", -0.0),
])
def test_begin_forms(begin, expected):
    anim, calls, _, _ = _parse("animate", _opacity(begin=begin))
    assert calls == []
    assert _same_float(anim.begin, expected)


_BEGIN = ("begin that is not one offset (list, event, syncbase or "
          "indefinite)")


@pytest.mark.parametrize("begin", ["", "  ", "1s;2s", "a.click", "a.end+1s",
                                   "indefinite", "click"])
def test_begin_that_is_not_one_offset_is_dropped(begin):
    anim, calls, _, _ = _parse("animate", _opacity(begin=begin))
    assert anim is None
    assert calls == [_BEGIN]


@pytest.mark.parametrize("repeat, expected", [
    ("1", 1.0), ("2.5", 2.5), (" 3 ", 3.0), ("1e-2", 0.01),
    ("indefinite", math.inf), ("  indefinite\t", math.inf),
])
def test_repeat_count_forms(repeat, expected):
    anim, calls, _, _ = _parse("animate", _opacity(repeatCount=repeat))
    assert calls == []
    assert _same_float(anim.repeat, expected)


@pytest.mark.parametrize("repeat", ["", "  ", "0", "-1", "-0.0", "nan",
                                    "inf", "1e400", "Indefinite", "2x",
                                    "1;2"])
def test_invalid_repeat_count_is_dropped(repeat):
    anim, calls, _, _ = _parse("animate", _opacity(repeatCount=repeat))
    assert anim is None
    assert calls == ["invalid repeatCount"]


def test_timing_faults_are_reported_dur_then_begin_then_repeat():
    bad = {"dur": "0", "begin": "click", "repeatCount": "0"}
    _, calls, _, _ = _parse("animate", _opacity(**bad))
    assert calls == [_DUR]
    bad["dur"] = "1s"
    _, calls, _, _ = _parse("animate", _opacity(**bad))
    assert calls == [_BEGIN]
    bad["begin"] = "1s"
    _, calls, _, _ = _parse("animate", _opacity(**bad))
    assert calls == ["invalid repeatCount"]


# ---------------------------------------------------------------------------
# additive
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("additive", ["sum", "bogus", "   ", " replace "])
def test_additive_on_animate_warns_unless_it_is_replace(additive):
    anim, calls, _, _ = _parse("animate", _opacity(additive=additive))
    assert anim is not None
    assert anim.additive == "replace"
    expected = [] if additive.strip() == "replace" else [
        "additive on <animate>"]
    assert calls == expected


@pytest.mark.parametrize("additive, stored, warnings", [
    (None, "replace", []),
    ("", "replace", []),
    ("replace", "replace", []),
    (" sum ", "sum", []),
    ("sum", "sum", []),
    ("Sum", "replace", ["additive='Sum'"]),
    ("   ", "replace", ["additive=''"]),
    ("bogus", "replace", ["additive='bogus'"]),
])
def test_additive_on_animate_transform(additive, stored, warnings):
    extra = {} if additive is None else {"additive": additive}
    anim, calls, _, _ = _parse("animateTransform", _transform(**extra))
    assert anim is not None
    assert anim.additive == stored
    assert calls == warnings


def test_additive_is_not_warned_when_the_animation_is_dropped():
    _, calls, _, _ = _parse("animate",
                            _opacity(additive="sum", repeatCount="0"))
    assert calls == ["invalid repeatCount"]


# ---------------------------------------------------------------------------
# Several faults at once: warnings up to the first fault that drops it
# ---------------------------------------------------------------------------

def test_fault_chain_reports_each_stage_in_order():
    attrs = {"href": "#nope", "attributeName": "x", "type": "rotate",
             "from": "0", "calcMode": "bogus", "keyTimes": "0;2",
             "dur": "0", "begin": "click", "repeatCount": "0",
             "additive": "bogus", "end": "1s", "keySplines": "x",
             "fill": "freeze", "accumulate": "sum"}
    ignored = ["timing attribute 'end'", "keySplines",
               "fill=freeze (treated as remove)", "accumulate=sum"]
    paced = ignored + ["calcMode=paced (treated as linear)"]
    steps = [
        ({}, ["href to a missing element"]),
        ({"href": "#box"}, ["<animateTransform> of attributeName='x'"]),
        ({"attributeName": "transform"},
         ["<animateTransform type='rotate'>"]),
        ({"type": "scale"}, ignored + ["from/to/by without values"]),
        ({"values": "1"}, ignored + ["calcMode='bogus'"]),
        ({"calcMode": "paced"},
         paced + ["animation with fewer than two values"]),
        ({"values": "1;2 3 4"},
         paced + ["scale value with a wrong number of components"]),
        ({"values": "1;2 3"}, paced + ["invalid keyTimes"]),
        ({"keyTimes": "0;1"}, paced + [_DUR]),
        ({"dur": "2s"}, paced + [_BEGIN]),
        ({"begin": "-1s"}, paced + ["invalid repeatCount"]),
    ]
    for change, expected in steps:
        attrs.update(change)
        anim, calls, _, _ = _parse("animateTransform", attrs)
        assert anim is None, change
        assert calls == expected, change

    attrs["repeatCount"] = "3"
    anim, calls, _, ids = _parse("animateTransform", attrs)
    assert calls == paced + ["additive='bogus'"]
    assert anim == Animation(
        target=ids["box"], attr="transform", kind="scale", calc="linear",
        values=((1.0, 1.0), (2.0, 3.0)), key_times=(0.0, 1.0),
        begin=-1.0, dur=2.0, repeat=3.0, additive="replace")
    assert anim.target is ids["box"]


def test_every_call_reaches_warn_even_when_the_feature_was_seen():
    # two animations with the same fault: warn is CALLED twice, the
    # document's feature list keeps one
    a = SvgNode("animate", {"attributeName": "width"})
    b = SvgNode("animate", {"attributeName": "width"})
    root = SvgNode("svg", {}, [SvgNode("rect", {}, [a, b])])
    w = _Recorder()
    assert parse_animations(root, {}, w) == []
    assert w.calls == ["<animate> of attributeName='width'"] * 2
    assert w.features == ["<animate> of attributeName='width'"]


def test_parsing_does_not_change_the_element_or_the_ids():
    attrs = dict(_transform(type="scale", additive="sum", begin="1s",
                            repeatCount="indefinite", keyTimes="0;1"),
                 **_ALL_IGNORED)
    before = dict(attrs)
    ids = _ids()
    ids_before = dict(ids)
    el = SvgNode("animateTransform", attrs)
    root = SvgNode("svg", {}, [SvgNode("g", {}, [el])])
    out = parse_animations(root, ids, _Recorder())
    assert len(out) == 1
    assert el.attrs == before and el.attrs is attrs
    assert ids == ids_before
    assert el.children == [] and el.tag == "animateTransform"
