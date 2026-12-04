"""
SMIL animation subset for the SVG front-end ([CXC-SVG-SMIL]).

The document is parsed ONCE into a list of validated animations
(:func:`parse_animations`); per frame only :func:`evaluate` runs, and its
result (a mapping of animated attribute -> value) is handed to the renderer
as overrides.  Evaluation is a PURE FUNCTION of document time T and the
parsed document ([CXC-SVG-SMIL-EVAL]): no wall clock, no accumulated state,
no randomness, so any T can be evaluated directly, in any order.

The subset ([CXC-SVG-SMIL-ANIMATE], [CXC-SVG-SMIL-TRANSFORM]):

  <animate attributeName="opacity">        calcMode linear (default)
  <animate attributeName="fill">           calcMode discrete; url(#id) and
                                            colour values (may be mixed)
  <animateTransform type="translate|scale"> calcMode linear (default) or
                                            discrete; additive replace|sum

Timing: values + keyTimes, dur (s / ms), one signed begin offset,
repeatCount (number or indefinite).  Everything outside the subset is warned
ONCE per document and feature and ignored ([CXC-SVG-SMIL-UNSUPPORTED]); it
never raises and never blanks the document.
"""

from __future__ import annotations

import bisect
import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("composeio.render.svg")

#: Element tags that are animation elements (never drawn).
ANIMATION_TAGS = frozenset({"animate", "animateTransform", "set",
                            "animateMotion", "animateColor", "mpath"})

_SUPPORTED_ELEMENTS = ("animate", "animateTransform")
_PAINT_SERVER_TAGS = ("linearGradient", "radialGradient", "pattern")

_CLOCK = re.compile(
    r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(ms|s)?\s*$")
_NUM = re.compile(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?")
_URL = re.compile(r"^\s*url\(\s*['\"]?#([^)'\"\s]+)['\"]?\s*\)\s*$")

#: Timing attributes outside the subset: warned once and ignored.
_IGNORED_TIMING = ("end", "min", "max", "restart", "repeatDur")

#: Key of an evaluated value: (id(target node), attribute name).
AnimKey = Tuple[int, str]


@dataclass(frozen=True)
class Animation:
    """One validated animation.  ``values`` are already typed: floats for
    opacity, ``"url(#id)"`` or colour strings for fill, (x, y) pairs for
    transforms."""
    target: Any                   # the SvgNode the animation drives
    attr: str                     # "opacity" | "fill" | "transform"
    kind: str                     # "opacity" | "fill" | "translate" | "scale"
    calc: str                     # "linear" | "discrete"
    values: Tuple[Any, ...]
    key_times: Tuple[float, ...]
    begin: float
    dur: float
    repeat: float                 # math.inf for indefinite
    additive: str = "replace"     # transforms only: "replace" | "sum"

    @property
    def key(self) -> AnimKey:
        return (id(self.target), self.attr)


class SmilWarnings:
    """ONE warning per document and feature ([CXC-SVG-SMIL-UNSUPPORTED])."""

    def __init__(self) -> None:
        self.features: List[str] = []
        self._seen: set = set()

    def warn(self, feature: str) -> None:
        if feature in self._seen:
            return
        self._seen.add(feature)
        self.features.append(feature)
        logger.warning("[CXC-SVG-SMIL] unsupported SMIL %s: ignored", feature)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def parse_clock(value: Optional[str]) -> Optional[float]:
    """A number of seconds with an optional ``s`` or ``ms`` unit -> seconds;
    None for anything else (indefinite, clock syntax, events, lists)."""
    if value is None:
        return None
    m = _CLOCK.match(value)
    if not m:
        return None
    v = float(m.group(1))
    if m.group(2) == "ms":
        v /= 1000.0
    return v


def _split_list(value: str) -> List[str]:
    items = [p.strip() for p in value.split(";")]
    if items and items[-1] == "":          # tolerate one trailing ';'
        items.pop()
    return items


def _floats(s: str) -> List[float]:
    return [float(m.group()) for m in _NUM.finditer(s)]


def _strict_float(s: str) -> Optional[float]:
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _fill_value(raw: str, ids: Dict[str, Any]) -> Optional[str]:
    """A `fill` animation value: ``url(#id)`` naming an existing paint
    server, or a colour in any syntax the static `fill` attribute accepts
    (the static fill parser decides).  None when it is neither."""
    m = _URL.match(raw)
    if m:
        node = ids.get(m.group(1))
        if node is None or node.tag not in _PAINT_SERVER_TAGS:
            return None
        return f"url(#{m.group(1)})"
    v = raw.strip()
    if v.lower() == "currentcolor":
        return v
    from .canvas_renderer import _parse_color     # the static fill parser
    return v if _parse_color(v, None) is not None else None


# ---------------------------------------------------------------------------
# Parse: tree -> validated animation list
# ---------------------------------------------------------------------------

def parse_animations(root: Any, ids: Dict[str, Any],
                     warnings: SmilWarnings) -> List[Animation]:
    """Walk the tree once and return every animation that survives
    validation, in document order.  Every rejected animation produces one
    warning (per feature) and is dropped."""
    out: List[Animation] = []

    def walk(node: Any) -> None:
        for child in node.children:
            if child.tag in ANIMATION_TAGS:
                anim = _parse_one(child, node, ids, warnings)
                if anim is not None:
                    out.append(anim)
            else:
                walk(child)

    walk(root)
    return out


#: Returned by :func:`_parse_target` when the animation is dropped.  A
#: private marker and not None, because a target may itself be None.
_DROPPED: Any = object()


def _parse_one(el: Any, parent: Any, ids: Dict[str, Any],
               w: SmilWarnings) -> Optional[Animation]:
    """One animation element -> a validated Animation, or None when it is
    dropped.  The checks run in a fixed order and stop at the first fault
    that drops the animation, so a faulty element gives the warnings found
    up to that fault and no more."""
    tag = el.tag
    if tag not in _SUPPORTED_ELEMENTS:
        w.warn(f"element <{tag}>")
        return None
    a = el.attrs

    target = _parse_target(a, parent, ids, w)
    if target is _DROPPED:
        return None
    attr = (a.get("attributeName") or "").strip()
    kind = _parse_kind(tag, attr, a, w)
    if kind is None:
        return None
    if not _warn_ignored_attributes(a, w):
        return None
    calc = _parse_calc_mode(a, kind, w)
    if calc is None:
        return None
    values = _parse_values(a, kind, ids, w)
    if values is None:
        return None
    key_times = _parse_key_times(a, len(values), calc, w)
    if key_times is None:
        return None
    timing = _parse_timing(a, w)
    if timing is None:
        return None
    begin, dur, repeat = timing
    additive = _parse_additive(tag, a, w)

    return Animation(target=target, attr=attr, kind=kind, calc=calc,
                     values=tuple(values), key_times=tuple(key_times),
                     begin=begin, dur=dur, repeat=repeat, additive=additive)


def _parse_target(a: Dict[str, str], parent: Any, ids: Dict[str, Any],
                  w: SmilWarnings) -> Any:
    """The node the animation drives: the parent, or the element a
    non-empty href names.  ``_DROPPED`` when that element is missing."""
    href = a.get("href")
    if not href:
        return parent
    target = ids.get(href.strip().lstrip("#"))
    if target is None:
        w.warn("href to a missing element")
        return _DROPPED
    return target


def _parse_kind(tag: str, attr: str, a: Dict[str, str],
                w: SmilWarnings) -> Optional[str]:
    """What is animated: "opacity" or "fill" for <animate>, "translate" or
    "scale" for <animateTransform>.  None when it is outside the subset."""
    if tag == "animate":
        if attr not in ("opacity", "fill"):
            w.warn(f"<animate> of attributeName={attr!r}")
            return None
        return attr
    if attr != "transform":
        w.warn(f"<animateTransform> of attributeName={attr!r}")
        return None
    kind = (a.get("type") or "translate").strip()
    if kind not in ("translate", "scale"):
        w.warn(f"<animateTransform type={kind!r}>")
        return None
    return kind


def _warn_ignored_attributes(a: Dict[str, str], w: SmilWarnings) -> bool:
    """Ignored attributes: warn once, the animation still runs.  False
    only for from/to/by without values, which drops the animation."""
    for name in _IGNORED_TIMING:
        if name in a:
            w.warn(f"timing attribute {name!r}")
    if "keySplines" in a:
        w.warn("keySplines")
    if (a.get("fill") or "").strip() == "freeze":
        w.warn("fill=freeze (treated as remove)")
    if (a.get("accumulate") or "").strip() == "sum":
        w.warn("accumulate=sum")
    if any(k in a for k in ("from", "to", "by")) and "values" not in a:
        w.warn("from/to/by without values")
        return False
    return True


def _parse_calc_mode(a: Dict[str, str], kind: str,
                     w: SmilWarnings) -> Optional[str]:
    """"linear" or "discrete", or None when the calcMode drops the
    animation."""
    # fill: discrete only; ANY other calcMode (linear, spline, paced, or an
    # unknown one) drops the animation with ONE warning per document
    # ([CXC-SVG-SMIL-ANIMATE] fill / other-calc-mode).  opacity and the
    # transforms: spline / paced warn once and act as linear.
    default_calc = "discrete" if kind == "fill" else "linear"
    calc = (a.get("calcMode") or default_calc).strip()
    if kind == "fill":
        if calc != "discrete":
            w.warn("fill animation with a calcMode other than discrete "
                   "(dropped; the static fill applies)")
            return None
        return calc
    if calc in ("spline", "paced"):
        w.warn(f"calcMode={calc} (treated as linear)")
        return "linear"
    if calc not in ("linear", "discrete"):
        w.warn(f"calcMode={calc!r}")
        return None
    return calc


def _parse_values(a: Dict[str, str], kind: str, ids: Dict[str, Any],
                  w: SmilWarnings) -> Optional[List[Any]]:
    """The typed values list (two or more), or None at the first value
    that is not valid for *kind*."""
    raw_vals = _split_list(a.get("values") or "")
    if len(raw_vals) < 2:
        w.warn("animation with fewer than two values")
        return None
    values: List[Any] = []
    for rv in raw_vals:
        if kind == "opacity":
            value = _opacity_value(rv, w)
        elif kind == "fill":
            value = _fill_animation_value(rv, ids, w)
        else:
            value = _transform_value(rv, kind, w)
        if value is None:
            return None
        values.append(value)
    return values


def _opacity_value(rv: str, w: SmilWarnings) -> Optional[float]:
    """One opacity value, clamped to 0..1; None when it is not a number."""
    v = _strict_float(rv)
    if v is None:
        w.warn("non-numeric opacity value")
        return None
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def _fill_animation_value(rv: str, ids: Dict[str, Any],
                          w: SmilWarnings) -> Optional[str]:
    """One fill value (see :func:`_fill_value`); None when it is neither a
    paint server reference nor a colour."""
    fv = _fill_value(rv, ids)
    if fv is None:
        w.warn("fill animation value that is neither "
               "url(#paint-server) nor a colour")
    return fv


def _transform_value(rv: str, kind: str,
                     w: SmilWarnings) -> Optional[Tuple[float, float]]:
    """One translate / scale value as an (x, y) pair.  A single number is
    (x, 0) for translate and (s, s) for scale; None for any other count."""
    nums = _floats(rv)
    if len(nums) == 1:
        nums = [nums[0], 0.0 if kind == "translate" else nums[0]]
    if len(nums) != 2:
        w.warn(f"{kind} value with a wrong number of components")
        return None
    return (nums[0], nums[1])


def _parse_key_times(a: Dict[str, str], n: int, calc: str,
                     w: SmilWarnings) -> Optional[List[float]]:
    """The key times for *n* values: evenly spaced when the attribute is
    absent, otherwise the validated list.  None when it is invalid."""
    kt_attr = a.get("keyTimes")
    if kt_attr is None:
        if calc == "linear":
            return [i / (n - 1) for i in range(n)]
        return [i / n for i in range(n)]
    key_times: List[float] = []
    for p in _split_list(kt_attr):
        v = _strict_float(p)
        if v is None:
            w.warn("invalid keyTimes")
            return None
        key_times.append(v)
    if not _key_times_ok(key_times, n, calc):
        w.warn("invalid keyTimes")
        return None
    return key_times


def _key_times_ok(key_times: List[float], n: int, calc: str) -> bool:
    """One key time per value, starting at 0, inside 0..1, never
    decreasing, and ending at 1 for linear."""
    return (len(key_times) == n and key_times[0] == 0.0
            and all(0.0 <= k <= 1.0 for k in key_times)
            and all(key_times[i] <= key_times[i + 1]
                    for i in range(n - 1))
            and (calc != "linear" or key_times[-1] == 1.0))


def _parse_timing(a: Dict[str, str], w: SmilWarnings
                  ) -> Optional[Tuple[float, float, float]]:
    """(begin, dur, repeat), checked in the order dur, begin, repeatCount;
    None at the first of them that drops the animation."""
    dur = parse_clock(a.get("dur"))
    if dur is None or not dur > 0.0:
        w.warn("dur that is missing, indefinite or not a positive offset")
        return None
    begin = _parse_begin(a, w)
    if begin is None:
        return None
    repeat = _parse_repeat(a, w)
    if repeat is None:
        return None
    return begin, dur, repeat


def _parse_begin(a: Dict[str, str], w: SmilWarnings) -> Optional[float]:
    """The begin offset in seconds (0 when absent); None when it is not
    one offset."""
    begin_attr = a.get("begin")
    if begin_attr is None:
        return 0.0
    b = parse_clock(begin_attr)
    if b is None:
        w.warn("begin that is not one offset (list, event, syncbase or "
               "indefinite)")
    return b


def _parse_repeat(a: Dict[str, str], w: SmilWarnings) -> Optional[float]:
    """The repeat count (1 when absent, infinity for indefinite); None
    when it is not a positive finite number."""
    rc = a.get("repeatCount")
    if rc is None:
        return 1.0
    if rc.strip() == "indefinite":
        return math.inf
    r = _strict_float(rc.strip())
    if r is None or not r > 0.0:
        w.warn("invalid repeatCount")
        return None
    return r


def _parse_additive(tag: str, a: Dict[str, str], w: SmilWarnings) -> str:
    """"replace" or "sum".  Only transforms may sum; anything else warns
    and acts as replace."""
    additive = (a.get("additive") or "replace").strip()
    if tag == "animate":
        if additive != "replace":
            w.warn("additive on <animate>")
        return "replace"
    if additive not in ("replace", "sum"):
        w.warn(f"additive={additive!r}")
        return "replace"
    return additive


# ---------------------------------------------------------------------------
# Evaluation: a pure function of T ([CXC-SVG-SMIL-EVAL])
# ---------------------------------------------------------------------------

def value_at(anim: Animation, T: float) -> Optional[Any]:
    """The animated value at document time *T*, or None when the animation
    is not active (the element's static value applies)."""
    u = T - anim.begin
    if u < 0.0:
        return None
    if anim.repeat != math.inf and u >= anim.repeat * anim.dur:
        return None
    p = (u % anim.dur) / anim.dur
    kt = anim.key_times
    i = bisect.bisect_right(kt, p) - 1
    if i < 0:
        i = 0
    vals = anim.values
    if anim.calc == "discrete" or i >= len(vals) - 1:
        return vals[i]
    span = kt[i + 1] - kt[i]
    f = (p - kt[i]) / span if span > 0.0 else 1.0
    v0, v1 = vals[i], vals[i + 1]
    if anim.kind == "opacity":
        return v0 + (v1 - v0) * f
    return (v0[0] + (v1[0] - v0[0]) * f, v0[1] + (v1[1] - v0[1]) * f)


def evaluate(animations: Sequence[Animation], T: float
             ) -> Dict[AnimKey, Any]:
    """Every active animated attribute at time *T*.  When several active
    animations drive the same element and attribute, the LAST one in
    document order wins.  Transform values are ``(kind, x, y, additive)``.
    The result is a plain dict, so two frames draw the same output iff
    their evaluations compare equal ([CXC-SVG-WIDGET-CLOCK] redraw test)."""
    out: Dict[AnimKey, Any] = {}
    for anim in animations:
        v = value_at(anim, T)
        if v is None:
            continue
        if anim.attr == "transform":
            v = (anim.kind, v[0], v[1], anim.additive)
        out[anim.key] = v
    return out


__all__ = ["Animation", "ANIMATION_TAGS", "SmilWarnings", "evaluate",
           "parse_animations", "parse_clock", "value_at"]
