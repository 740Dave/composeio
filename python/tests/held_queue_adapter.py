"""Adapter for test_transport_mqtt_send_failures.py (CXC-SOB-HELD-QUEUE-SEND-FAILURES).

Holds the fake client, the message builders, the way to bring the link up and down, the way to set
the retry limit and interval, log capture, thread helpers and a wait-until-deadline helper.
No assertion and no expected value lives here.

Seams are the test-seam field of [CXC-SOB-IF-SEND-ERROR-MODEL]: a fake client set as
transport._client, the link brought up with transport._connected = True or through
transport._on_connect(client, None, {}, 0), and taken down with transport._connected = False.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from composeio.transport import BusMessage, MessageType
from composeio.transport_mqtt import MQTTTransport

LIMIT = 3              # planted retry limit (the spec default is 5)
INTERVAL = 0.05        # planted retry interval in seconds (the spec default is 1.0)
DEADLINE_S = 5.0       # every wait for an outcome is bounded by this
LOGGER_NAME = "composeio.transport.mqtt"   # the logger named by the R6 test line of the spec
MARKER = "MARKER-INSIDE-A-SET-9f3c"        # planted inside a set-valued value; must never be logged
SET_VALUE = {MARKER}                       # a value JSON cannot carry


@dataclass(frozen=True)
class Pub:
    topic: str
    retain: bool
    payload: str
    at: float


class FakeClient:
    """Any object with publish(topic, payload, qos=0, retain=False, properties=None) and subscribe(...).

    publish records the call before deciding its outcome, so a call that raises is still in `calls`.
    A call that is not faulted is appended to `wire`. `hook`, when set, runs before the decision and
    outside the fake's own lock, so it may block.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._count = 0
        self.calls: list[Pub] = []
        self.wire: list[Pub] = []
        self.fail_once: dict[str, list[BaseException]] = {}
        self.fail_always: dict[str, BaseException] = {}
        self.fail_all: BaseException | None = None
        self.fail_every_nth: tuple[int, BaseException] | None = None
        self.hook: Callable[[str], None] | None = None
        self.subscriptions: list[str] = []

    def publish(self, topic, payload, qos=0, retain=False, properties=None):
        hook = self.hook
        if hook is not None:
            hook(topic)
        text = payload.decode() if isinstance(payload, bytes) else str(payload)
        with self._lock:
            self._count += 1
            rec = Pub(topic, bool(retain), text, time.monotonic())
            self.calls.append(rec)
            exc = self._planned_fault(topic, self._count)
            if exc is None:
                self.wire.append(rec)
        if exc is not None:
            raise exc

    def _planned_fault(self, topic: str, n: int) -> BaseException | None:
        if self.fail_all is not None:
            return self.fail_all
        if topic in self.fail_always:
            return self.fail_always[topic]
        queue = self.fail_once.get(topic)
        if queue:
            return queue.pop(0)
        if self.fail_every_nth is not None and n % self.fail_every_nth[0] == 0:
            return self.fail_every_nth[1]
        return None

    def subscribe(self, topic, qos=1, options=None):
        self.subscriptions.append(topic)

    def disconnect(self):
        pass

    def loop_stop(self, force=False):
        pass


def set_retry(transport: Any, limit: int, interval: float) -> None:
    """Set the two retry attributes on the instance. Works whether or not the class defines them."""
    transport.FLUSH_RETRY_MAX_ATTEMPTS = limit
    transport.FLUSH_RETRY_INTERVAL_S = interval


def read_key(transport: Any, key: str) -> Any:
    """Read one key of health(); None when the key is missing, so the caller's assertion decides."""
    snapshot = transport.health()
    return snapshot[key] if key in snapshot else None


class Harness:
    """One transport, one fake client, the link helpers and the reads the assertions need."""

    def __init__(self, cls: type = MQTTTransport, limit: int = LIMIT, interval: float = INTERVAL):
        self.transport = cls("localhost")
        set_retry(self.transport, limit, interval)
        self.client = FakeClient()
        self.transport._client = self.client
        self._stopped = False

    def link_up(self) -> None:
        self.transport._connected = True

    def link_down(self) -> None:
        self.transport._connected = False

    def connect(self) -> BaseException | None:
        """Run the connect callback (re-subscribe, flush, replay). Returns what it raised, if anything."""
        return try_call(self.transport._on_connect, self.client, None, {}, 0)[1]

    def send(self, message: BusMessage) -> BaseException | None:
        """Call send(message). Returns what it raised, if anything."""
        return try_call(self.transport.send, message)[1]

    def stop(self) -> BaseException | None:
        if self._stopped:
            return None
        self._stopped = True
        return try_call(self.transport.stop)[1]

    def pending(self) -> Any:
        return read_key(self.transport, "pending")

    def counter(self, key: str) -> Any:
        return read_key(self.transport, key)

    def calls_for(self, topic: str) -> list[Pub]:
        return [c for c in self.client.calls if c.topic == topic]

    def wire_for(self, topic: str) -> list[Pub]:
        return [c for c in self.client.wire if c.topic == topic]

    def wire_topics(self) -> list[str]:
        return [c.topic for c in self.client.wire]

    def call_topics(self) -> list[str]:
        return [c.topic for c in self.client.calls]


@contextlib.contextmanager
def running(cls: type = MQTTTransport, limit: int = LIMIT, interval: float = INTERVAL):
    """A Harness that is stopped at the end of the block, also when the block fails."""
    h = Harness(cls, limit, interval)
    try:
        yield h
    finally:
        h.stop()


class _NoLock:
    """A lock that locks nothing, usable both as acquire/release and as a with-block."""

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return True

    def release(self) -> None:
        pass

    def __enter__(self) -> "_NoLock":
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False


class RecordingHandler(logging.Handler):
    """Keeps every record it sees. `callback`, when given, runs inside emit (on the logging thread)."""

    def __init__(self, callback: Callable[[logging.LogRecord], None] | None = None):
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self.callback = callback

    def createLock(self) -> None:
        # logging.Handler.handle takes this lock around emit (a with-block on 3.13, which rejects None);
        # the callback may wait on another thread, so the lock must lock nothing.
        self.lock = _NoLock()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        if self.callback is not None:
            self.callback(record)


@contextlib.contextmanager
def transport_log(handler: logging.Handler | None = None):
    """Attach a handler to the transport's logger for the block, and detach it after."""
    h = handler if handler is not None else RecordingHandler()
    logger = logging.getLogger(LOGGER_NAME)
    logger.addHandler(h)
    try:
        yield h
    finally:
        logger.removeHandler(h)


def topic_of(name: str) -> str:
    return f"composeio/global/{name}"


def event(name: str, value: Any = 1, hold: bool = True) -> BusMessage:
    return BusMessage(namespace=name, value=value, type=MessageType.EVENT, scope="global", hold=hold)


def state(name: str, value: Any, hold: bool = True) -> BusMessage:
    return BusMessage(namespace=name, value=value, type=MessageType.STATE, scope="global", hold=hold)


def unserialisable(name: str, hold: bool = True) -> BusMessage:
    return event(name, value=SET_VALUE, hold=hold)


def unserialisable_state(name: str, hold: bool = True) -> BusMessage:
    return state(name, SET_VALUE, hold=hold)


def try_call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[Any, BaseException | None]:
    """Call fn; return (result, exception). Lets a test assert on what was raised, not crash on it."""
    try:
        return fn(*args, **kwargs), None
    except Exception as exc:
        return None, exc


def wait_until(predicate: Callable[[], bool], timeout: float = DEADLINE_S, step: float = 0.005) -> bool:
    """Poll predicate until it is true or the deadline passes. Returns whether it became true."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
    return True


def start_thread(fn: Callable[[], Any]) -> threading.Thread:
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    return t


def join_all(threads: list[threading.Thread], timeout: float = DEADLINE_S) -> list[threading.Thread]:
    """Join each thread with a timeout. Returns the ones still alive."""
    for t in threads:
        t.join(timeout)
    return [t for t in threads if t.is_alive()]
