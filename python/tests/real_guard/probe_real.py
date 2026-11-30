"""QA round 3: the multi-writer guard on a REAL mosquitto, real paho, real time.

usage: QA_TREE=<tree> python3 probe_real.py <scenario> [--unguarded]
Scenarios (all with H shortened to HZ s on the watcher's transport class):
  console      watcher (real run, bus=b) and the REAL deliverable_monitor._emit on ONE bus
  standalone   watcher self-creates its bus from mqtt_url; the monitor writes from a
               SEPARATE process on its own bus, so the write can only arrive via the broker
  replay       standalone watcher; broker SIGKILLed and restarted (x lost); the transport's
               reconnect replay echoes back. Does the watcher keep renewing its own value?
  stale        a monitor value y is persisted on the broker BEFORE the watcher's x; the
               broker is SIGKILLed (x lost, y survives in the db) and restarted. The
               re-subscribe hands back the OLD y (retained). Is that taken as a new write?
  samename     two watcher processes (two hosts: separate lock dirs), same SRC, one ns
  scoped       the helper on a scoped ns; another process writes the scoped ns, then the
               bare ns
--unguarded: the negative control -- the helper's guard forced off (like the builder's
stub), everything else identical. The real-path rows must FAIL it.
"""
from __future__ import annotations
import json, os, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
TREE = os.environ["QA_TREE"]
sys.path.insert(0, os.path.join(TREE, "compose_projects", "intelligence", "publisher"))
import qa_lib                                                   # noqa: E402
import composeio as _composeio_under_test                    # noqa: E402
assert os.path.abspath(_composeio_under_test.__file__).startswith(
    os.path.join(os.path.abspath(TREE), "python") + os.sep), (
    "this script imported composeio from outside the tree under test: "
    + _composeio_under_test.__file__)
from composeio import source_bus                                # noqa: E402
from composeio.transport_mqtt import MQTTTransport              # noqa: E402
import composeio, composebus                                    # noqa: E402
import deliverable_watcher                                      # noqa: E402

HZ = 12
MQTTTransport.RETAIN_EXPIRY_DEFAULT_S = HZ                      # H = 12 s, H/3 = 4 s
INTERVAL = 0.25
MOD = "deliverable/modified"
TOPIC = "composeio/global/" + MOD
T0 = time.monotonic()
UNGUARDED = "--unguarded" in sys.argv


def now():
    return round(time.monotonic() - T0, 2)


def out(*a):
    print(f"[{now():6.2f}]", *a, flush=True)


out("TREE", TREE)
out("composeio", composeio.__file__)
out("composebus", composebus.__file__)
out("H", HZ, "H/3", HZ / 3, "interval", INTERVAL, "unguarded", UNGUARDED)

HELPERS = []
_Base = source_bus.RetainedReassert


class Recording(_Base):
    """Records instances so the probe can READ `superseded`; changes nothing else."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        HELPERS.append(self)


class Unguarded(Recording):
    @property
    def superseded(self):
        return False

    @superseded.setter
    def superseded(self, v):
        pass


FIX = False
source_bus.RetainedReassert = Unguarded if UNGUARDED else Recording


def sup():
    return {h._ns: h.superseded for h in HELPERS if h._ns == MOD}


# ------------------------------------------------------------------ watcher harness
PENDING = []                       # alerts to emit at the next cycle


def alert(name):
    return {"path": f"docs/{name}", "name": name, "node_id": name, "change": "modified"}


def patch_watcher():
    deliverable_watcher.diff_snapshots = lambda prev, cur: [PENDING.pop(0)] if PENDING else []
    deliverable_watcher.snapshot = lambda ledger: {}
    deliverable_watcher.Ledger.load = staticmethod(lambda p: None)


def start_watcher(seconds, *, url="", bus=None):
    th = threading.Thread(target=deliverable_watcher.run,
                          args=(os.path.join(os.environ["COMPOSEIO_LOCK_DIR"], "l.md"), url, INTERVAL),
                          kwargs=dict(_loops=int(seconds / INTERVAL), persist=lambda *a: None, bus=bus),
                          daemon=True)
    th.start()
    return th


def writer(port, *args):
    env = dict(os.environ)
    r = subprocess.run([sys.executable, os.path.join(HERE, "writer.py"), str(port), *args],
                       env=env, capture_output=True, text=True, timeout=30)
    out("writer", args, "->", r.stdout.strip(), (r.stderr.strip().splitlines() or [""])[-1][:160])


def ret(port, topic=TOPIC):
    r = qa_lib.read_retained(port, topic)
    if r is None:
        return None
    p = json.loads(r["payload"])
    v = p.get("val") or {}
    return (p.get("src"), v.get("name", v), r["expiry"])


def wire(sn, topic=TOPIC):
    rows = []
    for t, tp, p, retain, exp in sn.entries(topic):
        j = json.loads(p)
        v = j.get("val") or {}
        rows.append((round(t - T0, 2), j.get("src"), v.get("name", v), "R" if retain else "L", exp))
    return rows


def sleep_until(t):
    d = t - (time.monotonic() - T0)
    if d > 0:
        time.sleep(d)


# ------------------------------------------------------------------ scenarios
def two_writer(port, sn, write_monitor, label):
    """x at ~1 s (watcher); y at ~2 s (monitor); watcher's x re-send due at ~5 s.
    Then z at ~7 s (watcher's own next alert): re-sends must resume ~4 s later."""
    sleep_until(1.0); PENDING.append(alert("x.md"))
    sleep_until(2.0); write_monitor("y.md")
    out("superseded after monitor write:", sup())
    sleep_until(6.0)
    r6 = ret(port); out("RETAINED at 6.0 (x's re-send was due ~5.0):", r6)
    sleep_until(7.0); PENDING.append(alert("z.md"))
    sleep_until(16.5)
    r16 = ret(port); out("RETAINED at 16.5:", r16)
    w = wire(sn)
    out("WIRE", w)
    after_y = [r for r in w if r[0] > 2.0 and r[1] == "deliverable-watcher" and r[2] == "x.md"]
    z_sends = [r[0] for r in w if r[2] == "z.md" and r[3] == "L"]
    ok1 = r6 is not None and r6[1] == "y.md" and not after_y
    ok2 = len(z_sends) >= 3 and max(b - a for a, b in zip(z_sends, z_sends[1:])) <= HZ / 3 + 0.6
    out(f"{label} ROW1 no re-send over the newer value:", "PASS" if ok1 else "FAIL")
    out(f"{label} ROW2 re-sends resume after own next alert (z sends {z_sends}):", "PASS" if ok2 else "FAIL")


def main():
    scen = sys.argv[1]
    m = qa_lib.Mosquitto(f"r3-{scen}{'-u' if UNGUARDED else ''}{'-f' if FIX else ''}")
    m.start()
    port = m.port
    url = f"mqtt://127.0.0.1:{port}"
    sn = qa_lib.Sniffer(port)
    patch_watcher()
    try:
        if scen == "console":
            b = source_bus.acquire_bus(url, label="qa-console")
            qa_lib.wait_until(lambda: b._global._connected, 5)
            import deliverable_monitor
            start_watcher(17, bus=b)
            two_writer(port, sn, lambda n: deliverable_monitor._emit(b, MOD, alert(n)), "CONSOLE")
        elif scen == "standalone":
            start_watcher(17, url=url)
            two_writer(port, sn, lambda n: writer(port, "monitor", MOD, n), "STANDALONE")
        elif scen == "replay":
            start_watcher(40, url=url)
            sleep_until(1.0); PENDING.append(alert("x.md"))
            sleep_until(2.5); out("pre-kill retained", ret(port), "superseded", sup())
            m.kill9(); out("broker SIGKILLed")
            time.sleep(0.5); m.start(); out("broker restarted (x lost)")
            qa_lib.wait_until(lambda: sn.connected.is_set(), 10)
            time.sleep(3.0)
            out("after reconnect: superseded", sup(), "retained", ret(port))
            sleep_until(30.0)
            r30 = ret(port); out("RETAINED at 30.0 (x sent at ~1, H=12):", r30)
            w = wire(sn); out("WIRE", w)
            x_after = [r[0] for r in w if r[2] == "x.md" and r[0] > 4.0]
            ok = r30 is not None and r30[1] == "x.md" and len(x_after) >= 4
            out("REPLAY ROW: own replay echo is not another writer; x still renewed:",
                "PASS" if ok else "FAIL", "x sends after reconnect", x_after)
        elif scen == "stale":
            writer(port, "monitor", MOD, "y.md")
            out("retained before restart", ret(port))
            m.stop(); out("broker stopped cleanly (y persisted)"); m.start(); out("broker restarted")
            start_watcher(40, url=url)
            time.sleep(1.0); out("superseded at start (y delivered at subscribe)", sup())
            PENDING.append(alert("x.md"))
            time.sleep(1.0); out("after x: superseded", sup(), "retained", ret(port))
            tx = now()
            m.kill9(); out("broker SIGKILLed (x lost; db holds the OLDER y)")
            time.sleep(0.5); m.start(); out("broker restarted")
            qa_lib.wait_until(lambda: sn.connected.is_set(), 10)
            time.sleep(3.0)
            out("after reconnect: superseded", sup(), "retained", ret(port))
            sleep_until(tx + HZ + 4)
            rl = ret(port); out(f"RETAINED at x+H+4 ({now()}):", rl)
            w = wire(sn); out("WIRE", w)
            x_renew = [r[0] for r in w if r[2] == "x.md" and r[1] == "deliverable-watcher" and r[0] > tx + 1 and r[3] == "L"]
            ok = rl is not None and rl[1] == "x.md"
            out("STALE ROW: an OLD retained value from another writer (written before x) is not "
                "a write since x; x must still be renewed:", "PASS" if ok else "FAIL",
                "watcher x sends after restart", x_renew)
        elif scen == "samename":
            # watcher A (this process) and watcher B (a second process, its own lock dir)
            start_watcher(14, url=url)
            env = dict(os.environ, COMPOSEIO_LOCK_DIR=os.environ["COMPOSEIO_LOCK_DIR"] + "-B")
            os.makedirs(env["COMPOSEIO_LOCK_DIR"], exist_ok=True)
            pb = subprocess.Popen([sys.executable, os.path.join(HERE, "watcher_b.py"), url, "2.0", "z.md", "10"],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            sleep_until(1.0); PENDING.append(alert("x.md"))
            sleep_until(6.5)
            r = ret(port); out("RETAINED at 6.5 (A's x re-send due ~5.0, B wrote z at ~2-3):", r, "A superseded", sup())
            pb.wait(30)
            w = wire(sn); out("WIRE", w)
            # judged from the WIRE, not a timed read (a timed read can land just after B's
            # own re-send and certify the overwrite it missed -- round-3 first cut did)
            z1 = min((r[0] for r in w if r[2] == "z.md"), default=None)
            over = [r[0] for r in w if r[2] == "x.md" and z1 is not None and r[0] > z1]
            ok = z1 is not None and not over
            out("SAMENAME ROW: A must not re-send x over B's newer z:", "PASS" if ok else "FAIL",
                "A's x sends after B's z", over)
        elif scen == "scoped":
            b = source_bus.acquire_bus(url, label="qa-scoped")
            qa_lib.wait_until(lambda: b._global._connected, 5)
            scoped, bare = "self/qa/avatar/expression", "self/avatar/expression"
            h = source_bus.RetainedReassert(b, scoped, tick_s=1.0, source="transcript-qa")
            from composeio.namespace import Scope
            source_bus.declare(b, scoped, scope=Scope.GLOBAL, source="transcript-qa", label="qa")
            h.send(lambda: b.publish_state(scoped, {"expression": "focused"}, source="transcript-qa"))
            time.sleep(1.0); out("after own send + echo: superseded", h.superseded)
            writer(port, "raw", bare, "intelligence-qa", json.dumps({"expression": "bare"}))
            time.sleep(0.5); out("after another writer on the BARE ns: superseded", h.superseded,
                                 "scoped retained", ret(port, "composeio/global/" + scoped))
            s1 = h.superseded
            writer(port, "raw", scoped, "intelligence-qa", json.dumps({"expression": "explicit"}))
            time.sleep(0.5); out("after another writer on the SCOPED ns: superseded", h.superseded)
            ok = (s1 is False) and h.superseded is True
            out("SCOPED ROW: bare write ignored, scoped write seen:", "PASS" if ok else "FAIL")
    finally:
        sn.close()
        m.stop()


main()
