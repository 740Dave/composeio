"""The bus clock decides WHEN on the steady clock and hands over the WALL time.

A computer's wall clock is set: by a time server, by a person, by a battery that
ran flat.  A periodic driver that asks the wall clock "has a second passed?"
answers "no" for as long as the clock was set back, and "yes, for everyone" the
moment it is set forward.  These tests hold the driver to the steady clock for
its timing, while what a subscriber is handed stays the wall time it always was.

HOW THEY RUN WITHOUT WAITING.  `bus_clock` reads both clocks through its own
reference to the `time` module, so a test replaces that one reference with a
pair of clocks it moves by hand (`FakeTime`).  The driver thread's own loop is
run in the test's thread with stand-in events whose `wait()` moves those clocks
instead of sleeping (`run_driver`), so the code under test is the real loop.
"""
from __future__ import annotations

import itertools
import logging
import threading
import time as real_time

import pytest
from composebus import bus_clock
from composebus.bus import ComposeIOBus
from composebus.bus_clock import MIN_PERIOD_S, BusClock

DAY = 86_400.0


class FakeTime:
    """Stands in for the `time` module as `bus_clock` sees it."""

    def __init__(self):
        self.steady = 5_000.0
        self.wall = 1_800_000_000.0
        self._jumps: list[tuple[float, float]] = []

    def monotonic(self) -> float:
        return self.steady

    def time(self) -> float:
        return self.wall

    def set_wall_at(self, steady: float, delta: float) -> None:
        """Set the wall clock by *delta* seconds once the steady clock reads *steady*."""
        self._jumps.append((steady, delta))

    def advance(self, seconds: float) -> None:
        """Let *seconds* pass on both clocks, applying any wall-clock setting on the way."""
        self.steady += seconds
        self.wall += seconds
        for jump in [j for j in self._jumps if j[0] <= self.steady]:
            self._jumps.remove(jump)
            self.wall += jump[1]


class FakeEvent:
    """A `threading.Event` whose `wait()` moves the fake clocks instead of sleeping."""

    def __init__(self, fake: FakeTime, until: float, stop: FakeEvent | None = None):
        self._fake = fake
        self._until = until
        self._stop = stop if stop is not None else self
        self._flag = False
        self.waits: list[float] = []

    def is_set(self) -> bool:
        return self._flag

    def set(self) -> None:
        self._flag = True

    def clear(self) -> None:
        self._flag = False

    def wait(self, timeout=None) -> bool:
        assert timeout is not None, "the driver must never sleep without a limit"
        assert timeout <= threading.TIMEOUT_MAX
        assert timeout > 0, "the driver asked for a sleep of zero: a busy loop"
        if self._flag:
            return True
        self.waits.append(timeout)
        if self._fake.steady + timeout > self._until:
            # The run is over: stop exactly at its end, with nothing half done.
            self._fake.advance(self._until - self._fake.steady)
            self._stop.set()
        else:
            self._fake.advance(timeout)
        return False


def run_driver(clock: BusClock, fake: FakeTime, seconds: float) -> list[float]:
    """Run the clock's own thread loop here for *seconds* of fake time.

    Returns every sleep the loop asked for."""
    stop = FakeEvent(fake, fake.steady + seconds)
    wake = FakeEvent(fake, fake.steady + seconds, stop=stop)
    clock._stop = stop
    clock._wake = wake
    clock._run()
    return stop.waits + wake.waits


@pytest.fixture
def fake(monkeypatch):
    f = FakeTime()
    monkeypatch.setattr(bus_clock, "time", f)
    return f


def recorder(fake: FakeTime, into: list):
    """A subscriber that records (steady time, value handed over) of each call."""
    def record(now):
        into.append((fake.steady, now))
    return record


def gaps(calls: list) -> list[float]:
    steady = [c[0] for c in calls]
    return [round(b - a, 6) for a, b in itertools.pairwise(steady)]


# --------------------------------------------------------------------------- #
# 1. THE WALL CLOCK IS SET, AND EVERY SUBSCRIBER KEEPS ITS PERIOD
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("delta", [-300.0, -DAY, DAY], ids=["back-300s", "back-a-day", "forward-a-day"])
def test_setting_the_wall_clock_changes_no_period(fake, delta):
    clock = BusClock(autostart=False)
    one, thirty = [], []
    clock.attach(recorder(fake, one), interval=1.0)
    clock.attach(recorder(fake, thirty), interval=30.0)
    fake.set_wall_at(fake.steady + 100.5, delta)

    run_driver(clock, fake, 600.0)

    assert len(one) == 600, f"a 1 s subscriber was called {len(one)} times in 600 s"
    assert set(gaps(one)) == {1.0}, f"gaps of the 1 s subscriber: {sorted(set(gaps(one)))}"
    # A subscriber's first call comes with the first tick after it is attached
    # (here the 1 s tick), and from then on it keeps its own period.
    assert set(gaps(thirty)) == {30.0}, f"gaps of the 30 s subscriber: {sorted(set(gaps(thirty)))}"
    assert len(thirty) == 20


def test_the_first_call_comes_with_the_first_tick_after_the_attach(fake):
    """As it always did: a subscriber that was never called is due at any tick.
    Beside a 1 s subscriber, a 30 s one is first called after 1 s, not after 30."""
    clock = BusClock(autostart=False)
    one, thirty = [], []
    clock.attach(recorder(fake, one), interval=1.0)
    clock.attach(recorder(fake, thirty), interval=30.0)

    run_driver(clock, fake, 40.0)

    assert [c[0] - 5_000.0 for c in thirty] == [1.0, 31.0]

    late = []
    clock.attach(recorder(fake, late), interval=30.0)
    assert clock.tick_once() == 1                 # by hand, at once after the attach
    assert len(late) == 1


def test_a_20_s_and_a_30_s_subscriber_each_keep_their_own_period(fake):
    clock = BusClock(autostart=False)
    twenty, thirty = [], []
    clock.attach(recorder(fake, twenty), interval=20.0)
    clock.attach(recorder(fake, thirty), interval=30.0)

    run_driver(clock, fake, 600.0)

    assert set(gaps(twenty)) == {20.0}
    assert set(gaps(thirty)) == {30.0}, (
        f"a 30 s subscriber beside a 20 s one fired with gaps {sorted(set(gaps(thirty)))}")
    assert len(twenty) == 30
    assert len(thirty) == 20


def test_the_driver_sleeps_until_the_next_due_time_and_not_in_small_steps(fake):
    """No busy loop: with a 20 s and a 30 s subscriber the thread wakes only
    when one of them is due, and never sleeps less than the floor."""
    clock = BusClock(autostart=False)
    clock.attach(lambda now: None, interval=20.0)
    clock.attach(lambda now: None, interval=30.0)

    waits = run_driver(clock, fake, 600.0)

    assert min(waits) >= MIN_PERIOD_S
    assert len(waits) <= 50, f"{len(waits)} wake-ups for 50 due times"


def test_the_floor_on_the_period_stays(fake):
    """A subscriber that declares 1 ms is served at the floor, not in a spin."""
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(recorder(fake, calls), interval=0.001)

    waits = run_driver(clock, fake, 1.0)

    assert min(waits) >= MIN_PERIOD_S
    assert 90 <= len(calls) <= 101


def test_an_empty_clock_parks_and_calls_nothing(fake):
    clock = BusClock(autostart=False)

    waits = run_driver(clock, fake, 10.0)

    assert waits and min(waits) >= MIN_PERIOD_S
    assert clock.tick_once() == 0


# --------------------------------------------------------------------------- #
# 2. WHAT A SUBSCRIBER IS HANDED IS THE WALL TIME
# --------------------------------------------------------------------------- #

def test_the_value_handed_over_is_the_wall_time(fake):
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(recorder(fake, calls), interval=1.0)
    fake.advance(1.0)

    assert clock.tick_once() == 1

    assert calls == [(5_001.0, 1_800_000_001.0)]


def test_after_the_wall_clock_is_set_back_the_handed_values_go_down_and_the_beat_goes_on(fake):
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(recorder(fake, calls), interval=1.0)
    fake.set_wall_at(fake.steady + 5.5, -300.0)

    run_driver(clock, fake, 10.0)

    handed = [c[1] - 1_800_000_000.0 for c in calls]
    assert handed == [1.0, 2.0, 3.0, 4.0, 5.0, -294.0, -293.0, -292.0, -291.0, -290.0]


def test_bus_time_repeats_or_goes_down_but_never_pauses_when_the_wall_clock_is_set_back(fake):
    """`_bus/time` carries the whole UNIX seconds of the wall clock at each beat."""
    bus = ComposeIOBus(bus_id="set-back")
    clock = BusClock(autostart=False)
    clock.attach(bus._time_engine._tick, interval=1.0)
    fake.set_wall_at(fake.steady + 3.5, -2.0)

    run_driver(clock, fake, 6.0)

    values = [m.value - 1_800_000_000 for m in bus.message_log if m.namespace == "_bus/time"]
    assert values == [1, 2, 3, 2, 3, 4]
    assert all(isinstance(m.value, int) for m in bus.message_log if m.namespace == "_bus/time")


# --------------------------------------------------------------------------- #
# 3. SLEEP AND WAKE: NOTHING IS CAUGHT UP
# --------------------------------------------------------------------------- #

def test_after_a_sleep_in_which_the_steady_clock_stood_still_nothing_fires_early(fake):
    """The computer slept 8 hours.  The steady clock did not count them; the wall
    clock did.  Each subscriber goes on from where it was."""
    clock = BusClock(autostart=False)
    one, thirty = [], []
    clock.attach(recorder(fake, one), interval=1.0)
    clock.attach(recorder(fake, thirty), interval=30.0)
    run_driver(clock, fake, 100.0)
    before = (len(one), len(thirty))

    fake.wall += 8 * 3600.0                       # asleep: only the wall clock moved
    assert clock.tick_once() == 0
    run_driver(clock, fake, 100.0)

    assert set(gaps(one)) == {1.0}
    assert set(gaps(thirty)) == {30.0}
    assert (len(one) - before[0], len(thirty) - before[1]) == (100, 3)


def test_after_a_sleep_that_the_steady_clock_did_count_each_subscriber_fires_once(fake):
    """Some steady clocks count the time asleep.  A whole day is then overdue:
    each subscriber is called ONCE, not once for every period that was missed."""
    clock = BusClock(autostart=False)
    one, thirty = [], []
    clock.attach(recorder(fake, one), interval=1.0)
    clock.attach(recorder(fake, thirty), interval=30.0)
    run_driver(clock, fake, 100.0)
    before = (len(one), len(thirty))

    fake.advance(DAY)                             # asleep: both clocks moved
    assert clock.tick_once() == 2
    assert clock.tick_once() == 0
    run_driver(clock, fake, 60.0)

    assert (len(one) - before[0], len(thirty) - before[1]) == (1 + 60, 1 + 2)


# --------------------------------------------------------------------------- #
# 4. A SLOW CALLBACK IS NAMED, ONCE A MINUTE AT MOST
# --------------------------------------------------------------------------- #

def slow_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == "composeio.bus_clock" and r.levelno == logging.WARNING]


def test_a_callback_slower_than_the_finest_interval_is_warned_about_by_name_and_duration(fake, caplog):
    clock = BusClock(autostart=False)

    def dawdler(now):
        fake.advance(0.6)

    clock.attach(dawdler, interval=5.0)
    clock.attach(lambda now: None, interval=0.5)

    with caplog.at_level(logging.WARNING, logger="composeio.bus_clock"):
        fake.advance(5.0)
        clock.tick_once()

    (message,) = slow_warnings(caplog)
    assert "dawdler" in message
    assert "0.600" in message


def test_a_callback_within_the_finest_interval_is_not_warned_about(fake, caplog):
    clock = BusClock(autostart=False)

    def brisk(now):
        fake.advance(0.5)

    clock.attach(brisk, interval=5.0)
    clock.attach(lambda now: None, interval=0.5)

    with caplog.at_level(logging.WARNING, logger="composeio.bus_clock"):
        run_driver(clock, fake, 60.0)

    assert slow_warnings(caplog) == []


def test_the_slow_warning_comes_at_most_once_a_minute_for_each_subscriber(fake, caplog):
    clock = BusClock(autostart=False)

    def first_dawdler(now):
        fake.advance(2.0)

    def second_dawdler(now):
        fake.advance(3.0)

    clock.attach(first_dawdler, interval=10.0)
    clock.attach(second_dawdler, interval=10.0)
    clock.attach(lambda now: None, interval=1.0)

    with caplog.at_level(logging.WARNING, logger="composeio.bus_clock"):
        run_driver(clock, fake, 150.0)        # each is called ten times or more

    messages = slow_warnings(caplog)
    assert len([m for m in messages if "first_dawdler" in m]) == 3, messages
    assert len([m for m in messages if "second_dawdler" in m]) == 3, messages


def test_a_slow_callback_that_raises_is_warned_about_too(fake, caplog):
    clock = BusClock(autostart=False)

    def stumbler(now):
        fake.advance(2.0)
        raise RuntimeError("fell over")

    clock.attach(stumbler, interval=1.0)

    with caplog.at_level(logging.WARNING, logger="composeio.bus_clock"):
        fake.advance(1.0)
        assert clock.tick_once() == 0

    (message,) = slow_warnings(caplog)
    assert "stumbler" in message and "2.000" in message


def test_a_slow_method_is_named_with_its_class(fake, caplog):
    clock = BusClock(autostart=False)

    class Publisher:
        def tick(self, now):
            fake.advance(1.5)

    p = Publisher()
    clock.attach(p.tick, interval=1.0)

    with caplog.at_level(logging.WARNING, logger="composeio.bus_clock"):
        fake.advance(1.0)
        clock.tick_once()

    (message,) = slow_warnings(caplog)
    assert "Publisher.tick" in message


# --------------------------------------------------------------------------- #
# 5. CALLBACKS THAT MISBEHAVE OR CHANGE THE CLOCK
# --------------------------------------------------------------------------- #

def test_a_callback_that_raises_keeps_its_period_and_stops_nobody(fake):
    clock = BusClock(autostart=False)
    bad, good = [], []

    def raiser(now):
        bad.append((fake.steady, now))
        raise RuntimeError("no")

    clock.attach(raiser, interval=2.0)
    clock.attach(recorder(fake, good), interval=3.0)

    waits = run_driver(clock, fake, 60.0)

    assert set(gaps(bad)) == {2.0}, "a raising subscriber is retried at its interval, not at once"
    assert set(gaps(good)) == {3.0}
    assert len(bad) == 30
    assert len(waits) <= 41


def test_tick_once_counts_only_the_callbacks_that_returned(fake):
    clock = BusClock(autostart=False)

    def raiser(now):
        raise RuntimeError("no")

    clock.attach(raiser, interval=1.0)
    clock.attach(lambda now: None, interval=1.0)
    fake.advance(1.0)

    assert clock.tick_once() == 1


def test_a_callback_that_detaches_itself_is_not_called_again(fake):
    clock = BusClock(autostart=False)
    once, other = [], []

    def leaver(now):
        once.append(now)
        assert clock.detach(leaver) is True

    clock.attach(leaver, interval=1.0)
    clock.attach(recorder(fake, other), interval=1.0)

    run_driver(clock, fake, 5.0)

    assert len(once) == 1
    assert len(other) == 5
    assert clock.subscriber_count == 1


def test_a_callback_that_attaches_another_gets_it_served_at_its_own_interval(fake):
    clock = BusClock(autostart=False)
    late = []
    added = []

    def adder(now):
        if not added:
            added.append(recorder(fake, late))
            clock.attach(added[0], interval=0.25)

    clock.attach(adder, interval=10.0)

    run_driver(clock, fake, 12.0)

    # Attached at 10 s (in the adder's first call): due a quarter second later.
    assert [c[0] - 5_000.0 for c in late[:3]] == [10.25, 10.5, 10.75]
    assert set(gaps(late)) == {0.25}
    assert clock.subscriber_count == 2


# --------------------------------------------------------------------------- #
# 6. A TIME GIVEN BY THE CALLER MEANS WHAT IT MEANT
# --------------------------------------------------------------------------- #

def test_a_time_given_by_the_caller_is_handed_over_and_judged_against_the_last_one_handed(fake):
    """`tick_once(now=...)` is the caller's own time line: no clock is asked
    whether a subscriber is due, so setting the wall clock changes nothing."""
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(lambda now: calls.append(now), interval=1.0)

    assert clock.tick_once(now=1000.0) == 1
    fake.wall -= 300.0
    assert clock.tick_once(now=1000.5) == 0
    assert clock.tick_once(now=1001.0) == 1
    fake.wall += DAY
    assert clock.tick_once(now=1001.9) == 0
    assert clock.tick_once(now=1002.0) == 1
    assert clock.tick_once(now=0.0) == 0          # zero is a time, not "no time given"
    assert calls == [1000.0, 1001.0, 1002.0]


def test_a_time_given_by_the_caller_is_judged_against_what_the_thread_last_handed(fake):
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(lambda now: calls.append(now), interval=5.0)
    fake.advance(5.0)
    assert clock.tick_once() == 1                 # as the thread would: handed the wall time

    assert clock.tick_once(now=fake.wall + 4.0) == 0
    assert clock.tick_once(now=fake.wall + 5.0) == 1
    assert calls == [1_800_000_005.0, 1_800_000_010.0]


def test_a_time_given_ahead_holds_the_thread_back_by_as_much_as_it_did_before(fake):
    """A caller that ticks at "the wall time plus 100 s" has always put the
    subscriber's next call 100 s plus one interval away.  It still does."""
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(recorder(fake, calls), interval=1.0)

    assert clock.tick_once(now=fake.wall + 100.0) == 1
    start = fake.steady
    run_driver(clock, fake, 110.0)

    assert [round(c[0] - start, 6) for c in calls[1:4]] == [101.0, 102.0, 103.0]


def test_a_time_given_far_behind_makes_the_subscriber_due_for_the_thread_at_once(fake):
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(recorder(fake, calls), interval=30.0)

    assert clock.tick_once(now=1000.0) == 1
    assert clock.tick_once() == 1                 # the wall time is far past 1000 + 30


def test_a_time_given_absurdly_far_ahead_does_not_break_the_driver(fake):
    clock = BusClock(autostart=False)
    calls = []
    clock.attach(recorder(fake, calls), interval=1.0)
    clock.tick_once(now=1e300)

    waits = run_driver(clock, fake, 300.0)        # FakeEvent refuses a sleep that a real one would

    assert waits and max(waits) <= 3600.0


# --------------------------------------------------------------------------- #
# 7. THE REAL THREAD (short real waits: these two cannot be faked)
# --------------------------------------------------------------------------- #

def test_attaching_a_finer_subscriber_wakes_a_thread_that_sleeps_for_a_slow_one():
    clock = BusClock()
    seen = threading.Event()
    try:
        clock.attach(lambda now: None, interval=30.0)
        real_time.sleep(0.05)                     # the thread is asleep until the 30 s are over
        clock.attach(lambda now: seen.set(), interval=0.05)
        assert seen.wait(2.0), "the new 50 ms subscriber waited for the 30 s sleep to end"
    finally:
        clock.stop()


def test_a_tick_given_by_hand_wakes_a_thread_that_sleeps_for_a_slow_subscriber():
    """A time given far behind makes the subscriber due for the thread; the
    thread must notice now, not at the end of the sleep it is in."""
    clock = BusClock()
    calls = []
    again = threading.Event()

    def slow_one(now):
        calls.append(now)
        if len(calls) == 2:
            again.set()

    try:
        clock.attach(slow_one, interval=30.0)
        real_time.sleep(0.05)
        assert clock.tick_once(now=1000.0) == 1
        assert again.wait(2.0), "the thread slept on although the subscriber was due"
        assert calls[0] == 1000.0
        assert abs(calls[1] - real_time.time()) < 5.0
    finally:
        clock.stop()


def test_stop_ends_a_thread_that_sleeps_for_a_slow_subscriber():
    clock = BusClock()
    clock.attach(lambda now: None, interval=30.0)
    real_time.sleep(0.05)
    thread = clock._thread
    began = real_time.monotonic()

    clock.stop()

    assert real_time.monotonic() - began < 1.0
    assert not thread.is_alive()
    assert not clock.is_running
