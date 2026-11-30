"""
ComposeUX Render Engine - Platform-Independent Drawing Contract (Layer 1)

Spec: [CXC-R-DRAW-CONTRACT]

Every platform backend (Skia, Canvas 2D, ESP32 framebuffer) implements this
abstract interface. Widget code draws against this contract and never imports
a platform-specific rendering library directly.

All coordinates are in logical pixels. The backend handles DPI scaling.
Angles are in radians. Colors are RGBA 0-255.
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Value types used across the contract
# ---------------------------------------------------------------------------

@dataclass
class Size:
    width: float
    height: float


@dataclass
class TextMetrics:
    width: float
    height: float
    ascent: float
    descent: float


@dataclass
class GradientStop:
    """A color stop in a gradient.  offset is 0.0-1.0."""
    offset: float
    r: int
    g: int
    b: int
    a: int = 255


# Path command types used by draw_path / fill_path
@dataclass
class MoveTo:
    x: float
    y: float


@dataclass
class LineTo:
    x: float
    y: float


@dataclass
class CurveTo:
    """Cubic bezier."""
    cp1x: float
    cp1y: float
    cp2x: float
    cp2y: float
    x: float
    y: float


@dataclass
class QuadTo:
    """Quadratic bezier (SVG Q command)."""
    x1: float
    y1: float
    x: float
    y: float


@dataclass
class ArcTo:
    """Elliptical arc (SVG A command)."""
    rx: float
    ry: float
    rotation: float   # x-axis rotation in degrees
    large_arc: bool
    sweep: bool
    x: float
    y: float


@dataclass
class Close:
    pass


PathCommand = MoveTo | LineTo | CurveTo | QuadTo | ArcTo | Close


# ---------------------------------------------------------------------------
# Fill rules, path bounds and one-time contract warnings
# ([CXC-R-DRAW-FILL-RULE] [CXC-R-DRAW-CLIP-PATH] [CXC-R-DRAW-SAVE-LAYER])
# ---------------------------------------------------------------------------

FILL_NONZERO = "nonzero"
FILL_EVENODD = "evenodd"
FILL_RULES = (FILL_NONZERO, FILL_EVENODD)

_contract_log = logging.getLogger("composeio.render.canvas")
_contract_warned: set = set()


def warn_once(key: str, message: str) -> None:
    """Log *message* once per process for *key* (the contract's
    "warns once per process" rule).  Never raises."""
    if key in _contract_warned:
        return
    _contract_warned.add(key)
    _contract_log.warning("[CXC-R-DRAW] %s", message)


def warn_degraded(primitive: str, message: str) -> None:
    """The one-time warning a degrading backend emits for *primitive*."""
    warn_once(f"degraded:{primitive}", message)


def normalize_fill_rule(rule: Any) -> str:
    """Return ``"nonzero"`` or ``"evenodd"``.  Any other value is a caller
    error: it is treated as ``nonzero`` with a one-time warning."""
    if rule == FILL_NONZERO or rule == FILL_EVENODD:
        return rule
    if isinstance(rule, str) and rule.strip().lower() in FILL_RULES:
        return rule.strip().lower()
    warn_once("invalid-fill-rule",
              f"fill rule {rule!r} is not nonzero/evenodd; using nonzero")
    return FILL_NONZERO


def clamp_layer_alpha(alpha: Any) -> float:
    """``save_layer`` alpha: clamped to 0.0 - 1.0; a non-numeric value is
    treated as 1.0 with a one-time warning."""
    try:
        a = float(alpha)
    except (TypeError, ValueError):
        warn_once("invalid-layer-alpha",
                  f"save_layer alpha {alpha!r} is not numeric; using 1.0")
        return 1.0
    if a != a:                                          # NaN
        warn_once("invalid-layer-alpha",
                  "save_layer alpha is NaN; using 1.0")
        return 1.0
    return 0.0 if a < 0.0 else 1.0 if a > 1.0 else a


def path_bounds(commands: List["PathCommand"]
                ) -> Tuple[float, float, float, float]:
    """Conservative (x0, y0, x1, y1) over every coordinate of *commands*
    (control points included).  An arc contributes its end point and a box
    of its radii around it, so the result always contains the arc.  Empty
    input returns (0, 0, 0, 0)."""
    xs: List[float] = []
    ys: List[float] = []
    for cmd in commands:
        if isinstance(cmd, (MoveTo, LineTo)):
            xs.append(cmd.x); ys.append(cmd.y)
        elif isinstance(cmd, CurveTo):
            xs += [cmd.cp1x, cmd.cp2x, cmd.x]
            ys += [cmd.cp1y, cmd.cp2y, cmd.y]
        elif isinstance(cmd, QuadTo):
            xs += [cmd.x1, cmd.x]
            ys += [cmd.y1, cmd.y]
        elif isinstance(cmd, ArcTo):
            r = max(abs(cmd.rx), abs(cmd.ry))
            xs += [cmd.x - 2 * r, cmd.x + 2 * r]
            ys += [cmd.y - 2 * r, cmd.y + 2 * r]
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


# ---------------------------------------------------------------------------
# Abstract drawing canvas
# ---------------------------------------------------------------------------

class Canvas(ABC):
    """Platform-independent drawing surface.

    Implements the full Layer 1 drawing primitive contract defined in
    [CXC-R-DRAW-CONTRACT].  A concrete backend (Skia, Canvas 2D, framebuffer)
    subclasses this and translates every call to platform-specific API.
    """

    # -- Geometry -----------------------------------------------------------

    @abstractmethod
    def fill_rect(self, x: float, y: float, w: float, h: float) -> None:
        """Filled rectangle using current fill style."""

    @abstractmethod
    def stroke_rect(self, x: float, y: float, w: float, h: float) -> None:
        """Outlined rectangle using current stroke style."""

    @abstractmethod
    def fill_round_rect(self, x: float, y: float, w: float, h: float,
                        radius: float) -> None:
        """Rounded filled rectangle."""

    @abstractmethod
    def stroke_round_rect(self, x: float, y: float, w: float, h: float,
                          radius: float) -> None:
        """Outlined rounded rectangle using current stroke style."""

    @abstractmethod
    def fill_circle(self, cx: float, cy: float, r: float) -> None:
        """Filled circle."""

    @abstractmethod
    def stroke_circle(self, cx: float, cy: float, r: float) -> None:
        """Circle outline."""

    @abstractmethod
    def fill_arc(self, cx: float, cy: float, r: float,
                 start_angle: float, end_angle: float) -> None:
        """Filled arc sector (pie slice). Angles in radians."""

    @abstractmethod
    def stroke_arc(self, cx: float, cy: float, r: float,
                   start_angle: float, end_angle: float) -> None:
        """Arc outline. Angles in radians."""

    @abstractmethod
    def draw_line(self, x1: float, y1: float,
                  x2: float, y2: float) -> None:
        """Line segment using current stroke style."""

    @abstractmethod
    def draw_path(self, commands: List[PathCommand]) -> None:
        """Stroked arbitrary path."""

    @abstractmethod
    def fill_path(self, commands: List[PathCommand],
                  rule: str = FILL_NONZERO) -> None:
        """Filled arbitrary path under *rule* ([CXC-R-DRAW-FILL-RULE]).

        ``rule`` is ``"nonzero"`` (the default, so every call site that
        passes no rule keeps its behaviour) or ``"evenodd"``.  Any other
        value is a caller error: treat it as ``nonzero`` and warn once per
        process.  A backend that cannot honour the rule fills with its
        native rule and warns once per process
        ([CXC-R-DRAW-PRIMITIVES-ENVELOPE])."""

    # -- Style State --------------------------------------------------------

    @abstractmethod
    def set_fill_color(self, r: int, g: int, b: int, a: int = 255) -> None:
        """Set the current fill color (RGBA 0-255)."""

    @abstractmethod
    def set_stroke_color(self, r: int, g: int, b: int, a: int = 255) -> None:
        """Set the current stroke color (RGBA 0-255)."""

    @abstractmethod
    def set_stroke_width(self, w: float) -> None:
        """Set the current stroke width in logical pixels."""

    @abstractmethod
    def set_linear_gradient(self, x1: float, y1: float,
                            x2: float, y2: float,
                            stops: List[GradientStop]) -> None:
        """Set a linear gradient as fill style."""

    @abstractmethod
    def set_radial_gradient(self, cx: float, cy: float, r: float,
                            stops: List[GradientStop]) -> None:
        """Set a radial gradient as fill style."""

    @abstractmethod
    def set_shadow(self, offset_x: float, offset_y: float,
                   blur: float,
                   color: Tuple[int, int, int, int]) -> None:
        """Configure drop shadow for subsequent draws."""

    @abstractmethod
    def clear_shadow(self) -> None:
        """Remove any active drop shadow."""

    @abstractmethod
    def set_opacity(self, a: float) -> None:
        """Global opacity multiplier (0.0 - 1.0)."""

    # -- Transform & Clip ---------------------------------------------------

    @abstractmethod
    def save(self) -> None:
        """Push graphics state (style + transform)."""

    @abstractmethod
    def restore(self) -> None:
        """Pop graphics state.  Also closes the innermost open
        ``save_layer`` and composites it ([CXC-R-DRAW-SAVE-LAYER])."""

    def save_layer(self, alpha: float) -> None:
        """Push graphics state AND begin a group that composites as ONE
        unit at *alpha* on the matching ``restore()``
        ([CXC-R-DRAW-SAVE-LAYER]).  Overlapping children inside the group
        do not show through each other during a fade.

        This concrete body is the DECLARED DEGRADATION
        ([CXC-R-DRAW-PRIMITIVES-ENVELOPE]) inherited by every backend that
        has not implemented offscreen layers: ``save()`` followed by
        per-paint alpha via ``set_opacity``, with a one-time warning.
        Overlapping children then bleed through each other during a fade;
        non-overlapping content is identical.  (The per-paint alpha relies
        on ``save()``/``restore()`` covering the opacity style state, as
        the contract's ``save()`` says; the generic default cannot read
        the current opacity, so nested degraded layers do not multiply.)
        The Skia backend overrides this with a real layer."""
        warn_degraded("save_layer",
                      "group opacity degraded to per-paint alpha")
        a = clamp_layer_alpha(alpha)
        self.save()
        if a < 1.0:
            self.set_opacity(a)

    @abstractmethod
    def translate(self, dx: float, dy: float) -> None:
        """Translate the origin."""

    @abstractmethod
    def rotate(self, angle: float) -> None:
        """Rotate around the current origin (radians)."""

    @abstractmethod
    def scale(self, sx: float, sy: float) -> None:
        """Scale the coordinate system."""

    @abstractmethod
    def clip_rect(self, x: float, y: float, w: float, h: float) -> None:
        """Restrict drawing to the given rectangle."""

    @abstractmethod
    def clip_round_rect(self, x: float, y: float, w: float, h: float,
                        radius: float) -> None:
        """Restrict drawing to a rounded rectangle."""

    def clip_path(self, commands: List[PathCommand],
                  rule: str = FILL_NONZERO) -> None:
        """Intersect the clip with the interior of *commands* under *rule*
        ([CXC-R-DRAW-CLIP-PATH]), interpreted in the CURRENT transform like
        ``clip_rect``.  The clip lasts until the enclosing ``restore()``
        and only ever narrows.  An EMPTY command list (or a zero-area path)
        is an EMPTY clip: nothing draws until ``restore()``.

        This concrete body is the DECLARED DEGRADATION
        ([CXC-R-DRAW-PRIMITIVES-ENVELOPE]) inherited by every backend that
        has not implemented path clips: ``clip_rect`` to the path's
        bounding box, with a one-time warning (the behaviour an SVG
        clipPath had before this primitive existed).  The box is taken in
        the current user space and handed to ``clip_rect``, which applies
        the current transform; under translate/scale that is exactly the
        device-space bounding box.  The Skia backend overrides this with a
        real anti-aliased path clip."""
        warn_degraded("clip_path", "path clip degraded to its bounding box")
        normalize_fill_rule(rule)
        x0, y0, x1, y1 = path_bounds(commands)
        if x1 <= x0 or y1 <= y0:
            self.clip_rect(0.0, 0.0, 0.0, 0.0)          # empty clip
            return
        self.clip_rect(x0, y0, x1 - x0, y1 - y0)

    # -- Text ---------------------------------------------------------------

    def set_font_scale(self, scale: float) -> None:
        """Set a global font-size MULTIPLIER applied at set_font time
        ([CXC-ICP-S2-FONTSCALE], console personalization).  Default 1.0.

        Part of the contract so a personalized console scales identically on
        every backend; a backend that has not implemented it (or the CYD C++
        canvas, whose set_opacity/decode_image set the no-op-stub precedent)
        simply ignores the multiplier.  The default here is a no-op so every
        non-console scene is byte-identical."""

    @abstractmethod
    def set_font(self, family: str, size: float,
                 weight: str = "regular") -> None:
        """Set the current font.  weight: regular | medium | bold."""

    @abstractmethod
    def draw_text(self, text: str, x: float, y: float,
                  align: str = "left") -> None:
        """Draw text at position.  align: left | center | right."""

    @abstractmethod
    def measure_text(self, text: str) -> TextMetrics:
        """Measure text with the current font."""

    # -- Image --------------------------------------------------------------

    @abstractmethod
    def draw_image(self, image_handle: Any, x: float, y: float,
                   w: float, h: float) -> None:
        """Draw a previously loaded image scaled to the destination rect."""

    @abstractmethod
    def load_image(self, uri: str) -> Any:
        """Load and decode an image. Returns an opaque handle."""

    @abstractmethod
    def decode_image(self, data: bytes) -> Any:
        """Decode raw image bytes (PNG/JPEG) to a backend image handle.

        Promoted to the contract 2026-07-06 ([CXC-R-DRAW] change record):
        the engine AssetManager fetches bytes itself (doc:// documents,
        bus:// payloads) and needs the Layer-1 codec without a URI —
        'asset decoding' is a Layer-1 responsibility per [CXC-R-ARCH].
        Returns None when the bytes are not a decodable image (the widget
        renders its fallback; the screen is never broken).
        """

    # -- Surface ------------------------------------------------------------

    @abstractmethod
    def create_surface(self, width: int, height: int) -> None:
        """Create the drawing surface (window, canvas, framebuffer)."""

    @abstractmethod
    def present(self) -> None:
        """Flush drawing commands to the display."""

    def present_partial(self, rects: List[Tuple[float, float, float, float]]) -> None:
        """Flush ONLY the given damaged sub-rectangles to the display
        ([CXC-R-DRAW-DAMAGE], promoted to the contract 2026-07-20).

        The engine's dirty-region path presents the union of what actually
        changed instead of the whole surface — a keystroke blits only the
        composer field.  Each rect is ``(x, y, w, h)`` in logical pixels.

        This is a CONCRETE default, not an abstractmethod: a backend that
        cannot present sub-regions inherits a correct (if unoptimized)
        full-surface ``present()``, so the damage INFO flows generically
        through the engine while each backend implements as much of the
        partial path as its hardware allows.  A raster/PNG backend has
        nothing to flush; a windowed backend overrides to update only the
        damaged texture sub-rect; an ESP32 framebuffer overrides to push
        only the dirty window over SPI (its single biggest refresh win)."""
        self.present()

    @abstractmethod
    def get_surface_size(self) -> Size:
        """Return the current surface size in logical pixels."""
