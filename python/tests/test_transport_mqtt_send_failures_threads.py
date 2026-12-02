"""Held-queue send failures: what the acceptance file does not cover.

[CXC-SOB-HELD-QUEUE-SEND-FAILURES] with [CXC-SOB-HQ-R2-RETRY], [CXC-SOB-HQ-R4-TRANSIENT],
[CXC-SOB-HQ-R5-UNCHANGED] and [CXC-SOB-IF-QUEUE-LOCKING]. Same fixtures and seams as
test_transport_mqtt_send_failures.py (a fake client set as `transport._client`). Every wait for an
outcome has a deadline; a fixed sleep appears only where a test proves that nothing happens in a window.
"""

import logging
import threading
import time

from composeio.transport_mqtt import MQTTTransport

from .held_queue_adapter import (
    DEADLINE_S,
    LIMIT,
    LOGGER_NAME,
    RecordingHandler,
    event,
    join_all,
    running,
    start_thread,
    topic_of,
    transport_log,
    try_call,
    wait_until,
)


def _new_threads(before):
    return [t for t in threading.enumerate() if t not in before and t.is_alive()]


def test_a_message_in_flight_is_never_shed_at_the_cap(monkeypatch):
    """[CXC-SOB-HQ-R5-UNCHANGED] (a) Wrong implementation: the cap sheds the front message while it is being
    published, so m1 (in flight, then failed) is lost and the wire is m2, m3. The client's publish sends two more
    messages from the same thread, which takes the queue past a cap of 2. Expected: the oldest message that is not
    in flight (m2) is shed and counted, and the wire is m1, m3."""
    monkeypatch.setattr(MQTTTransport, "PENDING_MAX", 2)
    dropped_during = []
    entered = []

    with running(limit=LIMIT, interval=0.05) as h:
        h.link_up()
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]

        def hook(topic):
            if topic == topic_of("m1") and not entered:
                entered.append(topic)
                assert h.send(event("m2")) is None
                assert h.send(event("m3")) is None
                dropped_during.append(h.counter("pending_dropped"))

        h.client.hook = hook
        assert h.send(event("m1")) is None, "the first send raised"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_topics()) == 2)
        assert settled, f"the queue did not drain: pending={h.pending()} wire={h.wire_topics()}"
        assert dropped_during == [1], f"pending_dropped was {dropped_during} after the cap was crossed once"
        expected = [topic_of("m1"), topic_of("m3")]
        assert h.wire_topics() == expected, f"wire was {h.wire_topics()}, expected {expected}"


def test_a_retry_never_runs_on_the_thread_that_ran_the_connect():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: the failed flush waits out the interval and retries on the thread
    that ran the connect callback (paho's network thread), which blocks that thread. Expected: the connect returns
    while m1 is still queued, and the second attempt is made on another thread."""
    attempt_threads = []
    with running(limit=LIMIT, interval=0.05) as h:
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]
        h.client.hook = lambda topic: attempt_threads.append(threading.current_thread())
        results = []
        paho = threading.Thread(target=lambda: results.append(h.connect()), name="simulated-paho-thread", daemon=True)
        paho.start()
        assert not join_all([paho]), "the connect did not return"
        assert results == [None], f"the connect raised: {results}"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_topics()) == 1)
        assert settled, f"m1 was not retried to the wire: pending={h.pending()}"
        assert len(attempt_threads) == 2, f"m1 was attempted {len(attempt_threads)} times; expected 2"
        assert attempt_threads[0] is paho, "the first attempt was not made by the connect"
        assert attempt_threads[1] is not paho, "the retry ran on the thread that ran the connect"
        assert attempt_threads[1] is not threading.current_thread(), "the retry ran on the test thread"


def test_stop_while_a_retry_is_publishing_waits_for_it_and_ends_the_retry():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: stop() returns while the retry is inside a publish, so a thread of
    the retry is alive when stop() returns; or the retry goes on after the publish returns. Expected: stop() does not
    return while that publish is in progress, and does not deadlock; once it is released stop() returns, no thread
    started by the transport is alive, and no publish follows within 5 intervals."""
    before = set(threading.enumerate())
    entered = threading.Event()
    release = threading.Event()
    seen = []

    def hook(topic):
        seen.append(topic)
        if len(seen) == 2:      # the first attempt is the connect's, the second is the retry's
            entered.set()
            release.wait(DEADLINE_S)

    with running(limit=100, interval=0.05) as h:
        h.client.fail_always[topic_of("m1")] = OSError("planted")
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        h.client.hook = hook
        assert h.connect() is None, "the connect raised"
        assert wait_until(entered.is_set), "the retry never published"
        stop_results = []
        stopper = start_thread(lambda: stop_results.append(h.stop()))
        try:
            stopper.join(0.3)
            assert stopper.is_alive(), "stop() returned while the retry was still inside its publish"
        finally:
            release.set()
        assert not join_all([stopper]), "stop() did not return after the publish was released"
        assert stop_results == [None], f"stop() raised: {stop_results}"
        alive = _new_threads(before)
        assert not alive, f"threads started by the transport alive after stop(): {[t.name for t in alive]}"
        made = len(h.client.calls)
        time.sleep(5 * 0.05)  # the stated window: no publish within 5 intervals of stop()
        assert len(h.client.calls) == made, f"{len(h.client.calls) - made} publish(es) after stop()"


def test_stop_does_not_wait_out_the_retry_interval():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: the retry thread sleeps the whole interval and stop() waits for it
    (or gives up after a timeout and leaves the thread running). Expected: with an interval of 30 s and the retry
    waiting for it, stop() returns within 3 s and no thread started by the transport is alive."""
    before = set(threading.enumerate())
    with running(limit=LIMIT, interval=30.0) as h:
        h.client.fail_always[topic_of("m1")] = OSError("planted")
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert h.connect() is None, "the connect raised"
        assert h.pending() == 1, f"expected m1 waiting for its retry, pending={h.pending()}"
        assert _new_threads(before), "no retry thread was waiting for the interval"
        time.sleep(0.2)  # the stated window: the retry thread gets to its wait, not just to its first check
        began = time.monotonic()
        assert h.stop() is None, "stop() raised"
        took = time.monotonic() - began
        assert took < 3.0, f"stop() took {took:.1f} s with a retry waiting out an interval of 30 s"
        alive = _new_threads(before)
        assert not alive, f"threads started by the transport alive after stop(): {[t.name for t in alive]}"


def test_stop_called_from_the_retry_threads_own_log_handler_does_not_deadlock():
    """[CXC-SOB-HQ-R2-RETRY] with [CXC-SOB-IF-QUEUE-LOCKING] Wrong implementation: stop() joins the retry thread from
    that thread (an error or a deadlock), or is called with the queue lock held. Expected: a handler on the retry
    thread that calls stop() on the drop WARNING gets a return with no exception, and the retry thread then ends."""
    before = set(threading.enumerate())
    test_thread = threading.current_thread()
    outcome = []
    done = threading.Event()

    def on_record(record):
        if record.levelno == logging.WARNING and threading.current_thread() is not test_thread and not done.is_set():
            outcome.append(try_call(h.transport.stop)[1])
            done.set()

    with running(limit=2, interval=0.05) as h:
        h.client.fail_always[topic_of("m1")] = OSError("planted")
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        with transport_log(RecordingHandler(callback=on_record)):
            assert h.connect() is None, "the connect raised"
            assert done.wait(DEADLINE_S), "the retry thread never logged the drop"
        assert outcome == [None], f"stop() called from the retry thread's handler raised: {outcome}"
        assert wait_until(lambda: not _new_threads(before)), (
            f"the retry thread did not end: {[t.name for t in _new_threads(before)]}"
        )
        assert h.counter("send_dropped_transient") == 1, "the drop was not counted"


def test_a_transport_that_was_stopped_and_started_again_retries_again():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: the stop is permanent, so after start() a failed message is never
    retried (pending stays 1). Expected: after stop() nothing is attempted; after start() a message that fails once
    with the link up reaches the wire at the retry."""
    topic = topic_of("m1")
    with running(limit=LIMIT, interval=0.05) as h:
        h.transport.stop()
        h.link_up()
        h.client.fail_once[topic] = [OSError("planted")]
        assert h.send(event("m1")) is None, "sending m1 after stop() raised"
        time.sleep(5 * 0.05)  # the stated window: no attempt within 5 intervals of a send after stop()
        assert len(h.calls_for(topic)) == 1, f"m1 was retried after stop(): {len(h.calls_for(topic))} attempts"
        h.transport.start()
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_for(topic)) == 1)
        assert settled, f"m1 was not retried after start(): pending={h.pending()} calls={len(h.calls_for(topic))}"


def test_repeats_of_a_failed_attempt_log_nothing_above_debug():
    """[CXC-SOB-HQ-R4-TRANSIENT] Wrong implementation: every failed attempt logs a WARNING. With a limit of 5 the
    message fails 5 times. Expected: exactly two records at INFO or above name it, both WARNINGs (the first failure and
    the drop), and the three repeats are logged at DEBUG."""
    topic = topic_of("m1")
    logger = logging.getLogger(LOGGER_NAME)
    old_level = logger.level
    logger.setLevel(logging.DEBUG)
    try:
        with running(limit=5, interval=0.02) as h, transport_log() as cap:
            h.client.fail_always[topic] = OSError("planted")
            assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
            assert h.connect() is None, "the connect raised"
            settled = wait_until(lambda: h.counter("send_dropped_transient") == 1)
            assert settled, f"m1 was not dropped: transient={h.counter('send_dropped_transient')}"
            wait_until(lambda: len([r for r in cap.records if r.levelno == logging.WARNING and topic in r.getMessage()]) >= 2)
            named = [r for r in cap.records if topic in r.getMessage()]
            loud = [r for r in named if r.levelno >= logging.INFO]
            assert [r.levelno for r in loud] == [logging.WARNING, logging.WARNING], (
                f"expected two WARNINGs naming m1, got {[(r.levelname, r.getMessage()) for r in loud]}"
            )
            quiet = [r for r in named if r.levelno == logging.DEBUG]
            assert len(quiet) == 3, f"expected 3 DEBUG records for the repeats, got {len(quiet)}"
            assert len(h.calls_for(topic)) == 5, f"m1 was published {len(h.calls_for(topic))} times; expected 5"
    finally:
        logger.setLevel(old_level)


def test_no_retry_thread_runs_unless_there_is_something_to_retry():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: a retry thread is started with nothing to retry, or is left running
    after the queue is empty (a thread leaked by every transport that is never stopped). Expected: no new thread
    while a message is held with the link down, none after a flush that succeeds, one while a failed message waits,
    and none again once it has been sent."""
    before = set(threading.enumerate())
    with running(limit=LIMIT, interval=0.05) as h:
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert not _new_threads(before), "a thread was started for a message held with the link down"
        assert h.connect() is None, "the connect raised"
        assert h.pending() == 0, f"the flush did not send m1: pending={h.pending()}"
        assert not _new_threads(before), "a thread was left running after a flush that succeeded"
        blocked = threading.Event()
        release = threading.Event()

        def hold_first_retry(topic):
            if topic == topic_of("m2") and len(h.calls_for(topic_of("m2"))) == 1:
                blocked.set()
                release.wait(DEADLINE_S)

        h.client.fail_once[topic_of("m2")] = [OSError("planted")]
        h.client.hook = hold_first_retry
        assert h.send(event("m2")) is None, "sending m2 raised"
        assert wait_until(blocked.is_set), "the retry never attempted m2"
        assert _new_threads(before), "no thread was running while a failed message waited for its retry"
        release.set()
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_for(topic_of("m2"))) == 1)
        assert settled, f"m2 did not reach the wire: pending={h.pending()}"
        assert wait_until(lambda: not _new_threads(before)), (
            f"a retry thread was left running with the queue empty: {[t.name for t in _new_threads(before)]}"
        )


def test_health_does_not_take_the_queue_lock():
    """[CXC-SOB-IF-QUEUE-LOCKING] (5) Wrong implementation: health() takes the queue lock, so a health check waits
    for a publish in progress and for the connect callback. Expected: while another thread holds the lock, health()
    returns within the deadline and reads pending."""
    with running() as h:
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        holding = threading.Event()
        release = threading.Event()

        def hold_the_lock():
            with h.transport._pending_lock:
                holding.set()
                release.wait(DEADLINE_S)

        holder = start_thread(hold_the_lock)
        try:
            assert holding.wait(DEADLINE_S), "the lock was never taken"
            reads = []
            reader = start_thread(lambda: reads.append(h.pending()))
            assert not join_all([reader], timeout=1.0), "health() did not return while another thread held the lock"
            assert reads == [1], f"health() read pending {reads}"
        finally:
            release.set()
        assert not join_all([holder]), "the lock holder did not finish"
