"""Acceptance tests for the held queue's send failures: [CXC-SOB-HELD-QUEUE-SEND-FAILURES] (CIO-0007).

Written from the spec's test list [CXC-SOB-TEST-HELD-QUEUE-SEND-FAILURES] and its requirement nodes only.
Each docstring starts with the requirement id and names the wrong implementation the test would fail.
Planted values: retry limit 3 and interval 0.05 s unless the test line gives others, PENDING_MAX 10 where the
spec says so. Every wait for an outcome has a deadline; a fixed sleep appears only where the test proves that
nothing happens within a stated window.
"""

import logging
import random
import threading
import time

import pytest

from composeio.transport_mqtt import MQTTTransport

from .held_queue_adapter import (
    DEADLINE_S,
    LIMIT,
    MARKER,
    RecordingHandler,
    event,
    join_all,
    running,
    start_thread,
    state,
    topic_of,
    transport_log,
    try_call,
    unserialisable,
    unserialisable_state,
    wait_until,
)

MAX_SECOND_SENDS = 8


def _counter(h, key):
    """A send counter, asserted to be an integer first, so a missing key is an assertion failure."""
    value = h.counter(key)
    assert isinstance(value, int), f"{key} is missing or not an integer: {value!r}"
    return value


def _warnings(cap):
    return [r for r in cap.records if r.levelno == logging.WARNING]


def _text(record):
    """Everything a record shows: its message, its arguments, its formatted traceback and its stack."""
    traceback = logging.Formatter().formatException(record.exc_info) if record.exc_info else ""
    return f"{record.getMessage()} {record.args!r} {traceback} {record.stack_info or ''}"


def _rendered(records):
    return "\n".join(_text(r) for r in records)


def _warnings_naming(cap, topic):
    return [r for r in _warnings(cap) if topic in _text(r)]


def _assert_one_drop_warning(cap, topic, class_name):
    """Exactly one WARNING in all names the topic and the exception class; no record carries the planted value."""
    warns = _warnings(cap)
    assert len(warns) == 1, f"expected exactly one WARNING, got {len(warns)}: {_rendered(warns)}"
    text = _text(warns[0])
    assert topic in text, f"the WARNING does not name the topic {topic!r}: {text}"
    assert class_name in text, f"the WARNING does not name {class_name!r}: {text}"
    assert MARKER not in _rendered(cap.records), "a log record printed the value inside the set"


def _bus_client_health():
    """bus_client.health(...) with any failure returned rather than raised, so the assertion decides."""
    try:
        from composeio import bus_client

        return bus_client.health("mqtt://localhost:1883"), None
    except Exception as exc:
        return None, exc


def test_a_send_after_a_failed_publish_with_the_link_up_goes_behind_the_queue():
    """[CXC-SOB-HQ-R1-ORDER] Wrong implementation: with the link up, a send publishes at once even while m2 waits after
    its failed publish, so the wire is m1, m3, m4, m2. Expected wire: m1, m2, m3, m4."""
    with running() as h:
        h.link_up()
        h.client.fail_once[topic_of("m2")] = [OSError("planted")]
        for n in ("m1", "m2", "m3", "m4"):
            h.send(event(n))
        settled = wait_until(lambda: len(h.wire_topics()) == 4)
        wire = h.wire_topics()
        assert settled, f"only {len(wire)} of 4 messages reached the wire: {wire}"
        expected = [topic_of(n) for n in ("m1", "m2", "m3", "m4")]
        assert wire == expected, f"wire order was {wire}, expected {expected}"


def test_a_send_after_a_failed_flush_goes_behind_the_requeued_tail():
    """[CXC-SOB-HQ-R1-ORDER] Wrong implementation: after a flush fails with the link still up, the next send publishes at
    once while m1 and m2 wait, so the wire is m3, m1, m2 (defect DEFECT-MQTT-TRANSPORT-SENDS-OUT-OF-638ADC).
    Expected: the wire is m1, m2, m3."""
    with running(limit=LIMIT, interval=5.0) as h:
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert h.send(event("m2")) is None, "queueing m2 with the link down raised"
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]
        assert h.connect() is None, "the first connect raised"
        assert h.pending() == 2, f"the failed flush did not leave m1 and m2 queued: pending={h.pending()}"
        assert h.counter("connected") is True, "the link went down with the failed flush"
        assert h.send(event("m3")) is None, "sending m3 raised"
        assert h.connect() is None, "the second connect raised"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_topics()) == 3)
        assert settled, f"the queue did not drain: pending={h.pending()} wire={h.wire_topics()}"
        expected = [topic_of(n) for n in ("m1", "m2", "m3")]
        assert h.wire_topics() == expected, f"wire was {h.wire_topics()}, expected {expected}"


def test_a_retained_topic_never_ends_on_the_older_value():
    """[CXC-SOB-HQ-R1-ORDER] Wrong implementation: NEW is published directly while OLD waits after its failed flush, so
    the retained topic ends on OLD (its first publish is NEW). Expected: OLD reaches the wire first and the last publish
    on the topic carries NEW."""
    topic = topic_of("t")
    with running(limit=LIMIT, interval=5.0) as h:
        assert h.send(state("t", "OLD-VALUE")) is None, "queueing OLD with the link down raised"
        h.client.fail_once[topic] = [OSError("planted")]
        assert h.connect() is None, "the first connect raised"
        assert len(h.calls_for(topic)) == 1, f"the failed flush made {len(h.calls_for(topic))} publish(es) of t"
        assert h.pending() == 1, f"OLD was not kept after the failed flush: pending={h.pending()}"
        assert h.counter("connected") is True, "the link went down with the failed flush"
        assert h.send(state("t", "NEW-VALUE")) is None, "sending NEW raised"
        assert h.connect() is None, "the second connect raised"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_for(topic)) >= 2)
        wire = h.wire_for(topic)
        assert settled, f"topic t got {len(wire)} publish(es) on the wire: pending={h.pending()}"
        assert "OLD-VALUE" in wire[0].payload, f"the first publish on t was not OLD: {wire[0].payload}"
        assert "NEW-VALUE" in wire[-1].payload, f"the last publish on t was not NEW: {wire[-1].payload}"


def test_a_send_that_arrives_during_a_flush_joins_the_back():
    """[CXC-SOB-HQ-R1-ORDER] Wrong implementation: the queue is swapped out for the flush (pending reads 0 while m1 is in
    flight), or m2 is offered to the client, or published, ahead of m1. Expected: pending is at least 1 while m1 is
    blocked, m2 is not offered to the client while m1 is blocked, and after release the wire is m1, m2."""
    entered = threading.Event()
    release = threading.Event()

    def block_first_m1(topic):
        if topic == topic_of("m1") and not entered.is_set():
            entered.set()
            release.wait(DEADLINE_S)

    with running() as h:
        h.client.hook = block_first_m1
        try:
            assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
            connect_results = []
            connector = start_thread(lambda: connect_results.append(h.connect()))
            assert wait_until(entered.is_set), "the connect flush never started to publish m1"
            pending_while_blocked = h.pending()
            assert pending_while_blocked is not None and pending_while_blocked >= 1, (
                f"pending read {pending_while_blocked} while m1 was in flight; expected at least 1"
            )
            send_results = []
            second = start_thread(lambda: send_results.append(h.send(event("m2"))))
            second.join(0.2)
            assert topic_of("m2") not in h.call_topics(), "m2 was offered to the client while m1 was in flight"
        finally:
            release.set()
        stuck = join_all([connector, second])
        assert not stuck, "a thread did not finish after m1 was released"
        assert connect_results == [None], f"the connect raised: {connect_results}"
        assert send_results == [None], f"the send of m2 raised: {send_results}"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_topics()) == 2)
        assert settled, f"the queue did not drain: pending={h.pending()} wire={h.wire_topics()}"
        assert h.wire_topics() == [topic_of("m1"), topic_of("m2")], f"wire was {h.wire_topics()}"


def test_the_replay_skips_a_topic_that_still_has_a_queued_message():
    """[CXC-SOB-HQ-R1B-REPLAY] Wrong implementation: the retained replay runs unconditionally after a failed flush, so
    the cached OLD value is published for topic t by the connect while NEW waits. Expected: no OLD publish after the
    connect began, the connect's flush attempted NEW, and NEW reaches the wire at the retry."""
    topic = topic_of("t")
    with running() as h:
        h.link_up()
        assert h.send(state("t", "OLD-VALUE")) is None, "caching OLD raised"
        assert wait_until(lambda: len(h.wire_for(topic)) == 1), "OLD never reached the wire"
        h.link_down()
        assert h.send(state("t", "NEW-VALUE")) is None, "queueing NEW with the link down raised"
        assert h.pending() == 1, f"expected NEW held, pending={h.pending()}"
        h.client.fail_once[topic] = [OSError("planted")]
        mark = len(h.client.calls)
        exc = h.connect()
        assert exc is None, f"the connect raised: {exc!r}"
        after = h.client.calls[mark:]
        assert any("NEW-VALUE" in c.payload for c in after), "the connect's flush never attempted NEW"
        assert not any("OLD-VALUE" in c.payload for c in after), "the replay published the older OLD value"
        settled = wait_until(lambda: any("NEW-VALUE" in c.payload for c in h.wire_for(topic)))
        assert settled, "NEW never reached the wire at the retry"
        assert "OLD-VALUE" not in h.wire_for(topic)[-1].payload, "the topic ends on OLD"


def test_a_dropped_message_leaves_the_cached_value_to_be_replayed():
    """[CXC-SOB-HQ-R1B-REPLAY] Wrong implementation: after the bad STATE message for topic t is dropped, t stays skipped
    by the replay, so the connect that dropped it publishes no OLD value for t; or the drop forgets the cached OLD.
    Expected: OLD reached the wire, the bad message was held, and at the connect it was dropped and counted, and the
    same connect replays OLD for t."""
    topic = topic_of("t")
    with running(limit=LIMIT, interval=5.0) as h, transport_log() as cap:
        h.link_up()
        assert h.send(state("t", "OLD-VALUE")) is None, "caching OLD raised"
        assert wait_until(lambda: len(h.wire_for(topic)) == 1), "OLD never reached the wire"
        h.link_down()
        assert h.send(unserialisable_state("t")) is None, "holding the bad STATE message raised"
        assert h.pending() == 1, f"the bad message was not held: pending={h.pending()}"
        mark = len(h.client.calls)
        assert h.connect() is None, "the connect raised"
        settled = wait_until(lambda: h.pending() == 0 and h.counter("send_dropped_permanent") == 1)
        assert settled, (
            f"pending={h.pending()} permanent={h.counter('send_dropped_permanent')} "
            f"(the bad message was not dropped and counted)"
        )
        after = h.client.calls[mark:]
        assert any(c.topic == topic and c.retain and "OLD-VALUE" in c.payload for c in after), (
            "the connect did not replay OLD for t after dropping the bad message"
        )
        assert h.counter("pending_dropped") == 0, "the permanent drop was counted as a cap drop"
        assert MARKER not in _rendered(cap.records), "a log record printed the value inside the set"


def test_a_failed_flush_with_the_link_up_retries_with_no_further_send():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: a failed flush is retried only on the next send or the next connect,
    so pending stays 1. Expected: with no send and no reconnect, the message is on the wire and pending reaches 0."""
    topic = topic_of("m1")
    with running() as h:
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert h.pending() == 1, f"expected m1 held, pending={h.pending()}"
        h.client.fail_once[topic] = [OSError("planted")]
        assert h.connect() is None, "the connect raised"
        settled = wait_until(lambda: len(h.wire_for(topic)) == 1 and h.pending() == 0)
        assert settled, f"m1 was not retried to the wire: pending={h.pending()} calls={h.call_topics()}"
        assert len(h.calls_for(topic)) == 2, "expected one failed and one successful publish of m1"


def test_a_burst_of_sends_does_not_use_up_the_retry_limit():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: the retry runs on every send, so attempts on the front message come
    closer together than the interval and a burst of 50 sends uses up the limit of 3 at once. Expected: over at least
    two attempts of m0, every gap between attempts is at least 0.15 s (interval 0.2), however long the burst took."""
    front = topic_of("m0")
    with running(limit=LIMIT, interval=0.2) as h:
        h.client.fail_always[front] = OSError("planted")
        assert h.send(event("m0")) is None, "queueing m0 with the link down raised"
        assert h.connect() is None, "the connect raised"
        assert h.pending() == 1, f"expected m0 held after its failed first attempt, pending={h.pending()}"
        burst_results = [h.send(event(f"b{i}")) for i in range(1, 51)]
        assert burst_results == [None] * 50, "a send in the burst raised"
        grew = wait_until(lambda: len(h.calls_for(front)) >= 2)
        assert grew, "m0 was never retried after the burst"
        attempts = [c.at for c in h.calls_for(front)]
        gaps = [b - a for a, b in zip(attempts, attempts[1:])]
        assert len(attempts) >= 2 and all(g >= 0.15 for g in gaps), (
            f"attempts of m0 were too close together: gaps {gaps}"
        )


def test_stop_ends_the_retry():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: the retry thread outlives stop(), so a thread the transport started is
    alive when stop() returns, and publishes go on. Expected: once a second attempt has been made with no send and no
    connect, no thread started by the transport is alive as stop() returns, and no publish follows within 5 intervals."""
    before = set(threading.enumerate())
    with running(limit=100, interval=0.1) as h:
        h.client.fail_always[topic_of("m0")] = OSError("planted")
        assert h.send(event("m0")) is None, "queueing m0 with the link down raised"
        assert h.connect() is None, "the connect raised"
        assert h.pending() == 1, f"expected a retry pending before stop, pending={h.pending()}"
        reached_two = wait_until(lambda: len(h.calls_for(topic_of("m0"))) >= 2)
        assert reached_two, "the retry made no second attempt with no send and no connect"
        assert h.stop() is None, "stop() raised"
        started = [t for t in threading.enumerate() if t not in before and t.is_alive()]
        assert not started, f"threads started by the transport alive after stop(): {[t.name for t in started]}"
        publishes_at_stop = len(h.client.calls)
        time.sleep(5 * 0.1)  # the stated window: no publish within 5 intervals of stop()
        assert len(h.client.calls) == publishes_at_stop, (
            f"{len(h.client.calls) - publishes_at_stop} publish(es) after stop()"
        )


def test_a_retry_that_comes_due_during_a_connect_flush_does_not_publish_twice():
    """[CXC-SOB-HQ-R2-RETRY] Wrong implementation: a flush and a retry overlap, so m1 is offered to the client a third
    time or is on the wire twice. Expected: m1 is offered exactly twice in all, once failed and once succeeded, and is
    on the wire exactly once."""
    topic = topic_of("m1")
    blocked = threading.Event()
    offered = []

    def hook(published):
        if published == topic:
            offered.append(published)
            if len(offered) == 2:
                blocked.set()
                time.sleep(0.3)

    with running(limit=LIMIT, interval=0.05) as h:
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        h.client.fail_once[topic] = [OSError("planted")]
        h.client.hook = hook
        assert h.connect() is None, "the first connect raised"
        second_results = []
        second = start_thread(lambda: second_results.append(h.connect()))
        assert wait_until(blocked.is_set), "the second publish of m1 was never reached"
        stuck = join_all([second])
        assert not stuck, "the second connect did not finish"
        assert second_results == [None], f"the second connect raised: {second_results}"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_for(topic)) >= 1)
        assert settled, f"m1 did not reach the wire: pending={h.pending()}"
        assert len(h.calls_for(topic)) == 2, f"m1 was offered {len(h.calls_for(topic))} times; expected exactly 2"
        assert len(h.wire_for(topic)) == 1, f"m1 is on the wire {len(h.wire_for(topic))} times; expected once"


def test_one_unserialisable_message_does_not_stop_the_others():
    """[CXC-SOB-HQ-R3-PERMANENT] Wrong implementation: the unserialisable message at the front blocks the tail (pending
    stays 3); or it is dropped silently (counter 0); or the log prints the value. Expected, within 1 s with no wait
    between the drop and the next message: the wire is m_a, m_b, pending is 0, send_dropped_permanent is 1, and exactly
    one WARNING names the topic and UnserialisableValue."""
    with running(limit=LIMIT, interval=5.0) as h, transport_log() as cap:
        assert h.send(unserialisable("bad")) is None, "queueing an unserialisable message with the link down raised"
        assert h.send(event("m_a")) is None, "queueing m_a raised"
        assert h.send(event("m_b")) is None, "queueing m_b raised"
        assert h.pending() == 3, f"expected 3 held before connect, pending={h.pending()}"
        assert h.connect() is None, "the connect raised"
        settled = wait_until(
            lambda: h.pending() == 0 and h.counter("send_dropped_permanent") == 1, timeout=1.0
        )
        assert settled, (
            f"pending={h.pending()} send_dropped_permanent={h.counter('send_dropped_permanent')} "
            f"wire={h.wire_topics()}"
        )
        assert h.wire_topics() == [topic_of("m_a"), topic_of("m_b")], f"wire was {h.wire_topics()}"
        _assert_one_drop_warning(cap, topic_of("bad"), "UnserialisableValue")


@pytest.mark.parametrize("exc_class", [ValueError, TypeError, OverflowError, RecursionError], ids=lambda c: c.__name__)
def test_a_client_rejection_of_a_topic_is_dropped_not_retried(exc_class):
    """[CXC-SOB-HQ-R3-PERMANENT] Wrong implementation: the client's rejection of a topic is treated as transient, so m2
    is published 3 times and counted as transient; or the exception's text or traceback is logged. Expected: m2 is
    published exactly once and dropped, m3 is delivered, the permanent counter is 1, the transient counter is 0, and no
    log record, its traceback included, contains the marker."""
    topic = topic_of("m2")
    with running(limit=LIMIT, interval=0.05) as h, transport_log() as cap:
        h.client.fail_always[topic] = exc_class(MARKER)
        for n in ("m1", "m2", "m3"):
            assert h.send(event(n)) is None, f"queueing {n} with the link down raised"
        assert h.connect() is None, "the connect raised"
        settled = wait_until(lambda: h.pending() == 0 and topic_of("m3") in h.wire_topics())
        assert settled, f"the queue did not drain: pending={h.pending()} wire={h.wire_topics()}"
        assert len(h.calls_for(topic)) == 1, (
            f"m2 was published {len(h.calls_for(topic))} times; expected exactly one"
        )
        assert h.counter("send_dropped_permanent") == 1, (
            f"send_dropped_permanent={h.counter('send_dropped_permanent')}, expected 1"
        )
        assert h.wire_topics() == [topic_of("m1"), topic_of("m3")], f"wire was {h.wire_topics()}"
        assert h.counter("send_dropped_transient") == 0, "the rejected topic was counted as transient"
        warns = _warnings_naming(cap, topic)
        assert len(warns) == 1 and exc_class.__name__ in _text(warns[0]), (
            f"expected one WARNING naming m2 and {exc_class.__name__}: {_rendered(warns)}"
        )
        assert MARKER not in _rendered(cap.records), "a log record contains the exception's text"


def test_an_unserialisable_value_sent_with_the_link_up_raises_as_before():
    """[CXC-SOB-HQ-R3-PERMANENT] Wrong implementation: the send swallows the error, or queues the message. Expected:
    UnserialisableValue (a TypeError) reaches the caller, pending is 0, send_dropped_permanent is 1, and one WARNING."""
    with running() as h, transport_log() as cap:
        h.link_up()
        exc = h.send(unserialisable("bad"))
        assert exc is not None, "send() did not raise for a value JSON cannot carry"
        assert isinstance(exc, TypeError), f"expected a TypeError, got {type(exc).__name__}"
        assert type(exc).__name__ == "UnserialisableValue", f"got {type(exc).__name__}"
        assert h.counter("send_dropped_permanent") == 1, (
            f"send_dropped_permanent={h.counter('send_dropped_permanent')}"
        )
        assert h.pending() == 0, f"the message was queued: pending={h.pending()}"
        _assert_one_drop_warning(cap, topic_of("bad"), "UnserialisableValue")


def test_an_unserialisable_value_sent_behind_a_queue_does_not_raise():
    """[CXC-SOB-HQ-R3-PERMANENT] Wrong implementation: the send serialises at enqueue, so it raises to the caller while
    m1 waits, or the set-valued message is published or dropped without a count. Expected: no exception, pending is 2,
    and after m1 goes out the set-valued one is dropped and counted once; exactly one WARNING names its topic (m1's
    own first-failure WARNING is expected beside it)."""
    with running(limit=LIMIT, interval=0.5) as h, transport_log() as cap:
        h.client.fail_once[topic_of("m1")] = [OSError("planted")]
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert h.connect() is None, "the connect raised"
        assert h.pending() == 1, f"expected m1 waiting after its failed publish, pending={h.pending()}"
        exc = h.send(unserialisable("bad"))
        assert exc is None, f"the send behind a queue raised: {exc!r}"
        assert h.pending() == 2, f"expected 2 held, pending={h.pending()}"
        settled = wait_until(lambda: h.pending() == 0 and h.counter("send_dropped_permanent") == 1)
        assert settled, f"pending={h.pending()} permanent={h.counter('send_dropped_permanent')}"
        assert h.wire_topics() == [topic_of("m1")], f"wire was {h.wire_topics()}"
        # the retry thread counts the drop under the lock and logs it after the release, so wait for the line
        wait_until(lambda: len(_warnings_naming(cap, topic_of("bad"))) >= 1)
        bad = _warnings_naming(cap, topic_of("bad"))
        assert len(bad) == 1 and "UnserialisableValue" in _text(bad[0]), (
            f"expected exactly one WARNING naming the bad topic and UnserialisableValue: {_rendered(bad)}"
        )
        assert MARKER not in _rendered(cap.records), "a log record printed the value inside the set"


def test_a_transient_failure_is_dropped_after_exactly_the_limit_and_the_next_message_goes():
    """[CXC-SOB-HQ-R4-TRANSIENT] Wrong implementation: unbounded retry, a drop at the first failure (1 call), or a
    hard-coded 5 (5 calls). Expected: m1 is published exactly 3 times, the transient counter is 1, m2 goes out after;
    exactly two WARNINGs name m1, the first failure and the drop, and the drop's one carries the attempt count 3; no
    record contains the exception's text."""
    with running(limit=LIMIT) as h, transport_log() as cap:
        h.client.fail_always[topic_of("m1")] = OSError("planted")
        for n in ("m1", "m2"):
            assert h.send(event(n)) is None, f"queueing {n} with the link down raised"
        assert h.connect() is None, "the connect raised"
        settled = wait_until(lambda: h.pending() == 0 and h.counter("send_dropped_transient") == 1)
        assert settled, f"pending={h.pending()} transient={h.counter('send_dropped_transient')}"
        assert len(h.calls_for(topic_of("m1"))) == LIMIT, (
            f"m1 was published {len(h.calls_for(topic_of('m1')))} times; expected {LIMIT}"
        )
        assert h.wire_topics() == [topic_of("m2")], f"wire was {h.wire_topics()}"
        # the retry thread counts the drop under the lock and logs it after the release, so wait for the line
        wait_until(lambda: len(_warnings_naming(cap, topic_of("m1"))) >= 2)
        m1_warns = _warnings_naming(cap, topic_of("m1"))
        assert len(m1_warns) == 2, f"expected two WARNINGs naming m1: {_rendered(m1_warns)}"
        assert all("OSError" in _text(r) for r in m1_warns), f"a WARNING does not name OSError: {_rendered(m1_warns)}"
        assert str(LIMIT) in _text(m1_warns[-1]), f"the drop WARNING lacks the attempt count: {_text(m1_warns[-1])}"
        assert "planted" not in _rendered(cap.records), "a log record contains the exception's text"


def test_no_message_behind_a_failing_front_message_is_attempted_before_it():
    """[CXC-SOB-HQ-R4-TRANSIENT] Wrong implementation: a failing front message is skipped, so m2 or m3 is attempted
    before m1 succeeds. Expected: the publish call order is m1, m1, m1, m2, m3."""
    with running() as h:
        h.client.fail_once[topic_of("m1")] = [OSError("planted"), OSError("planted")]
        for n in ("m1", "m2", "m3"):
            assert h.send(event(n)) is None, f"queueing {n} with the link down raised"
        assert h.connect() is None, "the connect raised"
        settled = wait_until(lambda: len(h.wire_topics()) == 3 and h.pending() == 0)
        assert settled, f"wire={h.wire_topics()} pending={h.pending()}"
        expected = [topic_of(n) for n in ("m1", "m1", "m1", "m2", "m3")]
        assert h.call_topics() == expected, f"publish call order was {h.call_topics()}"


def test_failures_with_the_link_down_do_not_count():
    """[CXC-SOB-HQ-R4-TRANSIENT] Wrong implementation: every failure counts whatever the link state, so m1 is dropped
    after 3 failures. Expected: after four failures with the link down, pending is 1 and the transient counter is 0;
    on the fifth connect m1 is delivered once."""
    topic = topic_of("m1")
    with running(limit=LIMIT) as h:
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        h.client.fail_once[topic] = [OSError("planted") for _ in range(4)]

        def drop_link_during_publish(published):
            # while failures remain, the link goes down during the publish, before the failure is caught
            if published == topic and h.client.fail_once.get(topic):
                h.link_down()

        h.client.hook = drop_link_during_publish
        for i in range(4):
            assert h.connect() is None, f"connect {i + 1} raised"
        assert len(h.calls_for(topic)) == 4, f"m1 was published {len(h.calls_for(topic))} times; expected 4"
        assert h.pending() == 1, f"expected m1 still held, pending={h.pending()}"
        assert _counter(h, "send_dropped_transient") == 0, "failures with the link down were counted"
        h.client.hook = None
        assert h.connect() is None, "the fifth connect raised"
        settled = wait_until(lambda: h.pending() == 0)
        assert settled, f"m1 was not delivered on the fifth connect: pending={h.pending()}"
        assert h.wire_topics() == [topic], f"wire was {h.wire_topics()}"


def test_the_attempt_count_survives_a_reconnect():
    """[CXC-SOB-HQ-R4-TRANSIENT] Wrong implementation: the attempt count resets at a connect, so the third failure is
    only the first of three more; or a connect waits for the interval before it attempts. Expected: after the second
    connect m1 is still held, and the third connect drops it at its third failed attempt: 3 publish calls, transient 1."""
    topic = topic_of("m1")
    with running(limit=LIMIT, interval=5.0) as h, transport_log():
        h.client.fail_always[topic] = OSError("planted")
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert h.connect() is None, "the first connect raised"
        assert len(h.calls_for(topic)) == 1, f"the first connect made {len(h.calls_for(topic))} attempts; expected 1"
        h.link_down()
        assert h.connect() is None, "the second connect raised"
        assert len(h.calls_for(topic)) == 2, f"the second connect made {len(h.calls_for(topic))} attempts; expected 2"
        assert h.pending() == 1, f"m1 was not held after the second failure: pending={h.pending()}"
        h.link_down()
        assert h.connect() is None, "the third connect raised"
        settled = wait_until(lambda: h.pending() == 0 and h.counter("send_dropped_transient") == 1)
        assert settled, f"pending={h.pending()} transient={h.counter('send_dropped_transient')}"
        assert len(h.calls_for(topic)) == LIMIT, (
            f"m1 was published {len(h.calls_for(topic))} times; expected {LIMIT}"
        )


def test_a_transient_failure_at_send_time_queues_and_does_not_raise():
    """[CXC-SOB-HQ-R4-TRANSIENT] Wrong implementation: the send raises, so the message is lost, or re-sends it, so it
    is on the wire twice. Expected: send returns, pending is 1, and the message reaches the wire exactly once."""
    topic = topic_of("m1")
    with running(limit=LIMIT, interval=0.5) as h:
        h.link_up()
        h.client.fail_once[topic] = [OSError("planted")]
        exc = h.send(event("m1"))
        assert exc is None, f"a transient failure at send time raised to the caller: {exc!r}"
        assert h.pending() == 1, f"expected m1 queued at the front, pending={h.pending()}"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_for(topic)) >= 1)
        assert settled, f"m1 did not reach the wire: pending={h.pending()}"
        time.sleep(2 * 0.5)  # the stated window: a second copy would appear within 2 intervals
        assert len(h.wire_for(topic)) == 1, f"m1 reached the wire {len(h.wire_for(topic))} times"


def test_a_do_not_hold_message_goes_out_at_once_with_the_link_up_behind_a_queue():
    """[CXC-SOB-HQ-R5-UNCHANGED] Wrong implementation: a hold-False message is queued behind m1 (not on the wire), or it
    is dropped with the link up. Expected: it is on the wire at once, pending is still 1 and pending_dropped is 0. With
    the link down the same kind of message is dropped and pending_dropped rises by 1."""
    with running(limit=LIMIT, interval=2.0) as h:
        h.client.fail_always[topic_of("m1")] = OSError("planted")
        assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
        assert h.connect() is None, "the connect raised"
        assert h.pending() == 1, f"expected m1 queued after its failed publish, pending={h.pending()}"
        assert h.send(event("dn", hold=False)) is None, "the do-not-hold send raised"
        assert topic_of("dn") in h.wire_topics(), f"the do-not-hold message was not on the wire: {h.wire_topics()}"
        assert h.pending() == 1, f"the do-not-hold message was queued: pending={h.pending()}"
        assert h.counter("pending_dropped") == 0, "a do-not-hold message was counted as dropped with the link up"
        h.link_down()
        assert h.send(event("dn2", hold=False)) is None, "the do-not-hold send with the link down raised"
        assert h.counter("pending_dropped") == 1, (
            f"expected pending_dropped 1 after a do-not-hold drop, got {h.counter('pending_dropped')}"
        )
        assert topic_of("dn2") not in h.call_topics(), "a do-not-hold message was published with the link down"


def test_a_do_not_hold_message_that_fails_raises_and_is_counted_not_queued():
    """[CXC-SOB-HQ-R5-UNCHANGED] Wrong implementation: a failing do-not-hold message is queued or retried. Expected:
    the exception reaches the caller, pending is 0, send_dropped_transient is 1, and publish was called once."""
    topic = topic_of("dn")
    with running(limit=LIMIT, interval=0.5) as h:
        h.link_up()
        h.client.fail_once[topic] = [OSError("planted")]
        exc = h.send(event("dn", hold=False))
        assert isinstance(exc, OSError), f"expected the OSError to reach the caller, got {exc!r}"
        assert h.counter("send_dropped_transient") == 1, (
            f"send_dropped_transient={h.counter('send_dropped_transient')}"
        )
        assert h.pending() == 0, f"the do-not-hold message was queued: pending={h.pending()}"
        assert len(h.calls_for(topic)) == 1, f"publish was called {len(h.calls_for(topic))} times"


def test_the_cap_applies_with_the_link_up_and_a_shed_message_is_not_a_send_failure(monkeypatch):
    """[CXC-SOB-HQ-R5-UNCHANGED] Wrong implementation: no cap while the link is up (pending grows past 10), or the shed
    messages are counted as send failures, or the overflow is not logged. Expected: pending never exceeds 10,
    pending_dropped is 15, both send counters are 0, at least one overflow WARNING is logged after the connect, and once
    the client stops failing and a connect runs, the wire is exactly the newest 10 messages in order."""
    monkeypatch.setattr(MQTTTransport, "PENDING_MAX", 10)
    with running(limit=LIMIT, interval=2.0) as h, transport_log() as cap:
        h.client.fail_always[topic_of("m0")] = OSError("planted")
        assert h.send(event("m0")) is None, "queueing m0 with the link down raised"
        assert h.connect() is None, "the connect raised"
        assert h.pending() == 1, f"expected m0 queued after its failed publish, pending={h.pending()}"
        mark = len(cap.records)
        samples = []
        for i in range(1, 25):
            assert h.send(event(f"m{i}")) is None, f"send m{i} raised"
            samples.append(h.pending())
        assert h.counter("pending_dropped") == 15, (
            f"pending_dropped={h.counter('pending_dropped')} after 25 sends into a cap of 10"
        )
        assert max(samples) <= 10, f"pending reached {max(samples)}, above the cap of 10"
        assert h.pending() == 10, f"pending={h.pending()}"
        assert h.counter("send_dropped_permanent") == 0, "a shed message was counted as a permanent failure"
        assert h.counter("send_dropped_transient") == 0, "a shed message was counted as a transient failure"
        burst_warns = [r for r in cap.records[mark:] if r.levelno == logging.WARNING]
        assert len(burst_warns) >= 1, "no overflow WARNING was logged after the connect with the link up"
        assert h.wire_topics() == [], f"a message was delivered: {h.wire_topics()}"
        h.client.fail_always.clear()
        assert h.connect() is None, "the final connect raised"
        settled = wait_until(lambda: h.pending() == 0 and len(h.wire_topics()) == 10)
        assert settled, f"the queue did not drain: pending={h.pending()} wire={h.wire_topics()}"
        expected = [topic_of(f"m{i}") for i in range(15, 25)]
        assert h.wire_topics() == expected, f"wire was {h.wire_topics()}, expected {expected}"


def test_nothing_raises_out_of_the_connect_callback_and_the_replay_still_runs():
    """[CXC-SOB-HQ-R5-UNCHANGED] Wrong implementation: the flush's exception escapes the connect callback, or it skips
    the retained replay. Expected: the connect returns without raising, and the replay of cached topic s1 (not in the
    queue) is still attempted as a retained publish."""
    with running() as h:
        h.link_up()
        assert h.send(state("s1", "CACHED-VALUE")) is None, "caching s1 raised"
        assert wait_until(lambda: len(h.wire_for(topic_of("s1"))) == 1), "s1 never reached the wire"
        h.link_down()
        assert h.send(event("q1")) is None, "queueing q1 with the link down raised"
        h.client.fail_all = OSError("planted")
        mark = len(h.client.calls)
        exc = h.connect()
        assert exc is None, f"an exception left the connect callback: {exc!r}"
        after = h.client.calls[mark:]
        assert any(c.topic == topic_of("q1") for c in after), "the connect's flush never attempted q1"
        assert any(c.topic == topic_of("s1") and c.retain for c in after), (
            "the retained replay of s1 was not attempted after the failed flush"
        )


CASES = ["send_time_drop", "connect_flush_drop", "retry_limit_drop", "cap_overflow_link_up"]


@pytest.mark.parametrize("case", CASES)
def test_a_log_handler_that_waits_for_another_thread_does_not_deadlock(case, monkeypatch):
    """[CXC-SOB-HQ-R6-THREADS] Wrong implementation: a WARNING is logged with _pending_lock held, the connect callback's
    own hold of it included, so a handler that waits for a second thread's send deadlocks. The four cases: a permanent
    drop found at send time; a permanent drop found in a connect flush; a drop at the limit found by the retry thread;
    the cap-overflow WARNING with the link up. Expected: the WARNING under test is seen, the call that logs returns
    within 5 s, and every second send returns within 2 s with no exception."""
    if case == "cap_overflow_link_up":
        monkeypatch.setattr(MQTTTransport, "PENDING_MAX", 10)
    interval = {"retry_limit_drop": 0.05, "cap_overflow_link_up": 2.0}.get(case, 5.0)
    with running(limit=LIMIT, interval=interval) as h:
        slots = []
        spawned = []

        def on_record(record):
            if record.levelno != logging.WARNING:
                return
            slot = {"returned": threading.Event(), "finished": threading.Event(), "ok": False, "exc": None}
            slots.append(slot)
            if len(spawned) >= MAX_SECOND_SENDS:
                slot["skipped"] = True
                slot["finished"].set()
                return
            name = f"good{len(slots)}"

            def second_send():
                try:
                    slot["exc"] = h.send(event(name))
                finally:
                    slot["returned"].set()

            spawned.append(start_thread(second_send))
            slot["ok"] = slot["returned"].wait(2.0)
            slot["finished"].set()

        handler = RecordingHandler(callback=on_record)
        with transport_log(handler):
            if case == "send_time_drop":
                h.link_up()

                def run():
                    return h.send(unserialisable("bad"))
            elif case == "connect_flush_drop":
                assert h.send(unserialisable("bad")) is None, "queueing the bad message with the link down raised"
                run = h.connect
            elif case == "retry_limit_drop":
                assert h.send(event("m1")) is None, "queueing m1 with the link down raised"
                h.client.fail_always[topic_of("m1")] = OSError("planted")
                run = h.connect
            else:
                assert h.send(event("m0")) is None, "queueing m0 with the link down raised"
                h.client.fail_always[topic_of("m0")] = OSError("planted")
                assert h.connect() is None, "the connect raised"
                # the handler is attached, and m0's first-failure WARNING (R4) makes it send once from a second thread, which joins the queue (R1)
                assert h.pending() >= 1, f"expected m0 held after its failed publish, pending={h.pending()} (at least 1)"

                def run():
                    return [h.send(event(f"m{i}")) for i in range(1, 25)]

            mark = len(handler.records)
            results = []
            caller = start_thread(lambda: results.append(run()))
            stuck = join_all([caller])
            assert not stuck, "the call that logs did not return within 5 s"
            assert results, "the call that logs produced no result"
            if case == "retry_limit_drop":
                assert wait_until(lambda: h.counter("send_dropped_transient") == 1), (
                    "the retry never dropped m1 at the limit"
                )
                assert wait_until(lambda: len(_warnings_naming(handler, topic_of("m1"))) >= 2), (
                    "the WARNING of the drop at the limit was not logged after the one of the first failure"
                )
            seen = _warnings(handler)
            if case == "cap_overflow_link_up":
                assert any(r.levelno == logging.WARNING for r in handler.records[mark:]), (
                    "the cap-overflow WARNING was not logged with the link up"
                )
            else:
                assert seen, "the WARNING under test was not logged"
            settled = wait_until(
                lambda: len(slots) == len(_warnings(handler)) and all(s["finished"].is_set() for s in slots)
            )
            assert settled, "a WARNING's handler did not finish"
        for s in slots:
            if s.get("skipped"):
                continue
            assert s["ok"], "a second send did not return within 2 s while the WARNING was being handled"
            assert s["exc"] is None, f"a second send raised: {s['exc']!r}"


def test_concurrent_senders_with_random_transient_failures_keep_per_thread_order_and_lose_nothing_uncounted(
    monkeypatch,
):
    """[CXC-SOB-HQ-R6-THREADS] Wrong implementation: contention reorders one thread's messages, a retry duplicates one,
    or a message is lost without a count. Expected: pending_dropped is 0, per thread the wire is in send order with no
    duplicate, and wire count plus both send counters is 200 once pending is 0."""
    monkeypatch.setattr(MQTTTransport, "PENDING_MAX", 500)
    threads_n, per_thread = 4, 50
    with running(limit=LIMIT, interval=0.01) as h:
        h.client.fail_every_nth = (7, OSError("planted"))
        h.link_up()

        def sender(k):
            rng = random.Random(1000 + k)
            for i in range(per_thread):
                h.send(event(f"t{k}_{i}"))
                if rng.random() < 0.3:
                    time.sleep(0)

        workers = [start_thread(lambda k=k: sender(k)) for k in range(threads_n)]
        stuck = join_all(workers)
        assert not stuck, "a sender thread did not finish"
        settled = wait_until(lambda: h.pending() == 0)
        assert settled, f"the queue did not drain: pending={h.pending()}"
        assert len(h.client.wire) > 0, "nothing reached the wire"
        assert _counter(h, "pending_dropped") == 0, "a message was shed at the cap with PENDING_MAX 500"
        total = (
            len(h.client.wire)
            + _counter(h, "send_dropped_permanent")
            + _counter(h, "send_dropped_transient")
        )
        assert total == threads_n * per_thread, f"accounted for {total} of {threads_n * per_thread} messages"
        for k in range(threads_n):
            prefix = f"composeio/global/t{k}_"
            seq = [int(t.rsplit("_", 1)[1]) for t in h.wire_topics() if t.startswith(prefix)]
            assert seq == sorted(set(seq)), f"thread {k} reached the wire out of order or twice: {seq}"


def test_the_new_health_keys_are_integers_start_at_zero_and_are_none_on_bus_client():
    """[CXC-SOB-IF-QUEUE-HEALTH-COUNTERS] Wrong implementation: a flush or a connect resets the two counters (as
    pending_dropped is reset), a key is missing or not an integer, or bus_client's health() omits the keys or gives them
    a value. Expected: both keys are the integer 0 on a new transport; after a permanent and a transient drop each reads
    1 and still reads 1 after a connect that flushes; both keys are present and None in
    bus_client.health("mqtt://localhost:1883"), which makes no connection."""
    with running() as h:
        assert type(h.counter("send_dropped_permanent")) is int and h.counter("send_dropped_permanent") == 0
        assert type(h.counter("send_dropped_transient")) is int and h.counter("send_dropped_transient") == 0
        h.link_up()
        exc = h.send(unserialisable("bad"))
        assert isinstance(exc, TypeError), f"the unserialisable send did not raise: {exc!r}"
        h.client.fail_once[topic_of("dn")] = [OSError("planted")]
        exc2 = h.send(event("dn", hold=False))
        assert isinstance(exc2, OSError), f"the failing do-not-hold send did not raise: {exc2!r}"
        assert h.counter("send_dropped_permanent") == 1, "the permanent drop was not counted"
        assert h.counter("send_dropped_transient") == 1, "the transient drop was not counted"
        h.link_down()
        assert h.send(event("held")) is None, "queueing a message with the link down raised"
        assert h.connect() is None, "the connect raised"
        assert len(h.wire_for(topic_of("held"))) == 1, "the connect did not flush the held message"
        assert type(h.counter("send_dropped_permanent")) is int and h.counter("send_dropped_permanent") == 1
        assert type(h.counter("send_dropped_transient")) is int and h.counter("send_dropped_transient") == 1

    health, failure = _bus_client_health()
    assert failure is None, f"bus_client.health raised: {failure!r}"
    assert isinstance(health, dict), f"bus_client.health returned {type(health).__name__}, not a dict"
    for key in ("send_dropped_permanent", "send_dropped_transient"):
        assert key in health, f"bus_client.health has no key {key!r}"
        assert health[key] is None, f"bus_client.health[{key!r}] is {health[key]!r}, expected None"


PROPERTY_SEEDS = (3, 17, 29, 101, 977)


def _where(seed, ops, detail):
    return f"seed={seed} sequence={ops}: {detail}"


def _run_property_sequence(seed):
    rng = random.Random(seed)
    ops = []
    good = []
    bad = 0
    n = 0
    with running(limit=LIMIT, interval=0.05) as h:
        h.link_up()
        up = True
        for _ in range(rng.randint(12, 30)):
            kind = rng.choice(["good", "good", "bad", "flaky", "flip"])
            if kind == "flip":
                if up:
                    h.link_down()
                    up = False
                    ops.append("disconnect")
                else:
                    ops.append("connect")
                    exc = h.connect()
                    up = True
                    assert exc is None, _where(seed, ops, f"the connect raised {exc!r}")
                continue
            name = f"g{n}" if kind in ("good", "flaky") else f"b{n}"
            n += 1
            if kind == "bad":
                ops.append(f"send {name} (unserialisable)")
                h.send(unserialisable(name))
                bad += 1
                continue
            if kind == "flaky":
                k = rng.choice([1, 2])
                h.client.fail_once[topic_of(name)] = [OSError("planted") for _ in range(k)]
                ops.append(f"send {name} with {k} transient failure(s)")
            else:
                ops.append(f"send {name}")
            h.send(event(name))
            good.append(name)
        if not up:
            ops.append("connect")
            exc = h.connect()
            assert exc is None, _where(seed, ops, f"the final connect raised {exc!r}")
        settled = wait_until(lambda: h.pending() == 0 and h.counter("send_dropped_permanent") == bad)
        expected = [topic_of(g) for g in good]
        assert settled, _where(
            seed, ops,
            f"did not settle: pending={h.pending()} permanent={h.counter('send_dropped_permanent')} expected {bad}",
        )
        assert h.wire_topics() == expected, _where(
            seed, ops, f"wire was {h.wire_topics()}, expected {expected}",
        )
        assert h.counter("send_dropped_permanent") == bad, _where(
            seed, ops, f"send_dropped_permanent={h.counter('send_dropped_permanent')}, expected {bad}",
        )


def test_any_sequence_of_sends_and_failures_arrives_in_order_and_one_bad_message_never_blocks_the_rest():
    """[CXC-SOB-HQ-R1-ORDER] with [CXC-SOB-HQ-R3-PERMANENT] and [CXC-SOB-HQ-R4-TRANSIENT]: fixed seeds, random mixes of
    good sends, unserialisable sends, transient failures below the limit, and disconnect/connect. Wrong implementations:
    a reordered wire, a duplicate on retry, a bad message that blocks the good ones behind it, or a bad message not
    counted exactly once. Expected: the good messages are on the wire in send order with no duplicate, and every bad
    message is counted once in send_dropped_permanent."""
    for seed in PROPERTY_SEEDS:
        _run_property_sequence(seed)
