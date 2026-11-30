"""composebus 0.1.3: choosing the default plug-ins, and proxy heartbeats.

Two additions to existing kernel plug-ins ([CXC-CS-DEFAULT-PLUGINS],
[CXC-CS-LIVENESS-FRESHNESS-SPLIT]):

* `ComposeIOBus(default_plugins=...)` picks which of the five default plug-ins a
  bus installs. A client bus that shares a broker with a bus master leaves out
  `time` (it must not add a second `_bus/time` publisher) and keeps `liveness`.
* `bus.beat_for(node)` / `bus.stop_beat_for(node)`: one bus beats on behalf of a
  changing set of nodes, in exactly the native wire shape, so the existing
  receiver judges each as a node.

Every positive check has a negative control: the wire-shape checker and the
"no _bus/time" checker are each shown to FAIL on a planted bad input.
"""
from __future__ import annotations

import time

import pytest

from composebus.bus import BUS_HEARTBEAT_INTERVAL_S, DEFAULT_PLUGINS, ComposeIOBus
from composebus.bus_clock import shared_clock
from composebus.transport import BusMessage, MessageType
from composebus.transport_local import LocalTransport

CLIENT_PLUGINS = {"state_manager", "discovery", "liveness", "log"}   # no time


class FakeClock:
    """A monotonic clock driven by hand (the receiver's `_mono`)."""

    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class RecordingTransport(LocalTransport):
    def __init__(self):
        super().__init__()
        self.messages: list[BusMessage] = []

    def send(self, message):
        self.messages.append(message)
        super().send(message)


def _beats(messages, node=None):
    out = [m for m in messages if m.namespace == "_bus/heartbeat"]
    if node is not None:
        out = [m for m in out if m.value.get("node") == node]
    return out


def _times(messages):
    return [m for m in messages if m.namespace == "_bus/time"]


# --- the checkers, shared by the tests and their negative controls ----------- #
def assert_native_wire_shape(msg: BusMessage, node: str, interval_s: float):
    """A beat for `node` is field-by-field the shape a native beat has."""
    assert msg.namespace == "_bus/heartbeat"
    assert msg.type is MessageType.HEARTBEAT
    assert msg.scope == "global"
    assert isinstance(msg.value, dict)
    assert set(msg.value) == {"node", "uptime_s", "interval_s"}, msg.value
    assert msg.source == node, f"envelope src {msg.source!r} != {node!r}"
    assert msg.value["node"] == node, f"val.node {msg.value['node']!r} != {node!r}"
    assert msg.source == msg.value["node"], "src and val.node disagree"
    assert msg.value["interval_s"] == interval_s
    assert isinstance(msg.value["uptime_s"], int) and msg.value["uptime_s"] >= 0


def assert_no_bus_time(messages):
    ticks = _times(messages)
    assert ticks == [], f"client bus published _bus/time {len(ticks)} time(s)"


# =========================================================================== #
# A. default_plugins
# =========================================================================== #
def test_a_bare_bus_installs_all_five_default_plugins_in_order():
    bus = ComposeIOBus(bus_id="bare")
    assert DEFAULT_PLUGINS == ("state_manager", "discovery", "time", "liveness", "log")
    assert bus.default_plugins == DEFAULT_PLUGINS
    assert bus._binding_engine is not None
    assert bus._time_engine is not None
    assert bus._liveness_engine is not None
    assert bus._log_engine is not None
    # start-hook order is time-then-liveness, as in 0.1.2
    assert [h.__self__.__class__.__name__ for h in bus._start_hooks] == [
        "TimeEngine", "LivenessEngine"]


def test_an_explicit_full_set_equals_the_default():
    a = ComposeIOBus(bus_id="a")
    b = ComposeIOBus(bus_id="b", default_plugins=set(DEFAULT_PLUGINS))
    assert a.default_plugins == b.default_plugins
    assert ([h.__self__.__class__.__name__ for h in a._start_hooks]
            == [h.__self__.__class__.__name__ for h in b._start_hooks])
    assert len(a._post_publish_hooks) == len(b._post_publish_hooks)
    assert len(a._module_hooks) == len(b._module_hooks)


def test_a_bare_bus_still_ticks_time_and_beats_on_start():
    sink = RecordingTransport()
    bus = ComposeIOBus(bus_id="bare", global_transport=sink)
    bus.start()
    try:
        assert len(_times(sink.messages)) == 1
        beats = _beats(sink.messages)
        assert len(beats) == 1
        assert_native_wire_shape(beats[0], "bare", BUS_HEARTBEAT_INTERVAL_S)
        assert bus.clock_interval == 1.0
    finally:
        bus.stop()


def test_a_client_bus_without_time_publishes_no_bus_time_but_still_beats():
    sink = RecordingTransport()
    client = ComposeIOBus(bus_id="client", global_transport=sink,
                          default_plugins=CLIENT_PLUGINS)
    # A fast declared cadence for BOTH namespaces, so the real shared clock
    # would tick _bus/time several times in the window if anything published it.
    client.register_namespace("_bus/time", "json", refresh_interval=0.05)
    client.register_namespace("_bus/heartbeat", "json", refresh_interval=0.05)
    client.start()
    try:
        deadline = time.time() + 2.0
        while time.time() < deadline and len(_beats(sink.messages)) < 4:
            time.sleep(0.02)
        assert len(_beats(sink.messages)) >= 4, "the client bus stopped beating"
        assert_no_bus_time(sink.messages)
        assert_no_bus_time(client.message_log)
        assert client._time_engine is None
        assert client.clock_interval is None
        assert client.node_is_alive("client") is True   # D2 self-liveness kept
    finally:
        client.stop()


def test_NEGATIVE_the_no_bus_time_check_fails_on_a_bus_that_ticks():
    """Planted fault: a 'client' bus that still has the time plug-in."""
    sink = RecordingTransport()
    leaky = ComposeIOBus(bus_id="leaky", global_transport=sink)   # all five
    leaky.start()
    try:
        with pytest.raises(AssertionError, match="_bus/time"):
            assert_no_bus_time(sink.messages)
    finally:
        leaky.stop()


def test_unknown_or_string_default_plugins_are_refused():
    with pytest.raises(ValueError, match="unknown default plug-in"):
        ComposeIOBus(default_plugins={"time", "clock"})
    with pytest.raises(TypeError):
        ComposeIOBus(default_plugins="time")


def test_a_bus_without_a_plugin_names_it_when_its_method_is_called():
    bus = ComposeIOBus(bus_id="thin", default_plugins=set())
    assert bus.default_plugins == ()
    with pytest.raises(RuntimeError, match="'state_manager'"):
        bus.add_binding("a", "b")
    with pytest.raises(RuntimeError, match="'log'"):
        bus.publish_log("x", 1)
    with pytest.raises(RuntimeError, match="'liveness'"):
        bus.publish_heartbeat()
    with pytest.raises(RuntimeError, match="'liveness'"):
        bus.beat_for("agent-x")
    assert bus.status()["bindings"] == []
    # an inbound beat on a bus with no receiver is dispatched, not a crash
    bus._dispatch_freshness(BusMessage(
        namespace="_bus/heartbeat", type=MessageType.HEARTBEAT,
        value={"node": "peer", "uptime_s": 1, "interval_s": 5.0},
        source="peer", scope="global"))


# =========================================================================== #
# B. proxy beats
# =========================================================================== #
def _hub_and_receiver():
    wire = LocalTransport()
    wire._running = True
    clock = FakeClock()
    rx = ComposeIOBus(bus_id="rx", clock=clock)
    hub = ComposeIOBus(bus_id="hub", default_plugins=CLIENT_PLUGINS)
    rx.attach_connector(wire, "global")
    hub.attach_connector(wire, "global")
    return hub, rx, clock


def test_proxy_beats_for_three_nodes_are_alive_and_a_removed_one_goes_silent():
    hub, rx, clock = _hub_and_receiver()
    ids = ["agent-a1", "agent-b2", "agent-c3"]
    rx.start()
    hub.start()
    try:
        # negative control: nothing heard yet
        assert not any(rx.node_is_alive(n) for n in ids)
        for n in ids:
            hub.beat_for(n)                  # prompt beat on a running bus
        assert all(rx.node_is_alive(n) for n in ids)
        assert hub._liveness_engine.proxied_nodes == tuple(ids)

        eng = hub._liveness_engine
        assert hub.stop_beat_for("agent-b2") is True
        assert hub.stop_beat_for("agent-b2") is False
        # Drive the hub's heartbeat tick by hand at the 5 s cadence while the
        # receiver's clock advances by the same amount.
        for _ in range(2):
            clock.advance(5.0)
            eng._tick(0.0)
        clock.advance(4.9)                   # 14.9 s since agent-b2's last beat
        assert rx.node_is_alive("agent-b2") is True
        clock.advance(0.1)                   # 15.0 s = 3 intervals: silent
        assert rx.node_is_alive("agent-b2") is False
        assert rx.node_is_alive("agent-a1") is True
        assert rx.node_is_alive("agent-c3") is True
        assert rx.node_is_alive("hub") is True   # the hub's own beat continues
    finally:
        hub.stop()
        rx.stop()


def test_proxy_beats_ride_the_bus_clock_with_one_subscriber():
    sink = RecordingTransport()
    hub = ComposeIOBus(bus_id="hub", global_transport=sink,
                       default_plugins=CLIENT_PLUGINS)
    hub.register_namespace("_bus/heartbeat", "json", refresh_interval=0.05)
    before = shared_clock().subscriber_count
    hub.start()
    try:
        hub.beat_for("agent-1")
        hub.beat_for("agent-2")
        assert shared_clock().subscriber_count == before + 1
        deadline = time.time() + 2.0
        while time.time() < deadline and min(
                len(_beats(sink.messages, "agent-1")),
                len(_beats(sink.messages, "agent-2"))) < 3:
            time.sleep(0.02)
        assert len(_beats(sink.messages, "agent-1")) >= 3
        assert len(_beats(sink.messages, "agent-2")) >= 3
        hub.stop_beat_for("agent-1")
        n1 = len(_beats(sink.messages, "agent-1"))
        n2 = len(_beats(sink.messages, "agent-2"))
        time.sleep(0.3)
        assert len(_beats(sink.messages, "agent-1")) == n1, "removed node still beats"
        assert len(_beats(sink.messages, "agent-2")) > n2
    finally:
        hub.stop()


def test_a_proxy_beat_has_the_native_wire_shape_field_by_field():
    sink = RecordingTransport()
    hub = ComposeIOBus(bus_id="hub", global_transport=sink,
                       default_plugins=CLIENT_PLUGINS)
    hub.start()
    try:
        hub.beat_for("agent-42", started_at=time.time() - 30)
        native = _beats(sink.messages, "hub")[-1]
        proxy = _beats(sink.messages, "agent-42")[-1]
        assert_native_wire_shape(native, "hub", 5.0)
        assert_native_wire_shape(proxy, "agent-42", 5.0)
        assert 29 <= proxy.value["uptime_s"] <= 31
        # field by field, the two envelopes differ only in the node id, the
        # uptime and the per-message stamps
        n, p = native.to_json(), proxy.to_json()
        assert set(n) == set(p)
        for key in n:
            if key in ("src", "seq", "ts", "val"):
                continue
            assert n[key] == p[key], key
        assert set(n["val"]) == set(p["val"])
        assert n["val"]["interval_s"] == p["val"]["interval_s"]
        assert p["src"] == p["val"]["node"] == "agent-42"
    finally:
        hub.stop()


def test_NEGATIVE_the_wire_shape_check_fails_when_src_differs_from_node():
    """Planted fault: a proxy beat whose envelope still names the hub."""
    bad = BusMessage(
        namespace="_bus/heartbeat", type=MessageType.HEARTBEAT,
        value={"node": "agent-42", "uptime_s": 3, "interval_s": 5.0},
        source="hub", scope="global")
    with pytest.raises(AssertionError, match="src"):
        assert_native_wire_shape(bad, "agent-42", 5.0)


def test_proxy_beats_never_claim_the_bus_own_id_unless_asked():
    sink = RecordingTransport()
    hub = ComposeIOBus(bus_id="hub", global_transport=sink,
                       default_plugins=CLIENT_PLUGINS)
    hub.start()
    try:
        with pytest.raises(ValueError, match="own id"):
            hub.beat_for("hub")
        hub.beat_for("agent-7")
        hub._liveness_engine._tick(0.0)
        own = _beats(sink.messages, "hub")
        assert len(own) == 2               # start beat + one tick, never doubled
        for m in _beats(sink.messages, "agent-7"):
            assert m.source == "agent-7"
        # asked explicitly: one beat in the bus's own name
        hub.publish_heartbeat(node="hub")
        assert len(_beats(sink.messages, "hub")) == 3
    finally:
        hub.stop()


def test_beat_for_before_start_sends_nothing_until_the_bus_starts():
    sink = RecordingTransport()
    hub = ComposeIOBus(bus_id="hub", global_transport=sink,
                       default_plugins=CLIENT_PLUGINS)
    hub.beat_for("agent-early")
    assert _beats(sink.messages) == []
    hub.start()
    try:
        assert len(_beats(sink.messages, "agent-early")) == 1
    finally:
        hub.stop()
