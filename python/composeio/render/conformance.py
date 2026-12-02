"""
ComposeUX Canvas Contract Conformance Suite (M0)

Spec: [CXC-R-C2] — "Platform backend implements drawing contract: backend
passes drawing primitive test suite (render reference shapes, compare output)".

The scenes below are the single source of truth for what a conforming
backend must draw.  Each scene is a pure function of the abstract Canvas
contract — no backend imports.  A backend is conformant when every scene
it has the primitives for renders pixel-equivalent to the Skia-raster
golden (tolerance handled by pixel_comparison.py, which already knows
about RGB565 quantization for the CYD).

Backends declare capabilities; scenes declare requirements.  The CYD
backend implements a documented subset (no fill_arc / paths / transforms /
draw_image / opacity — M5 work), so those scenes are skipped for it and
reported as SKIP, not FAIL.

Usage:
    # (Re)generate goldens from the reference backend:
    python -m composeio.render.conformance --generate

    # Verify a backend (default: SkiaCanvas raster — a self-check /
    # regression gate for the reference itself):
    python -m composeio.render.conformance --verify

Pass criterion: near-match >= 99.9 % for every golden EXCEPT those whose
Scene is flagged ``exact`` (the pattern-shader goldens, per
[CXC-R-DRAW-PATTERN-SHADER-EVIDENCE] seam-tolerance), which must be
pixel-identical.

Per-platform exact goldens (spec 12 known limit: linear-filtered image
sampling under rotation is not bit-identical across Skia builds).  The
verifier looks up a golden by scene AND platform key -- ``platform_key()``,
``<os>-<machine>-skia-python-<version>`` (e.g.
``linux-aarch64-skia-python-144.0.post2``).  When
``conformance_golden/platform/<key>/<scene>.png`` exists it replaces the
default golden for that key only, and is still compared with the scene's
own criterion (exact stays exact).  It is ADMITTED only when its diff image
``<scene>.diff.png`` (vs the default golden) and its diagnosis
``<scene>.diagnosis.json`` sit beside it and the diagnosis describes exactly
those bytes (see ``resolve_golden``); otherwise the scene FAILS as refused.
A refused platform golden never falls back to the default silently.

The C++/CYD side runs the same scenes via cyd/ (scene list mirrored in
firmware); its captures are compared with the same goldens through
pixel_comparison.py / cyd_dashboard_crosscheck.py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .canvas import (ArcTo, Canvas, Close, CurveTo, GradientStop, LineTo,
                     MoveTo, QuadTo)

SCENE_W, SCENE_H = 320, 240

# Capability tags a backend may lack (mirrors the CYD subset gap list)
CAP_FULL = {"fill_arc", "paths", "transforms", "draw_image", "opacity",
            "round_rect", "gradients", "shadow", "clip_round_rect",
            "vector_text", "fill_rule", "clip_path", "save_layer",
            "pattern_shader"}
# fill_rule / clip_path / save_layer ([CXC-R-DRAW-PRIMITIVES-ENVELOPE]):
# only Skia implements them; every other backend DECLARES the degradation
# (native fill rule, bounding-box clip, per-paint alpha), so their scenes
# SKIP there until the backend implements the primitive and passes.
# What the CYD ESP32Canvas implements today (see cyd/include/canvas.h).
# vector_text = rasterizing the bundled Plex TTFs directly; the CYD
# renders text from the pre-baked Plex atlas instead ([CXC-R-DRAW-FONT]).
CAP_CYD = {"round_rect", "gradients", "shadow"}


@dataclass
class Scene:
    name: str
    draw: Callable[[Canvas], None]
    requires: frozenset = frozenset()
    # Per-golden EXACT flag ([CXC-R-DRAW-PATTERN-SHADER-EVIDENCE]
    # seam-tolerance): the shared verifier compares an exact golden
    # pixel-for-pixel and FAILS on any differing pixel.  A one-pixel tile
    # seam is ~0.03 % of the scene, far inside the general near-match gate,
    # so that gate cannot be the instrument for a "no seam" claim.  Every
    # other golden keeps the general near-match threshold.
    exact: bool = False


def _bg(c: Canvas) -> None:
    c.set_fill_color(0x1E, 0x1E, 0x2E)
    c.fill_rect(0, 0, SCENE_W, SCENE_H)


# ---------------------------------------------------------------------------
# Scenes
# ---------------------------------------------------------------------------

def scene_rects(c: Canvas) -> None:
    _bg(c)
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.fill_rect(20, 20, 120, 80)
    c.set_fill_color(0xEF, 0x53, 0x50, 160)          # alpha fill
    c.fill_rect(80, 60, 120, 80)                      # overlaps -> blend
    c.set_stroke_color(0xFF, 0xA7, 0x26)
    c.set_stroke_width(3)
    c.stroke_rect(180, 30, 110, 70)
    c.set_stroke_color(0xE0, 0xE0, 0xE0)
    c.set_stroke_width(1)
    c.stroke_rect(30.5, 150.5, 100, 60)               # hairline on half-pixel


def scene_round_rects(c: Canvas) -> None:
    _bg(c)
    c.set_fill_color(0x42, 0xA5, 0xF5)
    c.fill_round_rect(20, 20, 130, 90, 16)
    c.set_stroke_color(0x26, 0xA6, 0x9A)
    c.set_stroke_width(4)
    c.stroke_round_rect(170, 20, 130, 90, 24)
    c.set_fill_color(0xAB, 0x47, 0xBC, 200)
    c.fill_round_rect(90, 130, 140, 80, 40)           # radius = h/2 (pill)


def scene_circles(c: Canvas) -> None:
    _bg(c)
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.fill_circle(80, 80, 50)
    c.set_stroke_color(0xFF, 0xA7, 0x26)
    c.set_stroke_width(5)
    c.stroke_circle(220, 80, 50)
    c.set_fill_color(0xEF, 0x53, 0x50, 140)
    c.fill_circle(150, 170, 45)                        # alpha blend over bg


def scene_arcs(c: Canvas) -> None:
    _bg(c)
    c.set_stroke_color(0x26, 0xA6, 0x9A)
    c.set_stroke_width(6)
    c.stroke_arc(80, 90, 55, math.radians(-225), math.radians(45))
    c.set_stroke_color(0xFF, 0xA7, 0x26)
    c.set_stroke_width(3)
    c.stroke_arc(230, 90, 55, math.radians(0), math.radians(270))
    c.set_stroke_color(0xE0, 0xE0, 0xE0)
    c.set_stroke_width(10)
    c.stroke_arc(155, 190, 35, math.radians(180), math.radians(360))


def scene_fill_arcs(c: Canvas) -> None:
    _bg(c)
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.fill_arc(90, 110, 70, math.radians(-90), math.radians(120))
    c.set_fill_color(0xEF, 0x53, 0x50, 180)
    c.fill_arc(230, 110, 70, math.radians(30), math.radians(330))


scene_fill_arcs._requires = {"fill_arc"}


def scene_lines(c: Canvas) -> None:
    _bg(c)
    c.set_stroke_color(0xE0, 0xE0, 0xE0)
    for i, w in enumerate([1, 2, 4, 8]):
        c.set_stroke_width(w)
        y = 30 + i * 30
        c.draw_line(20, y, 300, y)
    c.set_stroke_color(0x26, 0xA6, 0x9A)
    c.set_stroke_width(2)
    for i in range(8):                                 # radial fan
        a = math.radians(i * 22.5)
        c.draw_line(160, 190, 160 + 45 * math.cos(a), 190 - 45 * math.sin(a))


def scene_paths(c: Canvas) -> None:
    _bg(c)
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.fill_path([MoveTo(40, 120), LineTo(90, 30), LineTo(140, 120), Close()])
    c.set_stroke_color(0x26, 0xA6, 0x9A)
    c.set_stroke_width(3)
    c.draw_path([MoveTo(170, 110), QuadTo(230, 20, 290, 110)])
    c.set_stroke_color(0xE0, 0xE0, 0xE0)
    c.set_stroke_width(2)
    c.draw_path([MoveTo(40, 200),
                 CurveTo(90, 140, 150, 250, 200, 190),
                 ArcTo(30, 30, 0, False, True, 280, 200)])


scene_paths._requires = {"paths"}


def scene_gradients(c: Canvas) -> None:
    _bg(c)
    c.set_linear_gradient(20, 20, 300, 20, [
        GradientStop(0.0, 0x26, 0xA6, 0x9A),
        GradientStop(0.5, 0xFF, 0xA7, 0x26),
        GradientStop(1.0, 0xEF, 0x53, 0x50)])
    c.fill_rect(20, 20, 280, 70)
    c.set_radial_gradient(160, 165, 60, [
        GradientStop(0.0, 0xFF, 0xFF, 0xFF, 255),
        GradientStop(0.6, 0x42, 0xA5, 0xF5, 200),
        GradientStop(1.0, 0x42, 0xA5, 0xF5, 0)])
    c.fill_circle(160, 165, 60)


scene_gradients._requires = {"gradients"}


def scene_shadow_opacity(c: Canvas) -> None:
    _bg(c)
    c.set_shadow(4, 4, 8, (0, 0, 0, 180))
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.fill_round_rect(30, 30, 110, 70, 10)
    c.clear_shadow()
    c.set_opacity(0.5)
    c.set_fill_color(0xEF, 0x53, 0x50)
    c.fill_circle(230, 65, 45)
    c.set_opacity(1.0)
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.fill_rect(120, 140, 90, 60)


scene_shadow_opacity._requires = {"shadow", "opacity", "round_rect"}


def scene_transform_clip(c: Canvas) -> None:
    _bg(c)
    c.save()
    c.translate(80, 80)
    c.rotate(math.radians(30))
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.fill_rect(-40, -25, 80, 50)
    c.restore()
    c.save()
    c.translate(230, 80)
    c.scale(1.5, 0.75)
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.fill_circle(0, 0, 40)
    c.restore()
    c.save()
    c.clip_rect(60, 150, 200, 60)
    c.set_fill_color(0xEF, 0x53, 0x50)
    c.fill_circle(160, 180, 70)                        # clipped to band
    c.restore()


scene_transform_clip._requires = {"transforms"}


def scene_text(c: Canvas) -> None:
    """Text via the shared bitmap atlas when available (cross-backend
    glyph identity per [CXC-R-DRAW-FONT]); native text otherwise."""
    _bg(c)
    atlas = os.path.join(os.path.dirname(__file__), "font_atlas_data.json")
    if hasattr(c, "enable_bitmap_atlas") and os.path.isfile(atlas):
        c.enable_bitmap_atlas(atlas)
    c.set_fill_color(0xE0, 0xE0, 0xE0)
    c.set_font("sans-serif", 24, "bold")
    c.draw_text("ComposeUX", 160, 50, "center")
    c.set_font("sans-serif", 16, "regular")
    c.draw_text("left aligned", 20, 100, "left")
    c.draw_text("center aligned", 160, 130, "center")
    c.draw_text("right aligned", 300, 160, "right")
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.set_font("sans-serif", 12, "regular")
    c.draw_text("0123456789 -+.%", 160, 200, "center")
    if hasattr(c, "disable_bitmap_atlas"):
        c.disable_bitmap_atlas()


def scene_text_native(c: Canvas) -> None:
    """Native vector text from the BUNDLED IBM Plex faces — NO atlas.

    This is the [CXC-R-DRAW-FONT] M2 unlock proof: because every desktop
    backend loads the same Plex TTFs via Typeface.MakeFromFile, this
    scene must be pixel-identical across macOS and Linux/aarch64 (the
    M1 known-gap was fontconfig/CoreText resolving different faces).
    """
    _bg(c)
    c.set_fill_color(0xE0, 0xE0, 0xE0)
    c.set_font("sans-serif", 24, "bold")
    c.draw_text("IBM Plex Sans", 160, 44, "center")
    c.set_font("sans-serif", 16, "regular")
    c.draw_text("regular 16px — bundled TTF", 160, 78, "center")
    c.set_font("sans-serif", 16, "medium")
    c.draw_text("medium 16px", 160, 104, "center")
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.set_font("monospace", 14, "regular")
    c.draw_text("IBM Plex Mono 0123456789", 160, 136, "center")
    c.set_font("monospace", 14, "bold")
    c.draw_text("mono bold {[(=>)]}", 160, 162, "center")
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.set_font("sans-serif", 11, "regular")
    c.draw_text("pixel-identical on every desktop backend", 160, 200, "center")


scene_text_native._requires = {"vector_text"}


# ---------------------------------------------------------------------------
# Fill rule, path clip and group opacity ([CXC-R-DRAW-PRIMITIVES-EVIDENCE])
# Each scene is built from the test cases on its primitive's node and has a
# NEGATIVE control (the declared degradation) that must differ from it.
# Fills only, so the goldens are bit-exact across Skia builds.
# ---------------------------------------------------------------------------

def _square(x0: float, y0: float, x1: float, y1: float) -> list:
    """A closed square contour, clockwise in screen space."""
    return [MoveTo(x0, y0), LineTo(x1, y0), LineTo(x1, y1), LineTo(x0, y1),
            Close()]


def _circle_contour(cx: float, cy: float, r: float, n: int = 48) -> list:
    """A closed polygonal circle, wound the same way as _square."""
    cmds = [MoveTo(cx + r, cy)]
    for i in range(1, n):
        a = 2 * math.pi * i / n
        cmds.append(LineTo(cx + r * math.cos(a), cy + r * math.sin(a)))
    cmds.append(Close())
    return cmds


def ring_path(cx: float, cy: float, r_out: float, r_in: float) -> list:
    """Two concentric closed contours wound in the SAME direction."""
    return _circle_contour(cx, cy, r_out) + _circle_contour(cx, cy, r_in)


def star_path(cx: float, cy: float, r_out: float, r_in: float,
              points: int = 5) -> list:
    cmds = []
    for i in range(points * 2):
        r = r_out if i % 2 == 0 else r_in
        a = -math.pi / 2 + math.pi * i / points
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        cmds.append(MoveTo(x, y) if i == 0 else LineTo(x, y))
    cmds.append(Close())
    return cmds


def scene_fill_rule(c: Canvas) -> None:
    """[CXC-R-DRAW-FILL-RULE] test: the same ring under evenodd (hollow),
    nonzero (disc) and no rule (disc)."""
    _bg(c)
    ring = ring_path(0, 0, 45, 22)
    for x, rule in ((60, "evenodd"), (160, "nonzero"), (260, None)):
        c.save()
        c.translate(x, 120)
        c.set_fill_color(0x26, 0xA6, 0x9A)
        if rule is None:
            c.fill_path(ring)
        else:
            c.fill_path(ring, rule)
        c.restore()


def scene_clip_path(c: Canvas) -> None:
    """[CXC-R-DRAW-CLIP-PATH] test: a star clip over a filled rectangle; a
    nested second clip leaves only the intersection; after restore() the
    full rectangle draws again."""
    _bg(c)
    c.save()
    c.clip_path(star_path(80, 120, 70, 28))
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.fill_rect(0, 0, 160, 240)
    c.restore()
    c.save()
    c.clip_path(star_path(240, 100, 70, 28))
    c.clip_path(_circle_contour(240, 150, 55), "evenodd")
    c.set_fill_color(0x42, 0xA5, 0xF5)
    c.fill_rect(160, 0, 160, 240)
    c.restore()
    c.set_fill_color(0xEF, 0x53, 0x50)
    c.fill_rect(150, 215, 20, 20)                 # unclipped after restore


def scene_save_layer(c: Canvas) -> None:
    """[CXC-R-DRAW-SAVE-LAYER] test: two overlapping opaque rectangles of
    different colours inside save_layer(0.5): the lower one is NOT visible
    through the upper one in the overlap.  A nested layer multiplies."""
    _bg(c)
    c.save_layer(0.5)
    c.set_fill_color(0x26, 0xA6, 0x9A)
    c.fill_rect(30, 40, 120, 100)
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.fill_rect(90, 90, 120, 100)
    c.restore()
    c.save_layer(0.5)
    c.set_fill_color(0xEF, 0x53, 0x50)
    c.fill_rect(220, 30, 80, 80)
    c.save_layer(0.5)
    c.set_fill_color(0x42, 0xA5, 0xF5)
    c.fill_rect(240, 130, 60, 80)
    c.restore()
    c.restore()


def scene_fill_rule_degraded(c: Canvas) -> None:
    """Negative control: every ring filled nonzero (the degradation)."""
    _bg(c)
    ring = ring_path(0, 0, 45, 22)
    for x in (60, 160, 260):
        c.save()
        c.translate(x, 120)
        c.set_fill_color(0x26, 0xA6, 0x9A)
        c.fill_path(ring)
        c.restore()


def scene_clip_path_degraded(c: Canvas) -> None:
    """Negative control: each path clip replaced by its bounding box."""
    from .canvas import path_bounds
    _bg(c)

    def bbox_clip(cmds):
        x0, y0, x1, y1 = path_bounds(cmds)
        c.clip_rect(x0, y0, x1 - x0, y1 - y0)
    c.save()
    bbox_clip(star_path(80, 120, 70, 28))
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.fill_rect(0, 0, 160, 240)
    c.restore()
    c.save()
    bbox_clip(star_path(240, 100, 70, 28))
    bbox_clip(_circle_contour(240, 150, 55))
    c.set_fill_color(0x42, 0xA5, 0xF5)
    c.fill_rect(160, 0, 160, 240)
    c.restore()
    c.set_fill_color(0xEF, 0x53, 0x50)
    c.fill_rect(150, 215, 20, 20)


def scene_save_layer_degraded(c: Canvas) -> None:
    """Negative control: per-paint alpha instead of a layer."""
    _bg(c)
    c.set_fill_color(0x26, 0xA6, 0x9A, 128)
    c.fill_rect(30, 40, 120, 100)
    c.set_fill_color(0xFF, 0xA7, 0x26, 128)
    c.fill_rect(90, 90, 120, 100)
    c.set_fill_color(0xEF, 0x53, 0x50, 128)
    c.fill_rect(220, 30, 80, 80)
    c.set_fill_color(0x42, 0xA5, 0xF5, 64)
    c.fill_rect(240, 130, 60, 80)


def _seam_tile_fill(c: Canvas, begin, end, shader) -> None:
    """[CXC-R-DRAW-PATTERN-SHADER] test (1): one opaque rectangle filling
    the whole 10 x 10 cell, matrix rotate(30) * scale(1.37), filling a
    rectangle.  A seam pixel inside the rectangle is a failure."""
    import math
    _bg(c)
    begin(10, 10)
    c.set_fill_color(0xFF, 0xA7, 0x26)
    c.fill_rect(0, 0, 10, 10)
    h = end()
    co, si = math.cos(math.radians(30)), math.sin(math.radians(30))
    c.save()
    shader(h, 0.0, 0.0, [co * 1.37, si * 1.37, -si * 1.37, co * 1.37,
                         0.0, 0.0])
    c.fill_rect(20, 20, 280, 200)
    c.restore()


def scene_pattern_seam(c: Canvas) -> None:
    _seam_tile_fill(c, c.begin_pattern, c.end_pattern, c.set_pattern_shader)


def scene_pattern_seam_degraded(c: Canvas) -> None:
    """Negative control: the same fill through the ABC's declared
    degradation (one tile replay per cell): hairline seams."""
    _seam_tile_fill(c, lambda w, h: Canvas.begin_pattern(c, w, h),
                    lambda: Canvas.end_pattern(c),
                    lambda *a: Canvas.set_pattern_shader(c, *a))


def scene_pattern_circles(c: Canvas) -> None:
    """[CXC-R-DRAW-PATTERN-SHADER] test (2): a circle in a 10 x 10 cell,
    identity matrix: circle centres at the cell centres."""
    _bg(c)
    c.begin_pattern(10, 10)
    c.set_fill_color(0x42, 0xA5, 0xF5)
    c.fill_circle(5, 5, 3)
    h = c.end_pattern()
    c.save()
    c.set_pattern_shader(h, 0.0, 0.0, [1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
    c.fill_rect(20, 20, 280, 200)
    c.restore()


def _translucent_tile(c: Canvas):
    """A 12 x 12 tile whose content is partially transparent and
    anti-aliased: a circle at alpha 0xA0 and a rectangle at alpha 0x60 on
    fractional edges.  Unlike the opaque seam tile, every edge pixel here
    carries a premultiplied colour whose 8-bit rounding is visible, so a
    backend whose tile precision differs by platform cannot pass it."""
    c.begin_pattern(12, 12)
    c.set_fill_color(0x26, 0xA6, 0x9A, 0xA0)
    c.fill_circle(6, 6, 3.5)
    c.set_fill_color(0xEF, 0x53, 0x50, 0x60)
    c.fill_rect(1.5, 7.25, 9, 3)
    return c.end_pattern()


def scene_pattern_translucent(c: Canvas) -> None:
    """[CXC-R-DRAW-PATTERN-SHADER] tile-precision golden: the translucent
    anti-aliased tile, identity matrix.  Exact on every platform
    (rule-pattern-goldens-exact-every-platform): this is the case the
    Raspberry Pi 5 picture-shader tile (float precision) failed while the
    macOS one (8-bit) passed."""
    _bg(c)
    h = _translucent_tile(c)
    c.save()
    c.set_pattern_shader(h, 0.0, 0.0, [1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
    c.fill_rect(20, 20, 280, 200)
    c.restore()


def scene_pattern_translucent_xform(c: Canvas) -> None:
    """The same translucent tile under rotate(30) * scale(1.37) at a
    fractional cell origin: the tile is rasterised at device scale and
    sampled with filtering, so this pins the scaled tile path exactly."""
    _bg(c)
    h = _translucent_tile(c)
    co, si = math.cos(math.radians(30)), math.sin(math.radians(30))
    c.save()
    c.set_pattern_shader(h, 0.5, 0.25, [co * 1.37, si * 1.37, -si * 1.37,
                                        co * 1.37, 0.0, 0.0])
    c.fill_rect(20, 20, 280, 200)
    c.restore()


def scene_pattern_translucent_scaled(c: Canvas) -> None:
    """The translucent tile under a NON-INTEGER, UNROTATED scale(1.37) at a
    fractional cell origin.  The tile is rasterised at device scale and
    sampled with filtering exactly as under rotation, so this pins the
    scaled-but-axis-aligned path every scaled SVG pattern fill takes
    (patternTransform scale x the fit scale), which no other exact scene
    covers: the identity scenes never filter, the xform scene also
    rotates."""
    _bg(c)
    h = _translucent_tile(c)
    c.save()
    c.set_pattern_shader(h, 0.5, 0.25, [1.37, 0.0, 0.0, 1.37, 0.0, 0.0])
    c.fill_rect(20, 20, 280, 200)
    c.restore()


#: golden scene -> its degraded negative control
NEGATIVE_CONTROLS = {
    "fill_rule": scene_fill_rule_degraded,
    "clip_path": scene_clip_path_degraded,
    "save_layer": scene_save_layer_degraded,
    "pattern_seam": scene_pattern_seam_degraded,
}


# ---------------------------------------------------------------------------
# SVG scenes ([SPEC:CXC-SVG] [CXC-SVG-C1]/[CXC-SVG-C7]) — an SVG document
# rendered THROUGH the contract (render/svg decomposes it to primitives),
# so the same golden-verified pixels appear on every backend that has the
# primitives.  The "simple" scene uses only rects/circles/lines (CYD
# renders it now); the "complex" scene uses paths/transforms/gradients
# (SKIP on the CYD subset until M5 — degradation, not a crash).
# ---------------------------------------------------------------------------

_SVG_SIMPLE = """<svg xmlns="http://www.w3.org/2000/svg" width="320"
  height="240" viewBox="0 0 320 240">
  <rect x="0" y="0" width="320" height="240" fill="#1e1e2e"/>
  <rect x="20" y="20" width="120" height="80" fill="#26a69a"/>
  <rect x="180" y="30" width="110" height="70" rx="14" fill="none"
    stroke="#ffa726" stroke-width="4"/>
  <circle cx="80" cy="170" r="45" fill="#42a5f5"/>
  <circle cx="230" cy="170" r="45" fill="none" stroke="#ef5350"
    stroke-width="6"/>
  <line x1="20" y1="120" x2="300" y2="120" stroke="#e0e0e0"
    stroke-width="2"/>
</svg>"""

_SVG_COMPLEX = """<svg xmlns="http://www.w3.org/2000/svg" width="320"
  height="240" viewBox="0 0 320 240">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="#26a69a"/>
      <stop offset="0.5" stop-color="#ffa726"/>
      <stop offset="1" stop-color="#ef5350"/>
    </linearGradient>
    <radialGradient id="r" cx="0.5" cy="0.5" r="0.5">
      <stop offset="0" stop-color="#ffffff"/>
      <stop offset="1" stop-color="#42a5f5" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect x="0" y="0" width="320" height="240" fill="#1e1e2e"/>
  <rect x="20" y="18" width="280" height="46" fill="url(#g)"/>
  <path d="M30 150 L80 90 L130 150 Z" fill="#ffa726"/>
  <path d="M150 150 Q210 70 270 150" fill="none" stroke="#26a69a"
    stroke-width="3"/>
  <path d="M40 210 C90 160 150 220 200 190" fill="none" stroke="#e0e0e0"
    stroke-width="2"/>
  <g transform="translate(250,175) rotate(20)">
    <rect x="-30" y="-20" width="60" height="40" fill="#ab47bc"
      opacity="0.85"/>
  </g>
  <circle cx="160" cy="150" r="42" fill="url(#r)"/>
  <ellipse cx="70" cy="200" rx="24" ry="14" fill="#5d2f38"
    stroke="#c98f9a" stroke-width="1.5"/>
</svg>"""


def _svg_scene(source: str):
    def draw(c: Canvas) -> None:
        from .svg import SvgDocument, render_svg
        from .widget import Rect
        doc = SvgDocument.from_string(source)
        render_svg(c, doc, Rect(0, 0, SCENE_W, SCENE_H), fit="stretch")
    return draw


scene_svg_simple = _svg_scene(_SVG_SIMPLE)
scene_svg_complex = _svg_scene(_SVG_COMPLEX)


SCENES: List[Scene] = [
    Scene("rects", scene_rects),
    Scene("round_rects", scene_round_rects, frozenset({"round_rect"})),
    Scene("circles", scene_circles),
    Scene("arcs", scene_arcs),
    Scene("fill_arcs", scene_fill_arcs, frozenset({"fill_arc"})),
    Scene("lines", scene_lines),
    Scene("paths", scene_paths, frozenset({"paths"})),
    Scene("gradients", scene_gradients, frozenset({"gradients"})),
    Scene("shadow_opacity", scene_shadow_opacity,
          frozenset({"shadow", "opacity", "round_rect"})),
    Scene("transform_clip", scene_transform_clip, frozenset({"transforms"})),
    Scene("text", scene_text),
    Scene("text_native", scene_text_native, frozenset({"vector_text"})),
    Scene("fill_rule", scene_fill_rule, frozenset({"paths", "fill_rule"})),
    Scene("clip_path", scene_clip_path, frozenset({"paths", "clip_path"})),
    Scene("save_layer", scene_save_layer, frozenset({"save_layer"})),
    Scene("pattern_seam", scene_pattern_seam, frozenset({"pattern_shader"}),
          exact=True),
    Scene("pattern_circles", scene_pattern_circles,
          frozenset({"pattern_shader"}), exact=True),
    Scene("pattern_translucent", scene_pattern_translucent,
          frozenset({"pattern_shader"}), exact=True),
    Scene("pattern_translucent_xform", scene_pattern_translucent_xform,
          frozenset({"pattern_shader"}), exact=True),
    Scene("pattern_translucent_scaled", scene_pattern_translucent_scaled,
          frozenset({"pattern_shader"}), exact=True),
    Scene("svg_simple", scene_svg_simple),
    Scene("svg_complex", scene_svg_complex,
          frozenset({"paths", "transforms", "gradients", "opacity"})),
]

GOLDEN_DIR = os.path.join(os.path.dirname(__file__), "conformance_golden")
#: platform goldens live in GOLDEN_DIR/<this>/<platform key>/
PLATFORM_GOLDEN_SUBDIR = "platform"
#: keys a platform golden's diagnosis must carry
DIAGNOSIS_KEYS = ("scene", "platform_key", "platform_golden_sha256",
                  "default_golden_sha256", "differing_pixels", "diff_image",
                  "cause", "evidence", "ratified_by")


def _skia_python_version() -> str:
    try:
        import importlib.metadata
        return importlib.metadata.version("skia-python")
    except Exception:  # not installed as a distribution: ask the module
        import skia
        return skia.__version__


def platform_key() -> str:
    """This host's golden key: OS, machine architecture, skia-python version
    -- the three things a Skia rasteriser build is identified by here."""
    return (f"{platform.system().lower()}-{platform.machine().lower()}"
            f"-skia-python-{_skia_python_version()}")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _refusal(golden_dir: str, scene_name: str, key: str,
             pdir: str, pgolden: str) -> Optional[str]:
    """Why the platform golden *pgolden* is NOT admitted, or None."""
    default = os.path.join(golden_dir, f"{scene_name}.png")
    diag_path = os.path.join(pdir, f"{scene_name}.diagnosis.json")
    diff_path = os.path.join(pdir, f"{scene_name}.diff.png")
    if not os.path.isfile(default):
        return "no default golden to diagnose against"
    if not os.path.isfile(diag_path):
        return f"no diagnosis file beside it ({scene_name}.diagnosis.json)"
    if not os.path.isfile(diff_path):
        return f"no diff image beside it ({scene_name}.diff.png)"
    try:
        with open(diag_path) as fh:
            diag = json.load(fh)
    except (OSError, ValueError) as exc:
        return f"diagnosis unreadable: {exc}"
    if not isinstance(diag, dict):
        return "diagnosis is not a JSON object"
    missing = [k for k in DIAGNOSIS_KEYS if k not in diag]
    if missing:
        return f"diagnosis lacks {', '.join(missing)}"
    for k in ("cause", "ratified_by"):
        if not str(diag[k]).strip():
            return f"diagnosis {k} is empty"
    if not diag["evidence"]:
        return "diagnosis evidence is empty"
    if diag["scene"] != scene_name:
        return f"diagnosis scene is {diag['scene']!r}, not {scene_name!r}"
    if diag["platform_key"] != key:
        return f"diagnosis platform_key is {diag['platform_key']!r}, not {key!r}"
    if diag["diff_image"] != f"{scene_name}.diff.png":
        return f"diagnosis diff_image is {diag['diff_image']!r}"
    if diag["platform_golden_sha256"] != _sha256(pgolden):
        return "diagnosis platform_golden_sha256 does not match the golden"
    if diag["default_golden_sha256"] != _sha256(default):
        return ("diagnosis default_golden_sha256 does not match the default "
                "golden (regenerated since the diagnosis?)")
    measured = _differing_pixels(default, pgolden)
    if diag["differing_pixels"] != measured:
        return (f"diagnosis differing_pixels is {diag['differing_pixels']}, "
                f"measured {measured}")
    from PIL import Image
    try:
        with Image.open(diff_path) as d, Image.open(default) as g:
            if d.size != g.size:
                return f"diff image is {d.size}, golden is {g.size}"
            marked = d.size[0] * d.size[1] - d.convert("L").histogram()[0]
    except OSError as exc:
        return f"diff image unreadable: {exc}"
    if marked != measured:
        return (f"diff image marks {marked} px, the goldens differ in "
                f"{measured}")
    return None


def resolve_golden(golden_dir: str, scene_name: str,
                   key: Optional[str] = None
                   ) -> Tuple[str, str, Optional[str]]:
    """Return (golden path, source, refusal) for *scene_name* on *key*
    (default: this host's ``platform_key()``).

    source is ``"default"`` or ``"platform/<key>"``.  refusal is None when
    the returned golden may be used; otherwise it names why the platform
    golden for this key was refused (the path is then the refused file and
    the caller must FAIL the scene, not fall back)."""
    key = platform_key() if key is None else key
    default = os.path.join(golden_dir, f"{scene_name}.png")
    pdir = os.path.join(golden_dir, PLATFORM_GOLDEN_SUBDIR, key)
    pgolden = os.path.join(pdir, f"{scene_name}.png")
    if not os.path.isfile(pgolden):
        return default, "default", None
    return (pgolden, f"{PLATFORM_GOLDEN_SUBDIR}/{key}",
            _refusal(golden_dir, scene_name, key, pdir, pgolden))


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def render_scene(canvas: Canvas, scene: Scene) -> None:
    canvas.create_surface(SCENE_W, SCENE_H)
    scene.draw(canvas)
    canvas.present()


def generate_goldens(golden_dir: str = GOLDEN_DIR) -> List[str]:
    """Render every scene through the reference (Skia raster) backend."""
    from .skia_backend import SkiaCanvas
    os.makedirs(golden_dir, exist_ok=True)
    paths = []
    for scene in SCENES:
        c = SkiaCanvas()
        render_scene(c, scene)
        out = os.path.join(golden_dir, f"{scene.name}.png")
        c.save_png(out)
        paths.append(out)
    return paths


def _differing_pixels(golden_png: str, test_png: str) -> int:
    """Count pixels whose RGBA differs AT ALL between two PNGs (a size
    mismatch counts every pixel of the larger image)."""
    from PIL import Image, ImageChops
    with Image.open(golden_png) as a, Image.open(test_png) as b:
        a, b = a.convert("RGBA"), b.convert("RGBA")
        if a.size != b.size:
            return max(a.size[0] * a.size[1], b.size[0] * b.size[1])
        diff = ImageChops.difference(a, b)
        # a pixel differs when ANY channel differs: max over the bands
        bands = diff.split()
        m = bands[0]
        for band in bands[1:]:
            m = ImageChops.lighter(m, band)
        return a.size[0] * a.size[1] - m.histogram()[0]


_host_platform_key = platform_key  # verify_backend's parameter shadows it


def verify_backend(canvas_factory: Callable[[], Canvas],
                   capabilities: set = CAP_FULL,
                   golden_dir: str = GOLDEN_DIR,
                   out_dir: str | None = None,
                   near_match_gate: float = 99.9,
                   scenes: Optional[List[Scene]] = None,
                   platform_key: Optional[str] = None) -> Dict[str, dict]:
    """Render every scene through *canvas_factory* and pixel-diff against
    goldens.  Returns {scene: {status, stats}}.  A backend that cannot
    save_png must expose read-back another way (CYD uses its capture path).

    A scene flagged ``exact`` passes only when the render is pixel-identical
    to its golden (``differing_pixels == 0``); every other scene passes at
    ``near_match_pct >= near_match_gate``.  *scenes* defaults to SCENES.

    Each scene's golden is ``resolve_golden(golden_dir, scene, platform_key)``
    (*platform_key* defaults to this host's); the result's ``golden`` names
    which one was used.  A refused platform golden FAILS the scene with the
    reason in ``refused``.  A scene with no golden at all (no default and no
    admitted platform golden) FAILS too, with the missing path in
    ``missing_golden``: a scene compared against nothing is not verified.
    """
    key = _host_platform_key() if platform_key is None else platform_key
    sys.path.insert(0, os.path.join(os.path.dirname(__file__),
                                    os.pardir, os.pardir, "scripts"))
    try:
        from pixel_comparison import pixel_equivalency  # noqa: E402
    except ImportError as exc:
        raise ImportError(
            "verify_backend needs python/scripts/pixel_comparison.py and the "
            "golden images from a ComposeIO source checkout; neither is part "
            "of the composeio distribution") from exc

    import tempfile
    out_dir = out_dir or tempfile.mkdtemp(prefix="cxc_conformance_")
    os.makedirs(out_dir, exist_ok=True)
    results: Dict[str, dict] = {}

    for scene in (SCENES if scenes is None else scenes):
        missing = scene.requires - capabilities
        if missing:
            results[scene.name] = {"status": "SKIP",
                                   "missing": sorted(missing)}
            continue
        golden, source, refused = resolve_golden(golden_dir, scene.name, key)
        if refused is not None:
            results[scene.name] = {"status": "FAIL", "exact": scene.exact,
                                   "golden": source, "golden_path": golden,
                                   "refused": refused}
            continue
        if not os.path.isfile(golden):
            # nothing to compare against = not verified: FAIL, never a pass
            results[scene.name] = {"status": "FAIL", "exact": scene.exact,
                                   "golden": source, "golden_path": golden,
                                   "missing_golden": golden}
            continue
        c = canvas_factory()
        render_scene(c, scene)
        test_png = os.path.join(out_dir, f"{scene.name}.png")
        c.save_png(test_png)
        scene_out = os.path.join(out_dir, scene.name)
        stats = pixel_equivalency(golden, test_png, output_dir=scene_out)
        differing = _differing_pixels(golden, test_png)
        if scene.exact:
            ok = differing == 0
        else:
            ok = stats["near_match_pct"] >= near_match_gate
        results[scene.name] = {"status": "PASS" if ok else "FAIL",
                               "exact": scene.exact,
                               "golden": source,
                               "golden_path": golden,
                               "differing_pixels": differing,
                               "near_match_pct": stats["near_match_pct"],
                               "max_delta": stats["max_delta"],
                               "artifacts": scene_out}
    return results


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--generate", action="store_true",
                    help="(re)generate golden images from the Skia reference")
    ap.add_argument("--verify", action="store_true",
                    help="verify the Skia raster backend against goldens")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--golden-dir", default=GOLDEN_DIR,
                    help="golden directory to verify against (default: the "
                         "packaged conformance_golden/)")
    args = ap.parse_args(argv)

    if args.generate:
        for p in generate_goldens():
            print(f"golden: {p}")
        return 0

    # default / --verify: self-check the reference backend
    from .skia_backend import SkiaCanvas
    print(f"# platform key: {platform_key()}")
    results = verify_backend(SkiaCanvas, CAP_FULL, golden_dir=args.golden_dir,
                             out_dir=args.out_dir)
    failed = 0
    for name, r in results.items():
        line = f"  {name:16s} {r['status']}"
        if "near_match_pct" in r:
            line += f"  near-match={r['near_match_pct']:.2f}%  max_delta={r['max_delta']}"
            if r.get("exact"):
                line += f"  exact: differing_pixels={r['differing_pixels']}"
        if r.get("golden", "default") != "default":
            line += f"  golden={r['golden']}"
        if "refused" in r:
            line += f"  refused platform golden: {r['refused']}"
        if "missing_golden" in r:
            line += f"  no golden: {r['missing_golden']}"
        if r["status"] == "FAIL":
            failed += 1
        print(line)
    print(f"\n{'FAIL' if failed else 'PASS'}: "
          f"{len(results) - failed}/{len(results)} scenes conformant")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
