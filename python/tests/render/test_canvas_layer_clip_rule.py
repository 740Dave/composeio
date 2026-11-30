"""
Canvas contract: fill rule, path clip and group opacity
([CXC-R-DRAW-FILL-RULE] [CXC-R-DRAW-CLIP-PATH] [CXC-R-DRAW-SAVE-LAYER]
[CXC-R-DRAW-PRIMITIVES-ENVELOPE], evidence [CXC-R-DRAW-PRIMITIVES-EVIDENCE]).

  * the Skia backend IMPLEMENTS all three; each conformance golden is pinned
    by the hash of its pixels and paired with a NEGATIVE control rendered
    with the primitive's declared degradation, which must differ from it;
  * the Canvas ABC carries the declared degradation as the default every
    other Python backend inherits (bounding-box clip, per-paint alpha), each
    warned once and never raising;
  * the RecordingCanvas display list records and replays them verbatim.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PY_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir))
if PY_ROOT not in sys.path:
    sys.path.insert(0, PY_ROOT)

from composeio.render import canvas as canvas_mod
from composeio.render import conformance as cf
from composeio.render.canvas import Canvas, Close, LineTo, MoveTo
from composeio.render.record import RecordingCanvas
from composeio.render.skia_backend import SkiaCanvas

from .conftest import surface_to_array

#: sha256 of the RGBA pixels of each golden (fills only: bit-exact across
#: Skia builds).  A change here is a change of the golden.
GOLDEN_SHA256 = {
    "fill_rule":
        "387d59d3adf4aa298e9ae8512929976b04aaa1b7ce6bae70d915605c5e8ed7ba",
    "clip_path":
        "2498b2e0ad1f41a57614784f340e3729d623c284eb60a8bb8bfedaf1b4e5ea94",
    "save_layer":
        "09ab13b496388ce2c67e07fe954a558e9300e1052ea9a0c804d7662268ece2d9",
}

#: a pixel "differs" above this channel delta; a negative control must have
#: more than this share of differing pixels against its golden
DIFF_DELTA = 8
NEGATIVE_MIN_SHARE = 0.01


def _render(draw) -> np.ndarray:
    c = SkiaCanvas()
    c.create_surface(cf.SCENE_W, cf.SCENE_H)
    draw(c)
    c.present()
    return surface_to_array(c)


def _scene(name):
    return next(s for s in cf.SCENES if s.name == name)


def _golden_pixels(name) -> np.ndarray:
    import skia
    img = skia.Image.open(os.path.join(cf.GOLDEN_DIR, f"{name}.png"))
    return img.toarray(colorType=skia.ColorType.kRGBA_8888_ColorType)


def _px(arr, x, y):
    return tuple(int(v) for v in arr[y, x, :3])


BG = (0x1E, 0x1E, 0x2E)


@pytest.fixture(autouse=True)
def _fresh_warnings():
    canvas_mod._contract_warned.clear()
    yield
    canvas_mod._contract_warned.clear()


# ---------------------------------------------------------------------------
# Goldens pinned by hash, each with a negative control that can fail it
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["fill_rule", "clip_path", "save_layer"])
def test_golden_matches_and_is_pinned_by_hash(name):
    actual = _render(_scene(name).draw)
    assert np.array_equal(actual, _golden_pixels(name)), \
        f"{name}: Skia output differs from the committed golden"
    digest = hashlib.sha256(np.ascontiguousarray(actual).tobytes()).hexdigest()
    assert digest == GOLDEN_SHA256[name], (name, digest)


@pytest.mark.parametrize("name", ["fill_rule", "clip_path", "save_layer"])
def test_negative_control_differs_from_golden(name):
    golden = _golden_pixels(name).astype(int)
    negative = _render(cf.NEGATIVE_CONTROLS[name]).astype(int)
    diff = np.abs(golden - negative)[..., :3].max(axis=2)
    share = float((diff > DIFF_DELTA).mean())
    assert share > NEGATIVE_MIN_SHARE, (name, share)


def test_skia_degraded_by_abc_defaults_matches_negative_control():
    """The ABC's declared degradations, run on Skia, reproduce the negative
    controls: the controls are what a degrading backend really draws."""
    class Degraded(SkiaCanvas):
        clip_path = Canvas.clip_path

        def fill_path(self, commands, rule="nonzero"):
            SkiaCanvas.fill_path(self, commands)        # native nonzero

    for name in ("fill_rule", "clip_path"):
        c = Degraded()
        c.create_surface(cf.SCENE_W, cf.SCENE_H)
        _scene(name).draw(c)
        assert np.array_equal(surface_to_array(c),
                              _render(cf.NEGATIVE_CONTROLS[name])), name


# ---------------------------------------------------------------------------
# The primitive nodes' own test cases, read as pixels
# ---------------------------------------------------------------------------

def test_fill_rule_ring_evenodd_hollow_nonzero_and_default_filled():
    a = _render(_scene("fill_rule").draw)
    assert _px(a, 60, 120) == BG                       # evenodd centre empty
    assert _px(a, 160, 120) != BG                      # nonzero: disc
    assert _px(a, 260, 120) != BG                      # no rule: disc
    assert _px(a, 60 + 35, 120) == _px(a, 160 + 35, 120)   # ring body same


def test_invalid_fill_rule_is_nonzero_with_one_warning(caplog):
    ring = cf.ring_path(50, 50, 40, 20)

    def draw(c, rule):
        c.set_fill_color(255, 255, 255)
        c.fill_path(ring, rule)
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        bad = _render(lambda c: draw(c, "bogus"))
        _render(lambda c: draw(c, "bogus"))
    assert np.array_equal(bad, _render(lambda c: draw(c, "nonzero")))
    assert sum("bogus" in r.getMessage() for r in caplog.records) == 1


def test_clip_path_star_nested_and_restore():
    a = _render(_scene("clip_path").draw)
    assert _px(a, 80, 120) == (0xFF, 0xA7, 0x26)       # star centre
    assert _px(a, 15, 20) == BG                        # bbox corner, outside
    assert _px(a, 240, 110) == (0x42, 0xA5, 0xF5)      # in star AND circle
    assert _px(a, 240, 40) == BG                       # star tip, not circle
    assert _px(a, 160, 225) == (0xEF, 0x53, 0x50)      # after restore


def test_empty_clip_path_is_an_empty_clip():
    def draw(c):
        c.save()
        c.clip_path([])
        c.set_fill_color(255, 0, 0)
        c.fill_rect(0, 0, cf.SCENE_W, cf.SCENE_H)
        c.restore()
    a = _render(draw)
    assert not a[..., :3].any()


def test_save_layer_overlap_hides_lower_rect_per_paint_shows_it():
    layer = _render(_scene("save_layer").draw)
    perpaint = _render(cf.NEGATIVE_CONTROLS["save_layer"])
    overlap = (120, 115)
    upper_only = (180, 160)
    # group: the overlap is exactly the upper colour at 50% (no see-through)
    assert _px(layer, *overlap) == _px(layer, *upper_only)
    # per-paint alpha: the lower rectangle shows through in the overlap
    assert _px(perpaint, *overlap) != _px(perpaint, *upper_only)


def test_save_layer_alpha_bounds_and_unbalanced_restore(caplog):
    def draw(c):
        c.save_layer("not a number")                   # -> 1.0, warned
        c.set_fill_color(255, 0, 0)
        c.fill_rect(0, 0, 10, 10)
        c.restore()
        c.save_layer(7.0)                              # clamped to 1.0
        c.fill_rect(20, 0, 10, 10)
        c.restore()
        c.restore()                                    # unbalanced: no-op
        c.save_layer(0.5)                              # left open
        c.fill_rect(40, 0, 10, 10)
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        a = _render(draw)
    assert _px(a, 5, 5) == (255, 0, 0)
    assert _px(a, 25, 5) == (255, 0, 0)
    assert int(a[5, 45, 3]) == 128                     # closed at present()
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "not numeric" in msgs and "no open save" in msgs \
        and "left open" in msgs


# ---------------------------------------------------------------------------
# Declared degradation on a non-Skia backend (the ABC defaults)
# ---------------------------------------------------------------------------

class _CallLog(Canvas):
    """A minimal non-Skia backend: records calls, implements nothing
    beyond the abstract methods, so it inherits the declared degradations."""

    def __init__(self):
        self.calls = []

    def _r(self, *a):
        self.calls.append(a)

    def fill_rect(self, *a): self._r("fill_rect", *a)
    def stroke_rect(self, *a): self._r("stroke_rect", *a)
    def fill_round_rect(self, *a): self._r("fill_round_rect", *a)
    def stroke_round_rect(self, *a): self._r("stroke_round_rect", *a)
    def fill_circle(self, *a): self._r("fill_circle", *a)
    def stroke_circle(self, *a): self._r("stroke_circle", *a)
    def fill_arc(self, *a): self._r("fill_arc", *a)
    def stroke_arc(self, *a): self._r("stroke_arc", *a)
    def draw_line(self, *a): self._r("draw_line", *a)
    def draw_path(self, *a): self._r("draw_path", *a)
    def fill_path(self, commands, rule="nonzero"):
        self._r("fill_path", rule)
    def set_fill_color(self, *a): self._r("set_fill_color", *a)
    def set_stroke_color(self, *a): self._r("set_stroke_color", *a)
    def set_stroke_width(self, *a): self._r("set_stroke_width", *a)
    def set_linear_gradient(self, *a): self._r("set_linear_gradient")
    def set_radial_gradient(self, *a): self._r("set_radial_gradient")
    def set_shadow(self, *a): self._r("set_shadow")
    def clear_shadow(self): self._r("clear_shadow")
    def set_opacity(self, a): self._r("set_opacity", a)
    def save(self): self._r("save")
    def restore(self): self._r("restore")
    def translate(self, *a): self._r("translate", *a)
    def rotate(self, *a): self._r("rotate", *a)
    def scale(self, *a): self._r("scale", *a)
    def clip_rect(self, *a): self._r("clip_rect", *a)
    def clip_round_rect(self, *a): self._r("clip_round_rect", *a)
    def set_font(self, *a): self._r("set_font")
    def draw_text(self, *a): self._r("draw_text")
    def measure_text(self, text): return None
    def draw_image(self, *a): self._r("draw_image")
    def load_image(self, uri): return None
    def decode_image(self, data): return None
    def create_surface(self, w, h): pass
    def present(self): pass
    def get_surface_size(self): return None


def test_abc_default_degradations_warn_once_and_never_raise(caplog):
    c = _CallLog()
    star = cf.star_path(50, 50, 40, 16)
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        c.clip_path(star, "evenodd")
        c.clip_path(star)
        c.clip_path([])
        c.save_layer(0.25)
        c.save_layer(0.25)
    clips = [x for x in c.calls if x[0] == "clip_rect"]
    x0, y0, x1, y1 = canvas_mod.path_bounds(star)
    assert clips[0] == ("clip_rect", x0, y0, x1 - x0, y1 - y0)   # bbox clip
    assert clips[2] == ("clip_rect", 0.0, 0.0, 0.0, 0.0)          # empty
    assert ("set_opacity", 0.25) in c.calls                       # per paint
    assert c.calls.count(("save",)) == 2
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("clip_path degraded" in m or "path clip degraded" in m
               for m in msgs) == 1
    assert sum("per-paint alpha" in m for m in msgs) == 1


# ---------------------------------------------------------------------------
# RecordingCanvas: recorded verbatim, replayed onto the real backend
# ---------------------------------------------------------------------------

def test_recording_canvas_replays_the_three_primitives_identically():
    for name in ("fill_rule", "clip_path", "save_layer"):
        rec = RecordingCanvas()
        _scene(name).draw(rec)
        names = {op for op, _ in rec.ops}
        assert {"fill_rule": "fill_path", "clip_path": "clip_path",
                "save_layer": "save_layer"}[name] in names
        assert np.array_equal(_render(rec.replay), _render(_scene(name).draw))


def test_rule_less_fill_path_records_as_before():
    rec = RecordingCanvas()
    sq = [MoveTo(0, 0), LineTo(1, 0), LineTo(1, 1), Close()]
    rec.fill_path(sq)
    rec.fill_path(sq, "evenodd")
    assert rec.ops[0] == ("fill_path", (sq,))
    assert rec.ops[1] == ("fill_path", (sq, "evenodd"))
