# compose-plugins

The shared plug-in contract library for ComposeIO's ComposeServer and for
Gnomon, implementing the Shared Plug-in Contract v0.5 (ComposeIO spec 95,
`[SPEC:CXC-PLUGIN-CONTRACT]`, revision r24 plus its v0.2 delta plus the v0.3, v0.4 and v0.5 deltas,
sections 18, 20 and 21). It is the layer a plug-in is INSTALLED and CONSENTED to, plus the shared
manager that drives it. See `CHANGELOG.md` for what each release changes and what was measured.

Contract 0.5 is an additive MINOR over 0.4 that adds one optional manifest field, `ui` (an
object with `port_arg`, `ui_path` and optional `health_path`; valid only in a manifest that
states 0.5): the plug-in declares once, for every host, how its UI is reached. The library
records and shows it and never starts or checks the UI; the installing host's own section may
repeat a value only if it is the same; changing it in an upgrade asks for no consent.

Contract 0.4 is an additive MINOR over 0.3 that adds one optional manifest field,
`may_not_embed` (a boolean, default false; valid only in a manifest that states 0.4): when
true, a host that embeds plug-in apps opens that plug-in's app only in a separate window. The
library records and shows it and never verifies it; changing it in an upgrade asks for no
consent.

Contract 0.3 is an additive MINOR over 0.2 that FREEZES the manifest schema: optional
`capabilities` (`agent-messaging` is defined) and `warnings` (`{id, title, text}`, each
acknowledged on its own, its sha256 stored in the consent record); an optional
`Host.policy` hook (host-required warnings, refusal by policy) and `Host.data_dir`;
consent only at install and at an upgrade that widens or changes the EULA, a capability
or a warning; a refuse that always stops (an upgrade with no gate and `accepted=False`
raises `OperatorDeclined`); an operator-attributed lifecycle record in `installs.jsonl`
(`operator`, `result`, `consent_id`, new events `configure` and `decline`); an advisory
for grant-bearing `config_schema` fields; and a keep-or-delete choice for the plug-in's
data folder at uninstall. A host that mounts the web manager MUST keep every
state-changing route out of agents' reach (`[CXC-PC-V03-HOST-AGENT-BLOCK]`): the
library cannot tell a person from an agent.

Contract 0.2 is an additive MINOR over 0.1: optional manifest fields `license`
(an SPDX expression, informational) and `eula` (a package-relative UTF-8 text
file, shown verbatim at consent, its sha256 stored in the consent record);
`PluginManager.record_decline(prompt, *, decided_by)`; the append-only install
event log `installs.jsonl` and `PluginManager.install_log_findings()`; and a
confirm step in front of uninstall in the web manager. The one non-additive
change: the web manager's `POST .../uninstall` no longer uninstalls, it shows
the confirm screen.

One runtime dependency: `composebus==0.1.2` (the runtime `ComposePlugin` and
its `MessageType` names). No ComposeIO distribution is required, so a host
that is not ComposeIO can use the library on its own.

## What is in the package

| module | what |
|---|---|
| `compose_plugins.manifest` | the v0.1 manifest validator (authoritative) and the shipped JSON Schemas, one per contract (`schema/manifest-0.1.schema.json` and `schema/manifest-0.2.schema.json`, both byte-identical to the compose-plugins 0.2.0 files, `schema/manifest-0.3.schema.json`, byte-identical to the compose-plugins 0.3.0 file, and `schema/manifest-0.4.schema.json`, byte-identical to the compose-plugins 0.4.0 file, and `schema/manifest-0.5.schema.json`, frozen at the tag; `schema_for(manifest)` picks by the manifest's `contract`), generated from the validator's own patterns |
| `compose_plugins.package` | reading `manifest.json` from a directory or a wheel WITHOUT executing anything, and the `manifest_sha256` rule (exact bytes, no canonicalization) |
| `compose_plugins.version` | the contract version rule: a host accepts the same MAJOR and a MINOR at or below its own, and refuses anything newer, naming both versions |
| `compose_plugins.consent` | consent content rendered from the manifest alone, the granted set, the widening rule, and the append-only consent-record store |
| `compose_plugins.host` | the `Host` protocol each host implements: consent gate, install root, own host-section validator and renderer, auth hook, `extra_panels`, supported isolation levels |
| `compose_plugins.lifecycle` | `PluginManager`: install, configure, enable, disable, upgrade and uninstall, with the state machine of the contract |
| `compose_plugins.config` | config validated against `config_schema` before the plug-in is instantiated; invalid config parks loudly |
| `compose_plugins.derive` | `compose-plugin build` (writes `config_schema` and `bus` into `manifest.json` from the class) and the enable-time class/manifest drift check |
| `compose_plugins.runner` | running a plug-in in-process, or in a child process over an inherited `AF_UNIX` socketpair (never a network listener) |
| `compose_plugins.store` | the install records (the registry), stored config, and the append-only install event log `InstallLog` with its findings |
| `compose_plugins.web` | the plain Plugin Manager: server-rendered HTML, a mountable WSGI app that is correct under any URL prefix, with the host's auth hook and CSRF defence |
| `compose_plugins.conformance` | the conformance script (below) |
| `compose_plugins.fixtures` | the hello-world v1 and v2 conformance plug-ins, and `hello-world-eula` (contract 0.2, declares a EULA); unmodified since 0.2 |

```python
from compose_plugins.package import read_manifest
from compose_plugins.manifest import validate_manifest

mf = read_manifest("path/to/plugin_dir_or.whl")      # executes nothing
m = validate_manifest(mf.data, host="myhost",
                      section_validator=my_section_validator, package=mf.package)
```

## Starting enabled plug-ins after a restart

A plug-in the operator enabled is still `enabled` after the host restarts, but nothing runs
until the host starts it. `PluginManager.resume(domain)` does that for one domain, so the host
decides the order, the pace and what one failure means; resume in-process plug-ins one
after the other, as two at once can disturb each other's imports, as with `enable`. It asks
no consent and writes nothing to the library's own stores. A start that fails for the plug-in's
reasons does not raise: the status reads `failed(<reason>)` and the host may call again; the
library never retries. Do not call `resume` from inside your own `publish_status`: it can start a
second copy that `disable` does not reach. Retry after the call that reported the status has
returned. If the
old host was killed, its runner ends by itself when the link closes: 0.02 s measured for an
idle plug-in, but not before a non-daemon thread of the plug-in, or a `start` still running,
returns. A `ui` plug-in's `resume` meanwhile answers `failed(... Address already in use ...)`
for the same port. Without a `ui` nothing refuses the new copy, so both run until the old one
ends; a host can wait a moment before its first `resume` after a crash. The library never
picks another port.

```python
for domain in pm.installs.domains():
    if pm.state(domain) == "enabled":
        status = pm.resume(domain)
        if status.startswith(("failed(", "parked(")):
            log.warning("%s: %s", domain, status)    # your call: retry later, alert, skip
```

## The conformance script

The contract is authoritative, and the conformance script is the arbiter
between hosts: a host that fails any step or negative control is
non-conformant. It runs the hello-world lifecycle in nine steps (install with
consent, configure, start, health, a publish/subscribe round trip, an upgrade
to v2 with re-consent and config migration, disable, re-enable, and uninstall
with the retained topic tombstoned and the consent record kept). It then runs
negative controls NC1 to NC10 (NC9: a non-widening upgrade with `accepted=False`
stops and writes one `decline` entry; NC10: a grant-bearing config property draws a
named advisory and is not refused), each of which must fail loudly. This happens once
per host and per isolation level the host supports. At the subprocess level it
also checks that the child holds no network socket and that a child crash is
reported as `failed(<reason>)`.

    python -m compose_plugins.conformance --target <module>:<factory> --isolation inprocess|subprocess

The factory is called as `factory(isolation, workdir)` and returns a TARGET
with `.manager`, `.bus`, `.host`, `.isolation`, `.operator` and `.close()`,
plus the two members added in spec 95 r24:

- `foreign_host: str` (REQUIRED): the name of another host. NC4's paired
  positive control puts an unknown key inside `hosts.<foreign_host>` and
  expects this host to ignore it and install the plug-in. The key is never put
  in this host's own section, so the control runs unchanged on every host. The
  runner refuses to run before step 1 if `foreign_host` is absent
  ("foreign_host missing"), equals `target.host.name`, or breaks the host-name
  rule; the refusal names the value, the exit status is 2, and nothing is
  installed.
- `host_section(fixture: str) -> dict` (optional): this host's own valid
  section for a fixture id: `hello-world-v1`, `hello-world-v2`, or a
  negative-control id `NC1` to `NC10`. Before every install it hands to the
  host, the runner writes that value at `hosts.<target.host.name>`, so the
  consented `manifest_sha256` covers it. A target without the hook gets `{}`
  there. The shared fixtures never decide a host's section: each host owns its
  own.

The script prints the observed value for every step, and exits 0 only when
every step and control passes.

## Tests

From a checkout of the ComposeIO repository:

    pip install ./python/composebus ./python/compose_plugins -r python/compose_plugins/tests/requirements.txt
    pytest python/compose_plugins/tests
