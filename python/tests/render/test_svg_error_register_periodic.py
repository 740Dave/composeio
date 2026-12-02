"""[CXC-ERR-REGISTER] / [CXC-ERR-EPISTEMICS-GATE] (b): the svg widget's
`_error/<widget-id>/register` is STATE published PERIODICALLY, folded into the
bus's existing heartbeat cadence (`_bus/heartbeat`, 5 s by declaration) -- no
new timer.  Death is silence: a healthy widget publishes 0 on every beat, a
failed one keeps re-publishing its class bits whether or not they changed.

Observed on the WIRE (bus.on_message sees every message the bus sends), not
through a change-only subscriber, which by construction cannot see a repeat.
"""
import os
import time

from composebus.bus_clock import shared_clock
from composebus.transport import MessageType

from composeio.render.engine.runtime import RenderApp

MISSING = os.path.join(os.path.dirname(__file__), "no_such_doc_periodic.svg")


def _cfg(children):
    return {
        "design": {"width": 240, "height": 120, "title": "reg"},
        "widgets": [{
            "type": "pixel_stack", "id": "scene", "width": 240, "height": 120,
            "background": "#0A0A10", "children": children,
        }],
    }


def _svg(wid, src, x=0):
    w = {"type": "svg", "id": wid, "x": x, "y": 0, "w": 120, "h": 120}
    if src is not None:
        w["src"] = src
    return w


class WireTap:
    """Every STATE message the bus sends on `_error/<wid>/register`."""

    def __init__(self, bus):
        self.msgs = []
        bus.on_message(self._on)

    def _on(self, msg):
        if (msg.type == MessageType.STATE
                and msg.namespace.startswith("_error/")
                and msg.namespace.endswith("/register")):
            self.msgs.append((time.monotonic(), msg.namespace, msg.value))

    def of(self, wid):
        return [(t, v) for t, ns, v in self.msgs
                if ns == f"_error/{wid}/register"]


def _start(children, heartbeat_s=None):
    app = RenderApp.from_dict(_cfg(children), windowed=False)
    if heartbeat_s is not None:
        app.bus.get_namespace("_bus/heartbeat").refresh_interval = heartbeat_s
    tap = WireTap(app.bus)
    app.start()
    app.render_frame_at(0.0)
    return app, tap


def test_failed_register_republished_on_every_own_beat_unchanged():
    app, tap = _start([_svg("g", MISSING)])
    try:
        before = tap.of("g")
        assert before and before[-1][1] & 0x20, before   # 0x60 -> bit 5
        bits = before[-1][1]
        app.bus.publish_heartbeat()
        app.bus.publish_heartbeat()
        after = tap.of("g")
        assert len(after) == len(before) + 2, after
        assert [v for _, v in after[len(before):]] == [bits, bits]
    finally:
        app.stop()


def test_healthy_and_srcless_widgets_publish_zero_on_the_beat(tmp_path):
    """Silence is the death report, so a healthy producer must speak too."""
    valid = tmp_path / "ok.svg"
    valid.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" '
                     'height="10"><rect width="10" height="10" fill="red"/>'
                     '</svg>')
    app, tap = _start([_svg("ok", str(valid)), _svg("none", None, x=120)])
    try:
        assert tap.of("ok") == [] and tap.of("none") == []
        app.bus.publish_heartbeat()
        assert [v for _, v in tap.of("ok")] == [0]
        assert [v for _, v in tap.of("none")] == [0]
    finally:
        app.stop()


def test_proxy_and_peer_beats_do_not_drive_the_register():
    """Only THIS bus's own beat is the cadence: a proxy beat for another node
    (or a peer's beat) must not multiply the register publishes."""
    app, tap = _start([_svg("g", MISSING)])
    try:
        n = len(tap.of("g"))
        app.bus.publish_heartbeat("some-other-node")
        assert len(tap.of("g")) == n
    finally:
        app.stop()


def test_unmounted_widget_goes_silent():
    app, tap = _start([_svg("g", MISSING)])
    app.stop()
    n = len(tap.of("g"))
    app.bus.publish_heartbeat()
    assert len(tap.of("g")) == n


def test_live_cadence_is_the_bus_heartbeat_and_adds_no_timer():
    """Real clock: with the heartbeat namespace declared at 0.2 s the register
    arrives at that cadence with no state change in between, and mounting the
    svg widgets attaches nothing to the shared clock beyond what the same bus
    attaches with no svg widget at all."""
    clock = shared_clock()

    def attached_by(children):
        app = RenderApp.from_dict(_cfg(children), windowed=False)
        app.bus.get_namespace("_bus/heartbeat").refresh_interval = 0.2
        before = clock.subscriber_count
        app.start()
        app.render_frame_at(0.0)
        delta = clock.subscriber_count - before
        app.stop()
        return delta

    assert attached_by([_svg("g", MISSING), _svg("h", MISSING, x=120)]) \
        == attached_by([])

    app, tap = _start([_svg("g", MISSING)], heartbeat_s=0.2)
    try:
        n0 = len(tap.of("g"))
        # the shared clock thread may be mid-way through an idle wait (up to
        # 1 s) when the 0.2 s heartbeat attaches; allow for that start-up
        time.sleep(2.4)
        beats = tap.of("g")[n0:]
    finally:
        app.stop()
    assert len(beats) >= 5, beats
    assert len({v for _, v in beats}) == 1          # no change, still spoke
    gaps = [b[0] - a[0] for a, b in zip(beats, beats[1:])]
    assert all(0.1 <= g <= 0.45 for g in gaps), gaps
