"""A second REAL deliverable_watcher in its own process (another host: its own lock dir).
usage: watcher_b.py <mqtt_url> <emit_at_s> <name> <run_s>"""
import os, sys, threading, time
TREE = os.environ["QA_TREE"]
sys.path.insert(0, os.path.join(TREE, "compose_projects", "intelligence", "publisher"))
from composeio.transport_mqtt import MQTTTransport           # noqa: E402
import composeio as _composeio_under_test                    # noqa: E402
assert os.path.abspath(_composeio_under_test.__file__).startswith(
    os.path.join(os.path.abspath(TREE), "python") + os.sep), (
    "this script imported composeio from outside the tree under test: "
    + _composeio_under_test.__file__)
import deliverable_watcher                                   # noqa: E402
MQTTTransport.RETAIN_EXPIRY_DEFAULT_S = 12
url, at, name, run_s = sys.argv[1], float(sys.argv[2]), sys.argv[3], float(sys.argv[4])
P = []
deliverable_watcher.diff_snapshots = lambda prev, cur: [P.pop(0)] if P else []
deliverable_watcher.snapshot = lambda ledger: {}
deliverable_watcher.Ledger.load = staticmethod(lambda p: None)
t0 = time.monotonic()
th = threading.Thread(target=deliverable_watcher.run,
                      args=(os.path.join(os.environ["COMPOSEIO_LOCK_DIR"], "l.md"), url, 0.25),
                      kwargs=dict(_loops=int(run_s / 0.25), persist=lambda *a: None), daemon=True)
th.start()
time.sleep(max(0.0, at - (time.monotonic() - t0)))
P.append({"path": f"docs/{name}", "name": name, "node_id": name, "change": "modified"})
th.join()
print("B done", flush=True)
