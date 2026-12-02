"""
Native SVG animation on the Skia backend ([SPEC:CXC-SVG] section 4).

  C8   path clip, fill rule, group opacity      [CXC-SVG-CLIP-OPACITY]
  C9   pattern paint servers                    [CXC-SVG-PATTERN]
  C10  radialGradient spreadMethod="repeat"     [CXC-SVG-RADIAL-SPREAD]
  C11  the SMIL subset, unsupported SMIL warned [CXC-SVG-SMIL*]
  C12  evaluation is a pure function of T       [CXC-SVG-SMIL-EVAL]
  C13  the clock-driven widget                  [CXC-SVG-WIDGET-CLOCK]

Every document here is synthetic.  The fixture
fixtures/svg_anim_synthetic.svg carries an evenodd path, a pattern, a
repeat-spread radial gradient and SMIL opacity, fill url() switching and
translate / scale; its goldens live in reference_images/ and regenerate via
    CXC_REGEN_GOLDENS=1 python3 -m pytest tests/render/test_svg_animation.py
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import sys

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PY_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir))
if PY_ROOT not in sys.path:
    sys.path.insert(0, PY_ROOT)

from composeio.render.canvas import CurveTo, LineTo, MoveTo
from composeio.render.record import RecordingCanvas
from composeio.render.skia_backend import SkiaCanvas
from composeio.render.svg import SvgDocument, render_svg
from composeio.render.svg import canvas_renderer as cr
from composeio.render.svg.smil import evaluate, value_at
from composeio.render.widget import Rect
from composeio.render.widgets import SvgWidget

from .conftest import (REFERENCE_DIR, images_match, load_reference,
                       surface_to_array)

FIXTURE = os.path.join(HERE, "fixtures", "svg_anim_synthetic.svg")
SVG_NS = 'xmlns="http://www.w3.org/2000/svg"'


@pytest.fixture(autouse=True)
def _fresh_renderer_warnings():
    cr._warned.clear()
    yield
    cr._warned.clear()


def _doc(body: str, view="0 0 100 100") -> SvgDocument:
    return SvgDocument.from_string(
        f'<svg {SVG_NS} viewBox="{view}" width="100" height="100">{body}'
        f'</svg>')


def _render(doc, w=100, h=100, t=None, bg=(0, 0, 0)):
    c = SkiaCanvas()
    c.create_surface(w, h)
    c.set_fill_color(*bg)
    c.fill_rect(0, 0, w, h)
    render_svg(c, doc, Rect(0, 0, w, h), "stretch", time=t)
    c.present()
    return c, surface_to_array(c)


def _px(a, x, y):
    return tuple(int(v) for v in a[y, x, :3])


def _golden(canvas, name):
    actual = surface_to_array(canvas)
    path = REFERENCE_DIR / f"{name}.png"
    if not path.exists() or os.environ.get("CXC_REGEN_GOLDENS"):
        canvas.save_png(str(path))
        pytest.skip(f"golden (re)generated: {path}")
    match, ratio = images_match(actual, load_reference(name), tolerance=2,
                                max_diff_ratio=0.0)
    assert match, f"{name}: {ratio * 100:.3f}% of pixels exceed tolerance"


def _ops(doc, t=None, w=100, h=100):
    rec = RecordingCanvas()
    render_svg(rec, doc, Rect(0, 0, w, h), "stretch", time=t)
    return rec.ops


# ===========================================================================
# C8 — clip path, fill rule, group opacity
# ===========================================================================

def test_c8_group_opacity_no_see_through_in_overlap():
    doc = _doc('<g opacity="0.5">'
               '<rect x="10" y="10" width="50" height="50" fill="#ff0000"/>'
               '<rect x="30" y="30" width="50" height="50" fill="#0000ff"/>'
               '</g>')
    _, a = _render(doc)
    assert _px(a, 45, 45) == _px(a, 70, 70)          # overlap == upper only
    assert ("save_layer", (0.5,)) in _ops(doc)


def test_c8_single_paint_opacity_stays_per_paint_alpha():
    doc = _doc('<rect x="10" y="10" width="50" height="50" fill="#ff0000" '
               'opacity="0.5"/>')
    ops = _ops(doc)
    assert not any(op == "save_layer" for op, _ in ops)
    assert ("set_fill_color", (255, 0, 0, 128)) in ops


def test_c8_evenodd_ring_has_empty_centre():
    d = "M10 10 H90 V90 H10 Z M30 30 H70 V70 H30 Z"
    _, a = _render(_doc(f'<path fill-rule="evenodd" d="{d}" fill="#fff"/>'))
    _, b = _render(_doc(f'<path d="{d}" fill="#fff"/>'))
    assert _px(a, 50, 50) == (0, 0, 0) and _px(a, 20, 20) == (255, 255, 255)
    assert _px(b, 50, 50) == (255, 255, 255)


def test_c8_star_clip_path_leaves_only_star_pixels():
    star = " ".join(
        f"{'M' if i == 0 else 'L'}{50 + (45 if i % 2 == 0 else 18) * math.cos(-math.pi / 2 + math.pi * i / 5):.3f} "
        f"{50 + (45 if i % 2 == 0 else 18) * math.sin(-math.pi / 2 + math.pi * i / 5):.3f}"
        for i in range(10)) + " Z"
    doc = _doc(f'<defs><clipPath id="s"><path d="{star}"/></clipPath></defs>'
               f'<rect width="100" height="100" fill="#fff" '
               f'clip-path="url(#s)"/>')
    _, a = _render(doc)
    assert _px(a, 50, 50) == (255, 255, 255)
    assert _px(a, 50, 8) == (255, 255, 255)          # top point
    assert _px(a, 10, 10) == (0, 0, 0)               # inside bbox, not star
    assert _px(a, 50, 90) == (0, 0, 0)               # between the legs
    assert any(op == "clip_path" for op, _ in _ops(doc))


def test_c8_overlapping_clip_children_union_under_nonzero():
    # two overlapping squares wound in OPPOSITE directions: nonzero must
    # union them (winding normalised), not cancel the overlap
    doc = _doc('<defs><clipPath id="c">'
               '<path d="M10 10 H60 V60 H10 Z"/>'
               '<path d="M40 40 V90 H90 V40 Z"/>'
               '</clipPath></defs>'
               '<rect width="100" height="100" fill="#fff" '
               'clip-path="url(#c)"/>')
    _, a = _render(doc)
    assert _px(a, 50, 50) == (255, 255, 255)          # the overlap
    assert _px(a, 20, 20) == _px(a, 80, 80) == (255, 255, 255)
    assert _px(a, 80, 20) == (0, 0, 0)


def test_c8_missing_clip_draws_unclipped_and_empty_clip_draws_nothing(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        _, a = _render(_doc('<rect width="100" height="100" fill="#fff" '
                            'clip-path="url(#nope)"/>'))
    assert _px(a, 5, 5) == (255, 255, 255)
    assert any("nope" in r.getMessage() for r in caplog.records)
    _, b = _render(_doc('<defs><clipPath id="e"/></defs>'
                        '<rect width="100" height="100" fill="#fff" '
                        'clip-path="url(#e)"/>'))
    assert not b[..., :3].any()


def test_c8_opacity_and_clip_order_is_layer_transform_clip():
    doc = _doc('<defs><clipPath id="c"><circle cx="0" cy="0" r="20"/>'
               '</clipPath></defs>'
               '<g opacity="0.5" transform="translate(50,50)" '
               'clip-path="url(#c)">'
               '<rect x="-30" y="-30" width="40" height="40" fill="#f00"/>'
               '<rect x="-10" y="-10" width="40" height="40" fill="#00f"/>'
               '</g>')
    names = [op for op, _ in _ops(doc)]
    i = names.index("save_layer")
    assert names[i + 1:i + 3] == ["translate", "clip_path"]


# ===========================================================================
# C9 — pattern paint servers
# ===========================================================================

_DOTS = ('<defs><pattern id="p" patternUnits="userSpaceOnUse" width="10" '
         'height="10"{extra}><circle cx="5" cy="5" r="3" fill="#ff0"/>'
         '</pattern></defs><rect width="100" height="100" fill="url(#p)"/>')


def test_c9_circle_pattern_fills_rect_with_100_circles_at_tile_centres():
    doc = _doc(_DOTS.format(extra=""))
    ops = _ops(doc)
    # ONE shader paint: the tile is recorded once, never replayed per cell
    names = [op for op, _ in ops]
    assert names.count("begin_pattern") == 1
    assert names.count("set_pattern_shader") == 1
    assert names.count("fill_circle") == 1
    _, a = _render(doc)
    for i in range(10):
        for j in range(10):
            assert _px(a, i * 10 + 5, j * 10 + 5) == (255, 255, 0)
            assert _px(a, i * 10, j * 10) == (0, 0, 0)


def test_c9_lowering_is_save_begin_end_shader_fill_restore():
    ops = [op for op, _ in _ops(_doc(_DOTS.format(extra="")))]
    i = ops.index("begin_pattern")
    j = ops.index("end_pattern")
    k = ops.index("set_pattern_shader")
    assert ops[i - 1] == "save" and i < j < k
    assert ops[k + 1] == "fill_path" and ops[k + 2] == "restore"
    # no per-cell clip: the only clip_rect is render_svg's viewport clip
    assert "clip_path" not in ops and "clip_rect" not in ops[i:]


def test_c9_pattern_transform_rotated_still_covers_whole_rect():
    doc = _doc('<defs><pattern id="p" patternUnits="userSpaceOnUse" '
               'width="10" height="10" patternTransform="rotate(30)">'
               '<rect width="10" height="10" fill="#fff"/></pattern></defs>'
               '<rect width="100" height="100" fill="url(#p)"/>')
    _, a = _render(doc)
    assert (a[..., :3] == 255).all()                  # no seam, no gap
    shader = next(args for op, args in _ops(doc)
                  if op == "set_pattern_shader")
    co, si = math.cos(math.radians(30)), math.sin(math.radians(30))
    assert shader[3] == pytest.approx([co, si, -si, co, 0.0, 0.0])


def test_c18_opaque_tile_rotate_30_scale_1_37_has_zero_seam_pixels():
    """[CXC-SVG-PATTERN] test, no seam tolerance."""
    doc = _doc('<defs><pattern id="p" patternUnits="userSpaceOnUse" '
               'width="10" height="10" '
               'patternTransform="rotate(30) scale(1.37)">'
               '<rect width="10" height="10" fill="#ffa726"/></pattern></defs>'
               '<rect x="10" y="10" width="80" height="80" fill="url(#p)"/>')
    _, a = _render(doc)
    inner = a[11:89, 11:89, :3].astype(int)
    seams = (np.abs(inner - np.array((0xFF, 0xA7, 0x26))).max(axis=2) != 0)
    assert int(seams.sum()) == 0


def test_c9_zero_width_pattern_paints_nothing_and_warns_once(caplog):
    doc = _doc(_DOTS.format(extra="").replace('width="10"', 'width="0"'))
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        _, a = _render(doc)
        _render(doc)
    assert not a[..., :3].any()
    assert sum("width/height" in r.getMessage() for r in caplog.records) == 1


def test_c9_front_end_imposes_no_cell_cap():
    doc = _doc(_DOTS.format(extra="").replace('width="10" height="10"',
                                              'width="1" height="1"'))
    ops = [op for op, _ in _ops(doc)]
    assert ops.count("set_pattern_shader") == 1
    assert ops.count("fill_circle") == 1


def test_c9_missing_paint_url_uses_fallback_colour():
    _, a = _render(_doc('<rect width="100" height="100" '
                        'fill="url(#missing) #00ff00"/>'))
    assert _px(a, 50, 50) == (0, 255, 0)
    _, b = _render(_doc('<rect width="100" height="100" fill="url(#missing)"/>'))
    assert _px(b, 50, 50) == (0, 0, 0)


def test_c9_skew_pattern_transform_is_identity_with_warning(caplog):
    doc = _doc(_DOTS.format(extra=' patternTransform="skewX(20)"'))
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        ops = _ops(doc)
    shader = next(args for op, args in ops if op == "set_pattern_shader")
    assert list(shader[3]) == [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    assert any("skewX" in r.getMessage() for r in caplog.records)


# ===========================================================================
# C10 — radial spreadMethod repeat
# ===========================================================================

def _rings(spread):
    return _doc('<defs><radialGradient id="g" gradientUnits="userSpaceOnUse" '
                f'cx="50" cy="50" r="10" spreadMethod="{spread}">'
                '<stop offset="0" stop-color="#000"/>'
                '<stop offset="1" stop-color="#fff"/></radialGradient></defs>'
                '<rect width="100" height="100" fill="url(#g)"/>')


def test_c10_repeat_rings_every_r_out_to_the_corner():
    _, a = _render(_rings("repeat"))
    # the same phase repeats every 10 units along a ray, out to the corner
    for d in (2.5, 12.5, 22.5, 32.5, 42.5):
        assert abs(_px(a, int(50 + d), 50)[0] - _px(a, 52, 50)[0]) <= 3, d
    near_corner = _px(a, 97, 97)[0]                  # ~66 units: not flat
    assert near_corner not in (0, 255)
    ops = _ops(_rings("repeat"))
    grad = next(args for op, args in ops if op == "set_radial_gradient")
    assert grad[2] == 80.0                           # k = ceil(70.7/10) = 8
    assert len(grad[3]) == 16


def test_c10_pad_is_one_gradient_and_flat_outside():
    _, a = _render(_rings("pad"))
    assert _px(a, 75, 50) == (255, 255, 255) == _px(a, 95, 95)


def test_c10_reflect_warns_and_pads(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        _, a = _render(_rings("reflect"))
    _, b = _render(_rings("pad"))
    assert np.array_equal(a, b)
    assert any("reflect" in r.getMessage() for r in caplog.records)


# ===========================================================================
# C11 — the SMIL subset
# ===========================================================================

def _anim(el: str, target='<rect width="10" height="10" fill="url(#a)">'):
    return _doc('<defs><linearGradient id="a"><stop stop-color="#f00"/>'
                '</linearGradient><linearGradient id="b">'
                '<stop stop-color="#00f"/></linearGradient></defs>'
                f'{target}{el}</rect>')


def test_c11_opacity_values_1_0_1():
    d = _anim('<animate attributeName="opacity" values="1;0;1" dur="2s" '
              'repeatCount="indefinite"/>')
    a = d.animations[0]
    assert value_at(a, 0.0) == 1.0
    assert value_at(a, 1.0) == 0.0
    assert value_at(a, 0.5) == 0.5
    assert value_at(a, 2.0) == 1.0
    assert value_at(a, 5.5) == 0.5                   # repeats


def test_c11_fill_discrete_holds_each_url():
    d = _anim('<animate attributeName="fill" values="url(#a);url(#b)" '
              'dur="2s" repeatCount="indefinite"/>')
    a = d.animations[0]
    assert value_at(a, 0.0) == value_at(a, 0.99) == "url(#a)"
    assert value_at(a, 1.0) == value_at(a, 1.99) == "url(#b)"


def test_c16_fill_discrete_colour_values_hold_each_colour():
    d = _anim('<animate attributeName="fill" values="red;blue" dur="2s" '
              'repeatCount="indefinite"/>', target='<rect width="100" '
              'height="100" fill="#0f0">')
    assert len(d.animations) == 1 and d.smil_warnings == []
    a = d.animations[0]
    assert value_at(a, 0.0) == value_at(a, 0.99) == "red"
    assert value_at(a, 1.0) == value_at(a, 1.99) == "blue"
    _, p0 = _render(d, t=0.5)
    _, p1 = _render(d, t=1.5)
    assert _px(p0, 50, 50) == (255, 0, 0)
    assert _px(p1, 50, 50) == (0, 0, 255)


def test_c16_fill_mixed_colour_and_url_values():
    d = _anim('<animate attributeName="fill" '
              'values="#00ff00;url(#b);rgb(255,0,0)" dur="3s"/>',
              target='<rect width="100" height="100" fill="#000">')
    assert len(d.animations) == 1
    _, a = _render(d, t=0.5)
    _, b = _render(d, t=1.5)
    _, c = _render(d, t=2.5)
    assert _px(a, 50, 50) == (0, 255, 0)
    assert _px(b, 50, 50) == (0, 0, 255)
    assert _px(c, 50, 50) == (255, 0, 0)


@pytest.mark.parametrize("mode", ["linear", "spline", "paced"])
def test_c16_non_discrete_fill_is_dropped_with_one_warning(mode, caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        d = _anim('<animate attributeName="fill" values="red;blue" '
                  f'dur="2s" calcMode="{mode}"/>'
                  '<animate attributeName="fill" values="red;blue" '
                  f'dur="3s" calcMode="{mode}"/>',
                  target='<rect width="100" height="100" fill="#0f0">')
    assert d.animations == []
    assert len(d.smil_warnings) == 1
    assert sum("SMIL" in r.getMessage() for r in caplog.records) == 1
    _, a = _render(d, t=1.5)
    assert _px(a, 50, 50) == (0, 255, 0)             # the static fill


@pytest.mark.parametrize("values", ["red;notacolour", "red;url(#nope)",
                                    "url(#a);bogus(1)"])
def test_c16_invalid_fill_value_drops_the_animation(values):
    d = _anim(f'<animate attributeName="fill" values="{values}" dur="2s"/>')
    assert d.animations == []
    assert len(d.smil_warnings) == 1


@pytest.mark.parametrize("mode", ["spline", "paced"])
def test_c16_spline_and_paced_opacity_act_as_linear(mode):
    d = _anim('<animate attributeName="opacity" values="0;1" dur="1s" '
              f'calcMode="{mode}"/>')
    assert [a.calc for a in d.animations] == ["linear"]
    assert value_at(d.animations[0], 0.25) == 0.25


def test_c16_discrete_opacity_is_accepted():
    d = _anim('<animate attributeName="opacity" values="1;0" '
              'calcMode="discrete" dur="2s"/>')
    a = d.animations[0]
    assert value_at(a, 0.5) == 1.0 and value_at(a, 1.5) == 0.0


# ===========================================================================
# C15 — ignored timing attributes ([CXC-SVG-SMIL-IGNORED-TIMING])
# ===========================================================================

def test_c15_end_is_ignored_with_exactly_one_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        d = _anim('<animate attributeName="opacity" values="1;0" dur="2s" '
                  'repeatCount="indefinite" end="5s"/>'
                  '<animate attributeName="opacity" values="1;0" dur="2s" '
                  'end="1s"/>')
        for i in range(30):
            _render(d, t=i * 0.25)
    a = d.animations[0]
    # linear 1 -> 0 over 2 s (the spec's example says 0.0 at t = 1; under
    # linear interpolation that instant is 0.5: recorded as a spec-text item)
    assert value_at(a, 0.0) == 1.0 and value_at(a, 1.0) == 0.5
    assert value_at(a, 5.5) == 0.25 and value_at(a, 7.0) == 0.5
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("'end'" in m for m in msgs) == 1
    assert len(d.animations) == 2


def test_c15_each_ignored_attribute_warns_once_per_name(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        d = _anim('<animate attributeName="opacity" values="1;0" dur="2s" '
                  'end="5s" restart="never" min="1s" max="9s" '
                  'repeatDur="3s"/>'
                  '<animate attributeName="opacity" values="1;0" dur="2s" '
                  'restart="never" min="1s"/>')
    assert len(d.animations) == 2
    msgs = [r.getMessage() for r in caplog.records]
    for name in ("end", "restart", "min", "max", "repeatDur"):
        assert sum(f"'{name}'" in m for m in msgs) == 1, name
    # repeatDur ignored: repeatCount absent means 1 -> static after 2 s
    assert value_at(d.animations[0], 2.5) is None


def test_c15_event_begin_is_still_dropped():
    d = _anim('<animate attributeName="opacity" values="1;0" dur="2s" '
              'begin="click" end="5s"/>')
    assert d.animations == []


def test_c11_translate_and_additive_scale():
    d = _doc('<rect width="10" height="10">'
             '<animateTransform attributeName="transform" type="translate" '
             'values="0 0;10 0" dur="1s"/></rect>')
    assert value_at(d.animations[0], 0.5) == (5.0, 0.0)
    d2 = _doc('<rect width="10" height="10" transform="translate(10,0)">'
              '<animateTransform attributeName="transform" type="scale" '
              'values="1;2" dur="1s" additive="sum"/></rect>')
    ops = [(op, a) for op, a in _ops(d2, t=0.5) if op in ("translate",
                                                          "scale")]
    assert ("translate", (10.0, 0.0)) in ops          # own transform kept
    assert ("scale", (1.5, 1.5)) in ops


def test_c11_replace_transform_replaces_own_transform():
    d = _doc('<rect width="10" height="10" transform="translate(40,0)">'
             '<animateTransform attributeName="transform" type="translate" '
             'values="0 0;10 0" dur="1s"/></rect>')
    ops = [(op, a) for op, a in _ops(d, t=0.5) if op == "translate"
           and a != (0.0, 0.0)]
    assert ("translate", (40.0, 0.0)) not in ops
    assert ("translate", (5.0, 0.0)) in ops
    # after a finite animation ends, the static transform returns
    assert ("translate", (40.0, 0.0)) in _ops(d, t=3.0)


def test_c11_timing_begin_repeat_and_key_times():
    d = _anim('<animate attributeName="opacity" values="0;1" dur="1s" '
              'begin="-0.25s" repeatCount="2"/>')
    a = d.animations[0]
    assert value_at(a, 0.0) == 0.25                   # started part-way
    assert value_at(a, 1.74) is not None
    assert value_at(a, 1.75) is None                  # ended -> static
    d2 = _anim('<animate attributeName="opacity" values="1;0;0" '
               'keyTimes="0;0.5;1" dur="10" begin="500ms"/>')
    b = d2.animations[0]
    assert value_at(b, 0.4) is None and value_at(b, 3.0) == 0.5


@pytest.mark.parametrize("el", [
    '<animate attributeName="opacity" values="1" dur="1s"/>',
    '<animate attributeName="opacity" values="1;0" dur="indefinite"/>',
    '<animate attributeName="opacity" values="1;0" dur="0s"/>',
    '<animate attributeName="opacity" values="1;0" dur="1s" begin="a.end"/>',
    '<animate attributeName="opacity" values="1;0" dur="1s" begin="0s;1s"/>',
    '<animate attributeName="opacity" values="1;0" dur="1s" '
    'repeatCount="-1"/>',
    '<animate attributeName="opacity" values="1;0" dur="1s" '
    'keyTimes="0;0.9"/>',
    '<animate attributeName="opacity" values="1;0;1" dur="1s" '
    'keyTimes="0;0.6;0.5"/>',
    '<animate attributeName="stroke-width" values="1;2" dur="1s"/>',
    '<animateTransform attributeName="transform" type="rotate" '
    'values="0;90" dur="1s"/>',
    '<animateTransform attributeName="transform" type="translate" '
    'values="1 2 3;0" dur="1s"/>',
    '<set attributeName="opacity" to="0" dur="1s"/>',
])
def test_c11_out_of_subset_is_dropped_never_raises(el):
    d = _anim(el)
    assert d.animations == []
    assert d.smil_warnings
    _render(d, t=0.5)                                 # still renders


def test_c11_supported_and_unsupported_mixed_warns_once(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        d = _doc('<rect width="10" height="10">'
                 '<animate attributeName="opacity" values="1;0" dur="1s"/>'
                 '<animateMotion path="M0 0 L10 0" dur="1s"/>'
                 '<animateMotion path="M0 0 L10 0" dur="2s"/></rect>')
    assert len(d.animations) == 1
    assert d.smil_warnings == ["element <animateMotion>"]
    assert sum("animateMotion" in r.getMessage()
               for r in caplog.records) == 1


def test_c11_spline_is_linear_freeze_is_remove_last_wins():
    d = _anim('<animate attributeName="opacity" values="0;1" dur="1s" '
              'calcMode="spline" keySplines="0 0 1 1" fill="freeze"/>'
              '<animate attributeName="opacity" values="0.2;0.2" dur="1s"/>')
    assert [a.calc for a in d.animations] == ["linear", "linear"]
    assert value_at(d.animations[0], 2.0) is None     # freeze -> remove
    node_key = d.animations[0].key
    assert evaluate(d.animations, 0.5)[node_key] == 0.2   # last one wins


# ===========================================================================
# C12 — determinism
# ===========================================================================

def test_c12_direct_evaluation_equals_sequential():
    doc = SvgDocument.from_bytes(open(FIXTURE, "rb").read())
    direct = evaluate(doc.animations, 7.3)
    for i in range(74):
        seq = evaluate(doc.animations, i / 10.0)
    assert seq == direct
    _, a1 = _render(doc, 200, 120, t=7.3)
    for t in (0.0, 3.1, 9.9, 7.3):
        _, a2 = _render(doc, 200, 120, t=t)
    assert np.array_equal(a1, a2)


# ===========================================================================
# The synthetic fixture: goldens at chosen t, and opacity-0 skipping
# ===========================================================================

@pytest.mark.parametrize("t", [0.0, 0.5, 1.0, 1.75, 2.6])
def test_fixture_golden(t):
    doc = SvgDocument.from_bytes(open(FIXTURE, "rb").read())
    assert len(doc.animations) == 4 and doc.smil_warnings == []
    c = SkiaCanvas()
    c.create_surface(400, 240)
    render_svg(c, doc, Rect(0, 0, 400, 240), "contain", time=t)
    c.present()
    _golden(c, f"svg_anim_synthetic_t{str(t).replace('.', '_')}")


def test_fixture_frames_differ_where_the_animation_says():
    doc = SvgDocument.from_bytes(open(FIXTURE, "rb").read())

    def h(t):
        return hashlib.sha256(_render(doc, 200, 120, t=t)[1].tobytes()
                              ).hexdigest()
    assert h(0.0) != h(1.0) != h(2.6)
    assert h(1.0) == h(13.0)                          # all periods divide 12


def test_opacity_zero_layers_issue_no_draw_calls():
    layers = "".join(
        f'<use href="#s" fill="#{i:02x}{i:02x}ff" opacity="0"/>'
        for i in range(28))
    base = ('<defs><path id="s" d="M10 10 H90 V90 H10 Z"/></defs>'
            '<use href="#s" fill="#fff"/>')
    with_hidden = _ops(_doc(base + layers))
    without = _ops(_doc(base))
    assert with_hidden == without
    animated = _doc(base + '<use href="#s" fill="#f00" opacity="0">'
                    '<animate attributeName="opacity" values="0;0;1" '
                    'keyTimes="0;0.5;1" dur="2s"/></use>')
    assert _ops(animated, t=0.5) == without           # at 0: skipped
    assert len(_ops(animated, t=1.5)) > len(without)  # visible: drawn


# ===========================================================================
# C13 — the clock-driven widget
# ===========================================================================

class _Ctx:
    """Minimal engine context: assets, clock registry, redraw requests."""

    def __init__(self, files):
        self.files = files
        self.clocked = []
        self.redraws = 0

        class _Assets:
            def get_bytes(_s, uri):
                return self.files.get(uri)
        self.assets = _Assets()

    def register_clocked(self, w):
        if w not in self.clocked:
            self.clocked.append(w)

    def unregister_clocked(self, w):
        self.clocked = [x for x in self.clocked if x is not w]

    def request_redraw(self, rect=None):
        self.redraws += 1


_FADE = (f'<svg {SVG_NS} viewBox="0 0 10 10"><rect width="10" height="10" '
         'fill="#fff"><animate attributeName="opacity" values="1;0;1" '
         'dur="4s" repeatCount="indefinite"/></rect></svg>').encode()
_SWAP = (f'<svg {SVG_NS} viewBox="0 0 10 10"><defs>'
         '<linearGradient id="a"><stop stop-color="#f00"/></linearGradient>'
         '<linearGradient id="b"><stop stop-color="#00f"/></linearGradient>'
         '</defs><rect width="10" height="10" fill="url(#a)">'
         '<animate attributeName="fill" values="url(#a);url(#b)" dur="2s" '
         'repeatCount="indefinite"/></rect></svg>').encode()
_STATIC = (f'<svg {SVG_NS} viewBox="0 0 10 10"><rect width="10" height="10" '
           'fill="#0f0"/></svg>').encode()


def _mounted(src, files, **kw):
    ctx = _Ctx(files)
    w = SvgWidget("w", src=src, width=10, height=10, **kw)
    w.on_mount(ctx)
    return w, ctx


def _draw(w):
    c = RecordingCanvas()
    w.draw(c, Rect(0, 0, 10, 10))
    return c


def _ticks(w, times):
    out = []
    for t in times:
        changed = w.on_clock_tick(t)
        out.append(changed)
        if changed:
            _draw(w)
    return out


def test_c13_static_document_never_registers():
    w, ctx = _mounted("s.svg", {"s.svg": _STATIC})
    assert ctx.clocked == []
    _draw(w)


def test_c13_animated_registers_and_src_swap_reevaluates():
    files = {"a.svg": _FADE, "s.svg": _STATIC}
    w, ctx = _mounted("a.svg", files)
    assert ctx.clocked == [w]
    w.src = "s.svg"
    assert ctx.clocked == []
    w.src = "a.svg"
    assert ctx.clocked == [w]
    w.on_unmount()
    assert ctx.clocked == []


def test_c13_discrete_swap_redraws_only_at_swap_ticks():
    w, _ = _mounted("x.svg", {"x.svg": _SWAP})
    times = [i * 0.1 for i in range(41)]              # two 2 s cycles
    changed = _ticks(w, times)
    redraw_at = [round(t, 1) for t, c in zip(times, changed) if c]
    assert redraw_at == [0.0, 1.0, 2.0, 3.0, 4.0]     # first frame + swaps


def test_c13_playing_false_freezes_and_resume_does_not_jump():
    w, _ = _mounted("a.svg", {"a.svg": _FADE})
    _ticks(w, [0.0, 0.5, 1.0])
    T_frozen = w.document_time(1.0)
    w.playing = False
    assert _ticks(w, [1.5, 2.0, 5.0]) == [False, False, False]
    assert w.document_time(5.0) == T_frozen
    w.playing = True
    assert w.document_time(5.0) == T_frozen           # no jump at resume
    w.on_clock_tick(5.5)
    assert w.document_time(5.5) == pytest.approx(T_frozen + 0.5)


def test_c13_speed_rebases_and_rejects_bad_values(caplog):
    w, _ = _mounted("a.svg", {"a.svg": _FADE})
    _ticks(w, [10.0, 11.0])
    w.speed = 2.0
    w.on_clock_tick(12.0)
    assert w.document_time(12.0) == pytest.approx(3.0)
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        w.speed = -1
        w.speed = "fast"
    assert w.speed == 2.0
    assert sum("speed" in r.getMessage() for r in caplog.records) == 1
    w.speed = 0
    assert _ticks(w, [13.0, 14.0])[1] is False        # 0 == paused


def test_c13_reduced_motion_swaps_to_calm_variant_or_freezes():
    files = {"a.svg": _FADE, "calm.svg": _SWAP}
    w, ctx = _mounted("a.svg", files, reduced_motion_src="calm.svg")
    _ticks(w, [0.0, 3.0])
    w.reduced_motion = True
    assert w._doc is not None and w._doc.animations[0].attr == "fill"
    assert w.document_time() == 0.0                   # src change: T reset
    w2, ctx2 = _mounted("a.svg", files)
    w2.reduced_motion = True                          # no calm variant
    assert ctx2.clocked == []                         # frozen at T = 0
    ops = _draw(w2).ops
    assert ("set_fill_color", (255, 255, 255, 255)) in ops   # opacity 1


# ===========================================================================
# C19 — document failure is never silent ([CXC-SVG-DOC-FAILURE])
# ===========================================================================

class _BusCtx(_Ctx):
    """_Ctx plus a bus: records state publishes and event publishes."""

    def __init__(self, files):
        super().__init__(files)
        self.states = []
        self.events = []

    def publish(self, namespace, value, source="widget"):
        self.states.append((namespace, value))

    def publish_event(self, namespace, event_type, data=None, source=""):
        self.events.append((namespace, event_type, data))


def _bus_mounted(src, files, **kw):
    ctx = _BusCtx(files)
    w = SvgWidget("logo", src=src, width=10, height=10, **kw)
    w.on_mount(ctx)
    return w, ctx


def _skia_draw(w):
    c = SkiaCanvas()
    c.create_surface(10, 10)
    w.draw(c, Rect(0, 0, 10, 10))
    c.present()
    return surface_to_array(c)


def _err_events(ctx):
    return [d for ns, _t, d in ctx.events if ns == "_error/logo/event"]


def _register(ctx):
    vals = [v for ns, v in ctx.states if ns == "_error/logo/register"]
    return vals[-1] if vals else None


def test_c19_missing_document_draws_nothing_warns_once_publishes_once(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        w, ctx = _bus_mounted("doc://logos/missing.svg", {})
        for _ in range(60):
            assert not _skia_draw(w).any()            # no pixels at all
            w.on_clock_tick(0.1)
    msgs = [r.getMessage() for r in caplog.records
            if "missing.svg" in r.getMessage()]
    assert len(msgs) == 1
    ev = _err_events(ctx)
    # NEGATIVE CONTROL: the channel is OBSERVED carrying an event here
    assert len(ev) == 1
    assert ev[0]["code"] == 0x60 and ev[0]["severity"] == "warning"
    assert ev[0]["source"] == "doc://logos/missing.svg"
    assert ev[0]["occurrence_count"] == 1 and "ts" in ev[0]
    assert _register(ctx) == 1 << 5                   # resource class bit
    assert ctx.clocked == []


def test_c19_malformed_document_is_config_invalid(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        w, ctx = _bus_mounted("bad.svg", {"bad.svg": b"<svg><rect</svg"})
        for _ in range(10):
            assert _draw(w).ops == []
    assert sum("bad.svg" in r.getMessage() for r in caplog.records) == 1
    ev = _err_events(ctx)
    assert len(ev) == 1
    assert ev[0]["code"] == 0x20 and ev[0]["severity"] == "critical"
    assert _register(ctx) == 1 << 1                   # config class bit
    assert ctx.clocked == []


def test_c19_switch_to_a_valid_document_draws_and_clears_the_bit():
    files = {"ok.svg": _STATIC}
    w, ctx = _bus_mounted("gone.svg", files)
    _draw(w)
    assert _register(ctx) == 1 << 5
    w.src = "ok.svg"
    assert _skia_draw(w)[5, 5, 1] == 255              # green drawn
    assert _register(ctx) == 0
    assert len(_err_events(ctx)) == 1                 # no new event


def test_c19_absent_src_is_not_a_failure(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        w, ctx = _bus_mounted("", {})
        for _ in range(5):
            assert _draw(w).ops == []
    assert ctx.events == [] and _register(ctx) in (None, 0)
    assert not caplog.records


def test_c19_same_uri_new_error_warns_and_publishes_again(caplog):
    files = {"x.svg": b"not svg", "y.svg": _STATIC}
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        w, ctx = _bus_mounted("x.svg", files)
        _draw(w)
        del files["x.svg"]                            # now unfetchable
        w.src = "y.svg"
        w.src = "x.svg"
        _draw(w)
    codes = [e["code"] for e in _err_events(ctx)]
    assert codes == [0x20, 0x60]
    assert sum("x.svg" in r.getMessage() for r in caplog.records) == 2


# ===========================================================================
# C17 — radial gradientTransform and the single-stop gradient
# ===========================================================================

def _radial(gt, cx=50, cy=50, r=10):
    return _doc('<defs><radialGradient id="g" gradientUnits="userSpaceOnUse" '
                f'cx="{cx}" cy="{cy}" r="{r}" gradientTransform="{gt}">'
                '<stop offset="0" stop-color="#000"/>'
                '<stop offset="1" stop-color="#fff"/></radialGradient></defs>'
                '<rect width="100" height="100" fill="url(#g)"/>')


def _radial_call(doc):
    return next(a for op, a in _ops(doc) if op == "set_radial_gradient")


def test_c17_translate_moves_the_centre():
    cx, cy, r, _ = _radial_call(_radial("translate(10 0)"))
    assert (cx, cy, r) == pytest.approx((60.0, 50.0, 10.0))


def test_c17_uniform_scale_doubles_the_radius():
    cx, cy, r, _ = _radial_call(_radial("scale(2)", cx=20, cy=20))
    assert (cx, cy, r) == pytest.approx((40.0, 40.0, 20.0))


def test_c17_rotate_about_origin_moves_an_off_origin_centre_only():
    cx, cy, r, _ = _radial_call(_radial("rotate(45)", cx=50, cy=0))
    s = 50 / math.sqrt(2)
    assert (cx, cy, r) == pytest.approx((s, s, 10.0))
    cx, cy, r, _ = _radial_call(_radial("rotate(45)", cx=0, cy=0))
    assert (cx, cy, r) == pytest.approx((0.0, 0.0, 10.0))


@pytest.mark.parametrize("gt", ["scale(2 1)", "skewX(20)",
                                "matrix(1 0 0.5 1 0 0)"])
def test_c17_non_uniform_falls_back_to_no_transform_with_one_warning(
        gt, caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.svg"):
        with_t = _radial_call(_radial(gt, cx=30, cy=40))
        _radial_call(_radial(gt, cx=30, cy=40))
    assert with_t[:3] == pytest.approx((30.0, 40.0, 10.0))
    assert sum("gradientTransform" in r.getMessage()
               for r in caplog.records) == 1


def test_c17_non_invertible_transform_paints_the_last_stop():
    doc = _radial("scale(0)")
    assert not any(op == "set_radial_gradient" for op, _ in _ops(doc))
    _, a = _render(doc)
    assert _px(a, 50, 50) == (255, 255, 255)


def test_c17_single_stop_radial_paints_a_flat_colour():
    doc = _doc('<defs><radialGradient id="g"><stop offset="0.3" '
               'stop-color="#ff0000"/></radialGradient></defs>'
               '<rect width="50" height="50" fill="url(#g)"/>')
    assert not any(op in ("set_radial_gradient", "set_linear_gradient")
                   for op, _ in _ops(doc))
    _, a = _render(doc)
    assert (a[:50, :50, :3] == np.array((255, 0, 0))).all()
