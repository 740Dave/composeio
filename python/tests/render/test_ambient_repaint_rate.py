"""Ambient console animations repaint only when their drawn output changes.

The avatar's breathe and the header link dot's beat are multi-second eases. They
used to report a repaint on every clock tick (60 fps), which damaged their regions
every frame for motion no one can see at that rate. They are now sampled at
``console_theme.AMBIENT_FPS`` and return True only on a frame whose drawn values
moved, so a 60 fps clock yields roughly AMBIENT_FPS repaints per second.
"""
from __future__ import annotations

import time

from composeio.render.widgets import console_theme as ct
from composeio.render.widgets.avatar import AvatarWidget
from composeio.render.widgets.link_health import LinkHealthWidget


class _Transport:
    is_connected = True


class _Bus:
    global_transport = _Transport()


class _Ctx:
    theme = "dark"

    def __init__(self, reduced_motion=False):
        self.reduced_motion = reduced_motion
        self.bus = _Bus()
        self.published = []

    def publish(self, ns, value, source=""):
        self.published.append((ns, value))

    def request_redraw(self, rect=None):
        pass

    def register_clocked(self, w):
        pass

    def unregister_clocked(self, w):
        pass


def _repaints(widget, seconds=4.0, fps=60.0, t0=1.0):
    n = int(seconds * fps)
    return sum(1 for i in range(n) if widget.on_clock_tick(t0 + i / fps))


def test_ambient_now_snaps_to_grid():
    assert ct.ambient_now(1.0) == 1.0
    assert ct.ambient_now(1.0 + 0.5 / ct.AMBIENT_FPS) == 1.0
    assert abs(ct.ambient_now(1.0 + 1.0 / ct.AMBIENT_FPS) - (1.0 + 1.0 / ct.AMBIENT_FPS)) < 1e-9


def test_avatar_repaints_at_ambient_rate_not_every_frame():
    a = AvatarWidget("a")
    a._ctx = _Ctx()
    n = _repaints(a, seconds=4.0)
    # 240 ticks; the breathe moves ~AMBIENT_FPS times a second (plus blink edges)
    assert n <= 4.0 * ct.AMBIENT_FPS + 4, n
    assert n >= 4.0 * ct.AMBIENT_FPS * 0.8, n    # still animating


def test_avatar_blink_still_lands_on_the_true_clock():
    a = AvatarWidget("a")
    a._ctx = _Ctx()
    period = ct.BLINK_PERIOD
    lo, hi = ct.BLINK_WINDOW
    a.on_clock_tick(period * (lo - 0.01))
    assert a._blink == 1.0
    assert a.on_clock_tick(period * (lo + hi) / 2) is True
    assert a._blink == ct.BLINK_SCALE
    assert a.on_clock_tick(period * (hi + 0.01)) is True
    assert a._blink == 1.0


def test_avatar_unchanged_frame_returns_false():
    a = AvatarWidget("a")
    a._ctx = _Ctx()
    t = 2.0
    a.on_clock_tick(t)
    # same ambient grid cell, outside the blink window -> nothing visible moved
    assert a.on_clock_tick(t + 0.2 / ct.AMBIENT_FPS) is False


def test_link_dot_repaints_at_ambient_rate_when_engaged():
    w = LinkHealthWidget("d")
    w.on_mount(_Ctx())
    w._last_alive_mono = time.monotonic() + 3600   # stays fresh for the run
    n = _repaints(w, seconds=4.0)
    assert n <= 4.0 * ct.AMBIENT_FPS + 2, n
    assert n >= 4.0 * ct.AMBIENT_FPS * 0.8, n
