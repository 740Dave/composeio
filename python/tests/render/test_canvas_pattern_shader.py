"""
The pattern-shader primitive of the Canvas contract
([CXC-R-DRAW-PATTERN-SHADER], spec 12; evidence [CXC-R-DRAW-PATTERN-SHADER-EVIDENCE]).

  begin_pattern(w, h) ... end_pattern() -> handle
  set_pattern_shader(handle, x, y, matrix)   -> the current fill paint

  * the Skia backend IMPLEMENTS it with one repeating image shader over an
    engine-rasterised 8-bit N32 tile (not Skia's picture shader);
  * the ABC's concrete bodies are the DECLARED DEGRADATION (replay the tile
    once per cell under a clip, 4096-cell cap, warn once);
  * the RecordingCanvas records it verbatim and re-binds handles on replay.

The seam golden carries NO seam tolerance: the pixels are compared exactly
and pinned by hash.  Its negative control is the degraded path, RUN (not
assumed) and seen to show seams.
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

from composeio.render import canvas as canvas_mod
from composeio.render import conformance as cf
from composeio.render.canvas import Canvas
from composeio.render.record import RecordingCanvas
from composeio.render.skia_backend import SkiaCanvas

from .conftest import surface_to_array

#: sha256 of the RGBA pixels of each pattern golden.  A change here is a
#: change of the golden.  (Filled when the goldens were first generated.)
GOLDEN_SHA256 = {
    "pattern_seam":
        "8005ea2fd3af9319462526a537222eb371db795d3f8549cfbdc0b978e3190138",
    "pattern_circles":
        "a52422b1f3532d026025a15fa9ca25741fef540aa812fcbdea5fd04ef593ad94",
    "pattern_translucent":
        "880d01af228c132e2556310e8250561741faaff9188f2702e0b3e31d35dc590a",
    "pattern_translucent_xform":
        "1918991da545f92b33016a92490bfab5f5c0bf3bfb61d549564a03a031bbf8d1",
    "pattern_translucent_scaled":
        "cdf7810f64043a1b7c00344275401c2e79cb219ecd671a55175d39239abca7e2",
}
#: per-platform pins, for the platform goldens the conformance verifier
#: admits (conformance.resolve_golden; architect ruling 2,
#: RULINGS-PI-FIX-2026-12-02).  (scene, platform key) -> sha256.
PLATFORM_GOLDEN_SHA256 = {
    ("pattern_translucent_xform", "linux-aarch64-skia-python-144.0.post2"):
        "628a624dec1655a5ea1188cc2fd14ffc7d182730548a810a0e23c0d215dd7485",
}

TILE = (0xFF, 0xA7, 0x26)
BG = (0x1E, 0x1E, 0x2E)


@pytest.fixture(autouse=True)
def _fresh_warnings():
    canvas_mod._contract_warned.clear()
    yield
    canvas_mod._contract_warned.clear()


class DegradedSkia(SkiaCanvas):
    """Skia with the three pattern calls taken from the ABC: what a backend
    without the primitive draws (the declared degradation)."""
    begin_pattern = Canvas.begin_pattern
    end_pattern = Canvas.end_pattern
    set_pattern_shader = Canvas.set_pattern_shader


def _surface(cls=SkiaCanvas, w=120, h=120):
    c = cls()
    c.create_surface(w, h)
    c.set_fill_color(*BG)
    c.fill_rect(0, 0, w, h)
    return c


def _arr(c):
    c.present()
    return surface_to_array(c)


def _px(a, x, y):
    return tuple(int(v) for v in a[y, x, :3])


def _rot_scale(deg, s):
    co, si = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [co * s, si * s, -si * s, co * s, 0.0, 0.0]


def _opaque_tile(c):
    c.begin_pattern(10, 10)
    c.set_fill_color(*TILE)
    c.fill_rect(0, 0, 10, 10)
    return c.end_pattern()


def _seam_case(c):
    """Test (1): an opaque full-cell tile under rotate(30)*scale(1.37)
    filling the 100 x 100 rect at (10, 10)."""
    h = _opaque_tile(c)
    c.save()
    c.set_pattern_shader(h, 0.0, 0.0, _rot_scale(30, 1.37))
    c.fill_rect(10, 10, 100, 100)
    c.restore()


def _seam_pixels(a):
    inner = a[11:109, 11:109, :3].astype(int)
    return int((np.abs(inner - np.array(TILE)).max(axis=2) != 0).sum())


# ---------------------------------------------------------------------------
# Test (1): zero seam pixels on Skia; the degraded path shows seams
# ---------------------------------------------------------------------------

def test_1_opaque_tile_rotated_scaled_has_zero_seam_pixels_on_skia():
    c = _surface()
    _seam_case(c)
    assert _seam_pixels(_arr(c)) == 0


def test_1_negative_control_degraded_path_shows_seams(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        c = _surface(DegradedSkia)
        _seam_case(c)
        _seam_case(c)
    assert _seam_pixels(_arr(c)) > 0
    assert sum("pattern" in r.getMessage() and "degraded" in r.getMessage()
               for r in caplog.records) == 1


# ---------------------------------------------------------------------------
# Tests (2) - (6)
# ---------------------------------------------------------------------------

def _circle_tile(c):
    c.begin_pattern(10, 10)
    c.set_fill_color(*TILE)
    c.fill_circle(5, 5, 3)
    return c.end_pattern()


@pytest.mark.parametrize("cls", [SkiaCanvas, DegradedSkia])
def test_2_circle_tile_fills_100_circles_at_cell_centres(cls):
    c = _surface(cls, 100, 100)
    h = _circle_tile(c)
    c.set_pattern_shader(h, 0, 0, [1, 0, 0, 1, 0, 0])
    c.fill_rect(0, 0, 100, 100)
    a = _arr(c)
    for i in range(10):
        for j in range(10):
            assert _px(a, i * 10 + 5, j * 10 + 5) == TILE
            assert _px(a, i * 10, j * 10) == BG


def test_3_origin_shifts_circle_centres_by_5_5():
    c = _surface(SkiaCanvas, 100, 100)
    h = _circle_tile(c)
    c.set_pattern_shader(h, 5, 5, [1, 0, 0, 1, 0, 0])
    c.fill_rect(0, 0, 100, 100)
    a = _arr(c)
    assert _px(a, 10, 10) == TILE and _px(a, 50, 90) == TILE
    assert _px(a, 5, 5) == BG and _px(a, 45, 45) == BG


def test_4_zero_width_records_nothing_paints_nothing_warns_once(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        c = _surface(SkiaCanvas, 50, 50)
        for _ in range(2):
            c.begin_pattern(0, 10)
            c.set_fill_color(255, 0, 0)
            c.fill_rect(0, 0, 50, 50)          # recorded, never drawn
            h = c.end_pattern()
            assert h is None
            c.set_pattern_shader(h, 0, 0, [1, 0, 0, 1, 0, 0])
            c.fill_rect(0, 0, 50, 50)
    a = _arr(c)
    assert (a[..., :3] == np.array(BG)).all()
    assert sum("begin_pattern" in r.getMessage()
               for r in caplog.records) == 1


def test_5_non_invertible_matrix_paints_nothing_warns_once(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        c = _surface(SkiaCanvas, 50, 50)
        h = _opaque_tile(c)
        for _ in range(2):
            c.set_pattern_shader(h, 0, 0, [1, 2, 2, 4, 0, 0])
            c.fill_rect(0, 0, 50, 50)
    assert (_arr(c)[..., :3] == np.array(BG)).all()
    assert sum("matrix" in r.getMessage() for r in caplog.records) == 1


def test_6_restore_brings_back_the_previous_paint():
    c = _surface(SkiaCanvas, 50, 50)
    h = _opaque_tile(c)
    c.set_fill_color(0, 255, 0)
    c.save()
    c.set_pattern_shader(h, 0, 0, [1, 0, 0, 1, 0, 0])
    c.restore()
    c.fill_rect(0, 0, 50, 50)
    assert _px(_arr(c), 25, 25) == (0, 255, 0)


def test_set_fill_color_replaces_the_pattern_paint():
    c = _surface(SkiaCanvas, 50, 50)
    h = _opaque_tile(c)
    c.set_pattern_shader(h, 0, 0, [1, 0, 0, 1, 0, 0])
    c.set_fill_color(0, 0, 255)
    c.fill_rect(0, 0, 50, 50)
    assert _px(_arr(c), 25, 25) == (0, 0, 255)


def test_recorded_calls_do_not_reach_the_surface():
    c = _surface(SkiaCanvas, 50, 50)
    c.begin_pattern(10, 10)
    c.set_fill_color(255, 0, 0)
    c.fill_rect(0, 0, 50, 50)
    c.end_pattern()
    assert (_arr(c)[..., :3] == np.array(BG)).all()


def test_nested_begin_and_unmatched_end_warn_and_are_ignored(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        c = _surface(SkiaCanvas, 20, 20)
        assert c.end_pattern() is None
        c.begin_pattern(10, 10)
        c.begin_pattern(5, 5)                 # ignored
        c.set_fill_color(*TILE)
        c.fill_rect(0, 0, 10, 10)
        assert c.end_pattern() is None        # the inner one: ignored
        h = c.end_pattern()
        assert h is not None
        c.set_pattern_shader(h, 0, 0, [1, 0, 0, 1, 0, 0])
        c.fill_rect(0, 0, 20, 20)
    assert _px(_arr(c), 15, 15) == TILE
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("end_pattern" in m and "without" in m for m in msgs) == 1
    assert sum("nested" in m for m in msgs) == 1


def test_recording_open_at_present_is_closed_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        c = _surface(SkiaCanvas, 20, 20)
        c.begin_pattern(10, 10)
        c.present()
        c.set_fill_color(0, 255, 0)
        c.fill_rect(0, 0, 20, 20)             # drawn: recording was closed
    assert _px(_arr(c), 10, 10) == (0, 255, 0)
    assert any("present" in r.getMessage() for r in caplog.records)


def test_degraded_cell_cap_paints_nothing():
    c = _surface(DegradedSkia, 100, 100)
    c.begin_pattern(1, 1)
    c.set_fill_color(*TILE)
    c.fill_rect(0, 0, 1, 1)
    h = c.end_pattern()
    c.set_pattern_shader(h, 0, 0, [1, 0, 0, 1, 0, 0])
    c.fill_rect(0, 0, 100, 100)               # 10,000 cells > 4096
    assert (_arr(c)[..., :3] == np.array(BG)).all()


def test_degraded_path_on_a_non_skia_backend_issues_per_cell_calls(caplog):
    """The declared degradation run on a backend that is not Skia (a
    contract recorder that inherits the ABC's bodies)."""
    class Plain(RecordingCanvas):
        begin_pattern = Canvas.begin_pattern
        end_pattern = Canvas.end_pattern
        set_pattern_shader = Canvas.set_pattern_shader
    with caplog.at_level(logging.WARNING, logger="composeio.render.canvas"):
        c = Plain()
        h = _circle_tile(c)
        c.set_pattern_shader(h, 0, 0, [1, 0, 0, 1, 0, 0])
        c.fill_rect(0, 0, 100, 100)
    ops = [op for op, _ in c.ops]
    assert ops.count("fill_circle") == 100
    assert ops.count("clip_rect") == 100
    assert "begin_pattern" not in ops
    assert sum("degraded" in r.getMessage() for r in caplog.records) == 1


def test_recording_canvas_replays_the_primitive_identically():
    rec = RecordingCanvas()
    _seam_case(rec)
    names = [op for op, _ in rec.ops]
    assert names[:1] == ["begin_pattern"] and "end_pattern" in names
    assert "set_pattern_shader" in names
    direct = _surface()
    _seam_case(direct)
    replayed = _surface()
    rec.replay(replayed)
    assert np.array_equal(_arr(direct), _arr(replayed))


# ---------------------------------------------------------------------------
# Goldens: pinned by hash, NO seam tolerance; negative control can fail them
# ---------------------------------------------------------------------------

def _render_scene(name, cls=SkiaCanvas):
    scene = next(s for s in cf.SCENES if s.name == name)
    c = cls()
    c.create_surface(cf.SCENE_W, cf.SCENE_H)
    scene.draw(c)
    c.present()
    return surface_to_array(c)


def _golden(name):
    """The golden the shared verifier uses on this host (platform golden
    when one is admitted for this key, else the default)."""
    import skia
    path, _, refused = cf.resolve_golden(cf.GOLDEN_DIR, name)
    assert refused is None, (name, refused)
    img = skia.Image.open(path)
    return img.toarray(colorType=skia.ColorType.kRGBA_8888_ColorType)


@pytest.mark.parametrize("name", sorted(GOLDEN_SHA256))
def test_pattern_golden_exact_and_pinned_by_hash(name):
    actual = _render_scene(name)
    assert np.array_equal(actual, _golden(name)), name
    digest = hashlib.sha256(np.ascontiguousarray(actual).tobytes()).hexdigest()
    want = PLATFORM_GOLDEN_SHA256.get((name, cf.platform_key()),
                                      GOLDEN_SHA256[name])
    assert digest == want, (name, cf.platform_key(), digest)


@pytest.mark.parametrize("scene,key", sorted(PLATFORM_GOLDEN_SHA256))
def test_platform_golden_pins_match_the_packaged_platform_goldens(scene, key):
    """The per-platform pin is the pixel hash of the admitted platform
    golden for that key (checked on every host, not only on that key)."""
    import skia
    path, source, refused = cf.resolve_golden(cf.GOLDEN_DIR, scene, key)
    assert (source, refused) == (f"platform/{key}", None)
    px = skia.Image.open(path).toarray(
        colorType=skia.ColorType.kRGBA_8888_ColorType)
    digest = hashlib.sha256(np.ascontiguousarray(px).tobytes()).hexdigest()
    assert digest == PLATFORM_GOLDEN_SHA256[(scene, key)]


def test_pattern_seam_golden_itself_has_zero_seam_pixels():
    g = _golden("pattern_seam")[21:219, 21:299, :3].astype(int)
    assert int((np.abs(g - np.array(TILE)).max(axis=2) != 0).sum()) == 0


def test_pattern_seam_negative_control_differs_from_golden():
    golden = _golden("pattern_seam").astype(int)
    degraded = _render_scene("pattern_seam", DegradedSkia).astype(int)
    diff = np.abs(golden - degraded)[..., :3].max(axis=2)
    assert int((diff > 2).sum()) > 0
    assert np.array_equal(_render_scene("pattern_seam", DegradedSkia),
                          surface_to_array_of(cf.NEGATIVE_CONTROLS[
                              "pattern_seam"]))


def surface_to_array_of(draw):
    c = SkiaCanvas()
    c.create_surface(cf.SCENE_W, cf.SCENE_H)
    draw(c)
    c.present()
    return surface_to_array(c)


# ---------------------------------------------------------------------------
# Tile precision is the ENGINE's, never the wheel's
# ---------------------------------------------------------------------------
#
# Raspberry Pi 5 finding (skia-python 144.0.post2, linux aarch64): Skia's
# picture shader rasterised its cached tile at float precision there and at
# 8-bit on macOS, so pattern_circles differed by blue +1 on 6720 edge pixels.
# The backend now rasterises the tile itself into an 8-bit N32 premultiplied
# image.  This test reproduces the platform difference on ANY machine: a
# float (F16) destination makes Skia's picture shader choose a float tile,
# exactly what the Pi's build did; the engine-owned tile must stay 8-bit.

def test_cxc_pattern_tile_is_8bit_n32_whatever_the_destination_precision():
    import skia

    def render(color_type):
        c = SkiaCanvas()
        c.create_surface(24, 24)
        info = skia.ImageInfo.Make(24, 24, color_type,
                                   skia.AlphaType.kPremul_AlphaType)
        surf = skia.Surface.MakeRaster(info)
        c._surface, c._canvas = surf, surf.getCanvas()
        c._canvas.clear(skia.ColorTRANSPARENT)
        c.begin_pattern(10, 10)
        c.set_fill_color(0x42, 0xA5, 0xF5)
        c.fill_circle(5, 5, 3)
        h = c.end_pattern()
        c.set_pattern_shader(h, 0.0, 0.0, [1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
        c.fill_rect(0, 0, 24, 24)
        a = surf.makeImageSnapshot().toarray(
            colorType=skia.ColorType.kRGBA_F32_ColorType,
            alphaType=skia.AlphaType.kPremul_AlphaType)
        return np.rint(np.asarray(a, dtype=np.float64) * 255.0).astype(int)

    eight_bit = render(skia.ColorType.kN32_ColorType)
    float_dst = render(skia.ColorType.kRGBA_F16_ColorType)
    # the circle's anti-aliased edge pixels are where premultiply rounding
    # shows (245 * 162 / 255 = 155.6: 155 at 8-bit, 156 at float)
    assert int((eight_bit[..., 3] % 255 != 0).sum()) > 0
    diff = np.abs(eight_bit - float_dst).max(axis=2)
    assert int((diff != 0).sum()) == 0, (
        f"{int((diff != 0).sum())} px differ: the pattern tile precision "
        "follows the destination (Skia picture-shader cache), not the engine")


def test_cxc_pattern_tile_resolution_follows_the_transform_at_the_fill():
    """The engine-owned tile is rasterised at the DEVICE scale in force at
    the fill (SkPictureShader's rule), not at the unit scale end_pattern
    used: a 3x user transform and a 3x pattern matrix give the same pixels,
    and both are sharp (more distinct colours than a 3x-upsampled tile)."""
    def draw(ctm_scale, mat_scale):
        c = _surface(w=90, h=90)
        c.begin_pattern(10, 10)
        c.set_fill_color(0x42, 0xA5, 0xF5, 0xC0)
        c.fill_circle(5, 5, 3)
        h = c.end_pattern()
        c.save()
        c.scale(ctm_scale, ctm_scale)
        c.set_pattern_shader(h, 0.0, 0.0,
                             [mat_scale, 0.0, 0.0, mat_scale, 0.0, 0.0])
        c.fill_rect(0, 0, 90.0 / ctm_scale, 90.0 / ctm_scale)
        c.restore()
        return _arr(c)

    by_ctm, by_matrix = draw(3.0, 1.0), draw(1.0, 3.0)
    assert np.array_equal(by_ctm, by_matrix)
    cell = by_ctm[30:60, 30:60, :3].reshape(-1, 3)
    # a sharp 30 px circle edge: a crisp disc interior plus a thin AA ring;
    # a 10 px tile bilinearly upsampled 3x smears a ~6 px ramp instead
    ramp = int(((cell != cell[0]).any(axis=1)
                & (cell != by_ctm[45, 45, :3]).any(axis=1)).sum())
    assert ramp < 120, ramp
