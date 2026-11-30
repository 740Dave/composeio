"""The CHILD side of the subprocess runner. Run as
``python -m compose_plugins._child --fd N`` by the runner only.

It reads ``configure`` then ``start``, builds a PRIVATE in-process ComposeBus
(never started: no clock, no heartbeat, no connector), starts the plug-in on
it, and bridges: every message the plug-in emits on a declared publish becomes
a bus frame to the host; every bus frame from the host is replayed with source
``_host`` (never echoed back). It polls ``health_reason()`` and reports
``_ctl: health`` / ``_ctl: degraded`` on change. ``stop`` stops the plug-in and
exits 0. An exception in the plug-in exits non-zero with the reason on stderr.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import traceback

from composebus.transport import BusMessage

from .derive import resolve_entry
from .runner import (CTL_TO_CHILD, HOST_SOURCE, RunnerRefused, apply_to_bus, ctl_frame,
                     frame_from_message, recover_ui_port)

HEALTH_POLL_S = 0.2

#: the runner's own command-line options: name -> required
RUNNER_OPTIONS = {"--fd": True}


def main(argv: "list[str] | None" = None) -> int:
    # the runner's OWN options, by name; each is read once, from the front. Whatever follows
    # them is the tokens a host appended for a declared ``ui``: read once, below, to recover
    # the port, and passed to nothing else. A valid port declaration such as "--fd {port}" or
    # "-h {port}" therefore cannot collide (its words come after the runner's own).
    words = list(sys.argv[1:] if argv is None else argv)
    given: "dict[str, str]" = {}
    i = 0
    while i < len(words) and words[i] in RUNNER_OPTIONS and words[i] not in given:
        if i + 1 >= len(words):
            print(f"runner option {words[i]} needs a value", file=sys.stderr)
            return 2
        given[words[i]] = words[i + 1]
        i += 2
    if i == 0 and words and words[0].startswith("-"):
        print(f"unknown runner option {words[0]!r} (the options are {sorted(RUNNER_OPTIONS)})",
              file=sys.stderr)
        return 2
    missing = [o for o, required in RUNNER_OPTIONS.items() if required and o not in given]
    if missing:
        print(f"runner option {missing[0]} is required", file=sys.stderr)
        return 2
    try:
        args = argparse.Namespace(fd=int(given["--fd"]))
    except ValueError:
        print(f"runner option --fd {given['--fd']!r} is not an int", file=sys.stderr)
        return 2
    appended = words[i:]
    sock = socket.socket(fileno=args.fd)
    rfile = sock.makefile("rb")
    wlock = threading.Lock()

    def send(data: bytes) -> None:
        with wlock:
            sock.sendall(data)

    def read_obj() -> dict:
        raw = rfile.readline()
        if not raw:
            raise SystemExit(0)   # host closed the link
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("frame is not a JSON object")
        if "_ctl" in obj and obj["_ctl"] not in CTL_TO_CHILD:
            print(f"protocol: _ctl {obj['_ctl']!r} refused", file=sys.stderr)
            raise SystemExit(4)
        return obj

    cfg = read_obj()
    if cfg.get("_ctl") != "configure":
        print("protocol: first frame must be _ctl=configure", file=sys.stderr)
        return 4
    if read_obj().get("_ctl") != "start":
        print("protocol: second frame must be _ctl=start", file=sys.stderr)
        return 4
    for p in reversed(cfg["sys_path"]):
        sys.path.insert(0, p)
    publishes = {tuple(x) for x in cfg["publishes"]}
    template = cfg.get("ui_port_arg")      # None: the manifest declares no ``ui``
    ui_port = None
    extra = appended[:len(appended) - len(template)] if template else appended
    if extra:       # a word before the port tokens that is not a runner option
        what = "duplicate" if extra[0] in RUNNER_OPTIONS else "unknown"
        # the ui-port heading only when the plug-in declares a ui (otherwise there are no
        # port tokens to speak of)
        why = ("ui port not recovered: " if template else "") + \
            f"{what} runner option {extra[0]!r}" + (" before the port tokens" if template else "")
        print(f"{why} (the options are {sorted(RUNNER_OPTIONS)})", file=sys.stderr)
        return 2
    if template is not None:
        try:
            ui_port = recover_ui_port(template, appended)
            if argv is None:       # the plug-in must not see the port tokens in sys.argv
                del sys.argv[len(sys.argv) - len(template):]
        except RunnerRefused as exc:
            print(str(exc), file=sys.stderr)
            return 3

    from composebus.bus import ComposeIOBus
    bus = ComposeIOBus(bus_id=f"child-{cfg['domain']}")

    def forward(msg: BusMessage) -> None:
        if msg.source == HOST_SOURCE:
            return
        if (msg.namespace, msg.type.name) in publishes:
            send(frame_from_message(msg))

    bus.on_message(forward)
    try:
        cls = resolve_entry(cfg["entry"])
        plugin = cls(config=cfg["config"])
        if template is not None:
            plugin.ui_port = ui_port        # an int, set BEFORE start
        plugin.start(bus)
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        where = f" (ui_port {ui_port})" if ui_port is not None else ""
        print(f"start raised {type(exc).__name__}: {exc}{where}", file=sys.stderr)
        return 3

    stop = threading.Event()
    last: "list[object]" = [object()]

    def report() -> None:
        probe = getattr(plugin, "health_reason", None)
        reason = probe() if callable(probe) else None
        if reason != last[0]:
            last[0] = reason
            send(ctl_frame("health", state="running") if reason is None
                 else ctl_frame("degraded", reason=reason))

    report()

    def poll() -> None:
        while not stop.wait(HEALTH_POLL_S):
            try:
                report()
            except Exception:
                traceback.print_exc(file=sys.stderr)
                stop.set()

    threading.Thread(target=poll, daemon=True).start()
    while True:
        obj = read_obj()
        if obj.get("_ctl") == "stop":
            stop.set()
            plugin.stop()
            return 0
        if "_ctl" in obj:
            continue   # configure/start again: ignored
        apply_to_bus(bus, BusMessage.from_json(obj), HOST_SOURCE)


if __name__ == "__main__":
    sys.exit(main())
