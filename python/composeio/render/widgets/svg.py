"""
ComposeUX SVG Widget ([SPEC:CXC-SVG] [CXC-SVG-WIDGET])

Renders an SVG referenced as `src: doc://…/x.svg`, `bus://assets/…/x.svg`,
or `file://…` through the engine AssetManager ([CXC-R-ENGINE-ASSETS]),
scaled to its rect with Image-style fit modes (contain | cover | stretch).
The SVG is DECOMPOSED to the Canvas contract (render/svg/), so it draws
crisp at any scale on every backend — a stylized "Red Alert", a Mermaid /
Graphviz diagram, matplotlib output ([CXC-SVG-INTENT]).

A bound `src` swaps the graphic reactively ([SPEC:CXC-BIND] [CXC-SVG-C3]);
publishing a new URI to the bound namespace re-fetches and re-parses.

Diagram pan/zoom ([CXC-SVG-C6], the DiagramView variant): set
`pan_zoom: true` to make the widget interactive — scroll/pinch zooms about
the cursor, drag pans.  The view transform is pure state (offset + scale),
so a given (offset, scale) renders deterministically.  The upstream
Mermaid/Graphviz -> SVG diagram SERVICE ([CXC-SVG-C5]) is a Node hub
workload (out of this Python render engine); this widget is its universal
consumer — point `src` at the `doc://diagrams/{id}.svg` it produces.

Native SMIL animation ([CXC-SVG-WIDGET-CLOCK]): when the loaded document
has at least one surviving animation ([CXC-SVG-SMIL]) the widget registers
with the engine clock (the clocked-widget registry the Lottie widget uses),
computes its document time T on every tick (a pure function of the logical
clock, [CXC-SVG-SMIL-EVAL]) and requests a redraw ONLY when the evaluated
animation values differ from the set it last drew.  A static document never
registers and costs nothing per frame.  Bindable: `src`, `playing`,
`speed`, `reduced_motion` (shows `reduced_motion_src`, or `src` frozen at
T = 0 when that is absent).  The bus carries state; the widget owns time.
"""

from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

from ..canvas import Canvas, Size
from ..svg import SvgDocument, SvgError, render_svg
from ..svg.smil import evaluate
from ..widget import Constraints, Rect, Widget

logger = logging.getLogger("composeio.render.svg")

# Document failure ([CXC-SVG-DOC-FAILURE]) on the common error namespace
# ([SPEC:CXC-ERR-NAMESPACE]): codes from the v1 seed set [CXC-ERR-SEED-V1]
# (this widget allocates none): (code, class bit, severity, fmi).
ERR_CONFIG_INVALID = (0x20, 1 << 1, "critical", 13)      # unparsable
ERR_DEPENDENCY_MISSING = (0x60, 1 << 5, "warning", 31)   # unfetchable

# Parse cache ([CXC-SVG-SMIL] parse-time): a document is parsed ONCE per
# (source, content hash); a re-fetch of unchanged bytes reuses the tree and
# its validated animation list.
_PARSE_CACHE: "OrderedDict[Tuple[str, str], SvgDocument]" = OrderedDict()
_PARSE_CACHE_MAX = 32


def parse_cached(src: str, data: bytes) -> SvgDocument:
    """Parse *data* (fetched from *src*) once per (src, sha256(data))."""
    key = (src, hashlib.sha256(data).hexdigest())
    doc = _PARSE_CACHE.get(key)
    if doc is not None:
        _PARSE_CACHE.move_to_end(key)
        return doc
    doc = SvgDocument.from_bytes(data)
    _PARSE_CACHE[key] = doc
    while len(_PARSE_CACHE) > _PARSE_CACHE_MAX:
        _PARSE_CACHE.popitem(last=False)
    return doc


def _bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


class SvgWidget(Widget):
    """Vector graphic from an SVG asset, decomposed to Canvas primitives."""

    def __init__(self, widget_id: str, *,
                 src: str = "",
                 width: float = 200,
                 height: float = 200,
                 fit: str = "contain",
                 pan_zoom: Any = False,
                 default_font_family: str = "",
                 playing: Any = True,
                 speed: Any = 1.0,
                 reduced_motion: Any = False,
                 reduced_motion_src: Any = None,
                 **kwargs: Any) -> None:
        # state exists BEFORE super().__init__ so property setters invoked
        # via base-class kwargs find their fields (the Lottie convention).
        self._docs: Dict[str, Optional[SvgDocument]] = {}
        self._warned_load: set = set()          # (uri, error text) pairs
        self._err_register = 0                  # active error class bits
        self._err_counts: Dict[int, int] = {}   # code -> occurrence_count
        self._src = ""
        # -- animation clock ([CXC-SVG-WIDGET-CLOCK] / [CXC-SVG-SMIL-EVAL]) --
        self._playing = True
        self._speed = 1.0
        self._speed_warned = False
        self._reduced = False
        self._rm_src: Optional[str] = None
        self._T_base = 0.0                 # document time at the base
        self._t_base: Optional[float] = None   # engine clock at the base
        self._last_now: Optional[float] = None
        self._values: Optional[dict] = None    # evaluated at the last tick
        self._drawn: Optional[dict] = None     # values last drawn
        self._clocked = False
        # pan/zoom view transform ([CXC-SVG-C6])
        self.pan_zoom = bool(pan_zoom)
        self._view_scale = 1.0
        self._view_x = 0.0
        self._view_y = 0.0

        super().__init__(widget_id, "svg", **kwargs)
        self.img_width = float(width)
        self.img_height = float(height)
        self.fit = str(fit)
        # scene/app-scoped default font for un-named <text> ([SPEC:CXC-CIC]);
        # "" keeps the global Plex fallback (Intelligence Console stays Plex)
        self.default_font_family = str(default_font_family or "")
        self._src = str(src)
        self._playing = _bool(playing)
        self.speed = speed
        self._reduced = _bool(reduced_motion)
        self._rm_src = str(reduced_motion_src) if reduced_motion_src else None
        if self.pan_zoom:
            self.interactive = True

    # ------------------------------------------------------------------
    # Bindable src ([CXC-SVG-C3])
    # ------------------------------------------------------------------

    @property
    def src(self) -> str:
        return self._src

    @src.setter
    def src(self, value: Any) -> None:
        value = str(value or "")
        if value == self._src:
            return
        self._src = value
        self._docs.pop(value, None)
        self._doc_changed()

    @property
    def playing(self) -> bool:
        return self._playing

    @playing.setter
    def playing(self, value: Any) -> None:
        value = _bool(value)
        if value == self._playing:
            return
        self._rebase()
        self._playing = value

    @property
    def speed(self) -> float:
        return self._speed

    @speed.setter
    def speed(self, value: Any) -> None:
        try:
            v = float(value)
            ok = v >= 0.0 and v == v and v != float("inf") \
                and not isinstance(value, bool)
        except (TypeError, ValueError):
            ok = False
        if not ok:
            if not self._speed_warned:
                self._speed_warned = True
                logger.warning("[CXC-SVG-WIDGET-CLOCK] svg %s: speed %r "
                               "ignored (must be a number >= 0)",
                               self.widget_id if hasattr(self, "widget_id")
                               else "?", value)
            return
        if v == self._speed:
            return
        self._rebase()
        self._speed = v

    @property
    def reduced_motion(self) -> bool:
        return self._reduced

    @reduced_motion.setter
    def reduced_motion(self, value: Any) -> None:
        value = _bool(value)
        if value == self._reduced:
            return
        self._reduced = value
        self._doc_changed()

    @property
    def reduced_motion_src(self) -> Optional[str]:
        return self._rm_src

    @reduced_motion_src.setter
    def reduced_motion_src(self, value: Any) -> None:
        value = str(value) if value else None
        if value == self._rm_src:
            return
        self._rm_src = value
        if self._reduced:
            self._doc_changed()

    def coerce_bound_attr(self, attr: str, raw: Any) -> Any:
        """`speed` is validated by its setter (a bad value is ignored with
        one warning), so pass the raw bus value through."""
        if attr == "speed":
            return raw
        return NotImplemented

    def on_bus_state(self, namespace: str, value: Any) -> None:
        """A bound namespace value switches the source URI reactively."""
        if isinstance(value, str) and value != self._src:
            self.src = value

    def set_document(self, doc: SvgDocument) -> None:
        """Directly install a parsed document for the current source
        (tests / embedders)."""
        self._docs[self._active_src()] = doc
        self._doc_changed(reload=False)

    # ------------------------------------------------------------------
    # Which document, and its time ([CXC-SVG-WIDGET-CLOCK])
    # ------------------------------------------------------------------

    def _active_src(self) -> str:
        if self._reduced and self._rm_src:
            return self._rm_src
        return self._src

    def _frozen(self) -> bool:
        """reduced_motion with no calm variant: src frozen at T = 0."""
        return self._reduced and not self._rm_src

    @property
    def _doc(self) -> Optional[SvgDocument]:
        return self._docs.get(self._active_src())

    def _doc_changed(self, reload: bool = True) -> None:
        """A src / reduced_motion swap: rebase time with T reset to 0
        ([CXC-SVG-SMIL-EVAL]), re-decide clock registration, redraw."""
        self._T_base = 0.0
        self._t_base = self._last_now
        self._values = None
        self._drawn = None
        if self._ctx is not None:
            self._ensure_loaded()
        self._sync_clock()
        self.request_redraw()

    def _rebase(self) -> None:
        """Before `playing` or `speed` changes: move the base to the last
        ticked clock so T does not jump."""
        if self._t_base is not None and self._last_now is not None:
            self._T_base = self.document_time(self._last_now)
            self._t_base = self._last_now

    def document_time(self, now: Optional[float] = None) -> float:
        """Document time T at engine clock *now* — a pure function of the
        clock and the (base_t, base_T, playing, speed) state."""
        if self._frozen():
            return 0.0
        if now is None:
            now = self._last_now
        if not self._playing or self._t_base is None or now is None:
            return self._T_base
        return self._T_base + self._speed * (now - self._t_base)

    def _animates(self) -> bool:
        doc = self._doc
        return doc is not None and doc.animates and not self._frozen()

    def _sync_clock(self) -> None:
        if self._ctx is None:
            return
        want = self._animates()
        if want and not self._clocked:
            reg = getattr(self._ctx, "register_clocked", None)
            if reg is not None:
                reg(self)
                self._clocked = True
        elif not want and self._clocked:
            unreg = getattr(self._ctx, "unregister_clocked", None)
            if unreg is not None:
                unreg(self)
            self._clocked = False

    def on_mount(self, ctx: Any = None) -> None:
        super().on_mount(ctx)
        # [CXC-ERR-REGISTER]: the register is PERIODIC, folded into the bus
        # heartbeat cadence -- no timer of the widget's own.
        reg = getattr(ctx, "register_heartbeat", None)
        if reg is not None:
            reg(self)
        self._ensure_loaded()
        self._sync_clock()

    def on_unmount(self) -> None:
        if self._ctx is not None:
            unreg_hb = getattr(self._ctx, "unregister_heartbeat", None)
            if unreg_hb is not None:
                unreg_hb(self)
        if self._clocked and self._ctx is not None:
            unreg = getattr(self._ctx, "unregister_clocked", None)
            if unreg is not None:
                unreg(self)
        self._clocked = False
        super().on_unmount()

    def on_clock_tick(self, now: float) -> bool:
        """Advance T and evaluate every animated attribute.  Returns True
        (request a redraw) ONLY when the values differ from the set last
        drawn — holds between discrete swaps and a paused clock cost no
        repaint."""
        self._last_now = now
        if self._t_base is None:
            self._t_base = now                 # time origin: FIRST tick
        doc = self._doc
        if doc is None or not doc.animates or self._frozen():
            return False
        self._values = evaluate(doc.animations, self.document_time(now))
        return self._values != self._drawn

    def _frame_values(self, doc: SvgDocument) -> Optional[dict]:
        if not doc.animates:
            return None
        if self._frozen():
            return evaluate(doc.animations, 0.0)
        if self._values is None:
            self._values = evaluate(doc.animations, self.document_time())
        return self._values

    # ------------------------------------------------------------------
    # Loading ([CXC-SVG-WIDGET] via AssetManager)
    # ------------------------------------------------------------------

    def _ensure_loaded(self) -> Optional[SvgDocument]:
        src = self._active_src()
        if src in self._docs:                    # loaded, failed, or installed
            return self._docs[src]
        if not src:
            return None                          # not configured: no error
        data: Optional[bytes] = None
        fetch_error = "not found"
        assets = getattr(self._ctx, "assets", None) if self._ctx else None
        try:
            if assets is not None:
                data = assets.get_bytes(src)
            else:                                    # unmounted fallback (dev)
                from composeio import resolve as _resolve
                data = _resolve.resolve_bytes(src)
        except Exception as exc:                     # noqa: BLE001
            data, fetch_error = None, f"{type(exc).__name__}: {exc}"
        doc: Optional[SvgDocument] = None
        if data is None:
            self._doc_failed(src, ERR_DEPENDENCY_MISSING,
                             f"could not be fetched ({fetch_error})")
        else:
            try:
                doc = parse_cached(src, data)
            except Exception as exc:                 # noqa: BLE001
                # SvgError for malformed XML / not SVG; anything else a
                # parser raises is the same config defect, never a crash
                self._doc_failed(src, ERR_CONFIG_INVALID,
                                 f"could not be parsed ({exc})")
        if doc is not None:
            self._doc_loaded()
        self._docs[src] = doc
        return doc

    def _doc_failed(self, src: str, err: Tuple[int, int, str, int],
                    text: str) -> None:
        """[CXC-SVG-DOC-FAILURE]: draw nothing (the caller), warn ONCE per
        (uri, error), and publish ONE error event per failed load on
        `_error/<widget-id>/event` plus the class bit on
        `_error/<widget-id>/register`."""
        code, bit, severity, fmi = err
        if (src, text) not in self._warned_load:
            self._warned_load.add((src, text))
            logger.warning("[CXC-SVG-DOC-FAILURE] svg %s: %r %s; drawing "
                           "nothing", self.widget_id, src, text)
        if self._ctx is None:
            return
        n = self._err_counts.get(code, 0) + 1
        self._err_counts[code] = n
        payload = {"code": code, "fmi": fmi, "severity": severity,
                   "source": src,
                   # receiver-side per the convention: the bus envelope
                   # carries the stamp; the publisher sends no clock
                   "ts": None,
                   "occurrence_count": n, "error": text}
        ns = f"_error/{self.widget_id}/event"
        pub_event = getattr(self._ctx, "publish_event", None)
        try:
            if pub_event is not None:
                pub_event(ns, "error", payload, source=self.widget_id)
            else:
                self.publish(ns, payload)
            self._set_register(self._err_register | bit)
        except Exception as exc:                     # noqa: BLE001
            logger.warning("[CXC-SVG-DOC-FAILURE] svg %s: error publish "
                           "failed: %s", self.widget_id, exc)

    def _doc_loaded(self) -> None:
        """A clean load clears the register bits this widget set."""
        if self._err_register:
            try:
                self._set_register(0)
            except Exception as exc:                 # noqa: BLE001
                logger.warning("[CXC-SVG-DOC-FAILURE] svg %s: register "
                               "publish failed: %s", self.widget_id, exc)

    def _set_register(self, bits: int) -> None:
        self._err_register = bits
        self.publish(f"_error/{self.widget_id}/register", bits)

    def on_heartbeat(self, now: float) -> None:
        """[CXC-ERR-REGISTER] / [CXC-ERR-EPISTEMICS-GATE] (b): re-publish the
        register on every beat of the bus heartbeat, changed or not.  A
        healthy widget publishes 0: death is silence, so a producer that only
        spoke on change would look the same alive and dead."""
        try:
            self.publish(f"_error/{self.widget_id}/register",
                         self._err_register)
        except Exception as exc:                     # noqa: BLE001
            logger.warning("[CXC-SVG-DOC-FAILURE] svg %s: periodic register "
                           "publish failed: %s", self.widget_id, exc)

    # ------------------------------------------------------------------
    # Pan / zoom interaction ([CXC-SVG-C6])
    # ------------------------------------------------------------------

    def _zoom_about(self, factor: float, cx: float, cy: float) -> None:
        new_scale = max(0.2, min(20.0, self._view_scale * factor))
        factor = new_scale / self._view_scale
        # keep the cursor point fixed while scaling
        self._view_x = cx - (cx - self._view_x) * factor
        self._view_y = cy - (cy - self._view_y) * factor
        self._view_scale = new_scale
        self.request_redraw()

    def on_scroll(self, dx: float, dy: float) -> None:
        if not self.pan_zoom:
            return
        r = self.arranged_rect
        cx = r.x + r.w / 2 if r else 0.0
        cy = r.y + r.h / 2 if r else 0.0
        self._zoom_about(1.0 + (0.0015 * -dy), cx, cy)

    def hover_cursor(self) -> str:
        # [CXC-R-ENGINE-HOVER] the svg canvas is interactive only to CATCH
        # pan/zoom/pinch — it is not a click-activation target and holds no
        # selectable text, so the click-hand over its whole body would mislead.
        # Show the arrow (a plain diagram reads as static; the pan gesture is
        # discovered by dragging, not promised by the cursor).
        return "default"

    def on_pinch(self, scale: float, cx: float, cy: float) -> None:
        if self.pan_zoom and scale > 0:
            self._zoom_about(scale, cx, cy)

    def on_pan(self, dx: float, dy: float) -> None:
        if not self.pan_zoom:
            super().on_pan(dx, dy)
            return
        self._view_x += dx
        self._view_y += dy
        self.request_redraw()

    def reset_view(self) -> None:
        self._view_scale = 1.0
        self._view_x = self._view_y = 0.0
        self.request_redraw()

    # ------------------------------------------------------------------
    # Measure / draw
    # ------------------------------------------------------------------

    def measure(self, constraints: Constraints) -> Size:
        return Size(min(self.img_width, constraints.max_width),
                    min(self.img_height, constraints.max_height))

    def draw(self, canvas: Canvas, rect: Rect) -> None:
        doc = self._ensure_loaded()
        if doc is None:
            # an absent, unfetchable or unparseable document draws nothing
            # ([CXC-SVG-DOC-FAILURE]; warned once and published at load)
            return
        values = self._frame_values(doc)
        self._drawn = values
        if self.pan_zoom and (self._view_scale != 1.0
                              or self._view_x or self._view_y):
            canvas.save()
            canvas.clip_rect(rect.x, rect.y, rect.w, rect.h)
            canvas.translate(self._view_x, self._view_y)
            if self._view_scale != 1.0:
                # zoom about the rect origin (offset already accounts
                # for the cursor anchor)
                canvas.translate(rect.x, rect.y)
                canvas.scale(self._view_scale, self._view_scale)
                canvas.translate(-rect.x, -rect.y)
            render_svg(canvas, doc, rect, self.fit,
                       default_font_family=self.default_font_family or None,
                       values=values)
            canvas.restore()
        else:
            render_svg(canvas, doc, rect, self.fit,
                       default_font_family=self.default_font_family or None,
                       values=values)
