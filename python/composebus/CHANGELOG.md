# composebus changelog

## Unreleased (0.1.3)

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
