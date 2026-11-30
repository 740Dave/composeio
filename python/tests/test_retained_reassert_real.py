"""The multi-writer guard on a REAL mosquitto, real paho, real time (and processes).

Adapted from independent QA probes (`real_guard/`). Each scenario runs
`real_guard/probe_real.py <scenario>` in a subprocess against a throwaway broker it
starts itself on 127.0.0.1 (never any other broker), with H shortened to 12 s, and
the test asserts the scenario's judged ROW line says PASS and no row says FAIL. The
`--unguarded` negative control (the helper's guard forced off) must FAIL the
two-writer rows, so a harness that cannot fail is caught.

  stale     an OLD foreign value delivered RETAINED after an unclean broker restart
            must not silence renewal;
  replay    the reconnect replay's echo must not silence the source;
  samename  two copies of one source name are two writers: neither re-sends over
            the other's newer value;
  standalone / console   the two-writer row (stays the other writer's; resumes after
            the source's own next value) through the broker and on one bus.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "real_guard")
TREE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytestmark = pytest.mark.skipif(
    shutil.which("mosquitto") is None,
    reason="no `mosquitto` on PATH: the REAL-broker guard rows were NOT run")


def _run(scenario, tmp_path, *extra):
    work = tmp_path / f"w-{scenario}{'-'.join(extra)}"
    work.mkdir()
    # The subprocess must import composeio from THE TREE UNDER TEST, not from whatever is
    # installed or on the caller's path: PYTHONPATH is set to the tree's python dir alone,
    # so composebus resolves as it does live (the installed one). The scripts assert it.
    env = dict(os.environ, QA_TREE=TREE, GUARD_WORK=str(work),
               PYTHONPATH=os.path.join(TREE, "python"),
               COMPOSEIO_LOCK_DIR=str(work / "locks"), PYTHONDONTWRITEBYTECODE="1")
    (work / "locks").mkdir()
    r = subprocess.run([sys.executable, os.path.join(HERE, "probe_real.py"), scenario, *extra],
                       env=env, capture_output=True, text=True, timeout=120, cwd=str(work))
    out = r.stdout + r.stderr
    line = [l for l in out.splitlines() if "] composeio " in l]
    assert line and os.path.join(TREE, "python") in line[0], (
        "the probe did not import composeio from the tree under test:\n" + out[-800:])
    return out


def _rows(out):
    return [l for l in out.splitlines() if " ROW" in l]


def _verdicts(out):
    rows = _rows(out)
    assert rows, f"the scenario judged nothing:\n{out[-1500:]}"
    return rows


def test_an_old_foreign_value_delivered_retained_after_a_restart_does_not_silence_renewal(tmp_path):
    out = _run("stale", tmp_path)
    rows = _verdicts(out)
    assert all(": PASS" in r for r in rows), "\n".join(rows) + "\n" + out[-1500:]


def test_the_reconnect_replay_echo_does_not_silence_the_source(tmp_path):
    out = _run("replay", tmp_path)
    rows = _verdicts(out)
    assert all(": PASS" in r for r in rows), "\n".join(rows) + "\n" + out[-1500:]


def test_two_copies_with_the_same_source_name_do_not_overwrite_each_others_newer_value(tmp_path):
    out = _run("samename", tmp_path)
    rows = _verdicts(out)
    assert all(": PASS" in r for r in rows), "\n".join(rows) + "\n" + out[-1500:]


def test_the_two_writer_rows_hold_through_the_broker(tmp_path):
    rows = _verdicts(_run("standalone", tmp_path))
    assert len(rows) == 2 and all(": PASS" in r for r in rows), rows


def test_the_two_writer_rows_hold_on_one_bus(tmp_path):
    rows = _verdicts(_run("console", tmp_path))
    assert len(rows) == 2 and all(": PASS" in r for r in rows), rows


def test_negative_control_an_unguarded_helper_fails_the_real_two_writer_row(tmp_path):
    rows = _verdicts(_run("standalone", tmp_path, "--unguarded"))
    assert any("ROW1" in r and ": FAIL" in r for r in rows), rows
