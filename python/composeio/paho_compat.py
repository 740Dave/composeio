"""paho client construction, and the ONE supervised paho network loop.

A PURE helper: it imports nothing outside the standard library (the caller
passes its own paho module), so it has no paho, bus, namespace or transport
import. That is deliberate, so code whose import footprint is pinned to stay off
the transports (the Intelligence launcher's [CXC-SOB-EXEMPT] entry) can build
and run its client here too. `transport_mqtt` re-exports `new_paho_client`.

THE NETWORK LOOP ([CXC-SOB-NETWORK-LOOP-SURVIVES]). paho's own ``loop_start``
thread ends on any exception its loop does not classify: paho 1.6.1's
``_packet_read`` turns only ``BlockingIOError`` and ``ConnectionError`` into a
return code, so a ``TimeoutError`` (ETIMEDOUT, after the broker HOST vanished)
or a raising callback ends the thread, runs no ``on_disconnect`` and leaves
every ``connected`` flag reading True for a socket that is gone
(the Intelligence Console's bus link died this way on 2026-11-29).

So nothing in this repository starts or stops paho's own loop thread. Every
paho loop runs in a ``NetworkLoop``: OUR daemon thread calling paho's PUBLIC
``loop_forever(retry_first_connection=True)`` pass after pass. On any exception
it logs LOUDLY, marks the link down through the client's own ``on_disconnect``
(the flag a real disconnect sets), backs off, asks paho for a fresh connection
with the public ``reconnect()``, and runs the next pass. Stopping waits
(bounded) for the QoS 1/2 publishes paho still holds, then ``disconnect()``
(queued behind every pending packet, so they are written first) and a join.

Callbacks run on the loop thread when the caller uses ``connect_async()``
before ``start_network_loop`` (``connect_with_backoff`` does; the launcher and
the CAN bridge do too). A raw ``loop_start``/``loop_stop`` on a supervised
client is routed here and logged, never silently ignored.

Only PUBLIC paho attributes are used; ``test_paho_network_loop_survives.py``
scans this file for any ``client._name`` access.
"""
from __future__ import annotations

import inspect
import logging
import threading
import time
import weakref
from collections import deque

logger = logging.getLogger("composeio.paho_compat")

#: crash counts at which a repeated crash of one loop is logged again; after
#: them, at most once per CRASH_SUMMARY_EVERY_S (the LinkHealth interval).
CRASH_REPEAT_AT = (2, 4)
CRASH_SUMMARY_EVERY_S = 600

#: QoS 1/2 publishes tracked for the drain on stop (older ones are forgotten).
UNACKED_TRACK_MAX = 10000

#: paho's MQTT_ERR_CONN_LOST: 7 in paho 1.x and the value of
#: MQTTErrorCode.MQTT_ERR_CONN_LOST in 2.x. The rc our on_disconnect gets.
MQTT_ERR_CONN_LOST = 7

#: ``loop_forever``'s select timeout. The loop also selects on paho's wake-up
#: socket pair (primed in ``NetworkLoop.start``), so a publish from another
#: thread wakes it at once; this is only the idle tick (paho's own default).
SELECT_TIMEOUT_S = 1.0

#: how long ``stop`` waits for the loop thread after ``disconnect()``, on top
#: of the drain ``timeout``.
JOIN_TIMEOUT_S = 5.0

# client -> its running NetworkLoop
_LOOPS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
# client -> its _PublishTracker (ONE per client, for the client's lifetime)
_TRACKERS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
# client -> the userdata it was built with (paho 1.x has no public getter)
_USERDATA: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_LOOPS_LOCK = threading.RLock()


def _is_paho(client) -> bool:
    """A real paho client (or a subclass), as opposed to a test double."""
    return any((k.__module__ or "").startswith("paho.")
               for k in type(client).__mro__)


def _queue_only(client, userdata, sock):
    """``on_socket_register_write``: a no-op whose PRESENCE matters.

    Without paho's loop_start thread, paho writes a packet queued by ANOTHER
    thread directly from that thread unless an external write callback is
    registered. Two writers on one socket can reorder or interleave packets
    (each sender's order is a [CXC-SOB-PRE-START-HOLD] requirement), so the
    callback is registered and the loop thread stays the ONLY writer."""


def _userdata_of(client):
    get = getattr(client, "user_data_get", None)      # paho 2.x
    if callable(get):
        try:
            return get()
        except Exception:  # noqa: BLE001
            pass
    try:
        return _USERDATA.get(client)
    except TypeError:
        return None


def _qos_of(args, kwargs) -> int:
    """The qos of a ``publish(topic, payload=None, qos=0, retain=False, ...)``."""
    if "qos" in kwargs:
        q = kwargs["qos"]
    elif len(args) > 2:
        q = args[2]
    else:
        q = 0
    try:
        return int(q)
    except (TypeError, ValueError):
        return 0


#: paho's MQTT_ERR_NO_CONN (4): a QoS 1/2 publish made with no connection is
#: still HELD by paho (it has a mid) and sent after the reconnect.
MQTT_ERR_NO_CONN = 4


class _PublishTracker:
    """The QoS 1/2 publishes paho is HOLDING for this client, by mid, so
    ``NetworkLoop.stop`` can wait for them as paho's ``loop_stop`` did.

    Held means: a QoS 1/2 ``publish()`` that returned rc 0 (sent or queued)
    or rc 4 / MQTT_ERR_NO_CONN (no connection: paho keeps it and sends it
    after the reconnect). A mid is cleared by a chained PUBLIC
    ``on_publish(client, userdata, mid)``, which paho fires on PUBACK (QoS 1)
    or PUBCOMP (QoS 2), and which calls through to the owner's own
    ``on_publish``. QoS 0 and any other rc (paho did not keep it) are never
    held. Nothing here calls ``is_published()`` (paho 1.6.1 raises from it
    for rc > 0) and nothing here raises into a publisher.

    Installed ONCE per client: a restart reuses it. If the owner assigns its
    own ``on_publish`` later, the next publish re-chains it.
    """

    def __init__(self, client):
        self.client = client
        self.held: "dict[int, float]" = {}       # mid -> monotonic publish time
        self.lock = threading.Lock()
        self._chained = None                       # the owner's on_publish
        self._ours = None
        self._chain()
        publish = client.publish

        def tracked_publish(*args, **kwargs):
            info = publish(*args, **kwargs)
            try:
                self._note(info, _qos_of(args, kwargs))
            except Exception:  # noqa: BLE001 - tracking never fails a publish
                logger.exception("publish tracking failed (the publish itself "
                                 "was made)")
            return info
        client.publish = tracked_publish

    def _chain(self) -> None:
        current = self.client.on_publish
        if self._ours is None:
            self._ours = self._make_on_publish()
        if current is self._ours:
            return
        self._chained = current
        self.client.on_publish = self._ours

    def _make_on_publish(self):
        """The ONE tracker callback for this client, re-entrancy safe.

        The usual paho chaining idiom (``prev = c.on_publish; c.on_publish =
        wrapper`` calling ``prev``) makes the owner's wrapper call back into
        this function, which would call the wrapper again, forever. A
        per-thread guard stops that: a re-entered call (the owner's wrapper
        calling its ``prev``) returns at once, because tracking is already
        cleared and the owner's callback is already running. The owner's
        callback runs exactly once per PUBACK/PUBCOMP."""
        guard = threading.local()

        def on_publish(client, userdata, mid, *rest):
            if getattr(guard, "active", False):
                return
            guard.active = True
            try:
                with self.lock:
                    self.held.pop(mid, None)
                owner = self._chained
                if owner is not None:
                    owner(client, userdata, mid, *rest)
            finally:
                guard.active = False
        return on_publish

    def _note(self, info, qos: int) -> None:
        if qos <= 0:
            return
        rc = getattr(info, "rc", None)
        mid = getattr(info, "mid", None)
        if rc not in (0, MQTT_ERR_NO_CONN) or mid is None:
            return
        self._chain()
        with self.lock:
            self.held[mid] = time.monotonic()
            while len(self.held) > UNACKED_TRACK_MAX:   # forget the oldest
                self.held.pop(next(iter(self.held)))

    def pending(self) -> int:
        with self.lock:
            return len(self.held)


def _tracker_for(client) -> _PublishTracker:
    with _LOOPS_LOCK:
        t = _TRACKERS.get(client)
        if t is None:
            t = _TRACKERS[client] = _PublishTracker(client)
        return t


class NetworkLoop:
    """The supervised network loop of one paho client. See the module docstring.

    ``on_down(exc)`` defaults to calling the client's ``on_disconnect`` once,
    with the client's userdata and rc ``MQTT_ERR_CONN_LOST``, exactly as paho
    does for a lost connection, so ``MQTTTransport``, ``bus_client`` and any
    other owner mark the link down through the path they already have.
    """

    def __init__(self, client, *, name: str = "mqtt", min_delay: float = 1,
                 max_delay: float = 30, on_down=None,
                 select_timeout: float = SELECT_TIMEOUT_S):
        self.client = client
        self.name = name
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.select_timeout = select_timeout
        self._on_down = on_down
        self._stopping = threading.Event()
        self._between_passes = threading.Event()
        self._thread: "threading.Thread | None" = None
        self.crashes = 0
        self._crash_types: set = set()
        self._crash_logged_at: "float | None" = None
        #: wall-clock time of the last crash that was LOGGED at ERROR, so an
        #: owner can keep to one loud line per outage (see ``last_logged_crash``)
        self.crash_logged_wall: "float | None" = None
        self._tracker = _tracker_for(client)
        self._unacked = self._tracker.held         # for inspection

    # -- lifecycle --------------------------------------------------------- #
    def start(self) -> "NetworkLoop":
        if self._thread is not None:
            return self
        self.client.on_socket_register_write = _queue_only
        _route_raw_loop_calls(self.client)
        # Prime paho's wake-up socket pair with the PUBLIC loop(): loop_forever
        # then selects on it, so a publish queued by another thread wakes the
        # loop at once instead of at the next select timeout. Runs on the
        # caller's thread BEFORE the loop thread exists, so it is not a second
        # writer.
        try:
            self.client.loop(timeout=0)
        except Exception as exc:  # noqa: BLE001
            # The prime runs paho's loop once, so it can surface a raising
            # callback or a socket error; the supervised loop handles either.
            logger.warning("[%s] priming the MQTT loop raised %s: %s; the "
                           "supervised loop continues", self.name,
                           type(exc).__name__, exc)
        self._thread = threading.Thread(
            target=self._run, name=f"mqtt-loop-{self.name}", daemon=True)
        self._thread.start()
        return self

    def pending_publishes(self) -> int:
        return self._tracker.pending()

    def stop(self, timeout: float = 10.0) -> bool:
        """Stop the loop, as paho's ``loop_stop`` + ``disconnect`` did. Never
        raises. If the link is UP when stop is called, wait until paho holds
        no QoS 1/2 publish (see ``_PublishTracker``) or ``timeout`` passes; if
        it is down, do not wait (base dropped those too). Then DISCONNECT,
        queued behind every pending packet, and join (up to
        ``JOIN_TIMEOUT_S`` more). -> True if the thread ended."""
        deadline = time.monotonic() + timeout
        try:
            if self.client.is_connected():
                while (self.pending_publishes() and self.alive()
                       and time.monotonic() < deadline):
                    time.sleep(0.01)
                left = self.pending_publishes()
                if left:
                    logger.warning("[%s] stopping with %d QoS 1/2 publish(es) "
                                   "not yet acknowledged", self.name, left)
        except Exception:  # noqa: BLE001 - stopping must not raise
            logger.exception("[%s] drain before stop failed", self.name)
        self._stopping.set()
        try:
            self.client.disconnect()
        except Exception:  # noqa: BLE001 - stopping must not raise
            logger.exception("[%s] disconnect() raised while stopping", self.name)
        t = self._thread
        if t is None or t is threading.current_thread():
            return t is None
        t.join(max(0.0, deadline - time.monotonic()) + JOIN_TIMEOUT_S)
        if t.is_alive():
            logger.error("[%s] MQTT network loop did not stop", self.name)
            return False
        return True

    def alive(self) -> bool:
        """The loop thread is running AND inside a loop pass (not recovering)."""
        t = self._thread
        return (t is not None and t.is_alive()
                and not self._between_passes.is_set())

    # -- the loop ---------------------------------------------------------- #
    def _run(self) -> None:
        consecutive = 0
        while not self._stopping.is_set():
            self._between_passes.clear()
            began = time.monotonic()
            try:
                self.client.loop_forever(timeout=self.select_timeout,
                                         retry_first_connection=True)
            except Exception as exc:  # noqa: BLE001 - the point of this class
                self._between_passes.set()
                if self._stopping.is_set():
                    logger.error("[%s] MQTT network loop raised %s: %s while "
                                 "stopping; it ends as requested", self.name,
                                 type(exc).__name__, exc, exc_info=True)
                    return
                if time.monotonic() - began > 2 * self.max_delay:
                    consecutive = 0
                consecutive += 1
                self._note_crash(exc)
                self._mark_down(exc)
                delay = min(self.min_delay * 2 ** (consecutive - 1), self.max_delay)
                if self._stopping.wait(delay):
                    return
                try:
                    # A fresh socket and CONNECT. Another loop_forever pass
                    # alone would resume on the socket the exception came from.
                    self.client.reconnect()
                except Exception as rexc:  # noqa: BLE001
                    # The next pass retries with paho's own backoff.
                    logger.warning("[%s] MQTT reconnect after the loop crash "
                                   "failed (%s: %s); retrying", self.name,
                                   type(rexc).__name__, rexc)
                continue
            # A clean return: disconnect() was called (by stop() or by the
            # owner). The thread ends, as paho's own loop thread does.
            self._between_passes.set()
            if not self._stopping.is_set():
                logger.info("[%s] MQTT network loop ended after disconnect()",
                            self.name)
            return

    def _mark_down(self, exc) -> None:
        """Mark the link down ONCE: the owner's ``on_down``, or else the
        client's ``on_disconnect`` called once with the arity it declares."""
        try:
            if self._on_down is not None:
                self._on_down(exc)
                return
            cb = self.client.on_disconnect
            if cb is None:
                return
            args = [self.client, _userdata_of(self.client), MQTT_ERR_CONN_LOST]
            if _accepts(cb, 4):
                args.append(None)                       # MQTT 5 properties
            cb(*args)
        except Exception:  # noqa: BLE001 - the loop must survive its owner too
            logger.exception("[%s] marking the link down after the loop crash "
                             "raised", self.name)

    def _note_crash(self, exc) -> None:
        self.crashes += 1
        first_of_type = type(exc) not in self._crash_types
        self._crash_types.add(type(exc))
        now = time.monotonic()
        last = self._crash_logged_at
        if not (first_of_type or self.crashes in CRASH_REPEAT_AT or last is None
                or now - last >= CRASH_SUMMARY_EVERY_S):
            return
        self._crash_logged_at = now
        self.crash_logged_wall = time.time()
        logger.error(
            "[%s] MQTT network loop CRASHED (%s: %s), crash %d; treating it as a "
            "lost connection: health reads DOWN until the reconnect, retried "
            "with backoff", self.name, type(exc).__name__, exc, self.crashes,
            exc_info=first_of_type)


def _route_raw_loop_calls(client) -> None:
    """A raw ``loop_stop()`` on a supervised client would be a silent no-op
    (paho has no thread of its own to stop) and a raw ``loop_start()`` would
    start a SECOND loop. Route both to this module, loudly."""
    def loop_stop(*args, **kwargs):
        logger.warning("raw loop_stop() on a supervised MQTT client: routed to "
                       "stop_network_loop [CXC-SOB-NETWORK-LOOP-SURVIVES]")
        stop_network_loop(client)

    def loop_start(*args, **kwargs):
        logger.warning("raw loop_start() on a supervised MQTT client: routed to "
                       "start_network_loop [CXC-SOB-NETWORK-LOOP-SURVIVES]")
        start_network_loop(client)
    client.loop_stop = loop_stop
    client.loop_start = loop_start


def _accepts(fn, n: int) -> bool:
    """Does ``fn`` accept ``n`` positional arguments? (True if unknown.)"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    params = list(sig.parameters.values())
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return True
    positional = [p for p in params
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return len(positional) >= n


def start_network_loop(client, *, name: str = "mqtt", min_delay: float = 1,
                       max_delay: float = 30, on_down=None):
    """Run ``client``'s network loop under a ``NetworkLoop``. Idempotent.

    THE way to start a paho loop in this repository; any other reference to
    paho's own loop methods fails test_no_raw_paho_outside_transport.py.

    A client that is not a paho ``Client`` (a test double) is started with its
    own ``loop_start`` and gets no supervisor.
    """
    if not _is_paho(client):
        client.loop_start()
        return None
    with _LOOPS_LOCK:
        loop = _LOOPS.get(client)
        if loop is None:
            loop = NetworkLoop(client, name=name, min_delay=min_delay,
                               max_delay=max_delay, on_down=on_down)
            _LOOPS[client] = loop
    return loop.start()


def stop_network_loop(client, timeout: float = 10.0) -> bool:
    """Stop ``client``'s loop and disconnect; pending packets are written first.
    Never raises.

    Safe on a client whose loop was never started (it is just disconnected)
    and on a test double (its ``loop_stop`` and ``disconnect`` are called)."""
    with _LOOPS_LOCK:
        loop = _LOOPS.pop(client, None)
    if loop is not None:
        return loop.stop(timeout)
    try:
        if not _is_paho(client):
            for fn in (client.loop_stop, client.disconnect):
                fn()
            return True
        client.disconnect()
    except Exception:  # noqa: BLE001
        logger.exception("disconnect() raised while stopping an unstarted loop")
    return True


def network_loop_state(client):
    """(alive, crashes) for a client running under ``start_network_loop``.

    (None, None) when there is no NetworkLoop (never started, a test double),
    so a health builder can tell "dead" from "cannot say"."""
    with _LOOPS_LOCK:
        loop = _LOOPS.get(client) if client is not None else None
    if loop is None:
        return None, None
    return loop.alive(), loop.crashes


def last_logged_crash(client) -> "float | None":
    """Wall-clock time of the last loop crash logged at ERROR for ``client``.

    An owner compares it with its last successful connect: if the crash is
    newer, this outage already has its loud line, and the owner's own
    connect-failed line for the same outage goes at WARNING (one loud line
    per outage, [CXC-SOB-NETWORK-LOOP-SURVIVES])."""
    with _LOOPS_LOCK:
        loop = _LOOPS.get(client) if client is not None else None
    return None if loop is None else loop.crash_logged_wall

def new_paho_client(*, mqtt, protocol, **kwargs):
    """Build a paho ``Client`` on paho 1.x AND 2.x. Every paho client in the
    repository is built here, except one test that branches on the version
    itself (both pinned by test_paho2_and_bus_client_backoff.py).

    WHY. ``pyproject.toml`` allows ``paho-mqtt>=1.6.0``, so 2.x installs. paho
    2.0.0 made ``callback_api_version`` the REQUIRED first parameter of
    ``Client.__init__``, so the 1.x call ``Client(client_id=..., protocol=...)``
    is a TypeError there; 2.1.0 defaults it to VERSION1 with a
    DeprecationWarning. When the module has ``CallbackAPIVersion`` this passes
    ``VERSION1``, which keeps every callback in this repo on the signatures it
    was written for (``on_connect(client, userdata, flags, rc, properties)``
    under v5, ``on_connect_fail(client, userdata)``). Without the enum (1.x) it
    is the old call, unchanged. Moving to VERSION2 is a separate change: it
    rewrites every callback signature.

    ``protocol`` is REQUIRED, keyword-only: the generic ``mqtt.Client(`` call
    below is invisible to the v5 grep guard in test_mqtt5_negotiation.py, so the
    "no client takes paho's 3.1.1 default by omission" rule lives in this
    signature instead.

    ``mqtt`` is the caller's own ``paho.mqtt.client`` module, also REQUIRED:
    this module never imports paho, so it stays a pure helper that the
    "no paho outside the waist" ratchet has nothing to say about, and every
    caller already holds the module it constructs from.

    Its network loop is started with ``start_network_loop`` and stopped with
    ``stop_network_loop``, never with paho's ``loop_start``/``loop_stop``
    ([CXC-SOB-NETWORK-LOOP-SURVIVES]).
    """
    api = getattr(mqtt, "CallbackAPIVersion", None)
    if api is None:
        client = mqtt.Client(protocol=protocol, **kwargs)
    else:
        client = mqtt.Client(callback_api_version=api.VERSION1,
                             protocol=protocol, **kwargs)
    _USERDATA[client] = kwargs.get("userdata")
    return client
