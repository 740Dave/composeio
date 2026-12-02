"""Pattern fills must not re-rasterise or copy their tile on every frame
([CXC-R-DRAW-PATTERN-SHADER], Skia backend).

Raspberry Pi 5 regression at public main 1c008d2 (the image-shader change of
PR #59): pattern frames went from 42.6 to 74.2 ms at p95 on the bold logo.
Measured cause, on the Mac with the same documents:

  * ``skia.Paint.setShader`` in skia-python serialises the shader and
    deserialises a copy.  For an image shader that copies the whole tile,
    O(tile pixels): 3.7 ms for a 905 x 205 tile on an M4 Pro, on every fill
    of every frame.  ``skia.Paint(Shader=...)`` takes a reference instead.
  * the tile was rasterised twice per fill per frame (an eager unit-scale
    raster in end_pattern, then the device-scale one), because the cache
    lived on the handle and ``render_svg`` makes a new handle per fill per
    frame.

These tests drive an animated pattern document through ``render_svg`` on
ONE canvas, the way a live window or kiosk does, and count both costs.
"""

from __future__ import annotations

import os
import sys

import numpy as np
import pytest
import skia

HERE = os.path.dirname(os.path.abspath(__file__))
PY_ROOT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir))
if PY_ROOT not in sys.path:
    sys.path.insert(0, PY_ROOT)

from composeio.render.skia_backend import SkiaCanvas
from composeio.render.svg import SvgDocument, render_svg
from composeio.render.svg.smil import evaluate
from composeio.render.widget import Rect

from .conftest import surface_to_array

W, H, FPS, FRAMES = 300, 120, 30, 24

#: two pattern fills per frame, both at a non-integer device scale (the
#: patternTransform scale(1.37) times the contain scale), on shapes whose
#: geometry animates every frame while the tiles themselves do not
_DOC = """<svg xmlns="http://www.w3.org/2000/svg" width="200" height="80"
  viewBox="0 0 200 80">
  <defs>
    <pattern id="dots" width="12" height="12" patternUnits="userSpaceOnUse"
      patternTransform="scale(1.37)">
      <circle cx="6" cy="6" r="3.5" fill="#26a69a" fill-opacity="0.63"/>
      <rect x="1.5" y="7.25" width="9" height="3" fill="#ef5350"
        fill-opacity="0.38"/>
    </pattern>
    <pattern id="bars" width="7" height="9" patternUnits="userSpaceOnUse"
      patternTransform="translate(0.5 0.25) scale(2.3)">
      <rect x="0" y="0" width="3.3" height="9" fill="#ffa726"/>
    </pattern>
  </defs>
  <rect x="0" y="0" width="200" height="80" fill="#1e1e2e"/>
  <rect x="10" y="8" width="80" height="60" fill="url(#dots)">
    <animateTransform attributeName="transform" type="translate"
      values="0 0;30.5 0;0 0" dur="2s" repeatCount="indefinite"/>
  </rect>
  <rect x="110" y="8" width="80" height="60" fill="url(#bars)">
    <animateTransform attributeName="transform" type="translate"
      values="0 0;0 6.25;0 0" dur="1.3s" repeatCount="indefinite"/>
    <animate attributeName="opacity" values="1;0.4;1" dur="1.7s"
      repeatCount="indefinite"/>
  </rect>
</svg>"""


def _doc():
    return SvgDocument.from_string(_DOC)


def _frame(c, doc, i):
    c.set_fill_color(0x0E, 0x0E, 0x14)
    c.fill_rect(0, 0, W, H)
    render_svg(c, doc, Rect(0, 0, W, H), "contain",
               values=evaluate(doc.animations, i / FPS))
    c.present()


@pytest.fixture
def raster_count(monkeypatch):
    """Counts skia.Surface.MakeRaster calls: every tile raster the backend
    makes allocates one surface (the frame surface is made before)."""
    n = [0]
    orig = skia.Surface.MakeRaster

    def counting(*a, **k):
        n[0] += 1
        return orig(*a, **k)
    monkeypatch.setattr(skia.Surface, "MakeRaster", staticmethod(counting))
    return n


@pytest.fixture
def set_shader_count(monkeypatch):
    n = [0]
    orig = skia.Paint.setShader

    def counting(self, *a, **k):
        n[0] += 1
        return orig(self, *a, **k)
    monkeypatch.setattr(skia.Paint, "setShader", counting)
    return n


def test_tile_rasters_across_frames_are_constant_not_frames_x_fills(
        raster_count):
    """N frames of an animated pattern document on one canvas rasterise
    each distinct tile once: frames after the first add no raster."""
    doc = _doc()
    c = SkiaCanvas()
    c.create_surface(W, H)
    raster_count[0] = 0
    _frame(c, doc, 0)
    first = raster_count[0]
    assert first >= 1, "the document's pattern tiles were never rasterised"
    for i in range(1, FRAMES):
        _frame(c, doc, i)
    assert raster_count[0] == first, (
        f"{raster_count[0]} tile rasters over {FRAMES} frames "
        f"({first} in the first): tiles are re-rasterised per frame")


def test_pattern_fill_paint_does_not_copy_the_tile_via_setShader(
        set_shader_count):
    """skia-python's Paint.setShader serialises and deserialises the shader:
    for an image shader that is a full copy of the tile per fill.  The
    pattern paint must take the shader by reference."""
    doc = _doc()
    c = SkiaCanvas()
    c.create_surface(W, H)
    for i in range(FRAMES):
        _frame(c, doc, i)
    assert set_shader_count[0] == 0, (
        f"Paint.setShader called {set_shader_count[0]} times over {FRAMES} "
        "frames of a document with only pattern fills")


def test_the_test_document_animates_every_frame():
    """Guard on the instrument: the frames really differ (an unsupported
    animation would leave a static document and an empty test)."""
    doc = _doc()
    c = SkiaCanvas()
    c.create_surface(W, H)
    seen = set()
    for i in range(FRAMES):
        _frame(c, doc, i)
        seen.add(surface_to_array(c).tobytes())
    assert len(seen) == FRAMES


def test_warm_canvas_frames_equal_cold_canvas_frames():
    """A tile reused from earlier frames gives the same pixels as a fresh
    canvas rendering that frame alone."""
    doc = _doc()
    warm = SkiaCanvas()
    warm.create_surface(W, H)
    for i in range(FRAMES):
        _frame(warm, doc, i)
        cold = SkiaCanvas()
        cold.create_surface(W, H)
        _frame(cold, doc, i)
        assert np.array_equal(surface_to_array(warm),
                              surface_to_array(cold)), i


def test_pattern_fill_paint_holds_the_built_shader_not_a_copy(monkeypatch):
    """The direct form of the no-copy rule, independent of WHICH binding
    call sets the shader: the paint a pattern fill draws with must hold the
    very shader object the backend built from the tile.  A serialise /
    deserialise copy (what Paint.setShader does) is a different object."""
    built = []
    orig = skia.Image.makeShader

    def recording(self, *a, **k):
        sh = orig(self, *a, **k)
        built.append(sh)
        return sh
    monkeypatch.setattr(skia.Image, "makeShader", recording)
    c = SkiaCanvas()
    c.create_surface(60, 60)
    c.begin_pattern(10, 10)
    c.set_fill_color(0xC8, 0x0A, 0x0A, 0xA0)
    c.fill_circle(5, 5, 3)
    h = c.end_pattern()
    c.set_pattern_shader(h, 0.0, 0.0, [1.37, 0.0, 0.0, 1.37, 0.0, 0.0])
    paint = c._active_fill()
    assert built, "the pattern paint built no image shader"
    assert paint.getShader() is built[-1]
