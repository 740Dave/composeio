# Changelog

## 0.5.1 (not uploaded)

Clarifies how a plug-in's `ui` is served. The contract stays "0.5": no manifest field,
schema or version table changes, and a manifest that validated under 0.5.0 validates the
same under 0.5.1.

### Added

- **The UI is served by the plug-in's own runner process.** For a plug-in that declares
  `ui` and runs at the subprocess level, the host assigns the port and the runner is
  started with the `port_arg` words added, every `{port}` replaced by that port. The
  runner reads those words back against the `port_arg` template and sets `self.ui_port`
  (an `int`) on the plug-in before its `start` runs. If the words do not match, or the
  number is not from 1 to 65535, the start fails with "ui port not recovered". The
  plug-in binds exactly that port on 127.0.0.1; if the bind fails, the start fails and
  the plug-in shows `failed(...)`. A plug-in that declares no `ui` gets no `ui_port`
  from the library; read it with `getattr(self, "ui_port", None)`.
- **`Host.assign_ui_port(domain)`**, an optional member. Its default finds a free
  loopback port without listening on it. A host that keeps a port table overrides it.
  The value must be exactly an `int` from 1 to 65535: a bool, a string, a float, `None`,
  0, 65536, -1, and an `IntEnum` or any other `int` subclass are all refused, naming
  `assign_ui_port` and the value. The check runs at every launch (enable, restart and
  upgrade) before that operation records anything.
- **The operator's decline comes first.** An upgrade the operator declines asks the host
  for no port, whatever the host would have returned, and writes its one decline entry
  (plus its one refused consent line when the upgrade needed consent). An accepted
  upgrade asks for one port, after that decision and before the consent gate.
- **The runner reads its own options by name.** An unknown option before the runner's own
  options, or any other word before the port words, fails the start naming that word; it
  is never taken as part of the port words. A `port_arg` such as `--fd {port}` or
  `-h {port}` therefore works.
- **The port words leave the plug-in's `sys.argv`.** The runner removes them before any
  plug-in code runs; the runner's own words stay.
- **`PluginManager.ui_port(domain)`** returns the port assigned to the plug-in's current
  runner, or `None` (not running, no `ui`, in-process). A host that keeps the default port
  assignment reads the port it must probe from it. It only reads; a domain that is not
  installed is refused, naming it.
- **`PluginManager.ui_state(domain)`** returns `"none"` (no `ui` declared),
  `"not-running"`, `"running"` or `"unavailable-inprocess"`. It reads the level stored
  with the install (the level the plug-in actually ran at, else the level consented to),
  never calls the host, and only reads. A domain that is not installed is refused.
- **The UI lives exactly as long as the runner.** Stop, disable, uninstall, upgrade and a
  crash each end the runner, so no listener is left on the port. A restart gets a fresh
  port.
- **At the in-process level there is no UI.** `ui_port` is `None`, nothing is started or
  bound by the library, and the plug-in otherwise runs as usual.

### Unchanged

- The library still does not open the UI's port, connect to it or check that it answers.
  Probing a declared `health_path` and showing an unhealthy or unavailable UI are the
  host's job.
- The link between the host and a plug-in's runner is still an inherited local socket pair.
  The conformance script's "no network sockets" check applies to plug-ins without `ui`
  (every conformance fixture); a runner that serves a `ui` holds exactly one more socket,
  its listener on 127.0.0.1.

## 0.5.0

Implements the Shared Plug-in Contract v0.5 (ComposeIO spec 95, section 21,
`[CXC-PC-V05-BASIS]`; base: compose-plugins 0.4.0, composeio main 028cb64). Contract 0.5 is
an additive MINOR over 0.4 that adds ONE optional manifest field, `ui`, and changes nothing
else. `HOST_CONTRACT` is `"0.5"`: the library reads manifests that state 0.1, 0.2, 0.3, 0.4
or 0.5 and refuses a newer MINOR (`"0.6"`) naming both versions. A 0.4 library refuses a 0.5
manifest, so a plug-in that declares a UI is never installed where the declaration would be
ignored.

### Added

- **`ui`**, an optional top-level object in which a plug-in says once, for every host, how
  its UI is reached. It holds `port_arg` (required: the command-line words a host adds when
  it starts the plug-in's UI, as a string split on spaces and tabs with no quote handling,
  or as a non-empty list of non-empty strings; at least one word must contain the literal
  `{port}`, which the host replaces with the port it assigns), `ui_path` (required: a path
  that starts with `/`) and `health_path` (optional: a path that starts with `/`). Any other
  key inside `ui` is refused. A host builds the address as `http://127.0.0.1:{port}{ui_path}`.
  The field is valid only in a manifest that states `contract: "0.5"`; a "0.1" to "0.4"
  manifest that carries it is refused naming `ui` and "defined from contract 0.5". Every
  refusal names the field, for example `ui.port_arg`. The library records and exposes the
  value (`Manifest.ui`, a copy as the author wrote it, or `None` when absent; the web manager
  shows it on the installed plug-in's page) and never starts the UI or checks that it
  answers. It is not a grant: it adds nothing to the granted set or the consent content,
  and `manifest_sha256` stays the digest of the shipped bytes.
- **Agreement with the host's own section.** If the installing host's own section
  (`hosts.<name>`, the one passed to that host's validator) repeats `port_arg`, `ui_path` or
  `health_path` from `ui` with a different value, the manifest is refused, naming the field
  (`hosts.<name>.<key>`) and the host. The same value is accepted, and a `port_arg` written
  as a string and as a list agrees when the words are the same. Only the installing host's
  own section is compared; another host's section is not read.
- **`manifest-0.5.schema.json`**, reporting `x-compose-plugins-contract: "0.5"`: the 0.4
  schema plus the optional `ui` object. The 0.1 to 0.4 schema files are byte-identical to the
  ones compose-plugins 0.4.0 shipped.
- `FIELDS_FROM_0_5`, `UI_KEYS` and `ui_port_arg_tokens` (in `compose_plugins.manifest`).

### Changed

- The 0.3 and 0.4 features (`capabilities`, `warnings`, the grant-free config advisory, the
  host policy hook, and `may_not_embed`) apply to a manifest that states that contract or a
  later one, as the 0.3 freeze rule says. `may_not_embed` may now sit beside `ui`: when it is
  `true` a host opens the declared UI in a separate window.
- An upgrade whose only change in the manifest (besides `version` and `contract`) is `ui`
  calls no consent gate and writes no consent record: the port is on the loopback address and
  the host assigns it. An upgrade that also widens a grant is gated by that other change.
- **`Host.ui_exposure`** (new, optional): `"loopback"` (default) or `"beyond-loopback"`.
  A host that exposes plug-in UIs beyond loopback must set `Host.ui_exposure` to
  `"beyond-loopback"`: that means any non-loopback bind, a LAN or tailnet address, or a proxy
  or tunnel that makes a UI reachable off the machine. The library cannot see the network, so
  the declaration and its truth are the host's. On a beyond-loopback host, adding, changing
  or removing `ui` in an upgrade asks for consent once, together with any other trigger (a
  `port_arg` written as a string and as an equal list is not a change), and the consent
  content shows the declared `ui` (or "none declared") at install and at every upgrade; the
  granted set is unchanged. On a loopback host nothing changes. Only the exact lowercase
  strings are accepted: any other value is refused when the library is constructed with the
  host, naming `ui_exposure`, and nothing is written.
- On a beyond-loopback host, an accepted consent line for a plug-in that declares a `ui`
  gains the optional key `ui_exposure: "beyond-loopback"` (omitted on a loopback host, for a
  plug-in with no `ui`, and on every refusal line). `ui_exposure_findings(host)` (also
  `PluginManager.ui_exposure_findings()`) returns, ordered by domain, each installed plug-in
  whose stored manifest declares a `ui` and whose latest accepted consent line lacks that
  key (empty on a loopback host), and the web manager index shows the findings like the
  install-log findings. A host must keep such a plug-in's UI loopback-only until it is
  consented to. There is no consent-only re-confirm: on a beyond-loopback host an upgrade
  whose new manifest declares `ui` asks for consent once when the plug-in is in the findings,
  even if `ui` did not change, and that consent clears it; a refused upgrade leaves it listed.
  The installed record has no separate `ui` key: an upgrade compares against the stored
  manifest, which 0.4.0 also keeps current.
- `Host.ui_exposure` may be declared as a class attribute or passed to `Host(...)`; the value
  in effect is checked when the library is constructed with the host.
- Conformance script: the negative control for a newer MINOR now sends "0.6" (the host's
  MINOR plus one), so a 0.5 host is not sent a manifest it accepts.

### Rolling back to 0.4.0

Measured, not assumed. State roots were written with compose-plugins 0.5.0 (a host named
`testhost`; the hello-world fixture stating contract 0.5 with `ui` `{"port_arg": "--port
{port}", "ui_path": "/ui", "health_path": "/health"}`), once on a loopback host and once on a
beyond-loopback host. Then the released compose-plugins 0.4.0 from PyPI, in a throwaway virtual
environment, was run against each state root with the same host class: read the state and the
record, enable, disable, uninstall, read the consent store.

On a LOOPBACK host's state root, 0.4.0 does everything without complaint:

```
read state: OK -> 'installed'
read record: OK -> {'version': '1.0.0', 'state': 'installed', 'manifest_sha256': '253fe07d...', 'manifest.ui': {'health_path': '/health', 'port_arg': '--port {port}', 'ui_path': '/ui'}}
enable: OK -> 'running'
read state after enable: OK -> 'enabled'
disable: OK -> 'stopped'
read state after disable: OK -> 'disabled'
uninstall: OK -> {'domain': 'hello_world', 'event_seq': 4, 'last_version': '1.0.0', 'state': 'uninstalled', ...}
read consent store: OK -> ['granted']
read state after uninstall: OK -> 'uninstalled'
```

On a BEYOND-LOOPBACK host's state root, whose consent line carries `ui_exposure`, 0.4.0
reads the state and the record but cannot use the consent store, so it cannot enable or
uninstall (nothing is changed when it refuses):

```
read state: OK -> 'installed'
enable: RAISED compose_plugins.errors.InstallLogRefused: install log REFUSED: an event could not be appended to .../installs.jsonl (ConsentRefused); nothing changed
read state after enable: OK -> 'installed'
disable: RAISED compose_plugins.lifecycle.TransitionRefused: disable REFUSED for 'hello_world': it is 'installed'; disable is allowed only from ['enabled']
uninstall: RAISED compose_plugins.errors.InstallLogRefused: install log REFUSED: an event could not be appended to .../installs.jsonl (ConsentRefused); nothing changed
read consent store: RAISED compose_plugins.errors.ConsentRefused: consent store .../consent.jsonl line 1 is unreadable: consent record REFUSED: keys must be exactly ['domain', 'version', 'manifest_sha256', 'granted', 'decided_by', 'decided_at', 'host', 'decision'], plus optionally ['eula_sha256', 'acknowledged_warnings'] (got [... 'ui_exposure' ...]; unknown key(s) ['ui_exposure'])
```

So a host that declared `beyond-loopback` and then rolls back to 0.4.0 must first take the
`ui_exposure` key out of its consent lines (the consent store is append-only, so this is an
operator action, not something the library does). A loopback host rolls back cleanly. While
rolled back, nothing shows or acts on `ui`, and 0.4.0 still refuses to install or upgrade to
a manifest that states 0.5.

### Compatibility

- Manifests that state 0.1 to 0.4 validate, hash and install exactly as under 0.4.0: the
  same refusals naming the same fields, the same granted set, the same `manifest_sha256`. The
  hello-world fixtures are unchanged, byte for byte.
- The only 0.4.0 test assertions that no longer hold are the ones about the library's own
  contract constant ("0.4"), about "0.5" being refused, the next-minor input of the
  conformance negative control, the page footer's contract version, and the field-set pins
  (which now have the one added field).

## 0.4.0

Implements the Shared Plug-in Contract v0.4 (ComposeIO spec 95, section 20,
`[CXC-PC-V04-BASIS]`; base: compose-plugins 0.3.0, composeio main bd79b21). Contract 0.4 is
an additive MINOR over 0.3 that adds ONE optional manifest field and changes nothing else.
`HOST_CONTRACT` is `"0.4"`: the library reads manifests that state 0.1, 0.2, 0.3 or 0.4 and
refuses a newer MINOR (`"0.5"`) naming both versions. A 0.3 library refuses a 0.4 manifest,
so a plug-in that needs the new field is never installed where it would be ignored.

### Added

- **`may_not_embed`**, an optional top-level boolean (default false). A plug-in sets it to
  `true` to say that its app must not be embedded in a host's own UI; a host that embeds
  plug-in apps then opens that plug-in's app only in a separate window. The field is valid
  only in a manifest that states `contract: "0.4"`; a "0.1", "0.2" or "0.3" manifest that
  carries it is refused naming `may_not_embed` and "defined from contract 0.4", and a value
  that is not a JSON boolean is refused naming the field. The library records and exposes
  the value (`Manifest.may_not_embed`, `False` when absent; the web manager shows it on the
  installed plug-in's page) and never verifies it. It is not a grant: it adds nothing to the
  granted set or the consent content, and `manifest_sha256` stays the digest of the shipped
  bytes.
- **`manifest-0.4.schema.json`**, reporting `x-compose-plugins-contract: "0.4"`: the 0.3
  schema plus the optional boolean `may_not_embed`. The 0.1, 0.2 and 0.3 schema files are
  byte-identical to the ones compose-plugins 0.3.0 shipped.
- `FIELDS_FROM_0_4` (in `compose_plugins.manifest`) names the fields defined from 0.4.

### Changed

- The 0.3 features (`capabilities`, `warnings`, the grant-free config advisory and the host
  policy hook) apply to a manifest that states 0.3 or later, as the 0.3 freeze rule says.
- An upgrade whose only change in the manifest (besides `version` and `contract`) is
  `may_not_embed` calls no consent gate and writes no consent record: the field is
  presentation, not reach.
- Conformance script: the negative control for a newer MINOR now sends "0.5" (the host's
  MINOR plus one), so a 0.4 host is not sent a manifest it accepts.

### Compatibility

- Manifests that state 0.1, 0.2 or 0.3 validate, hash and install exactly as under 0.3.0:
  the same refusals naming the same fields, the same granted set, the same `manifest_sha256`.
  The hello-world fixtures are unchanged, byte for byte.
- The only 0.3.0 assertions that no longer hold are the ones about the library's own contract
  constant ("0.3"), about "0.4" being refused, and the 0.3 field-set pin (which now has the
  one added field).

## 0.3.0

Implements the Shared Plug-in Contract v0.3 (ComposeIO spec 95, section 18,
`[CXC-PC-V03-BASIS]`; base: compose-plugins 0.2.0, composeio main 058d40c9).
Contract 0.3 is an additive MINOR over 0.2 that FREEZES the manifest schema
(`[CXC-PC-V03-MANIFEST-FROZEN]`). `HOST_CONTRACT` is `"0.3"`: the library reads
manifests that state 0.1, 0.2 or 0.3 and refuses a newer MINOR (`"0.4"`) naming both.

### Added

- **Declared `capabilities` and `warnings`** (optional manifest fields, valid only in a
  manifest that states `contract: "0.3"`; a "0.1" or "0.2" manifest that carries either is
  refused naming the key and "defined from contract 0.3"). `agent-messaging` is the one
  defined token; a well-formed undefined token is accepted and shown. A declaration is
  never enforced or verified.
- **`manifest-0.3.schema.json`**, reporting `x-compose-plugins-contract: "0.3"`. The 0.1 and
  0.2 schema files are byte-identical to the ones compose-plugins 0.2.0 shipped.
- **A grant-free config advisory**: for a manifest that states "0.3" the validator adds
  `Manifest.advisories` (a tuple of `Advisory(code, field, message)`), one
  `config-grant-bearing` advisory per property of `config_schema` whose name tokens or
  `format` look grant-bearing. It never refuses; the consent content shows one line per
  advisory; `compose-plugin build` prints them. A structural author aid, not enforcement.
- **`Host.policy(view) -> HostPolicy`** (optional, base class returns no warnings and no
  refusal): host-required warnings keyed on declared capabilities, and refusal by policy
  (`PolicyRefused`). It is called at prepare and again inside `install` and `upgrade`, and
  fails closed (a raising hook refuses naming the exception class only).
- **Warning acknowledgement**: each warning (the plug-in's, then the host's) has its own
  acknowledgement; `install` and `upgrade` take `acknowledged_warnings` (acknowledgement key
  `<source>:<id>` to the sha256 of the text shown); a bad mapping raises
  `WarningAckRefused` before the gate. The consent record gains one optional key,
  `acknowledged_warnings` (a list of `{id, sha256}` sorted by id, only on a granted record
  whose prompt carried warnings).
- **Consent triggers**: the gate runs at install, and at an upgrade that widens, changes the
  EULA, or adds or changes a capability token or a warning (`declarations_change`, by text
  sha256; a removal is never a trigger). Enable, disable, configure and uninstall take no
  gate. The install record gains `capabilities` and `warning_digests` (omitted when empty).
- **The lifecycle record**: `installs.jsonl` entries carry `operator`, `result` and
  `consent_id` (the sha256 of the consent record's line), and an `uninstall` entry carries
  `data`. New event names `configure` and `decline`. `operator` is a new keyword-only
  argument (default None) of `configure`, `enable`, `disable` and `uninstall`; the web
  manager passes the authenticated identity on every state-changing route. The `configure`
  entry is written ahead of the config write and never carries a config value.
- **Uninstall keeps or deletes the plug-in's data folder**: `Host.data_dir(domain)` (default
  `<state_root>/data/<domain>`) and `uninstall(..., delete_data=False)`; the web confirm screen
  offers keep (default) or delete. A preflight refuses `delete` (and the whole uninstall)
  for a symlink, a symlink component below the state root, a path outside the state root, a
  non-directory, or a folder that is or contains the install root, the config store, a store
  file or the plug-in's code.
- **`OperatorDeclined`, `PolicyRefused`, `WarningAckRefused`** (subclasses of
  `PluginContractRefusal`).
- Conformance script: NC9 (a non-widening upgrade with `accepted=False` stops, one `decline`
  entry) and NC10 (a grant-bearing config property draws a named advisory and is not
  refused); NC3 still sends the host's MINOR plus one (now "0.4").

### Fixed

- **DEFECT-COMPOSE-PLUGINS-UPGRADE-THAT-WIDENS-3E963B**: in 0.2.0 an upgrade that did not widen
  and kept the EULA proceeded whatever the operator chose (a click on "Refuse" upgraded the
  plug-in). A refuse now always stops: with no gate, `accepted=False` raises
  `OperatorDeclined` before any side effect and writes a `decline` entry. The web manager
  labels that screen "Upgrade" and "Cancel", counts a decision as accepted only when
  `decision` is exactly one value that is `accept` or `upgrade`, and answers a cancel with a
  redirect to the plug-in's detail page.

### Behaviour that differs from 0.2.0 (read before upgrading a host)

- `upgrade(..., accepted=False)` on an upgrade that needs no gate used to proceed; it now
  raises `OperatorDeclined`. A caller that passed `accepted=False` meaning "no consent was
  asked" must pass `accepted=True`.
- `install` or `upgrade` with `accepted=False` no longer calls the host's consent gate
  (rulings r27, R4): the refusal is recorded as a `refused` consent record plus one
  `decline` entry and raises `ConsentDenied`. A gate that waits for a person is asked only
  for an accept. `acknowledged_warnings` is checked before the gate, and only for an accept.
- `Host.policy` is called only for a manifest that states "0.3" (R5).
- The gated consent screen's buttons read "Accept" and "Refuse" (values unchanged).
- `configure` now appends a lifecycle entry; a refused gate now appends a `decline` entry.
  The 0.2 statement that those write no event is superseded (`[CXC-PC-V03-LIFECYCLE-RECORD-COMPAT]`).
  `install_log_findings()` does not treat `configure` or `decline` entries as snapshot
  writes, so they never show as an unreflected event.
- The web manager's page footer reads `contract 0.3`.
- A blank, multi-line or over-long `operator` is refused with `InstallLogRefused` before
  any side effect.

### Changes after independent QA (architect's rulings r27, 2026-11-28)

- **R1 `CXC-PC-V03-RULING-DATA-DELETE-SCOPE`**: `delete_data` also refuses (the whole
  uninstall, nothing changed) a data folder that is, contains or lies inside the install
  root, the config store or a state file, or the data folder of any OTHER domain the host
  knows (its record or its install log). A folder that is or contains `<state_root>/data`
  (the parent of every plug-in's default folder) is refused too. The default
  `<state_root>/data/<domain>` always passes.
- **R3 `CXC-PC-V03-RULING-DATA-DELETE-ORDER`**: the data folder is renamed (in place,
  atomically) to `<state_root>/data/.deleting-<domain>-<seq>` before anything else changes;
  the code, config and snapshot follow as for keep; the staging folder is removed last. A
  failed rename aborts with nothing changed; a failed removal leaves a succeeded uninstall
  and an `install_log_findings()` finding of kind `staged-data-left`.
- **R4 `CXC-PC-V03-RULING-REFUSE-BEFORE-GATE`**: see "Behaviour that differs". Round 3: a
  library `upgrade` with `accepted=False` always raises `OperatorDeclined`
  ("upgrade of '<domain>' <version> DECLINED by the operator; nothing changed"), gate or no
  gate (it is still a `ConsentDenied`, so a 0.2 caller that catches that keeps working); an
  `install` with `accepted=False` still raises `ConsentDenied`. A refuse checks neither
  `consented_eula_sha256` nor acknowledgements. A decline entry after a refused gated call
  carries `consent_id` = the sha256 of the refused consent line; the no-gate decline carries
  null.
- **D2**: an empty `acknowledged_warnings` mapping counts as none.
- **R5 `CXC-PC-V03-RULING-POLICY-SCOPE`**: see above.
- **R6 `CXC-PC-V03-RULING-TOKENIZER`**: grant-name tokens split at `_`, `-`, `.`, spaces,
  each lower-to-upper boundary and each upper-to-upper-then-lower boundary, THEN are
  lower-cased: `IPAddress` gives `ip`, `address`; `URLBase` gives `url`, `base`.
- **R7 `CXC-PC-V03-RULING-BUTTON-LABELS`**: "Accept"/"Refuse" and "Upgrade"/"Cancel".
- **R8 `CXC-PC-V03-RULING-CONFORMANCE-NC9`** (round 3: and the web half, the no-gate upgrade
  answered with Cancel and Refuse through the web manager: a 303 to the detail page, nothing
  changed): NC9 also checks that the stored config is
  byte-identical, the status is `running`, and `consent_basis` and `consent_id` are unchanged
  (the decline entry carries none; earlier entries are unchanged).
- A web accept with a warning unticked answers 409 with the consent screen again and each
  unticked warning named.

### Compatibility, measured

A state root written by this library, read by the RELEASED compose-plugins 0.2.0
(measured in a throwaway environment with compose-plugins 0.2.0 from PyPI; the folder
names in the output below are shortened to `<throwaway venv>` and `<root-...>`, nothing else
is changed). Result, verbatim (`root-installed` is install, configure and enable with a
plug-in warning and a host warning acknowledged; `root-final` is the whole lifecycle):

```
######## root-installed
library used to READ: 0.2.0 <throwaway venv>/lib/python3.13/site-packages/compose_plugins/__init__.py
installs.jsonl: 3 lines; valid events 0; malformed 3
problems (line, reason): [(1, 'bad-keys'), (2, 'bad-keys'), (3, 'bad-keys')]
findings:
   malformed-line line 1 bad-keys | installs.jsonl line 1 is malformed (bad-keys) and is skipped
   malformed-line line 2 bad-keys | installs.jsonl line 2 is malformed (bad-keys) and is skipped
   malformed-line line 3 bad-keys | installs.jsonl line 3 is malformed (bad-keys) and is skipped
   snapshot-ahead line None None | installs.json record for hello_world is at event 3, beyond the last event 0 of installs.jsonl
last_seq: 0
state of hello_world: enabled | record keys: ['capabilities', 'consented_runs_as', 'domain', 'event_seq', 'granted', 'installed_at', 'manifest', 'manifest_sha256', 'path', 'runs_as', 'state', 'version', 'warning_digests']
manager.install_log_findings() count: 4
consent.jsonl read REFUSED: ConsentRefused - consent store <root-installed>/consent.jsonl line 1 is unreadable: consent record REFUSED: keys must be exactly ['domain', 'version', 'manifest_sha256', 'granted', 'decided_by', 'decided_at', 'host', 'decision'], plus op
a 0.2.0 state-changing call REFUSED: InstallLogRefused - install log REFUSED: an event could not be appended to <root-installed>/installs.jsonl (ConsentRefused); nothing changed
a new 0.2 event appended to a copy took seq 1; the file had 3 lines (seq 1..3)
######## root-final
library used to READ: 0.2.0 <throwaway venv>/lib/python3.13/site-packages/compose_plugins/__init__.py
installs.jsonl: 8 lines; valid events 0; malformed 8
problems (line, reason): [(1, 'bad-keys'), (2, 'bad-keys'), (3, 'bad-keys'), (4, 'bad-keys'), (5, 'bad-keys'), (6, 'bad-keys'), (7, 'bad-keys'), (8, 'bad-keys')]
findings:
   malformed-line line 1 bad-keys | installs.jsonl line 1 is malformed (bad-keys) and is skipped
   malformed-line line 2 bad-keys | installs.jsonl line 2 is malformed (bad-keys) and is skipped
   malformed-line line 3 bad-keys | installs.jsonl line 3 is malformed (bad-keys) and is skipped
   malformed-line line 4 bad-keys | installs.jsonl line 4 is malformed (bad-keys) and is skipped
   malformed-line line 5 bad-keys | installs.jsonl line 5 is malformed (bad-keys) and is skipped
   malformed-line line 6 bad-keys | installs.jsonl line 6 is malformed (bad-keys) and is skipped
   malformed-line line 7 bad-keys | installs.jsonl line 7 is malformed (bad-keys) and is skipped
   malformed-line line 8 bad-keys | installs.jsonl line 8 is malformed (bad-keys) and is skipped
   snapshot-ahead line None None | installs.json record for hello_world is at event 8, beyond the last event 0 of installs.jsonl
last_seq: 0
state of hello_world: uninstalled | record keys: ['domain', 'event_seq', 'last_version', 'state', 'uninstalled_at']
manager.install_log_findings() count: 9
consent.jsonl read REFUSED: ConsentRefused - consent store <root-final>/consent.jsonl line 1 is unreadable: consent record REFUSED: keys must be exactly ['domain', 'version', 'manifest_sha256', 'granted', 'decided_by', 'decided_at', 'host', 'decision'], plus option
a new 0.2 event appended to a copy took seq 1; the file had 8 lines (seq 1..8)
```

What it says, against `[CXC-PC-V03-LIFECYCLE-RECORD-COMPAT]` and `[CXC-PC-V03-STORES-COMPAT]`:

- Every 0.3 `installs.jsonl` line is reported by 0.2.0 as `malformed-line` with reason
  `bad-keys` and skipped (0 valid events in both roots), and nothing raises.
- 0.2.0 also reports a `snapshot-ahead` finding for each plug-in (spec 95 r27 lists it),
  because it skips every log line and so sees `installs.json` ahead of the log
  ("record is at event 3, beyond the last event 0").
- 0.2.0 refuses the consent line that carries `acknowledged_warnings` loudly
  (`keys must be exactly ...`), and because enable, disable, uninstall and a non-widening
  upgrade carry the last granted consent into their log entry, a 0.2.0 `disable` on that root
  raised `InstallLogRefused` (cause class `ConsentRefused`): nothing changed. A roll-back
  after warnings were acknowledged needs a person.
- A new 0.2 event appended after a roll-back took `seq` 1, repeating the `seq` of a skipped
  0.3 line.

Hosts move their pin forward; do not point 0.2.0 at a state root 0.3 has written to.

### Tests

New: `tests/test_v03_*.py`, one test or more per v0.3 test node of spec 95 and each negative
control, named with the node id. Tests of 0.2 whose assertion IS the library's own contract
constant, the footer, the key set of a library-written log line, or the old `accepted=False`
behaviour were adapted and are listed in the build report; the 0.2 fixtures are unmodified.
