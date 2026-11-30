"""The install-log finding ``snapshot-changed-without-event``
([CXC-PC-V02-INSTALL-LOG-DIVERGENCE], [CXC-PC-V02-INSTALL-LOG-FINDINGS-METHOD]).

compose-plugins 0.1.0 has no install log. Pointed at a state root a newer library
wrote, its enable, disable and upgrade rewrite ``installs.json``, keep the record's
unknown keys (``event_seq`` among them) and append nothing to ``installs.jsonl``. The
record then still names the last logged event while saying something that event did
not do. The same happens after a hand edit. ``install_log_findings()`` reports it.
"""
from __future__ import annotations

import html
import json

from v02_helpers import snapshot, web_app, wsgi
from wave2_helpers import fixture_copy, install, make

D = "hello_world"
KIND = "snapshot-changed-without-event"


def _rewrite_record(host, **changes):
    """Rewrite installs.json the way a library without an install log does: the
    record keeps every key it does not know (``event_seq`` included), and no event
    is appended."""
    ip = host.state_root / "installs.json"
    d = json.loads(ip.read_text())
    d[D].update(changes)
    ip.write_text(json.dumps(d))


def _log_bytes(host) -> bytes:
    return (host.state_root / "installs.jsonl").read_bytes()


def test_snapshot_changed_without_event_old_library_disable(tmp_path):
    """An enabled plug-in disabled by a library that writes no event: one finding,
    naming the domain, the event the record points at and the field that moved."""
    host, pm, app = web_app(tmp_path)
    install(pm, fixture_copy(tmp_path, "v1"))
    pm.enable(D)
    assert pm.install_log_findings() == ()
    log_before = _log_bytes(host)
    at = pm.record(D)["event_seq"]
    _rewrite_record(host, state="disabled")
    assert _log_bytes(host) == log_before            # no event was appended
    before = snapshot(host.state_root)
    got = pm.install_log_findings()
    assert got == pm.install_log_findings()
    (f,) = got
    assert (f.kind, f.domain, f.seq, f.line, f.code) == (KIND, D, at, None, None)
    assert f.message == (
        f"installs.json record for {D} is at event {at} (enable) but differs from it "
        "in state; installs.json changed without an installs.jsonl event")
    assert snapshot(host.state_root) == before       # the check writes nothing
    host.auth_hook = lambda env: "op"
    st, hd, page = wsgi(app, "", "/")
    assert "Install log findings" in page and html.escape(f.message) in page


def test_snapshot_changed_without_event_old_library_upgrade(tmp_path):
    """A version and manifest digest that moved with no event are both named."""
    host, pm = make(tmp_path / "h")
    install(pm, fixture_copy(tmp_path, "v1"))
    at = pm.record(D)["event_seq"]
    _rewrite_record(host, version="2.0.0", manifest_sha256="b" * 64)
    (f,) = pm.install_log_findings()
    assert (f.kind, f.domain, f.seq) == (KIND, D, at)
    assert "differs from it in version, manifest_sha256;" in f.message


def test_snapshot_changed_without_event_clean_root_has_none(tmp_path):
    """Negative control: a root written only by this library, through a whole
    lifecycle, yields no finding at any step."""
    host, pm = make(tmp_path / "h")
    assert pm.install_log_findings() == ()
    install(pm, fixture_copy(tmp_path, "v1"))
    assert pm.install_log_findings() == ()
    for step in (lambda: pm.enable(D), lambda: pm.disable(D), lambda: pm.enable(D)):
        step()
        assert pm.install_log_findings() == ()
    v2 = fixture_copy(tmp_path, "v2")
    p2 = pm.prepare_upgrade(v2)
    pm.upgrade(v2, consented_sha256=p2.manifest_sha256, operator="op", accepted=True)
    assert pm.state(D) == "enabled" and pm.record(D)["version"] == "2.0.0"
    assert pm.install_log_findings() == ()
    pm.disable(D)
    pm.uninstall(D)
    assert pm.state(D) == "uninstalled"
    assert pm.install_log_findings() == ()
