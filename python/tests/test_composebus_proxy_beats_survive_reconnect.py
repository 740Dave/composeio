"""composebus 0.1.3 proxy heartbeats across an MQTT transport drop and reconnect.

THE CLAIM UNDER TEST. "beat_for state lives in the liveness engine inside the
bus process, independent of the transport; the bus clock keeps ticking through
a drop, so after reconnect the next tick beats for every registered node. While
disconnected, the MQTT transport holds outgoing messages in its bounded queue,
so held beats may flush on reconnect, which is harmless."

THE RIG. No broker. Two buses, each with a real `MQTTTransport` whose paho
client is a fake (the repo's transport tests fake paho at the same boundary):

    hub bus --MQTTTransport--> FakeBroker --MQTTTransport--> rx bus
    (beats for itself and              (records every     (the existing
     for A, B, C)                       payload it        HeartbeatReceiver,
                                        carries)          on a hand-driven clock)

A drop is paho's `on_disconnect` on the hub's transport; a reconnect is paho's
`on_connect` with rc 0, which re-subscribes and flushes the held queue. The hub's
heartbeat tick is driven by hand (detached from the process clock after start)
in lockstep with the receiver's monotonic clock, so every verdict is exact. One
test runs the REAL process clock to show it keeps ticking through a drop.

Every positive check has a negative control: the planted fault (a drop that
clears the registered set) is shown to fail check (1).
"""
from __future__ import annotations

import json
import time

import pytest

pytest.importorskip("paho.mqtt.client")

from composebus.bus import ComposeIOBus                      # noqa: E402
from composebus.bus_clock import shared_clock                # noqa: E402
from composebus.plugins.liveness import LivenessEngine       # noqa: E402
from composeio.transport_mqtt import MQTTTransport           # noqa: E402

INTERVAL = 5.0          # the declared `_bus/heartbeat` cadence
SILENT_AFTER = 3 * INTERVAL
T0 = 1000.0             # receiver clock origin
NODES = ("agent-a", "agent-b", "agent-c")
HUB_PLUGINS = {"state_manager", "discovery", "liveness", "log"}   # no time


# --------------------------------------------------------------------------- #
# The boundary fakes
# --------------------------------------------------------------------------- #
class FakeMqttMessage:
    def __init__(self, topic: str, payload: str, retain: bool):
        self.topic = topic
        self.payload = payload.encode()
        self.retain = retain
        self.properties = None


class FakeBroker:
    """Delivers each publish to every OTHER attached transport, and records
    (decoded payload, receiver-clock time of delivery) for every carry."""

    def __init__(self, clock):
        self.clock = clock
        self.transports: list[MQTTTransport] = []
        self.carried: list[tuple[dict, float]] = []

    def deliver(self, sender, topic: str, payload: str, retain: bool) -> None:
        self.carried.append((json.loads(payload), self.clock()))
        for t in self.transports:
            if t._client is not sender:
                t._on_message(t._client, None,
                              FakeMqttMessage(topic, payload, retain))


class FakePaho:
    """paho's client surface as `MQTTTransport` uses it after `start()`."""

    def __init__(self, broker: FakeBroker):
        self.broker = broker

    def publish(self, topic, payload, qos=0, retain=False, properties=None):
        self.broker.deliver(self, topic, payload, retain)

    def subscribe(self, topic, qos=1, options=None, **kw):
        pass

    def message_callback_add(self, *a, **kw):
        pass

    def loop_stop(self):                  # called by MQTTTransport.stop()
        pass

    def disconnect(self):
        pass


class FakeClock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _transport(broker: FakeBroker, cid: str) -> MQTTTransport:
    t = MQTTTransport(broker="test.local", client_id=cid)
    t._client = FakePaho(broker)          # as start() would leave it; start() is then a no-op
    broker.transports.append(t)
    return t


class Rig:
    def __init__(self, *, real_clock: bool = False, cadence: float = INTERVAL):
        self.clock = FakeClock()
        self.broker = FakeBroker(self.clock)
        self.hub_t = _transport(self.broker, "hub")
        self.rx_t = _transport(self.broker, "rx")
        self.rx = ComposeIOBus(bus_id="rx", clock=self.clock,
                               default_plugins={"liveness"})
        self.hub = ComposeIOBus(bus_id="hub", default_plugins=HUB_PLUGINS)
        if cadence != INTERVAL:
            self.hub.register_namespace("_bus/heartbeat", "json",
                                        refresh_interval=cadence)
        self.rx.attach_connector(self.rx_t, "global")
        self.hub.attach_connector(self.hub_t, "global")
        self.rx_t._on_connect(self.rx_t._client, None, {}, 0)
        self.hub_t._on_connect(self.hub_t._client, None, {}, 0)
        self.rx.start(announce_time=False)     # receiver only: no clock of its own
        self.hub.start()                       # prompt beat for "hub"
        self.eng: LivenessEngine = self.hub._liveness_engine
        if not real_clock:
            # Drive the hub's heartbeat tick by hand, in lockstep with rx's clock.
            assert shared_clock().detach(self.eng._tick)

    # -- time and link control ------------------------------------------- #
    def at(self, t: float) -> None:
        assert T0 + t >= self.clock.t, "time runs forward only"
        self.clock.t = T0 + t

    def tick(self, t: float) -> None:
        """The hub's heartbeat tick at elapsed time t."""
        self.at(t)
        self.eng._tick(0.0)

    def drop(self) -> None:
        self.hub_t._on_disconnect(self.hub_t._client, None, 7)
        assert not self.hub_t.is_connected

    def reconnect(self) -> None:
        self.hub_t._on_connect(self.hub_t._client, None, {}, 0)
        assert self.hub_t.is_connected

    # -- wire reads ------------------------------------------------------- #
    def beats(self, node=None, *, delivered_after=None):
        out = [(p, at) for p, at in self.broker.carried
               if p["ns"] == "_bus/heartbeat"]
        if node is not None:
            out = [(p, at) for p, at in out if p["val"]["node"] == node]
        if delivered_after is not None:
            out = [(p, at) for p, at in out if at > T0 + delivered_after]
        return out

    def alive(self, node: str) -> bool:
        return self.rx.node_is_alive(node)

    def close(self) -> None:
        self.hub.stop()
        self.rx.stop()


@pytest.fixture
def rig():
    r = Rig()
    yield r
    r.close()


def _beat_ts_at_creation(hub: ComposeIOBus, node: str) -> dict[int, float]:
    """seq -> ts for every beat the hub CREATED for `node` (its message log is
    written at send time, before the transport holds anything)."""
    return {m.sequence: m.timestamp for m in hub.message_log
            if m.namespace == "_bus/heartbeat" and m.value["node"] == node}


# --------------------------------------------------------------------------- #
# (1) + (4): every registered node, and the hub itself, beats fresh after reconnect
# --------------------------------------------------------------------------- #
def run_drop_and_reconnect(r: Rig) -> None:
    """Register A, B, C; beat; drop at 12 s; tick through the drop; reconnect at
    32 s; one fresh tick at 35 s. Asserts the post-reconnect verdicts."""
    for n in NODES:
        r.hub.beat_for(n)
    assert all(r.alive(n) for n in (*NODES, "hub"))
    r.tick(5.0)
    r.tick(10.0)
    r.at(12.0)
    r.drop()
    for t in (15.0, 20.0, 25.0, 30.0):
        r.tick(t)
    r.at(31.0)
    # Nothing reached rx during the drop: every node is silent there.
    assert not any(r.alive(n) for n in (*NODES, "hub"))
    r.at(32.0)
    r.reconnect()
    r.tick(35.0)                                  # the first tick after reconnect
    for n in (*NODES, "hub"):
        fresh = [p for p, at in r.beats(n, delivered_after=32.0)
                 if p["ts"] >= r.reconnect_wall]
        assert fresh, f"no beat CREATED after reconnect for {n}"
    # 14.9 s after the 35 s tick. The flush at 32 s alone would have expired
    # at 47 s, so ALIVE at 49.9 s is the 35 s tick's beat, not the flush.
    r.at(35.0 + SILENT_AFTER - 0.1)
    for n in (*NODES, "hub"):
        assert r.alive(n), f"{n} not alive after reconnect"
    r.at(35.0 + SILENT_AFTER)
    assert not any(r.alive(n) for n in (*NODES, "hub")), "negative control"


@pytest.fixture
def wall_marked_rig():
    r = Rig()
    orig = r.reconnect

    def reconnect():
        time.sleep(0.002)                 # held beats' ts strictly precede this
        r.reconnect_wall = time.time()
        orig()

    r.reconnect = reconnect
    yield r
    r.close()


def test_1_4_a_b_c_and_the_hub_beat_fresh_after_a_drop_and_reconnect(wall_marked_rig):
    r = wall_marked_rig
    run_drop_and_reconnect(r)
    assert r.eng.proxied_nodes == NODES
    # (4) the hub's own beat rode every tick through the drop: 1 prompt + 7 ticks.
    hub_created = _beat_ts_at_creation(r.hub, "hub")
    assert len(hub_created) == 1 + 7
    # and every one of them reached the wire, the held ones on reconnect.
    assert sorted(p["seq"] for p, _ in r.beats("hub")) == sorted(hub_created)


def test_NEGATIVE_planted_fault_a_drop_that_clears_the_registered_set_fails_1(
        wall_marked_rig, monkeypatch):
    """Planted fault: the transport drop wipes the liveness engine's proxy set."""
    r = wall_marked_rig
    real = MQTTTransport._on_disconnect

    def clearing_on_disconnect(self, client, userdata, rc, properties=None):
        real(self, client, userdata, rc, properties)
        with r.eng._proxies_lock:
            r.eng._proxies.clear()

    monkeypatch.setattr(MQTTTransport, "_on_disconnect", clearing_on_disconnect)
    with pytest.raises(AssertionError, match="no beat CREATED after reconnect for agent-a"):
        run_drop_and_reconnect(r)
    assert r.eng.proxied_nodes == ()


def test_1_4_the_real_process_clock_keeps_ticking_through_a_drop():
    """The real shared BusClock, at a 50 ms cadence: beats keep being CREATED
    while the link is down (they land in the held queue), and go out after."""
    r = Rig(real_clock=True, cadence=0.05)
    try:
        r.hub.beat_for("agent-a")
        r.drop()
        held_before = len(r.hub_t._pending)
        # 10 s, not 2: the shared clock thread re-reads its period only after
        # each wait, so if an earlier rig (5 s cadence) set it, the first tick
        # at 50 ms can be up to one 5 s wait away. Typical runtime is ~0.3 s.
        deadline = time.time() + 10.0
        while time.time() < deadline and len(r.hub_t._pending) < held_before + 6:
            time.sleep(0.01)
        held = [m.value["node"] for m in r.hub_t._pending]
        assert held.count("hub") >= 3 and held.count("agent-a") >= 3, held
        r.reconnect()
        assert r.hub_t._pending == []
        n = len(r.beats("agent-a"))
        deadline = time.time() + 10.0
        while time.time() < deadline and len(r.beats("agent-a")) < n + 3:
            time.sleep(0.01)
        assert len(r.beats("agent-a")) >= n + 3, "no beats after reconnect"
    finally:
        r.close()


# --------------------------------------------------------------------------- #
# (2) a node removed DURING the drop does not reappear after reconnect
# --------------------------------------------------------------------------- #
def _remove_b_during_a_short_drop(r: Rig) -> float:
    """Returns the elapsed time of B's last pre-removal beat."""
    for n in NODES:
        r.hub.beat_for(n)
    r.tick(5.0)
    r.tick(10.0)
    r.at(12.0)
    r.drop()
    r.tick(15.0)                         # B's last beat: created, held
    r.at(17.0)
    r.removed_wall = time.time()
    assert r.hub.stop_beat_for("agent-b") is True
    time.sleep(0.002)
    r.tick(20.0)
    r.at(22.0)
    r.reconnect()                        # flushes the held beats, B's 15 s one included
    r.tick(25.0)
    return 15.0


def test_2_no_beat_for_a_removed_node_is_created_after_its_removal(rig):
    r = rig
    _remove_b_during_a_short_drop(r)
    for t in (30.0, 35.0, 40.0):
        r.tick(t)
    late = [p for p, _ in r.beats("agent-b") if p["ts"] > r.removed_wall]
    assert late == [], "a beat for agent-b was created after stop_beat_for"
    assert "agent-b" not in r.eng.proxied_nodes
    # A and C kept beating after reconnect (control: the wire is not just quiet)
    for n in ("agent-a", "agent-c"):
        assert any(p["ts"] > r.removed_wall for p, _ in r.beats(n))


@pytest.mark.xfail(strict=True, reason=(
    "DEFECT: a beat held during the drop is flushed on reconnect and the "
    "HeartbeatReceiver stamps it with its RECEIPT time (it never reads `ts`), "
    "so a node removed during the drop is judged alive again for a full "
    "3 intervals after the reconnect"))
def test_2_3_a_removed_node_is_silent_3_intervals_after_its_last_pre_removal_beat(rig):
    r = rig
    last = _remove_b_during_a_short_drop(r)
    # rx heard B's 10 s beat before the drop, then the held 15 s beat in the
    # flush at 22 s. B's last beat was CREATED at 15 s, so from 30 s on it
    # must read silent, and the age the receiver reports must count from 15 s.
    r.at(last + SILENT_AFTER)
    age = r.rx._heartbeat_rx.age("agent-b")
    assert not r.alive("agent-b"), (
        f"agent-b, removed at 17 s with its last beat created at "
        f"{last:.0f} s, is judged ALIVE at {last + SILENT_AFTER:.0f} s; the "
        f"receiver dates its last beat {age:.1f} s old (the flush at 22 s)")
    assert age >= SILENT_AFTER


# --------------------------------------------------------------------------- #
# (3) held beats keep their creation ts; the queue bound holds on a long drop
# --------------------------------------------------------------------------- #
def test_3_flushed_beats_carry_the_ts_they_were_created_with(rig):
    r = rig
    for n in NODES:
        r.hub.beat_for(n)
    r.at(12.0)
    r.drop()
    r.tick(15.0)
    r.tick(20.0)
    held = list(r.hub_t._pending)
    assert len(held) == 2 * 4
    time.sleep(0.002)
    reconnect_wall = time.time()
    r.at(22.0)
    r.reconnect()
    flushed = {(p["src"], p["seq"]): p["ts"]
               for p, at in r.beats(delivered_after=21.0)}
    for m in held:
        assert flushed[(m.source, m.sequence)] == m.timestamp
        assert m.timestamp < reconnect_wall
    for n in (*NODES, "hub"):
        created = _beat_ts_at_creation(r.hub, n)
        for p, _ in r.beats(n):
            assert p["ts"] == created[p["seq"]]


def test_3_a_long_drop_never_holds_more_than_the_queue_bound(rig):
    r = rig
    for n in NODES:
        r.hub.beat_for(n)
    r.at(2.0)
    r.drop()
    r.tick(5.0)
    r.at(6.0)
    r.hub.stop_beat_for("agent-b")       # removed early in a LONG drop
    cap = MQTTTransport.PENDING_MAX
    peak = 0
    ticks = 100                          # 500 s down, 3 beats per tick
    for i in range(ticks):
        r.tick(10.0 + 5.0 * i)
        peak = max(peak, len(r.hub_t._pending))
    assert peak == cap
    assert len(r.hub_t._pending) == cap
    assert r.hub_t._pending_dropped == 4 + 3 * ticks - cap
    newest = [m.sequence for m in r.hub_t._pending]
    r.at(10.0 + 5.0 * ticks)
    r.reconnect()
    after = 10.0 + 5.0 * (ticks - 1)
    flushed = [p["seq"] for p, _ in r.beats(delivered_after=after)]
    assert flushed == newest, "the flush is the newest `cap` beats, in order"
    # B's held beats were the oldest, so the bound evicted them: B stays silent.
    assert not r.alive("agent-b")
    assert all(r.alive(n) for n in ("agent-a", "agent-c", "hub"))
