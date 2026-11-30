"""`countdown` and `decisions_curator` re-send their retained STATE within the horizon.

[SPEC:CXC-SOURCES-ON-BUS] [CXC-SOB-RETAINED-REASSERT-WITHIN-HORIZON]: both are
change-only GLOBAL STATE sources. `CountdownService.schedule` publishes
`<subject>/at` once per schedule, so a countdown more than one horizon away went
blank on the broker while its service still ran. `decisions_curator` publishes
`self/decisions` only after a curate operation and then parked with no tick, so
its projection lapsed the same way. Each now renews its own last value through
the shared `source_bus.RetainedReassert`, the helper `deliverable_watcher` uses.

Same instruments as test_retained_reassert_sources.py: the REAL source code, a
REAL `MQTTTransport` on a fake paho client, a fake broker whose retained store
honours Message Expiry Interval on one injected clock, and H shortened on the
transport class. Time passes only where the source itself waits (the bus clock's
tick for the countdown, the park wait for the curator).
"""
from __future__ import annotations

import json
import os
import sys
import types

import pytest

from composeio import source_bus
from composeio.bus import ComposeIOBus
from composeio.bus_clock import BusClock
from composeio.countdown import COUNTDOWN_INTERVAL_S, CountdownService
from composeio.namespace import Scope
from composeio.transport_mqtt import MQTTTransport

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TOOLS = os.path.join(_REPO, "compose_projects", "intelligence", "tools")
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
import decisions_curator                                          # noqa: E402

H = 90                       # shortened horizon; H/3 = 30 s


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeBroker:
    def __init__(self, clock):
        self.clock = clock
        self.store = {}
        self.log = []

    def publish(self, topic, payload, retain, expiry):
        self.log.append((self.clock(), topic, payload))
        if retain:
            self.store[topic] = (payload, int(expiry), self.clock())

    def read(self, topic):
        got = self.store.get(topic)
        if got is None:
            return None
        payload, expiry, stored = got
        remaining = expiry - (self.clock() - stored)
        return None if remaining <= 0 else (payload, int(remaining))

    def sends(self, topic):
        return [t for t, tp, _ in self.log if tp == topic]


class FakeClient:
    def __init__(self, broker):
        self.broker = broker

    def publish(self, topic, payload, qos=0, retain=False, properties=None):
        self.broker.publish(topic, payload, retain,
                            getattr(properties, "MessageExpiryInterval", None))

    def subscribe(self, *a, **k):
        pass

    def message_callback_add(self, *a):
        pass


@pytest.fixture
def world(monkeypatch, tmp_path):
    clock = Clock()
    broker = FakeBroker(clock)
    monkeypatch.setattr(MQTTTransport, "RETAIN_EXPIRY_DEFAULT_S", H)
    monkeypatch.setattr(source_bus, "_monotonic", clock, raising=False)
    monkeypatch.setenv("COMPOSEIO_LOCK_DIR", str(tmp_path))
    t = MQTTTransport(broker="test.local", client_id="t")
    t._client, t._connected = FakeClient(broker), True
    return types.SimpleNamespace(clock=clock, broker=broker, transport=t,
                                 bus=ComposeIOBus(bus_id="console", global_transport=t),
                                 tmp=tmp_path)


def _gaps_ok(sends, tick):
    gaps = [b - a for a, b in zip(sends, sends[1:])]
    assert len(gaps) >= 2, f"expected repeated re-sends, saw sends at {sends}"
    for g in gaps:
        assert g <= H / 3.0 + 1e-9, f"gap {g} exceeds H/3"
        assert g >= H / 3.0 - 2 * tick - 1e-9, f"gap {g} is faster than H/3 (a storm)"


# ---------------------------------------------------------------------------
# countdown: <subject>/at
# ---------------------------------------------------------------------------
SUBJECT = "cylons/arrival"
AT_TOPIC = f"composeio/global/{SUBJECT}/at"


def _countdown(world, *, seconds, stop_at=None, probe=None):
    """Schedule a countdown ten horizons away and drive the REAL bus clock tick
    once per injected second. `stop_at` (seconds) stops the service there."""
    bus_clock = BusClock(autostart=False)
    svc = CountdownService(world.bus, clock=bus_clock)
    at = int(world.clock.t) + 10 * H
    svc.schedule(SUBJECT, at_unix=at, now=world.clock.t)
    stopped = False
    for i in range(1, seconds + 1):
        world.clock.t += 1.0
        if stop_at is not None and i == stop_at and not stopped:
            svc.stop()
            stopped = True
        bus_clock.tick_once(now=world.clock.t)
        if probe is not None:
            probe(world.clock.t)
    if not stopped:
        svc.stop()
    return at


def test_a_countdown_target_stays_retained_across_three_horizons(world):
    """A schedule more than one horizon away is still on the broker after 3 H
    while its service runs, and the renewed value is the unchanged target."""
    samples = []
    at = _countdown(world, seconds=3 * H + 2,
                    probe=lambda now: samples.append(world.broker.read(AT_TOPIC)))
    assert samples and all(s is not None for s in samples), \
        "the retained countdown target lapsed while its service was running"
    assert json.loads(world.broker.read(AT_TOPIC)[0])["val"] == at


def test_a_countdown_target_is_never_resent_faster_than_a_third_of_the_horizon(world):
    """The renewal is periodic at H/3: every gap between sends of `/at` is at
    most H/3 and at least H/3 minus two ticks, never once per clock tick."""
    _countdown(world, seconds=3 * H + 2)
    _gaps_ok(world.broker.sends(AT_TOPIC), COUNTDOWN_INTERVAL_S)


def test_a_stopped_countdown_service_target_still_expires(world):
    """Stopped at 0.5 H, the target was renewed while running (present at
    1.2 H, past the first send's lapse) and is gone one horizon after its last
    send: the expiry still reports a dead source."""
    present = []
    _countdown(world, seconds=int(1.2 * H), stop_at=int(0.5 * H),
               probe=lambda now: present.append(world.broker.read(AT_TOPIC)))
    assert present[-1] is not None, \
        "the target was not renewed while the service ran"
    last = world.broker.sends(AT_TOPIC)[-1]
    assert last <= 1000.0 + 0.5 * H, "a stopped service kept re-sending"
    world.clock.t = last + H - 1
    assert world.broker.read(AT_TOPIC) is not None
    world.clock.t = last + H
    assert world.broker.read(AT_TOPIC) is None, "a stopped source's copy never expired"


# ---------------------------------------------------------------------------
# countdown with another writer of <subject>/at
# ---------------------------------------------------------------------------
IN_TOPIC = f"composeio/global/{SUBJECT}/in"


class _MqttMsg:
    """What paho hands the transport's `_on_message`: topic, payload bytes,
    the retain flag and the MQTT 5 Message Expiry Interval."""

    def __init__(self, topic, payload, retain, expiry):
        self.topic, self.payload, self.retain = topic, payload.encode(), retain
        self.properties = types.SimpleNamespace(MessageExpiryInterval=expiry)


def _foreign_at(world, value):
    """The exact wire payload another app's own bus sends for `<subject>/at`."""
    capture = FakeBroker(world.clock)
    t2 = MQTTTransport(broker="test.local", client_id="scene")
    t2._client, t2._connected = FakeClient(capture), True
    b2 = ComposeIOBus(bus_id="scene", global_transport=t2)
    b2.register_namespace(f"{SUBJECT}/at", "json", scope=Scope.GLOBAL,
                          quiet_by_construction=True)
    b2.publish_state(f"{SUBJECT}/at", value, source="scene-app")
    return capture.log[-1][2]


def _deliver(world, payload, *, retained):
    """Hand a broker delivery to the console's REAL transport inbound path."""
    world.transport._on_message(world.transport._client, None,
                                _MqttMsg(AT_TOPIC, payload, retained, H - 5))


def _listening(world, monkeypatch):
    """Start the console bus so inbound broker traffic is dispatched to its
    subscribers and monitors (`start()` wires that). The transport's own network
    start is stubbed: the fake client is already "connected"."""
    monkeypatch.setattr(world.transport, "start", lambda *a, **k: None)
    world.bus.start(announce_time=False)
    seen = []
    world.bus.on_message(lambda m: seen.append(m) if m.namespace == f"{SUBJECT}/at"
                         and m.source == "scene-app" else None)
    return seen


def _ticks(world, bus_clock, seconds):
    for _ in range(seconds):
        world.clock.t += 1.0
        bus_clock.tick_once(now=world.clock.t)


def _countdown_at_sends(world, since=0.0):
    return [(t, json.loads(p)["val"]) for t, tp, p in world.broker.log
            if tp == AT_TOPIC and t >= since and json.loads(p)["src"] == "countdown"]


def _last_in(world):
    return [json.loads(p)["val"] for _, tp, p in world.broker.log if tp == IN_TOPIC][-1]


def test_a_foreign_target_retained_before_schedule_does_not_replace_the_new_schedule(world, monkeypatch):
    """Another writer's older `/at` sits retained on the broker; `schedule()`
    subscribes `/at` and the broker hands that copy back RETAINED. The new
    schedule stands: the service keeps its own target, every `/at` it sends (the
    first and each renewal) carries the new time, and `/in` counts to it."""
    seen = _listening(world, monkeypatch)
    foreign = int(world.clock.t) + 300
    payload = _foreign_at(world, foreign)
    bus_clock = BusClock(autostart=False)
    svc = CountdownService(world.bus, clock=bus_clock)
    new = int(world.clock.t) + 600
    svc.schedule(SUBJECT, at_unix=new, now=world.clock.t)
    _deliver(world, payload, retained=True)
    assert len(seen) == 1 and seen[0].retained, "the retained delivery never reached the bus"
    _ticks(world, bus_clock, H)
    try:
        assert svc.active[SUBJECT].at_unix == new, "the retained foreign copy replaced the schedule"
        sends = _countdown_at_sends(world)
        assert len(sends) >= 3, f"the target was not renewed: {sends}"
        assert all(v == new for _, v in sends), f"a foreign value went out as countdown: {sends}"
        assert _last_in(world) == new - int(world.clock.t)
    finally:
        svc.stop()


def test_a_live_foreign_target_after_schedule_is_adopted_and_renewal_stops(world, monkeypatch):
    """A LIVE write of `/at` by another writer after `schedule()` is the schedule
    now: the service adopts it, `/in` counts to the foreign time, and the
    service never re-sends `/at` again."""
    seen = _listening(world, monkeypatch)
    bus_clock = BusClock(autostart=False)
    svc = CountdownService(world.bus, clock=bus_clock)
    new = int(world.clock.t) + 600
    svc.schedule(SUBJECT, at_unix=new, now=world.clock.t)
    _ticks(world, bus_clock, 5)
    foreign = int(world.clock.t) + 300
    written = world.clock.t
    _deliver(world, _foreign_at(world, foreign), retained=False)
    assert len(seen) == 1 and not seen[0].retained, "the live delivery never reached the bus"
    _ticks(world, bus_clock, H)
    try:
        assert svc.active[SUBJECT].at_unix == foreign, "the live foreign write was not adopted"
        assert _countdown_at_sends(world, since=written) == [], \
            "the service kept renewing after another writer took the schedule"
        assert _last_in(world) == foreign - int(world.clock.t)
    finally:
        svc.stop()


# ---------------------------------------------------------------------------
# decisions_curator: self/decisions
# ---------------------------------------------------------------------------
DEC_TOPIC = "composeio/global/self/decisions"
PROJECTION = {"anchor": "DEC-X", "corpus": "c", "nodes": [{"id": "DEC-X"}], "edges": []}


class _Ops:
    def __init__(self, *a, **k):
        pass

    def dispatch(self, name, arguments):
        return {"success": True, "changed": True}


class _Stop:
    """A stop event for the REAL `source_bus.park`: each `wait(poll_s)` advances
    the injected clock by `poll_s`; the first wait delivers one curate intent;
    `stop_at` (seconds) ends the park there."""

    def __init__(self, world, *, seconds, intent=True, probe=None):
        self.world, self.left, self.intent, self.probe = world, seconds, intent, probe

    def wait(self, poll_s):
        if self.intent:
            self.intent = False
            self.world.bus.publish_state(
                decisions_curator.CURATE_NS,
                {"id": "DEC-X", "op": "prioritize", "value": "high", "corpus": "c"},
                source="decisions-tab")
        if self.left <= 0:
            return True
        self.left -= poll_s
        self.world.clock.t += poll_s
        if self.probe is not None:
            self.probe(self.world.clock.t)
        return False


def _run_curator(world, monkeypatch, *, seconds, intent=True, probe=None):
    from composeio.decision_ops import mcp_server
    monkeypatch.setattr(mcp_server, "DecisionOpsMcp", _Ops)
    pub = types.ModuleType("decisions_publisher")
    pub.build_projection = lambda anchor, corpus, depth, root: dict(PROJECTION)
    monkeypatch.setitem(sys.modules, "decisions_publisher", pub)
    stop = _Stop(world, seconds=seconds, intent=intent, probe=probe)
    assert decisions_curator.run("x", "c", str(world.tmp), bus=world.bus, stop=stop) == 0


def test_a_curated_projection_stays_retained_across_three_horizons(world, monkeypatch):
    """After one curate operation and no further ones, `self/decisions` is still
    on the broker after 3 H, and the renewed value is that same projection."""
    samples = []
    _run_curator(world, monkeypatch, seconds=3 * H + 2,
                 probe=lambda now: samples.append(world.broker.read(DEC_TOPIC)))
    assert samples and all(s is not None for s in samples), \
        "the retained decisions projection lapsed while the curator was running"
    assert json.loads(world.broker.read(DEC_TOPIC)[0])["val"] == PROJECTION


def test_a_curated_projection_is_never_resent_faster_than_a_third_of_the_horizon(world, monkeypatch):
    """Every gap between sends of `self/decisions` is at most H/3 and at least
    H/3 minus two park ticks."""
    _run_curator(world, monkeypatch, seconds=3 * H + 2)
    _gaps_ok(world.broker.sends(DEC_TOPIC), 1.0)


def test_a_stopped_curator_projection_still_expires(world, monkeypatch):
    """Stopped at 0.5 H, the projection was renewed while running and is still
    present at 1.2 H (after the first send would have lapsed), then gone one
    horizon after the last send."""
    _run_curator(world, monkeypatch, seconds=int(0.5 * H))
    last = world.broker.sends(DEC_TOPIC)[-1]
    assert last > 1000.0, "the projection was not renewed while the curator ran"
    world.clock.t = 1000.0 + 1.2 * H
    assert world.broker.read(DEC_TOPIC) is not None
    world.clock.t = last + H
    assert world.broker.read(DEC_TOPIC) is None, "a stopped source's copy never expired"


def test_a_curator_that_never_curated_publishes_nothing(world, monkeypatch):
    """The renewal re-sends only a value the curator itself published: with no
    curate operation, nothing is invented on `self/decisions`."""
    _run_curator(world, monkeypatch, seconds=H, intent=False)
    assert world.broker.sends(DEC_TOPIC) == []
