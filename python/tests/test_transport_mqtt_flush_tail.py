"""[w-32] a flush that raises partway must not lose the unsent tail.

`_flush_pending` swaps the held queue out and then sends it message by
message. When paho raises mid-flush (the link drops again during the
reconnect flush) the rest of the held list used to vanish: out of `_pending`,
not counted in `_pending_dropped`, not logged. These tests assert on what is
re-queued, in which order, and what is counted.
"""

from __future__ import annotations

import logging

import pytest

from composeio.transport import BusMessage, MessageType
from composeio.transport_mqtt import MQTTTransport


class FlakyClient:
    """Publishes recorded in order; raises on the publish numbers in `fail_on`
    (1-based, counted over calls made)."""

    def __init__(self, fail_on=()):
        self.fail_on = set(fail_on)
        self.calls = 0
        self.published: list[str] = []

    def publish(self, topic, payload, qos=0, retain=False, properties=None):
        self.calls += 1
        if self.calls in self.fail_on:
            raise OSError("link dropped mid-flush")
        self.published.append(topic)

    def subscribe(self, topic, qos=1, options=None):
        pass


def _msg(i, hold=True):
    return BusMessage(namespace=f"m{i}", value=i, type=MessageType.EVENT,
                      scope="global", hold=hold)


def _ns(msgs):
    return [m.namespace for m in msgs]


def _held(n, fail_on=()):
    t = MQTTTransport(broker="test.local", client_id="t")
    fake = FlakyClient(fail_on)
    t._client = fake
    t._pending = [_msg(i) for i in range(1, n + 1)]
    return t, fake


def test_failure_on_third_of_five_requeues_the_tail_in_order(caplog):
    t, fake = _held(5, fail_on={3})
    with caplog.at_level(logging.WARNING, logger="composeio.transport_mqtt"):
        t._flush_pending()
    assert fake.published == ["composeio/global/m1", "composeio/global/m2"]
    assert _ns(t._pending) == ["m3", "m4", "m5"]       # none lost, in order
    assert t._pending_dropped == 0
    warns = [r.getMessage() for r in caplog.records
             if r.levelno >= logging.WARNING]
    assert any("3 message(s) re-queued" in w for w in warns), warns


def test_requeued_tail_goes_ahead_of_messages_queued_meanwhile():
    t, fake = _held(5, fail_on={3})
    # a send that lands while the flush is running goes into the fresh list
    orig = fake.publish

    def publish(*a, **k):
        if fake.calls == 1:
            t._pending.append(_msg(99))
        return orig(*a, **k)
    fake.publish = publish
    t._flush_pending()
    assert _ns(t._pending) == ["m3", "m4", "m5", "m99"]


def test_next_flush_sends_the_requeued_tail_with_nothing_lost():
    t, fake = _held(5, fail_on={3})
    t._flush_pending()
    t._flush_pending()
    assert fake.published == [f"composeio/global/m{i}" for i in range(1, 6)]
    assert t._pending == []


def test_do_not_hold_message_in_the_tail_is_dropped_and_counted():
    t, fake = _held(5, fail_on={3})
    t._pending[3] = _msg(4, hold=False)                # in the tail
    t._flush_pending()
    assert _ns(t._pending) == ["m3", "m5"]
    assert t._pending_dropped == 1
    assert t._pending_unheld == 1


def test_requeue_crossing_pending_max_drops_oldest_and_counts():
    t, fake = _held(5, fail_on={3})
    t.PENDING_MAX = 4
    orig = fake.publish

    def publish(*a, **k):
        if fake.calls == 1:                            # 3 newer land meanwhile
            t._pending.extend([_msg(90), _msg(91), _msg(92)])
        return orig(*a, **k)
    fake.publish = publish
    t._flush_pending()
    # tail m3 m4 m5 + m90 m91 m92 = 6, cap 4: the two oldest (m3, m4) go
    assert _ns(t._pending) == ["m5", "m90", "m91", "m92"]
    assert t._pending_dropped == 2
    assert t._pending_unheld == 0


def test_flush_failure_does_not_break_the_reconnect_path():
    """The flush runs in `finally` of `_on_connect_ok`: an exception out of it
    would skip the retained replay and leave the callback raising in paho's
    thread. It must return instead."""
    t, fake = _held(3, fail_on={2})
    t._flush_pending()                                  # must not raise
    assert _ns(t._pending) == ["m2", "m3"]


def test_unreported_drop_counts_survive_a_failed_flush():
    t, fake = _held(3, fail_on={2})
    t._pending_dropped = 5
    t._pending_unheld = 2
    t._flush_pending()
    assert t._pending_dropped == 5 and t._pending_unheld == 2
