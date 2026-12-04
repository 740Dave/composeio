"""[CXC-SOB-NETWORK-LOOP-SURVIVES]: paho's network thread survives ANY exception, loudly,
and health() reads DOWN while the link is down.

THE DEFECT (2026-11-29). The live
console, the launch bar and the app launcher each logged, when the broker host was
rebooted:

    Exception in thread Thread-1 (_thread_main):
      ... paho/mqtt/client.py loop_forever -> _loop -> loop_read -> _packet_read
      -> _sock_recv -> self._sock.recv(bufsize)
    TimeoutError: [Errno 60] Operation timed out

paho 1.6.1's `_packet_read` turns only `BlockingIOError` and `ConnectionError` into a
return code. `TimeoutError` (ETIMEDOUT) is an `OSError` but NOT a `ConnectionError`, so
it escapes `loop_forever`, ends the `loop_start` thread, and paho's own reconnect never
runs. No `on_disconnect` fires either, so `MQTTTransport.health()` and
`bus_client.health()` kept reading `connected: True` for a socket that was gone. The
process stayed up, its in-process daemons kept logging, and it was off the bus for 14 h.

THE INSTRUMENT. No broker binary is needed: `_FakeBroker` is a TCP listener that
answers every MQTT 5 CONNECT with a success CONNACK, drains whatever the client sends,
and can be told to make the client's socket readable (`poke`) or to refuse new
sessions (`gate`). The fault is injected where the real one was raised: the client's
`_sock_recv`, so the exception travels paho's real `_packet_read` / `loop_read` /
`_loop` / `loop_forever` / `_thread_main` frames.

Parametrized over every way a paho network thread is started in this repository:
the bare `paho_compat.new_paho_client` client (what the Intelligence launcher uses),
`MQTTTransport` (the console's bus) and `bus_client` (the shared publish connection).
TWO PAHO GENERATIONS. The above is paho 1.6.1. paho 2.x returns MQTT_ERR_CONN_LOST
for EVERY `OSError` from a receive, calls `on_disconnect` and reconnects on its own, so
the supervisor has nothing to catch; any other exception still escapes it. The tests ask
the installed paho which of the two it does (`_escapes_paho`) and expect that one by
name. What a user sees is the same on both: down, loud, back, nothing lost.

A future way of starting a paho loop that does not go through `new_paho_client` is a
fork of this invariant and must be added here.
"""
from __future__ import annotations

import logging
import socket
import threading
import time

import pytest

mqtt = pytest.importorskip("paho.mqtt.client")

import ast
import re
from pathlib import Path

from composeio import bus_client as bc
from composeio import paho_compat
from composeio.paho_compat import (MQTT_ERR_CONN_LOST, new_paho_client,
                                   network_loop_state, start_network_loop,
                                   stop_network_loop)
from composeio.transport_mqtt import MQTTTransport


# --------------------------------------------------------------------------- #
# A minimal MQTT 5 broker: CONNACK every CONNECT, drain the rest.
# --------------------------------------------------------------------------- #
class _FakeBroker:
    CONNACK_V5 = bytes([0x20, 0x03, 0x00, 0x00, 0x00])
    PINGRESP = bytes([0xD0, 0x00])

    def __init__(self):
        self.port = 0
        self.sessions = 0          # CONNACKs sent
        self.packets: list[int] = []   # packet types received after CONNECT
        self.published: list[tuple[str, float]] = []   # (topic, recv time)
        self.gated = False         # True: accept, then close without CONNACK
        self._conns: list[socket.socket] = []
        self._stop = False
        self._listen()

    def _listen(self):
        ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ls.bind(("127.0.0.1", self.port))
        ls.listen(8)
        self.port = ls.getsockname()[1]
        self._lsock = ls
        threading.Thread(target=self._accept_loop, args=(ls,), daemon=True).start()

    def down(self):
        """The broker goes away: listener closed (connects are REFUSED, so the
        client's socket is None between attempts) and live sessions dropped."""
        try:
            self._lsock.close()
        except OSError:
            pass
        for c in list(self._conns):
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except OSError:
                pass
        self._conns.clear()

    def up(self):
        self._listen()

    def refuse(self):
        """New connections are REFUSED; live sessions stay open."""
        try:
            self._lsock.close()
        except OSError:
            pass

    def _read_packet(self, conn) -> bool:
        first = conn.recv(1)
        if not first:
            return False
        ptype = first[0] >> 4
        mult, length = 1, 0
        while True:
            b = conn.recv(1)
            if not b:
                return False
            length += (b[0] & 0x7F) * mult
            if not b[0] & 0x80:
                break
            mult *= 128
        body = b""
        while length:
            chunk = conn.recv(length)
            if not chunk:
                return False
            body += chunk
            length -= len(chunk)
        if ptype == 3:
            tlen = int.from_bytes(body[:2], "big")
            self.published.append((body[2:2 + tlen].decode(), time.perf_counter()))
            if (first[0] >> 1) & 3:                     # QoS > 0: PUBACK
                mid = body[2 + tlen:4 + tlen]
                conn.sendall(bytes([0x40, 0x02]) + mid)
        self.packets.append(ptype)
        return True

    def _accept_loop(self, ls):
        while not self._stop:
            try:
                conn, _ = ls.accept()
            except OSError:
                return
            if self.gated:
                conn.close()
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            if not self._read_packet(conn):     # CONNECT
                return
            self.packets.pop()
            conn.sendall(self.CONNACK_V5)
            self._conns.append(conn)
            self.sessions += 1
            while self._read_packet(conn):      # drain SUBSCRIBE/PUBLISH/PINGREQ
                pass
        except OSError:
            pass

    def poke(self):
        """Make every live client socket readable, so its loop calls recv."""
        for c in list(self._conns):
            try:
                c.sendall(self.PINGRESP)
            except OSError:
                pass

    def close(self):
        self._stop = True
        try:
            self._lsock.close()
        except OSError:
            pass
        for c in list(self._conns):
            try:
                c.close()
            except OSError:
                pass


def _arm(client, exc):
    """The next `_sock_recv` on `client` raises `exc` (once), from paho's own frame."""
    real = client._sock_recv
    armed = {"exc": exc}

    def _sock_recv(bufsize):
        e = armed.pop("exc", None)
        if e is not None:
            raise e
        return real(bufsize)

    client._sock_recv = _sock_recv


def _escapes_paho(exc) -> bool:
    """Does the INSTALLED paho let `exc`, raised by a receive, out of its loop?

    True: the supervisor catches a crash. False: paho reports a lost connection
    and reconnects itself. Asked of paho's own `_packet_read`, not of its version."""
    client = new_paho_client(mqtt=mqtt, client_id="ask", protocol=mqtt.MQTTv5)
    _arm(client, exc)
    try:
        rc = client._packet_read()
    except type(exc):
        return True
    assert rc == MQTT_ERR_CONN_LOST, rc
    return False


def _held(broker, prefix):
    """What the broker received under `prefix`, in order, repeats included."""
    return [int(t.rsplit("/", 1)[1]) for t, _ in list(broker.published)
            if prefix in t]


def _wait(pred, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


# --------------------------------------------------------------------------- #
# The three ways this repository starts a paho network thread.
# Each yields (client, connected() -> bool, stop()).
# --------------------------------------------------------------------------- #
def _start_bare(port):
    from composeio.transport_mqtt import connect_with_backoff
    client = new_paho_client(mqtt=mqtt, client_id="loop-survives-bare",
                             protocol=mqtt.MQTTv5)
    connect_with_backoff(client, "127.0.0.1", port, keepalive=60,
                         min_delay=1, max_delay=1, clean_start=True)

    def stop():
        stop_network_loop(client)
    return client, client.is_connected, stop


def _start_transport(port):
    t = MQTTTransport(broker="127.0.0.1", port=port, client_id="loop-survives-t")
    t.RECONNECT_MAX_DELAY_S = 1
    t.start()
    return t._client, lambda: t.health()["connected"], t.stop


def _start_bus_client(port):
    bc._reset_for_tests()
    url = f"mqtt://127.0.0.1:{port}"
    client = bc.acquire(url, label="loop-survives")
    client.reconnect_delay_set(min_delay=1, max_delay=1)

    def stop():
        stop_network_loop(client)
        bc._reset_for_tests()
    return client, lambda: bc.health(url)["connected"], stop


STARTERS = {"new_paho_client": _start_bare,
            "MQTTTransport": _start_transport,
            "bus_client": _start_bus_client}

FAULTS = {
    # The exact exception the console died on.
    "TimeoutError-ETIMEDOUT": lambda: TimeoutError(60, "Operation timed out"),
    # Any other OSError paho does not classify (EHOSTUNREACH after a reboot).
    "OSError-EHOSTUNREACH": lambda: OSError(65, "No route to host"),
    # Not an OSError at all: ANY exception must not end the loop.
    "RuntimeError": lambda: RuntimeError("injected fault in the network loop"),
}


@pytest.fixture
def broker():
    b = _FakeBroker()
    yield b
    b.close()


@pytest.mark.parametrize("fault", sorted(FAULTS))
@pytest.mark.parametrize("starter", sorted(STARTERS))
def test_network_loop_survives_any_exception_loudly_and_health_reads_down(
        broker, starter, fault, caplog):
    caplog.set_level(logging.WARNING)
    escapes = _escapes_paho(FAULTS[fault]())
    assert escapes or isinstance(FAULTS[fault](), OSError)
    client, connected, stop = STARTERS[starter](broker.port)
    owner, told = client.on_disconnect, []

    def on_disconnect(c, userdata, rc, properties=None):
        told.append(rc)
        if owner is not None:
            owner(c, userdata, rc, properties)
    client.on_disconnect = on_disconnect
    try:
        assert _wait(connected), "never connected to the fake broker"
        assert broker.sessions == 1
        assert network_loop_state(client) == (True, 0)

        # The broker host goes away: new sessions are refused from here on.
        broker.gated = True
        _arm(client, FAULTS[fault]())
        broker.poke()

        # 1. health() reads DOWN while the link is down. Before the fix the
        #    thread is dead, no on_disconnect ran, and this stays True forever.
        assert _wait(lambda: not connected()), (
            f"{starter}: the network loop died on {fault} and health still "
            f"reads connected=True")

        # 2. The supervisor caught exactly what paho let out: one crash, or
        #    none when paho reports the lost connection itself.
        time.sleep(0.3)
        alive, crashes = network_loop_state(client)
        assert crashes == int(escapes), (
            f"{starter}: the supervisor saw {crashes} crashes")

        # 3. It was LOUD. The owner was told the connection was lost, and a
        #    crash is one ERROR naming the exception type. A loss that paho
        #    reports is the owner's one WARNING (a bare client has no owner
        #    that logs).
        assert told and told[0] == MQTT_ERR_CONN_LOST, told
        name = type(FAULTS[fault]()).__name__
        crash_lines = [r for r in caplog.records if r.levelno >= logging.ERROR
                       and "CRASHED" in r.getMessage() and name in r.getMessage()]
        assert len(crash_lines) == int(escapes), (
            f"{starter}: {len(crash_lines)} ERROR lines name {name}")
        if owner is not None:
            lost = [r for r in caplog.records if r.levelno == logging.WARNING
                    and "unexpected disconnect" in r.getMessage()]
            assert len(lost) == 1, [r.getMessage() for r in caplog.records]
        for i in range(3):
            client.publish(f"outage/{i}", b"x", qos=1)

        # 4. When the broker is back, the SAME loop reconnects on its own.
        broker.gated = False
        assert _wait(connected, timeout=10), (
            f"{starter}: the broker came back but the client never reconnected")
        assert broker.sessions >= 2
        assert network_loop_state(client) == (True, int(escapes)), (
            f"{starter}: the paho network loop is not running after {fault}")

        # 5. Nothing published during the outage is lost, repeated or reordered.
        assert _wait(lambda: len(_held(broker, "outage/")) >= 3)
        time.sleep(0.1)
        assert _held(broker, "outage/") == [0, 1, 2]
    finally:
        stop()


def test_health_reads_down_when_the_loop_thread_is_gone(broker):
    """Belt and braces: if the loop thread ends by a path the supervisor does
    NOT catch (a BaseException), health() must not keep reading connected.
    No on_disconnect runs then, so only the dead thread can say it."""
    t = MQTTTransport(broker="127.0.0.1", port=broker.port, client_id="loop-gone")
    t.start()
    try:
        assert _wait(lambda: t.health()["connected"])

        class _Killed(BaseException):
            pass

        _arm(t._client, _Killed())             # no paho catches a BaseException
        broker.poke()
        assert _wait(lambda: network_loop_state(t._client)[0] is False)
        assert t._connected is True, "something else marked the link down"
        assert _wait(lambda: t.health()["connected"] is False)
        assert t.is_connected is False
        assert t.health()["loop_alive"] is False
    finally:
        t.stop(), None


def test_stop_flushes_pending_qos1_publishes_before_it_returns(broker):
    """Stopping writes every pending QoS 1 PUBLISH before DISCONNECT, and
    before stop() returns, as paho's loop_stop + disconnect did."""
    t = MQTTTransport(broker="127.0.0.1", port=broker.port, client_id="flush")
    t.start()
    assert _wait(lambda: t.health()["connected"])
    n = 200
    for i in range(n):
        t._client.publish(f"flush/{i}", b"x" * 64, qos=1)
    t.stop()
    # stop() has returned: the broker must already have them all, in order
    # before DISCONNECT (type 14).
    assert _wait(lambda: 14 in broker.packets, timeout=3)
    before = broker.packets[:broker.packets.index(14)]
    assert before.count(3) == n, (
        f"{before.count(3)} of {n} QoS 1 publishes reached the broker before "
        f"DISCONNECT")


def test_the_supervisor_uses_only_public_paho_attributes():
    """A paho private (``x._name``) on a client in paho_compat breaks on a
    paho upgrade; the supervisor must stay on the public API."""
    src = Path(paho_compat.__file__).read_text()
    tree = ast.parse(src)
    hits = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr.startswith("_")
                and not node.attr.startswith("__")):
            base = node.value
            # our own `self._x` inside NetworkLoop is ours, not paho's ...
            if isinstance(base, ast.Name) and base.id == "self":
                continue
            hits.append(f"{ast.unparse(node)} (line {node.lineno})")
    assert not hits, f"paho_compat reaches into private attributes: {hits}"
    # ... and `self.client._x` (paho's) is caught by the walk above, because
    # its base is `self.client`, not `self`. Prove the scan sees that shape:
    probe = ast.parse("self.client._sock_close()")
    assert any(isinstance(n, ast.Attribute) and n.attr == "_sock_close"
               and not (isinstance(n.value, ast.Name) and n.value.id == "self")
               for n in ast.walk(probe))


# --------------------------------------------------------------------------- #
# Publishing DURING an outage, stop races,
# one writer, latency, on_disconnect once, one loud line per outage.
# --------------------------------------------------------------------------- #
def _loop_threads():
    """Live supervised-loop threads started by THIS test (a thread leaked by
    another test module is not this test's business)."""
    return [t for t in threading.enumerate() if t.name.startswith("mqtt-loop-")
            and t.is_alive() and t not in _BEFORE]


_BEFORE: set = set()


@pytest.fixture(autouse=True)
def _snapshot_threads():
    _BEFORE.clear()
    _BEFORE.update(threading.enumerate())
    yield


def _try(f):
    try:
        return ("ok", f())
    except Exception as e:   # noqa: BLE001
        return ("raised", f"{type(e).__name__}: {e}")


def _launcher_shape(port):
    """The launcher and CAN-bridge pattern: connect(), then the loop."""
    client = new_paho_client(mqtt=mqtt, client_id="loop-launcher-shape",
                             protocol=mqtt.MQTTv5)
    client.reconnect_delay_set(min_delay=1, max_delay=1)
    client.connect_async("127.0.0.1", port, keepalive=60)
    start_network_loop(client, name="launcher-shape", min_delay=1, max_delay=1)
    return client, client.is_connected, lambda: stop_network_loop(client, timeout=3)


OUTAGE_STARTERS = {"bus_client": _start_bus_client,
                   "MQTTTransport": _start_transport,
                   "launcher_shape": _launcher_shape}


@pytest.mark.parametrize("starter", sorted(OUTAGE_STARTERS))
def test_a_publish_during_an_outage_never_poisons_the_client(broker, starter):
    """paho 1.6.1's is_published() raises for rc > 0; a
    publish refused during an outage must not make any LATER publish, health
    or stop() raise or lie."""
    client, connected, stop = OUTAGE_STARTERS[starter](broker.port)
    stopped = False
    try:
        assert _wait(connected)
        broker.down()
        assert _wait(lambda: not connected())
        time.sleep(1.3)                  # between reconnect attempts: no socket
        during = [_try(lambda: client.publish("o/q0", b"0", qos=0)),
                  _try(lambda: client.publish("o/held", b"1", qos=1)),
                  _try(lambda: client.publish("o/q0b", b"2", qos=0))]
        assert all(k == "ok" for k, _ in during), during
        assert during[0][1].rc != 0, "a QoS 0 publish with no socket returned rc 0"
        assert not connected()
        broker.up()
        assert _wait(connected, timeout=10)
        after = [_try(lambda: client.publish("o/after", b"3", qos=0))
                 for _ in range(3)]
        after.append(_try(lambda: client.publish("o/after1", b"4", qos=1)))
        assert all(k == "ok" and v.rc == 0 for k, v in after), after
        assert _wait(lambda: {"o/after", "o/after1", "o/held"}
                     <= {t for t, _ in broker.published}), broker.published
        assert connected()
        assert network_loop_state(client)[0] is True
        t0 = time.monotonic()
        res = _try(stop)
        stopped = True
        assert res[0] == "ok", res
        assert time.monotonic() - t0 < 3.0, "stop waited on what cannot arrive"
        assert not _loop_threads()
    finally:
        if not stopped:
            stop()


def test_transport_send_after_an_outage_publish_does_not_raise(broker):
    """MQTTTransport: a direct client publish while down, then
    send() of an EVENT and a STATE after the reconnect, then stop()."""
    from composeio.transport import BusMessage, MessageType
    t = MQTTTransport(broker="127.0.0.1", port=broker.port, client_id="outage-send")
    t.RECONNECT_MAX_DELAY_S = 1
    t.start()
    try:
        assert _wait(lambda: t.health()["connected"])
        broker.down()
        assert _wait(lambda: not t.health()["connected"])
        time.sleep(1.3)
        assert _try(lambda: t._client.publish("outage/direct", b"x", qos=0))[0] == "ok"
        assert _try(lambda: t.send(BusMessage(namespace="p6e", type=MessageType.EVENT,
                                              value=1, source="qa")))[0] == "ok"
        broker.up()
        assert _wait(lambda: t.health()["connected"], timeout=10)
        for ns, mt in (("p6e", MessageType.EVENT), ("p6s", MessageType.STATE)):
            r = _try(lambda: t.send(BusMessage(namespace=ns, type=mt, value=2,
                                               source="qa")))
            assert r[0] == "ok", r
        assert t.health()["connected"] is True
    finally:
        t0 = time.monotonic()
        assert _try(t.stop)[0] == "ok"
        assert time.monotonic() - t0 < 3.0
    assert not _loop_threads()


def test_stop_racing_concurrent_publishers_returns_and_ends_the_thread(broker):
    """4 threads publish QoS 1 flat out while stop() runs.
    No publisher gets an exception, stop() returns and the loop thread ends;
    a publish after stop does not raise and a second stop returns."""
    from composeio.transport_mqtt import connect_with_backoff
    c = new_paho_client(mqtt=mqtt, client_id="stop-race", protocol=mqtt.MQTTv5)
    connect_with_backoff(c, "127.0.0.1", broker.port, keepalive=60,
                         min_delay=1, max_delay=2, clean_start=True)
    assert _wait(c.is_connected)
    go, errs, n = threading.Event(), [], [0]

    def pub(i):
        while not go.is_set():
            try:
                c.publish(f"race/{i}", b"x", qos=1)
                n[0] += 1
            except Exception as e:   # noqa: BLE001
                errs.append(repr(e))
                return
    ths = [threading.Thread(target=pub, args=(i,)) for i in range(4)]
    for t in ths:
        t.start()
    time.sleep(0.5)
    res = _try(lambda: stop_network_loop(c, timeout=3))
    go.set()
    for t in ths:
        t.join()
    assert res == ("ok", True), res
    assert not errs, errs[:3]
    assert n[0] > 100
    assert not _loop_threads()
    assert _try(lambda: c.publish("race/after", b"x", qos=1))[0] == "ok"
    assert _try(lambda: c.publish("race/after", b"x", qos=0))[0] == "ok"
    assert _try(lambda: stop_network_loop(c, timeout=1))[0] == "ok"


def test_restarting_a_client_installs_the_publish_wrapper_once(broker):
    """Stop/start cycles do not stack publish wrappers."""
    from composeio.transport_mqtt import connect_with_backoff
    c = new_paho_client(mqtt=mqtt, client_id="restart", protocol=mqtt.MQTTv5)
    first = None
    for _ in range(5):
        connect_with_backoff(c, "127.0.0.1", broker.port, keepalive=60,
                             min_delay=1, max_delay=1, clean_start=True)
        assert _wait(c.is_connected)
        first = first or c.publish
        assert c.publish is first
        assert stop_network_loop(c, timeout=3) is True
    assert not _loop_threads()


def test_on_disconnect_runs_once_with_the_clients_userdata(broker):
    """The crash marks the link down with ONE on_disconnect call,
    carrying the client's userdata, even when the callback raises TypeError.
    The fault is one that every paho lets out of its loop."""
    from composeio.transport_mqtt import connect_with_backoff
    c = new_paho_client(mqtt=mqtt, client_id="ud", protocol=mqtt.MQTTv5,
                        userdata={"owner": "qa"})
    calls = []

    def on_disconnect(client, userdata, rc, properties=None):
        calls.append((userdata, rc))
        raise TypeError("a bug inside the callback")
    c.on_disconnect = on_disconnect
    connect_with_backoff(c, "127.0.0.1", broker.port, keepalive=60,
                         min_delay=1, max_delay=1, clean_start=True)
    try:
        assert _wait(c.is_connected)
        _arm(c, FAULTS["RuntimeError"]())
        broker.poke()
        assert _wait(lambda: network_loop_state(c)[1] == 1)
        time.sleep(0.3)
        assert calls == [({"owner": "qa"}, 7)], calls
    finally:
        stop_network_loop(c, timeout=3)


@pytest.mark.parametrize("fault", [TimeoutError(60, "Operation timed out"),
                                   ConnectionResetError(54, "Connection reset by peer")],
                         ids=lambda e: type(e).__name__)
def test_a_second_on_disconnect_for_one_loss_changes_nothing_a_user_sees(broker, fault):
    """paho reports a lost connection and the owner's callback raises: that
    exception leaves paho's loop, so the supervisor marks the link down AGAIN.
    paho 1.6.1 does this for a ConnectionError, 2.x for every OSError. Both
    calls come before the reconnect; the link stays down until then, and what
    was sent before, between and after them arrives once and in order."""
    from composeio.transport import BusMessage, MessageType
    t = MQTTTransport(broker="127.0.0.1", port=broker.port, client_id="twice")
    t.RECONNECT_MIN_DELAY_S = t.RECONNECT_MAX_DELAY_S = 2
    t.start()
    calls, n = [], [0]

    def send():
        t.send(BusMessage(namespace=f"twice/{n[0]}", type=MessageType.EVENT,
                          value=1, source="qa"))
        n[0] += 1

    def on_disconnect(client, userdata, rc, properties=None):
        t._on_disconnect(client, userdata, rc, properties)
        calls.append((rc, t.health()["connected"], broker.sessions))
        send()
        raise TypeError("a bug inside the callback")
    try:
        assert _wait(lambda: t.health()["connected"])
        t._client.on_disconnect = on_disconnect
        _arm(t._client, fault)
        broker.poke()
        assert _wait(lambda: network_loop_state(t._client)[1] == 1)
        time.sleep(0.3)
        expected = 1 if _escapes_paho(fault) else 2
        assert calls == [(MQTT_ERR_CONN_LOST, False, 1)] * expected, calls
        assert t.health()["connected"] is False
        send()
        assert t.health()["pending"] == n[0] == expected + 1
        t._client.on_disconnect = t._on_disconnect
        assert _wait(lambda: t.health()["connected"], timeout=10)
        assert _wait(lambda: len(_held(broker, "twice/")) >= n[0])
        time.sleep(0.1)
        assert _held(broker, "twice/") == list(range(n[0]))
        assert t.health()["pending"] == 0
        assert network_loop_state(t._client) == (True, 1)
    finally:
        t.stop()


def _errors(records, since):
    return [r for r in records[since:] if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("fault", ["RuntimeError", "TimeoutError-ETIMEDOUT"])
def test_one_loud_line_per_outage(broker, caplog, fault):
    """An outage with a loop crash logs ONE ERROR (the
    crash); the transport's connect-failed for it is a WARNING. An outage
    without a crash still logs its connect-failed at ERROR. A RuntimeError is
    a crash on every paho; a TimeoutError is one only where paho lets it out."""
    caplog.set_level(logging.WARNING)
    escapes = _escapes_paho(FAULTS[fault]())
    t = MQTTTransport(broker="127.0.0.1", port=broker.port, client_id="loud")
    t.RECONNECT_MAX_DELAY_S = 1
    t.start()
    try:
        assert _wait(lambda: t.health()["connected"])
        # outage 1: the receive fails and the broker refuses the reconnects
        mark = len(caplog.records)
        broker.refuse()
        _arm(t._client, FAULTS[fault]())
        broker.poke()
        assert _wait(lambda: t.health()["connect_failures"] >= 2, timeout=10)
        errs = _errors(caplog.records, mark)
        loud, quiet = (("CRASHED", "failed") if escapes
                       else ("failed", "unexpected disconnect"))
        assert len(errs) == 1 and loud in errs[0].getMessage(), \
            [r.getMessage() for r in errs]
        assert any(r.levelno == logging.WARNING and quiet in r.getMessage()
                   for r in caplog.records[mark:])
        broker.down()
        broker.up()
        assert _wait(lambda: t.health()["connected"], timeout=10)
        # outage 2: a clean drop, no crash -> the connect-failed is the ERROR
        mark = len(caplog.records)
        broker.down()
        assert _wait(lambda: t.health()["connect_failures"] >= 1, timeout=10)
        errs = _errors(caplog.records, mark)
        assert len(errs) == 1 and "CRASHED" not in errs[0].getMessage(), \
            [r.getMessage() for r in errs]
    finally:
        t.stop()


def test_one_writer_and_no_added_latency(broker):
    """The wake-up pair is primed with the public loop(), so a
    publish reaches the broker promptly, and the loop thread is still the
    ONLY socket writer. Negative control: a bare loop_forever thread with no
    write callback lets publisher threads write, so the instrument works."""
    import collections
    import statistics
    writers = collections.defaultdict(collections.Counter)
    real = mqtt.Client._sock_send

    def rec(self, buf):
        writers[id(self)][threading.current_thread().name] += 1
        return real(self, buf)
    mqtt.Client._sock_send = rec
    try:
        from composeio.transport_mqtt import connect_with_backoff
        sup = new_paho_client(mqtt=mqtt, client_id="writer-sup", protocol=mqtt.MQTTv5)
        connect_with_backoff(sup, "127.0.0.1", broker.port, keepalive=60,
                             min_delay=1, max_delay=1, clean_start=True)
        assert _wait(sup.is_connected)
        writers[id(sup)].clear()

        def blast(c, tag, senders=8, n=200):
            bar = threading.Barrier(senders)

            def pub(i):
                bar.wait()
                for k in range(n):
                    c.publish(f"w/{tag}", b"x", qos=k % 2)
            ths = [threading.Thread(target=pub, args=(i,), name=f"pub-{tag}-{i}")
                   for i in range(senders)]
            for t in ths:
                t.start()
            for t in ths:
                t.join()
        blast(sup, "sup")
        assert _wait(lambda: sum(1 for t, _ in broker.published if t == "w/sup") >= 1600)
        names = set(writers[id(sup)])
        assert names and all(n.startswith("mqtt-loop-") for n in names), names

        # latency: publish() -> the broker reads it
        lats = []
        for k in range(100):
            topic = f"lat/{k}"
            t0 = time.perf_counter()
            sup.publish(topic, b"x", qos=0)
            assert _wait(lambda: any(t == topic for t, _ in broker.published[-5:]),
                         timeout=2)
            lats.append((next(ts for t, ts in reversed(broker.published)
                              if t == topic) - t0) * 1000)
            time.sleep(0.005)
        lats.sort()
        mean, pct95 = statistics.mean(lats), lats[94]
        assert mean < 10 and pct95 < 25, (mean, pct95)
        stop_network_loop(sup, timeout=3)

        # negative control: no write callback, a bare loop_forever thread
        ctl = new_paho_client(mqtt=mqtt, client_id="writer-ctl", protocol=mqtt.MQTTv5)
        ctl.connect("127.0.0.1", broker.port)
        th = threading.Thread(target=lambda: ctl.loop_forever(timeout=0.05),
                              name="ctl-loop", daemon=True)
        th.start()
        assert _wait(ctl.is_connected)
        writers[id(ctl)].clear()
        blast(ctl, "ctl")
        foreign = {n for n in writers[id(ctl)] if n.startswith("pub-")}
        assert foreign, "the writer instrument saw no publisher-thread writes"
        ctl.disconnect()
        th.join(3)
    finally:
        mqtt.Client._sock_send = real


def test_a_test_double_with_loop_forever_is_not_supervised():
    """A double that defines loop_forever (tools/source_capture_diff's
    RecordingPahoClient) is not paho, so it is not supervised."""
    class Double:
        started = stopped = False

        def loop_forever(self):
            raise AssertionError("must not be called")

        def loop_start(self):
            self.started = True

        def loop_stop(self):
            self.stopped = True

        def disconnect(self):
            pass
    d = Double()
    assert start_network_loop(d) is None and d.started
    assert stop_network_loop(d) is True and d.stopped
    assert network_loop_state(d) == (None, None)


# --------------------------------------------------------------------------- #
# Held QoS 1/2 publishes, on_publish chaining, callbacks on the loop thread.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("k", [1, 200, 2000])
def test_held_qos1_publishes_from_an_outage_are_delivered_by_a_stop_right_after_reconnect(broker, k):
    """K QoS 1 publishes made while the
    link is down (rc 4, held by paho), the broker returns, and stop() is
    called the moment the client reconnects. paho's own loop_stop +
    disconnect delivered all of them; so must the supervised stop."""
    c = new_paho_client(mqtt=mqtt, client_id=f"held-{k}", protocol=mqtt.MQTTv5)
    c.reconnect_delay_set(1, 1)
    c.connect_async("127.0.0.1", broker.port, keepalive=60)
    start_network_loop(c, name=f"held-{k}", min_delay=1, max_delay=1)
    assert _wait(c.is_connected)
    broker.down()
    assert _wait(lambda: not c.is_connected())
    time.sleep(1.3)
    rcs = {c.publish(f"held/{i}", str(i), qos=1).rc for i in range(k)}
    assert rcs == {4}, rcs
    broker.up()
    assert _wait(c.is_connected, timeout=10)
    assert stop_network_loop(c, timeout=30) is True
    got = {t for t, _ in broker.published if t.startswith("held/")}
    assert len(got) == k, f"{len(got)} of {k} held QoS 1 publishes delivered"


def test_held_qos1_and_a_stop_while_still_down_does_not_wait(broker):
    """The link is down when stop is called, so stop does
    not wait (base dropped these too) and returns at once."""
    c = new_paho_client(mqtt=mqtt, client_id="held-down", protocol=mqtt.MQTTv5)
    c.reconnect_delay_set(1, 1)
    c.connect_async("127.0.0.1", broker.port, keepalive=60)
    start_network_loop(c, name="held-down", min_delay=1, max_delay=1)
    assert _wait(c.is_connected)
    broker.down()
    assert _wait(lambda: not c.is_connected())
    time.sleep(1.3)
    for i in range(50):
        c.publish(f"down/{i}", b"x", qos=1)
    t0 = time.monotonic()
    assert stop_network_loop(c, timeout=10) is True
    assert time.monotonic() - t0 < 2.0
    assert not _loop_threads()


def test_the_owners_on_publish_still_runs_and_is_rechained(broker):
    """The tracker's on_publish is chained through to the owner's, and an
    on_publish the owner assigns later is re-chained, not bypassed."""
    from composeio.paho_compat import _LOOPS
    c = new_paho_client(mqtt=mqtt, client_id="chain", protocol=mqtt.MQTTv5)
    first, later = [], []
    c.on_publish = lambda cl, u, mid: first.append(mid)
    c.connect_async("127.0.0.1", broker.port, keepalive=60)
    start_network_loop(c, name="chain")
    try:
        assert _wait(c.is_connected)
        m1 = c.publish("chain/1", b"x", qos=1).mid
        assert _wait(lambda: m1 in first)
        c.on_publish = lambda cl, u, mid: later.append(mid)
        m2 = c.publish("chain/2", b"x", qos=1).mid
        assert _wait(lambda: m2 in later)
        assert _wait(lambda: _LOOPS[c].pending_publishes() == 0)
    finally:
        stop_network_loop(c, timeout=3)


def test_callbacks_run_on_the_loop_thread_in_the_launcher_shape(broker):
    """With connect_async() before start_network_loop (the
    launcher and the CAN bridge), on_connect runs on the mqtt-loop thread,
    never on the caller's, in every trial."""
    names = []
    for k in range(30):
        c = new_paho_client(mqtt=mqtt, client_id=f"cb-{k}", protocol=mqtt.MQTTv5)
        seen = threading.Event()

        def on_connect(cl, u, f, rc, p=None):
            names.append(threading.current_thread().name)
            seen.set()
        c.on_connect = on_connect
        c.connect_async("127.0.0.1", broker.port, keepalive=60)
        start_network_loop(c, name=f"cb-{k}")
        assert _wait(seen.is_set)
        stop_network_loop(c, timeout=3)
    assert names and all(n.startswith("mqtt-loop-") for n in names), \
        sorted(set(names))


def test_the_launcher_and_bridge_connect_async_before_the_loop():
    """At the call sites: neither connects synchronously before start."""
    root = Path(__file__).resolve().parents[2]
    for rel in ("compose_projects/intelligence/launcher/launcher.py",
                "services/can_mqtt_bridge/bridge.py"):
        tree = ast.parse((root / rel).read_text())
        attrs = [n.func.attr for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        assert "connect_async" in attrs, rel
        assert "connect" not in attrs, f"{rel} still connects synchronously"


def test_a_raw_loop_stop_on_a_supervised_client_is_routed_not_ignored(broker, caplog):
    """A raw loop_stop() would be a silent no-op on a supervised
    client and leak its loop thread. It is routed to stop_network_loop."""
    caplog.set_level(logging.WARNING)
    c = new_paho_client(mqtt=mqtt, client_id="raw-stop", protocol=mqtt.MQTTv5)
    c.connect_async("127.0.0.1", broker.port, keepalive=60)
    start_network_loop(c, name="raw-stop")
    assert _wait(c.is_connected)
    c.loop_stop()
    assert _wait(lambda: not _loop_threads(), timeout=5)
    assert any("raw loop_stop()" in r.getMessage() for r in caplog.records)


def test_the_owner_wrapping_the_current_on_publish_does_not_recurse(broker):
    """The standard paho chaining idiom,
    `prev = c.on_publish; c.on_publish = wrapper` calling `prev`, wraps the
    tracker's own callback. Before the guard every PUBACK raised RecursionError
    in the loop (a supervisor crash each), the owner never ran and stop could
    not drain. The owner's callback must run exactly once per PUBACK, tracking
    must clear, and the loop must not crash."""
    from composeio.paho_compat import _LOOPS
    from composeio.transport_mqtt import connect_with_backoff
    c = new_paho_client(mqtt=mqtt, client_id="wraps", protocol=mqtt.MQTTv5)
    connect_with_backoff(c, "127.0.0.1", broker.port, keepalive=60,
                         min_delay=1, max_delay=1, clean_start=True)
    try:
        assert _wait(c.is_connected)
        c.publish("wraps/0", b"x", qos=1)            # the tracker is installed
        assert _wait(lambda: _LOOPS[c].pending_publishes() == 0)
        prev = c.on_publish
        mine = []

        def wrapper(cl, u, mid, *rest):
            if prev:
                prev(cl, u, mid, *rest)
            mine.append(mid)
        c.on_publish = wrapper
        mids = [c.publish(f"wraps/{i}", b"x", qos=1).mid for i in range(1, 4)]
        assert _wait(lambda: sorted(mine) == sorted(mids), timeout=4), (mine, mids)
        time.sleep(0.3)
        assert sorted(mine) == sorted(mids), "owner callback not exactly once per PUBACK"
        assert _LOOPS[c].pending_publishes() == 0
        assert network_loop_state(c) == (True, 0), "the loop crashed"
        assert c.is_connected()
    finally:
        t0 = time.monotonic()
        assert stop_network_loop(c, timeout=3) is True
        assert time.monotonic() - t0 < 2.0
