"""A SEPARATE process that writes one value on its OWN bus through a real broker.

usage: writer.py <port> monitor <ns> <name>        -- the REAL deliverable_monitor._emit
       writer.py <port> raw <ns> <src> <json-val>  -- bus.publish_state(ns, val, source=src)
Prints the envelope identity it sent. Its own process, so acquire_bus cannot hand it the
watcher's memoized bus: the value can only reach the watcher through the broker.
"""
import json, os, sys, time
TREE = os.environ["QA_TREE"]
sys.path.insert(0, os.path.join(TREE, "compose_projects", "intelligence", "publisher"))
from composeio import source_bus                     # noqa: E402
import composeio as _composeio_under_test                    # noqa: E402
assert os.path.abspath(_composeio_under_test.__file__).startswith(
    os.path.join(os.path.abspath(TREE), "python") + os.sep), (
    "this script imported composeio from outside the tree under test: "
    + _composeio_under_test.__file__)

port, mode, ns = int(sys.argv[1]), sys.argv[2], sys.argv[3]
b = source_bus.acquire_bus(f"mqtt://127.0.0.1:{port}", label=f"qa-writer-{os.getpid()}")
t = b._global
end = time.time() + 5
while time.time() < end and not getattr(t, "_connected", False):
    time.sleep(0.02)
from composeio.namespace import Scope                     # noqa: E402
source_bus.declare(b, ns, scope=Scope.GLOBAL, source=(sys.argv[4] if mode == "raw" else "deliverable-monitor"),
                   label="qa writer")
if mode == "monitor":
    import deliverable_monitor
    name = sys.argv[4]
    deliverable_monitor._emit(b, ns, {"path": f"docs/{name}", "name": name,
                                      "node_id": name, "change": ns.split("/")[-1]})
else:
    b.publish_state(ns, json.loads(sys.argv[5]), source=sys.argv[4])
time.sleep(0.5)
print("WROTE", mode, ns, "connected", getattr(t, "_connected", None), flush=True)
