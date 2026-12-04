"""stop() against a connect flush that is running, and stop() on the thread that is starting the retry.

[CXC-SOB-PRE-START-HOLD]: what is held goes out on the first successful connect, and the cap is the only drop, so a
stop() that lands in the flush waits for it. [CXC-SOB-HQ-R2-RETRY]: the retry makes no attempt after stop().
[CXC-SOB-IF-QUEUE-LOCKING]: a stop() from a signal handler runs on the thread it interrupted, whatever locks that
thread holds, and must not wait for itself.

No broker. The fake client's publish blocks on an event; a wait for an outcome has a deadline. A fixed window appears
only where a test shows that something does not happen in it.
"""

import logging
import sys
import threading
import time

import pytest

from composeio.transport_mqtt import MQTTTransport

from .held_queue_adapter import (
    DEADLINE_S,
    Harness,
    event,
    join_all,
    running,
    start_thread,
    state,
    topic_of,
    transport_log,
    try_call,
    wait_until,
)

HELD = 20                 # messages held before the connect
BLOCK_AT = 5              # the publish (counted from 1) that blocks
WINDOW_S = 0.3            # the window in which stop() may not return and may not cut the link
RETRY_THREAD = "mqtt-held-retry"
_BEFORE: set = set()


@pytest.fixture(autouse=True)
def _snapshot_threads():
    _BEFORE.clear()
    _BEFORE.update(threading.enumerate())


def _retry_threads():
    """The live retry threads this test started (conftest reports one that another test leaked, at that test)."""
    return [t for t in threading.enumerate() if t.name == RETRY_THREAD and t not in _BEFORE]


def _hold(h, count=HELD):
    topics = []
    for i in range(count):
        assert h.send(state(f"v{i}", i)) is None, "holding a message with the link down raised"
        topics.append(topic_of(f"v{i}"))
    return topics


def _block_publish(h, number):
    """Publish `number` (from 1) waits for `release`. -> (seen, entered, release); `seen` counts begun publishes."""
    seen, entered, release = [], threading.Event(), threading.Event()

    def hook(topic):
        seen.append(topic)
        if len(seen) == number:
            entered.set()
            release.wait(DEADLINE_S)

    h.client.hook = hook
    return seen, entered, release


def _record_disconnect(h):
    """-> a list that gets the number of messages on the wire at each disconnect()."""
    cuts = []
    h.client.disconnect = lambda: cuts.append(len(h.client.wire))
    return cuts


def test_a_stop_during_the_connect_flush_lets_the_flush_finish():
    """[CXC-SOB-PRE-START-HOLD] Wrong implementations: the flush ends at stop() and the rest of the queue is lost with
    the process; or the flush goes on and stop() cuts the link under it. Expected: while the flush is inside a publish
    stop() neither returns nor disconnects; then all messages go out in order, and the disconnect comes after them."""
    with running() as h:
        topics = _hold(h)
        cuts = _record_disconnect(h)
        _, entered, release = _block_publish(h, BLOCK_AT)
        connects, stops = [], []
        network = start_thread(lambda: connects.append(h.connect()))
        stopper = None
        try:
            assert entered.wait(DEADLINE_S), "the flush never reached the publish that blocks"
            stopper = start_thread(lambda: stops.append(h.stop()))
            assert wait_until(lambda: h.transport._stopped), "stop() did not begin"
            stopper.join(WINDOW_S)
            returned_early, cut_early = not stopper.is_alive(), list(cuts)
        finally:
            release.set()
        assert not join_all([network, stopper]), "the connect or stop() did not return"
        assert connects == [None] and stops == [None], f"raised: connect {connects}, stop {stops}"
        assert h.wire_topics() == topics, (
            f"{len(h.wire_topics())} of {HELD} held messages were sent; pending={h.pending()}")
        assert not cut_early, f"the link was cut with {cut_early} of {HELD} messages sent"
        assert not returned_early, "stop() returned while the flush was running"
        assert cuts == [HELD], f"messages on the wire at each disconnect: {cuts}; expected [{HELD}]"
        assert h.pending() == 0


def test_a_stop_does_not_wait_for_ever_for_a_flush_that_does_not_end():
    """Wrong implementation: stop() waits for the flush without a limit. Expected: with a publish that does not return,
    stop() gives up after STOP_JOIN_TIMEOUT_S, says so in one WARNING, and closes the connection."""
    with running() as h, transport_log() as cap:
        h.transport.STOP_JOIN_TIMEOUT_S = 0.2
        _hold(h)
        cuts = _record_disconnect(h)
        _, entered, release = _block_publish(h, BLOCK_AT)
        network = start_thread(h.connect)
        stops = []
        try:
            assert entered.wait(DEADLINE_S), "the flush never reached the publish that blocks"
            stopper = start_thread(lambda: stops.append(h.stop()))
            stuck = join_all([stopper], timeout=DEADLINE_S / 2)
        finally:
            release.set()
        assert not stuck, "stop() waited for a flush that does not end"
        assert stops == [None], f"stop() raised: {stops}"
        assert cuts == [BLOCK_AT - 1], f"stop() did not close the connection once: {cuts}"
        warned = [r for r in cap.records if r.levelno == logging.WARNING and "flush" in r.getMessage()]
        assert len(warned) == 1, [r.getMessage() for r in cap.records]
        assert not join_all([network]), "the connect did not return"


def test_a_stop_on_the_thread_that_runs_the_flush_does_not_wait_for_itself():
    """Wrong implementation: stop() waits for the flush on the thread that runs it, which can only time out. Expected:
    it returns at once, and the flush then goes on to the end."""
    took = []
    with running() as h:
        topics = _hold(h)

        def hook(topic):
            if topic == topics[BLOCK_AT] and not took:
                began = time.monotonic()
                took.append(None)
                assert h.stop() is None, "stop() raised"
                took[0] = time.monotonic() - began

        h.client.hook = hook
        assert h.transport.STOP_JOIN_TIMEOUT_S >= 10
        assert h.connect() is None, "the connect raised"
        assert took and took[0] < DEADLINE_S, f"stop() waited for its own thread: {took}"
        assert h.wire_topics() == topics


def test_the_retry_makes_no_attempt_after_a_stop_that_the_connect_flush_would_outlive():
    """[CXC-SOB-HQ-R2-RETRY] The other side of the first test. Wrong implementation: the retry's drain goes on after
    stop() as the connect's does. The connect's first attempt fails, the retry is blocked inside the second, and
    stop() gives up waiting. Expected: no publish begins after stop() returned, and the rest stays queued."""
    with running(limit=100, interval=0.02) as h:
        h.transport.STOP_JOIN_TIMEOUT_S = 0.2
        topics = _hold(h)
        h.client.fail_once[topics[0]] = [OSError("planted")]
        seen, entered, release = _block_publish(h, 2)
        assert h.connect() is None, "the connect raised"
        try:
            assert entered.wait(DEADLINE_S), "the retry never published"
            assert h.stop() is None, "stop() raised"
            h.link_up()         # only the stop may end the retry, not the link
            at_stop = len(seen)
        finally:
            release.set()
        assert wait_until(lambda: not _retry_threads()), "the retry thread did not end"
        assert at_stop == 2 and len(seen) == at_stop, f"{len(seen) - at_stop} publish(es) began after stop() returned"
        assert h.pending() == HELD - 1


def test_stop_spends_one_time_limit_on_the_retry_and_the_flush_together():
    """Wrong implementation: stop() waits the full limit for the retry thread and then again for the lock that the same
    blocked thread holds. Expected: with the retry blocked in a publish, stop() takes one limit, not two."""
    with running(limit=100, interval=0.02) as h:
        h.transport.STOP_JOIN_TIMEOUT_S = limit = 2.0
        topics = _hold(h, 1)
        h.client.fail_once[topics[0]] = [OSError("planted")]
        _, entered, release = _block_publish(h, 2)
        assert h.connect() is None, "the connect raised"
        try:
            assert entered.wait(DEADLINE_S), "the retry never published"
            began = time.monotonic()
            assert h.stop() is None, "stop() raised"
            took = time.monotonic() - began
        finally:
            release.set()
        assert limit * 0.9 <= took < limit * 1.8, f"stop() took {took:.1f} s with a limit of {limit} s"


def test_a_start_that_lands_as_stop_begins_does_not_leave_the_retry_running():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: stop() sets its flag before it takes the registry lock, so a start()
    in between clears it and the retry goes on after stop() returned. Expected: a message that fails after stop() is
    attempted by its own send at most, and no retry thread runs."""
    with running(limit=10 ** 6, interval=0.02) as h:
        t = h.transport
        assert h.send(event("m1")) is None
        h.client.fail_all = OSError("planted")
        real, me, ran = t._retry_ctl, threading.current_thread(), []

        class StartFirst:
            def __enter__(self):
                if threading.current_thread() is me and not ran:
                    ran.append(1)
                    assert not join_all([start_thread(t.start)]), "start() did not return"
                return real.__enter__()

            def __exit__(self, *exc):
                return real.__exit__(*exc)

        t._retry_ctl = StartFirst()
        t.stop()
        t._retry_ctl = real
        assert ran, "start() was not run as stop() began"
        h.link_up()
        before = len(h.client.calls)
        h.send(event("m2"))
        time.sleep(WINDOW_S)    # the stated window: 15 intervals
        assert len(h.client.calls) == before, f"{len(h.client.calls) - before} attempt(s) after stop() returned"
        assert not _retry_threads()


# ---------------------------------------------------------------------------------------------------------------
# stop() on the thread that is starting the retry, as a signal handler runs it.
# ---------------------------------------------------------------------------------------------------------------
#: the functions in which the interruption may land: the start of the retry and the standard library under it.
INTERRUPTED = (
    MQTTTransport._ensure_retry.__code__,
    threading.Thread.start.__code__,
    threading.Event.wait.__code__,
    threading.Condition.wait.__code__,
)


class _Interrupted:
    """One failing send whose retry start is interrupted by stop() before its line number `step` (from 0).

    A trace function runs on the traced thread between two lines, with that thread's locks held, which is where a
    signal handler runs too. It is deterministic where a timer is not."""

    def __init__(self, step):
        self.step = step
        self.lines = 0
        self.where = None
        self.not_started = self.started = False
        self.stop_result = self.send_result = "did not return"
        self.took = None
        self.h = h = Harness(limit=10 ** 6, interval=0.02)
        h.transport.STOP_JOIN_TIMEOUT_S = 2 * DEADLINE_S
        h.link_up()
        h.client.fail_all = OSError("planted")
        self.cuts = _record_disconnect(h)
        self.thread = start_thread(self._run)

    def _run(self):
        old = sys.gettrace()
        sys.settrace(self._trace)
        try:
            result = try_call(self.h.transport.send, event("m1"))[1]
        finally:
            sys.settrace(old)
        self.send_result = result

    def _trace(self, frame, what, arg):
        if frame.f_code not in INTERRUPTED:
            return None
        if frame.f_code is not INTERRUPTED[0] and not self.h.transport._retry_threads:
            return None
        if what == "line":
            if self.lines == self.step:
                self.where = f"{frame.f_code.co_name}:{frame.f_lineno}"
                self._stop()
            self.lines += 1
        return self._trace

    def _stop(self):
        registered = list(self.h.transport._retry_threads)
        self.not_started = any(not t.is_alive() for t in registered)
        self.started = any(t.is_alive() for t in registered)
        began = time.monotonic()
        self.stop_result = try_call(self.h.transport.stop)[1]
        self.took = time.monotonic() - began
        self.h.link_up()        # only the stop may end the retry, not the link


def test_a_stop_on_the_thread_that_is_starting_the_retry_returns_and_ends_it():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementations: stop() waits for a lock its own thread holds; or joins a thread that
    has not started, which raises; or joins one that waits for the queue lock the interrupted thread holds, which lasts
    the whole time limit; or a thread started after stop() makes an attempt. stop() is run before every line of the
    retry's start. Expected each time: stop() and send() return None soon, the connection is closed, the retry thread
    ends, and the send's own attempt is the only one."""
    not_started = started = 0
    for step in range(500):
        run = _Interrupted(step)
        stuck = join_all([run.thread])
        assert not stuck, f"stop() did not return when it interrupted {run.where} (step {step})"
        if run.where is None:
            run.h.transport.stop()
            break
        at = f"stop() interrupting {run.where} (step {step})"
        assert run.stop_result is None, f"{at} raised {run.stop_result!r}"
        assert run.send_result is None, f"{at}: send() raised {run.send_result!r}"
        assert run.took < DEADLINE_S, f"{at} took {run.took:.1f} s"
        assert run.cuts, f"{at} did not close the connection"
        assert wait_until(lambda: not _retry_threads()), f"{at}: a retry thread was left running"
        assert len(run.h.client.calls) == 1, f"{at}: {len(run.h.client.calls) - 1} attempt(s) after stop()"
        not_started += run.not_started
        started += run.started
    else:
        raise AssertionError("the retry's start has no end: the trace is wrong")
    # The interruption has to have landed in both states, or the loop above proved nothing about them.
    assert not_started, "stop() never met a registered thread that had not started"
    assert started, "stop() never met a thread that had started"
