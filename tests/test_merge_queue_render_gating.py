"""merge-queue.yml: only the ARM `render` job gates `merge-queue/tested`; the x86_64 run is advisory.

The advisory job must be one nothing depends on (a result read through `needs.<job>.result`, or a
`continue-on-error` matrix leg, can still turn a required check red), must not be a matrix leg of
the gating job, and must still upload its artifacts and print an ADVISORY FAIL line.
"""
import copy
import os

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOW = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir,
                        ".github", "workflows", "merge-queue.yml")


def _needs(job):
    n = job.get("needs", [])
    return [n] if isinstance(n, str) else list(n)


def advisory_violations(wf):
    jobs = wf["jobs"]
    adv = [k for k, j in jobs.items() if "advisory" in k]
    out = []
    if adv != ["render-x86-advisory"]:
        out.append(f"expected exactly one advisory job render-x86-advisory, found {adv}")
        return out
    for k, j in jobs.items():
        if k != "render-x86-advisory" and "render-x86-advisory" in _needs(j):
            out.append(f"job {k} needs the advisory job")
    if "render" not in _needs(jobs["tested"]):
        out.append("tested does not need the gating render job")
    if "strategy" in jobs["render"] or jobs["render"].get("continue-on-error"):
        out.append("the gating render job has a matrix or continue-on-error")
    if jobs["render"]["runs-on"] != "ubuntu-24.04-arm":
        out.append("the gating render job is not the ARM runner")
    a = jobs["render-x86-advisory"]
    if a.get("continue-on-error") is not True:
        out.append("the advisory job lacks job-level continue-on-error: true")
    if a["runs-on"] == "ubuntu-24.04-arm":
        out.append("the advisory job runs on the gating runner")
    uploads = [s for s in a["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact")]
    if not uploads or "!cancelled()" not in str(uploads[0].get("if", "")):
        out.append("the advisory job does not always upload its artifacts")
    if not any("ADVISORY FAIL" in str(s.get("run", "")) for s in a["steps"]):
        out.append("the advisory job prints no ADVISORY FAIL summary")
    return out


@pytest.fixture(scope="module")
def wf():
    with open(WORKFLOW) as fh:
        return yaml.safe_load(fh)


def test_workflow_gates_on_arm_only(wf):
    assert advisory_violations(wf) == []


def test_NEG_a_job_that_needs_the_advisory_job_is_caught(wf):
    bad = copy.deepcopy(wf)
    bad["jobs"]["tested"]["needs"].append("render-x86-advisory")
    assert any("needs the advisory job" in v for v in advisory_violations(bad))


def test_NEG_advisory_as_a_matrix_leg_of_the_gating_job_is_caught(wf):
    bad = copy.deepcopy(wf)
    bad["jobs"]["render"]["strategy"] = {"matrix": {"runner": ["ubuntu-24.04-arm", "ubuntu-latest"]}}
    assert any("matrix" in v for v in advisory_violations(bad))


def test_NEG_a_non_continue_on_error_advisory_job_is_caught(wf):
    bad = copy.deepcopy(wf)
    del bad["jobs"]["render-x86-advisory"]["continue-on-error"]
    assert any("continue-on-error" in v for v in advisory_violations(bad))
