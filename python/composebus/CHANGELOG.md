# composebus changelog

## Unreleased

For 0.1.4. One fix, in the process clock (`composebus.bus_clock`). No name, argument or message changes.

**The clock no longer stops when the computer's time is set.** The clock decided on the wall time which subscriber was
due. When the wall time was set back (by a time server, by hand), nothing was called for as long as it had been set
back: no `_bus/time`, no heartbeat, no countdown. Set back five minutes meant five minutes of silence, and every node
looked dead to its peers. Set forward, everything was called at once. The clock now times every subscriber on the steady
clock (`time.monotonic()`), which cannot be set.

What stays as it was:

- A subscriber is still handed the wall time (`time.time()`), and `_bus/time` still carries whole UNIX seconds of the
  wall clock, on the same topic at the same cadence.
- `tick_once(now=T)` means what it meant: `T` is handed to the subscribers as it is, and a subscriber is due when `T`
  is at least one interval past the value it was last handed. A test that drives the clock by hand needs no change.
- A subscriber's first call still comes with the first tick after it is attached.

What you may notice:

- After the wall time is set back, the values of `_bus/time` repeat or go down for a moment, and after it is set forward
  they jump up. The beat itself does not move. Take the arrival of a message as the tick, not its value.
- Each subscriber keeps its own period. Before, the thread ticked at the finest interval, so a slower one was rounded
  up to a multiple of it: 30 s beside a 20 s subscriber came every 40 s. It now comes every 30 s. The thread sleeps
  until the next subscriber is due, and an `attach()` wakes it, so a new subscriber no longer waits for the end of a
  longer sleep.
- A subscriber alone on the clock gets its first call one interval after `attach()`. (Before, it came within a second
  if the clock's thread happened to be running with nothing attached.)
- Nothing is caught up. After a pause of any length (the computer slept, a callback hung) each subscriber is called
  once and goes on from there. On macOS and Linux the steady clock stands still while the computer sleeps, so the call
  that was pending comes that much later.
- One thread still calls the subscribers in turn, so a slow callback makes the others late. That is now logged: a
  callback that takes longer than the finest interval on the clock gets one warning on the logger `composeio.bus_clock`
  with its name and how long it took, at most once a minute for each subscriber.

## 0.1.3 (2026-11-30)

Minor, additive: two options on existing kernel plug-ins. A bus built without either option behaves exactly as in 0.1.2.

- `ComposeIOBus(default_plugins=...)` chooses which of the five default plug-ins a bus installs (`state_manager`,
  `discovery`, `time`, `liveness`, `log`; the tuple is `composebus.bus.DEFAULT_PLUGINS`). The default, `None`, installs
  all five. A client bus that shares a broker with a bus master can leave out `time`, so it does not add a second
  `_bus/time` publisher, and still beat. An unknown name raises `ValueError`. On a bus without a plug-in, that plug-in's
  delegating methods (`add_binding`, `publish_log`, `publish_heartbeat`) raise a `RuntimeError` naming it.
- Proxy heartbeats. `bus.beat_for(node_id, started_at=None)` makes the liveness plug-in beat on behalf of `node_id` on
  every heartbeat tick, in the same wire shape as the bus's own beat (namespace `_bus/heartbeat`, type heartbeat,
  envelope `src` and `val.node` both `node_id`, `val.interval_s` the declared cadence, `val.uptime_s` since
  `started_at`). `bus.stop_beat_for(node_id)` stops it; receivers then mark the node silent after 3 intervals.
  `bus.publish_heartbeat(node=...)` sends one beat for a given id. `beat_for` refuses the bus's own id.
- Do-not-hold mark. `BusMessage.hold` (default `True`, not serialised) and the namespace declaration
  `register_namespace(..., hold=False)` / `Namespace.hold` mark a periodic message that is worthless once stale. The bus
  stamps the declaration onto each outgoing message, and a transport with a hold queue drops such a message while its
  link is down instead of flushing it late. `_bus/heartbeat` and `_bus/time` now declare `hold=False`: a heartbeat held
  through a link drop was aged from its arrival, so a node removed with `stop_beat_for` during the drop read alive for up
  to 3 more intervals. `hold=False` is refused on a `quiet_by_construction` namespace.

## 0.1.2

0.1.2: replace device identifiers in a source comment with documentation-range placeholders; no code change.

## 0.1.1

Fix lost messages under concurrent publish (unlocked `_emitted_fingerprints` trim); no API change.

When several threads called `publish_state` (or any `publish_*`) on one bus with a global or remote connector, the
self-echo memory was trimmed without a lock. Two threads could delete the same oldest entry (`KeyError`), or one could
iterate while another inserted (`RuntimeError`). The exception left `publish_*` after the local state update and
before the connector send, so that message never reached the transport. The memory is now guarded by a lock.

## 0.1.0

First release: the ComposeBus kernel as a standalone package.
