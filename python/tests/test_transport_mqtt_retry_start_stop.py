"""Acceptance tests for how the retry thread starts and stops: [CXC-SOB-HQ-R2-RETRY], [CXC-SOB-IF-SEND-ERROR-MODEL],
[CXC-SOB-HQ-R5-UNCHANGED] (e) (CIO-0007).

Written from the spec nodes only. The one seam beyond the adapter is a patch of threading.Thread.start that touches
only threads this file did not start (the transport's own), and always ends in the real start. Threads of this file
carry the name prefix MINE. Every thread of this file is a daemon and is joined with a limit; every event is released
in a finally. A fixed sleep appears only as the stated delay of a start, as the window in which nothing may happen,
and as the time a publish stays blocked; none waits for stop() to return.
"""

import threading
import time

from .held_queue_adapter import (
    DEADLINE_S,
    event,
    running,
    state,
    topic_of,
    try_call,
    wait_until,
)

MINE = "test-own-"
INTERVAL_S = 0.1          # retry interval planted for these tests
LIMIT_N = 3               # retry limit planted for these tests
QUIET_S = 5 * INTERVAL_S  # "within 5 intervals"
START_DELAY_S = 0.5       # fixed delay of a retry thread's start (test 1)
GRACE_S = 1.0             # a thread of the transport may take this long to end after both calls returned


def _own_thread(fn, name):
    t = threading.Thread(target=fn, daemon=True, name=MINE + name)
    t.start()
    return t


def _patch_start(monkeypatch, before):
    """Patch Thread.start for threads that are not ours. `before(thread)` runs first and may sleep or raise.
    Returns the list of foreign threads that were really started."""
    real = threading.Thread.start
    started = []

    def start(self):
        if self.name.startswith(MINE):
            return real(self)
        before(self)
        real(self)
        started.append(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    return started


def test_a_stop_that_lands_while_the_retry_thread_is_being_started_still_stops_it(monkeypatch):
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: stop() lands between the failed send and the retry thread's start, so
    it raises (joins a thread not yet started), or returns without closing the client's connection, or the retry thread
    starts afterwards and goes on publishing. Expected: stop() raises nothing and returns within the deadline, the
    client's disconnect was called, no thread of the transport is alive after both calls returned, no publish follows."""
    intercepted = threading.Event()
    stop_called_at = []
    delay_ended_at = []
    disconnects = []
    stop_result = []
    send_result = []
    threads = []

    def delay(thread):
        intercepted.set()
        time.sleep(START_DELAY_S)
        delay_ended_at.append(time.monotonic())

    with running(limit=LIMIT_N, interval=INTERVAL_S) as h:
        h.link_up()
        h.client.disconnect = lambda: disconnects.append(1)
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]
        started = _patch_start(monkeypatch, delay)

        def do_send():
            send_result.append(h.send(event("m1")))

        def do_stop():
            stop_called_at.append(time.monotonic())
            stop_result.append(h.stop())

        try:
            sender = _own_thread(do_send, "send")
            threads.append(sender)
            assert intercepted.wait(DEADLINE_S), "no thread start was intercepted: the retry was not being started"
            assert len(h.calls_for(topic_of("m1"))) == 1, "the first attempt of m1 was not made and failed"
            stopper = _own_thread(do_stop, "stop")
            threads.append(stopper)
            stopper.join(DEADLINE_S + START_DELAY_S)
            sender.join(DEADLINE_S)
        finally:
            for t in threads:
                t.join(DEADLINE_S)
        assert stop_called_at, "stop() was never called"
        assert delay_ended_at, "the delayed start never ended"
        assert stop_called_at[0] < delay_ended_at[0], "stop() was not called during the delay of the start"
        assert not stopper.is_alive(), "stop() did not return within the deadline"
        assert not sender.is_alive(), "send() did not return within the deadline"
        assert stop_result == [None], f"stop() raised: {stop_result!r}"
        assert send_result == [None], f"send() raised: {send_result!r}"
        assert disconnects, "stop() returned without calling the client's disconnect"
        for t in started:
            t.join(GRACE_S)
        alive = [t for t in started if t.is_alive()]
        assert not alive, f"a thread started by the transport is still alive after stop() returned: {alive}"
        before = len(h.client.calls)
        time.sleep(QUIET_S)
        assert len(h.client.calls) == before, (
            f"{len(h.client.calls) - before} publish attempt(s) followed after stop() returned: {h.call_topics()}"
        )


def test_a_retry_thread_that_cannot_start_does_not_raise_and_the_queue_still_drains(monkeypatch):
    """[CXC-SOB-IF-SEND-ERROR-MODEL] Wrong implementation: send() raises RuntimeError("can't start new thread") for a message
    it queued, or the failed start leaves the queue without any retry so that it never drains. Expected: send() returns
    None and m1 is held; after a later send, with starts working again, m1 and m2 reach the wire in that order, and
    stop() raises nothing."""
    failures = []

    with running(limit=LIMIT_N, interval=INTERVAL_S) as h:
        h.link_up()
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]

        def refuse_once(thread):
            if not failures:
                failures.append(thread)
                raise RuntimeError("can't start new thread")

        _patch_start(monkeypatch, refuse_once)
        first = h.send(event("m1"))
        assert failures, "no thread start was attempted: the retry was not being started"
        assert len(h.calls_for(topic_of("m1"))) == 1, "the first attempt of m1 was not made and failed"
        assert first is None, f"send() raised for a message it queued: {first!r}"
        assert h.pending() == 1, f"m1 is not held: pending={h.pending()}"
        second = h.send(event("m2"))
        assert second is None, f"the later send raised: {second!r}"
        expected = [topic_of("m1"), topic_of("m2")]
        settled = wait_until(lambda: len(h.wire_topics()) >= 2)
        assert settled, f"the queue did not drain: wire={h.wire_topics()} pending={h.pending()}"
        assert h.wire_topics() == expected, f"wire was {h.wire_topics()}, expected {expected}"
        stopped = h.stop()
        assert stopped is None, f"stop() raised: {stopped!r}"


def test_a_retry_thread_that_cannot_start_inside_the_connect_callback_leaves_the_connect_whole(monkeypatch):
    """[CXC-SOB-HQ-R5-UNCHANGED] (e) Wrong implementation: the RuntimeError of the failed thread start leaves the connect
    callback, so the retained replay of another topic does not run, or the held message is lost or never delivered.
    Expected: the connect callback raises nothing, the replay of topic t still runs, and m1 is delivered at the next
    connect."""
    failures = []
    t_topic = topic_of("t")

    with running(limit=LIMIT_N, interval=INTERVAL_S) as h:
        h.link_up()
        assert h.send(state("t", "VALUE-T")) is None, "sending t raised"
        assert len(h.wire_for(t_topic)) == 1, "t did not reach the wire"
        assert h.connect() is None, "the baseline connect raised"
        replayed = len(h.calls_for(t_topic))
        assert replayed >= 2, f"the replay of t does not run on a plain connect (calls={replayed}): no baseline"
        h.link_down()
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert h.pending() == 1, f"m1 is not held: pending={h.pending()}"
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]

        def refuse_once(thread):
            if not failures:
                failures.append(thread)
                raise RuntimeError("can't start new thread")

        _patch_start(monkeypatch, refuse_once)
        raised = h.connect()
        assert failures, "no thread start was attempted in the connect: the retry was not being started"
        assert len(h.calls_for(topic_of("m1"))) == 1, "the connect's flush did not attempt m1 and fail"
        assert raised is None, f"the connect callback raised: {raised!r}"
        assert len(h.calls_for(t_topic)) == replayed + 1, (
            f"the retained replay of t did not run after the failed start: calls for t {len(h.calls_for(t_topic))}, "
            f"expected {replayed + 1}"
        )
        assert h.pending() == 1, f"m1 was lost after the failed start: pending={h.pending()}"
        assert h.connect() is None, "the next connect raised"
        settled = wait_until(lambda: h.pending() == 0 and topic_of("m1") in h.wire_topics())
        assert settled, f"m1 was not delivered at the next connect: pending={h.pending()} wire={h.wire_topics()}"
        assert h.stop() is None, "stop() raised"


def test_no_attempt_is_made_after_stop_returns_with_several_messages_held(monkeypatch):
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: the retry, told to stop while one publish is in progress, goes through
    the rest of the queue after that publish returns. Expected: after stop() returns at most the message in progress has
    been published since stop() was called, no publish follows within 5 intervals, and the others are still pending."""
    entered = threading.Event()
    release = threading.Event()
    names = ["m1", "m2", "m3", "m4", "m5"]
    stop_result = []
    stop_called = threading.Event()
    seen = {"m1": 0}

    with running(limit=LIMIT_N, interval=INTERVAL_S) as h:
        def block_second_m1(topic):
            if topic == topic_of("m1"):
                seen["m1"] += 1
                if seen["m1"] == 2:
                    entered.set()
                    release.wait(DEADLINE_S)

        h.client.hook = block_second_m1
        for n in names:
            assert h.send(event(n)) is None, f"queueing {n} with the link down raised"
        assert h.pending() == 5, f"five messages were not held: pending={h.pending()}"
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]
        threads = []

        def do_stop():
            stop_called.set()
            stop_result.append(h.stop())

        try:
            assert h.connect() is None, "the connect raised"
            assert entered.wait(DEADLINE_S), "the retry never reached its next publish of m1"
            assert len(h.calls_for(topic_of("m1"))) == 1, "the blocked publish was already recorded"
            assert h.wire_topics() == [], f"something reached the wire before the stop: {h.wire_topics()}"
            wire_at_stop = len(h.client.wire)
            stopper = _own_thread(do_stop, "stop")
            threads.append(stopper)
            assert stop_called.wait(DEADLINE_S), "stop() was not called"
            time.sleep(0.2)
            release.set()
            stopper.join(DEADLINE_S)
        finally:
            release.set()
            for t in threads:
                t.join(DEADLINE_S)
        assert not stopper.is_alive(), "stop() did not return within the deadline"
        assert stop_result == [None], f"stop() raised: {stop_result!r}"
        since_stop = len(h.client.wire) - wire_at_stop
        assert since_stop <= 1, f"{since_stop} messages were published after stop() was called: {h.wire_topics()}"
        calls_at_return = len(h.client.calls)
        time.sleep(QUIET_S)
        assert len(h.client.calls) == calls_at_return, (
            f"attempts followed after stop() returned: {h.call_topics()}"
        )
        assert len(h.client.wire) - wire_at_stop <= 1, f"more than the message in progress was published: {h.wire_topics()}"
        later = [t for t in h.call_topics() if t != topic_of("m1")]
        assert later == [], f"messages behind m1 were attempted after the stop: {later}"
        assert h.pending() >= 4, f"the other messages are not all still pending: pending={h.pending()}"
