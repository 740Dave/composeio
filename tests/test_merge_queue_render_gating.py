"""merge-queue.yml: what may turn the one required check, `merge-gate`, green, and what may reach the self-hosted runner.

`violations(text)` judges a workflow TEXT: it reads the structure (triggers, conditions, needs, permissions, checkouts) and
it RUNS the shell steps that decide, taken from the YAML, under `bash -e` (what Actions uses when a step sets no `shell:`):
  - the gate's `decide` step, over the combinations of event, job results and text answer (the real file: every one; a planted
    fault: those that differ from an allowed one in at most two places);
  - every step of the hosted test jobs, with stand-ins for python, pip and sudo that record their calls: each job must run
    exactly its suites, and a step must be red when any one of its commands fails;
  - the leak check's `group` step (event, ref, PR number), over good and hostile refs;
  - its `base` step (the base must be the default branch's tip) and its `fetch` step (the group is exactly one merge of that
    PR), against real git repositories in the test's own folder that stand in for github.com.
Nothing else may change what a step does: jobs and steps may use only the keys, shells, environments, action versions and
checkout settings listed here. The real file must have no violation, and every planted fault must be caught by the rule it
breaks. What GitHub itself does (event payloads, the queue's refs and merge commits, branch rules) is not proven here.
"""
import concurrent.futures
import functools
import importlib.util
import itertools
import os
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

yaml = pytest.importorskip("yaml")

REPO = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github" / "workflows" / "merge-queue.yml"
BASH = shutil.which("bash")
GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(not (BASH and GIT), reason="bash and git are needed to run the workflow's steps")

RUNNER = ["self-hosted", "macOS", "composeio-private-vocab"]
ON_GROUP = "github.event_name == 'merge_group'"
ON_PR = "github.event_name == 'pull_request'"
EVENT_HEAD = "${{ github.event.merge_group.head_sha || github.event.pull_request.head.sha }}"
BASE = "${{ github.event.merge_group.base_sha }}"
HEAD = "${{ github.event.merge_group.head_sha }}"
DEFAULT = "${{ github.event.repository.default_branch }}"
REPOSITORY = "${{ github.repository }}"
NUMBER = "${{ steps.group.outputs.number }}"
STEP_ENV = {
    ("leakcheck", "group"): {"EVENT": "${{ github.event_name }}", "REF": "${{ github.ref }}", "DEFAULT": DEFAULT},
    ("leakcheck", "base"): {"BASE_SHA": BASE, "DEFAULT": DEFAULT, "REPO": REPOSITORY},
    ("leakcheck", "fetch"): {"NUMBER": NUMBER, "REF": "${{ github.ref }}", "BASE_SHA": BASE, "HEAD_SHA": HEAD, "REPO": REPOSITORY},
    ("leakcheck", "scan"): {"NUMBER": NUMBER, "HEAD_SHA": HEAD, "REPO": REPOSITORY,
                            "RUNNER_PRECONDITIONS": "${{ vars.RUNNER_PRECONDITIONS }}"},
    ("merge-gate", "text"): {"GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}", "NUMBER": "${{ needs.leakcheck.outputs.number }}",
                             "REPO": REPOSITORY, "SCANNED": "${{ needs.leakcheck.outputs.pr_text_sha256 }}"},
    ("merge-gate", "decide"): {"EVENT": "${{ github.event_name }}", "SUITE": "${{ needs.suite.result }}",
                               "RENDER": "${{ needs.render.result }}", "PYTHON": "${{ needs.python.result }}",
                               "PLUGINS": "${{ needs.plugins.result }}", "LEAK": "${{ needs.leakcheck.result }}",
                               "TEXT_SAME": "${{ steps.text.outputs.same }}"},
}
SCAN = 'python3 -I tools/queue_leakcheck.py --head "$HEAD_SHA" --pr "$NUMBER" --repo "$REPO" --output "$GITHUB_OUTPUT"'


# What may change how a step runs, as the workflow has it today.
ADVISORY = "render-x86-advisory"
HOSTED = ["suite", "render", "python", "plugins"]
WORKFLOW_KEYS = {"name", "on", True, "permissions", "concurrency", "jobs"}
JOB_KEYS = {"name", "if", "needs", "runs-on", "timeout-minutes", "permissions", "env", "outputs", "steps"}
STEP_KEYS = {"id", "name", "if", "uses", "with", "env", "run", "shell", "working-directory"}
CONCURRENCY = {"group": "merge-queue-${{ github.event.pull_request.number || github.ref }}",
               "cancel-in-progress": "${{ github.event_name == 'pull_request' }}"}
QUIET_PIP = {"COMPOSEIO_OVERLAY_ENV": "none", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
JOB_ENV = {"render": {**QUIET_PIP, "SDL_VIDEODRIVER": "dummy"}, "python": {**QUIET_PIP, "SDL_VIDEODRIVER": "dummy"},
           ADVISORY: {**QUIET_PIP, "SDL_VIDEODRIVER": "dummy"}, "plugins": QUIET_PIP}
CHECKOUT = "actions/checkout@11d5960a326750d5838078e36cf38b85af677262"
UPLOAD = "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
SHELLS = {None: ["-e"], "bash": ["--noprofile", "--norc", "-eo", "pipefail"]}  # a step's `shell:` -> bash's arguments on Actions
HANG = "-o faulthandler_timeout=300 -o faulthandler_exit_on_timeout=true"
# The checks each hosted job runs: (folder, command), with $RUNNER_TEMP as RT.
SUITES = {
    "suite": [(".", "python3 -I tests/leakcheck/negative_control.py --synthetic"),
              ("python/composebus", "python -m pytest -q -p no:cacheprovider tests")],
    "render": [("python", "python -m pytest -q -p no:cacheprovider tests/render --basetemp=RT/render-out/pytest --junitxml=RT/render-out/render-junit.xml"),
               ("python", "python -m composeio.render.conformance --verify --out-dir RT/render-out/conformance")],
    "python": [("python", f"python -m pytest -q -rfEs -p no:cacheprovider tests --ignore=tests/render {HANG} --junitxml=RT/python-out/python-junit.xml")],
    "plugins": [("python", f"python -m pytest -q -rfEs -p no:cacheprovider compose_plugins/tests {HANG} --junitxml=RT/plugins-out/plugins-junit.xml")],
}


def needs(job):
    n = job.get("needs", [])
    return [n] if isinstance(n, str) else list(n)


def step(job, step_id):
    return next((s for s in job.get("steps", []) if s.get("id") == step_id), {})


def clean_env(home, **extra):
    """An environment that cannot reach the operator's git settings, a hook's GIT_* variables, or the network."""
    return {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "file", **extra}


def bash_e(script, cwd, env):
    """-> (exit, {outputs}, log) of a step's `run:` text, run as Actions runs a step with no `shell:` key."""
    with tempfile.TemporaryDirectory(dir=cwd) as d:
        f, out = pathlib.Path(d, "step.sh"), pathlib.Path(d, "out")
        f.write_text(script, encoding="utf-8")
        out.write_text("", encoding="utf-8")
        r = subprocess.run([BASH, "-e", str(f)], cwd=cwd, env={**env, "GITHUB_OUTPUT": str(out)}, capture_output=True, text=True, timeout=60)
        return r.returncode, dict(ln.split("=", 1) for ln in out.read_text(encoding="utf-8").splitlines() if "=" in ln), r.stdout + r.stderr


# ---- the gate's decision ------------------------------------------------------------------------------------------------

EVENTS = ["pull_request", "merge_group", "pull_request_target", "push", "workflow_dispatch", ""]
RESULTS = ["success", "failure", "cancelled", "skipped", ""]
TEXTS = ["true", "false", "unreadable", "not-scanned", ""]
FIELDS = [EVENTS, *[RESULTS] * 5, TEXTS]  # event; suite, render, python, plugins, leakcheck; text
ALLOWED = ({("pull_request", *["success"] * 4, "skipped", t) for t in TEXTS} | {("merge_group", *["success"] * 5, "true")})
NEAR = sorted({c for a in ALLOWED for i, j in itertools.combinations(range(len(FIELDS)), 2)
               for c in itertools.product(*(FIELDS[k] if k in (i, j) else [a[k]] for k in range(len(FIELDS))))})


@functools.lru_cache(maxsize=None)
def passing(decide, combinations=tuple(NEAR)):
    """-> the set of combinations for which the `decide` step exits 0. Each runs in its own `set -e` subshell of one bash."""
    driver = ("while IFS='|' read -r EVENT SUITE RENDER PYTHON PLUGINS LEAK TEXT_SAME; do\n"
              '  ( set -e; . "$STEP" ) >/dev/null 2>&1\n  echo $?\ndone\n')
    with tempfile.TemporaryDirectory() as d:
        f = pathlib.Path(d, "decide.sh")
        f.write_text(decide, encoding="utf-8")
        r = subprocess.run([BASH, "-c", driver], input="".join("|".join(c) + "\n" for c in combinations), cwd=d,
                           env=clean_env(d, STEP=str(f)), capture_output=True, text=True, timeout=300)
    codes = r.stdout.split()
    assert len(codes) == len(combinations), r.stderr
    return frozenset(c for c, rc in zip(combinations, codes) if rc == "0")


# ---- the hosted test jobs -----------------------------------------------------------------------------------------------

# A stand-in for python3, python, pip, sudo and node: it records "folder|name arguments", and call number $FAIL exits 5, which is
# what pytest exits when it collects no tests.
STUB = '#!/bin/bash\necho "$PWD|${0##*/} $*" >> "$CALLS"\nif [ "$(wc -l < "$CALLS" | tr -d " ")" = "$FAIL" ]; then exit 5; fi\n'
VERIFIED = ["# platform key: linux-aarch64-skia-python-144.0.post2",
            "pattern_translucent_xform ok golden=platform/linux-aarch64-skia-python-144.0.post2"]


@functools.lru_cache(maxsize=None)
def run_hosted(script, shell, folder, fail=0, verified="\n".join(VERIFIED)):
    """-> (exit, [(folder, command), ...]) of one hosted step; ``verified`` is the conformance log a later step reads."""
    with tempfile.TemporaryDirectory() as d:
        root = pathlib.Path(d).resolve()
        for x in ("bin", "rt/venv/bin", "rt/render-out", "repo/python/composebus"):
            (root / x).mkdir(parents=True)
        for x in ("bin/python3", "bin/sudo", "bin/node", "rt/venv/bin/python", "rt/venv/bin/pip"):
            (root / x).write_text(STUB)
            (root / x).chmod(0o755)
        (root / "rt/render-out/conformance-verify.txt").write_text(verified + "\n")
        (root / "step.sh").write_text(script)
        (root / "calls").write_text("")
        env = clean_env(root, RUNNER_TEMP=str(root / "rt"), CALLS=str(root / "calls"), FAIL=str(fail))
        env["PATH"] = f"{root / 'bin'}{os.pathsep}{env['PATH']}"
        r = subprocess.run([BASH, *SHELLS[shell], str(root / "step.sh")], cwd=root / "repo" / folder, env=env, capture_output=True, text=True, timeout=60)
        calls = [ln.replace(str(root / "rt"), "RT").split("|", 1) for ln in (root / "calls").read_text().splitlines()]
        return r.returncode, tuple((os.path.relpath(c, root / "repo"), cmd) for c, cmd in calls)


def hosted_job_faults(name, job):
    out, suites = [], []
    for s in job["steps"]:
        what = f"job {name}, step {s.get('name')!r}"
        if "run" not in s:
            continue
        if s.get("if") not in (None, "${{ !cancelled() }}"):
            out.append(f"{what}: it runs only if {s['if']!r}")
        if "| tee" in s["run"] and not s["run"].rstrip().endswith('exit "${PIPESTATUS[0]}"'):
            out.append(f"{what}: a piped command's own exit code is not the step's")
        if s.get("shell") not in SHELLS:
            continue  # reported with the other keys
        args = (s["run"], s.get("shell"), s.get("working-directory", "."))
        rc, calls = run_hosted(*args)
        if rc != 0:
            out.append(f"{what}: exit {rc} when every command succeeds")
        out += [f"{what}: green although this failed: {cmd}" for i, (_, cmd) in enumerate(calls, 1) if run_hosted(*args, fail=i)[0] == 0]
        if "conformance-verify.txt" in s["run"] and not calls:
            out += [f"{what}: green without {ln!r}" for ln in VERIFIED if run_hosted(*args, verified="\n".join(x for x in VERIFIED if x != ln))[0] == 0]
        suites += [(d, c) for d, c in calls if re.match(r"python3? (-I|-m) (?!venv )", c)]
    if suites != SUITES[name]:
        out.append(f"job {name} runs {suites}")
    return out


# ---- the leak check's refs ----------------------------------------------------------------------------------------------

SHA = "0123456789abcdef0123456789abcdef01234567"
QUEUE = "refs/heads/gh-readonly-queue/"
GOOD_REFS = [("main", f"{QUEUE}main/pr-7-{SHA}", "7"), ("main", f"{QUEUE}main/pr-123456-{SHA}", "123456"),
             ("release/1.x", f"{QUEUE}release/1.x/pr-42-{SHA}", "42")]
BAD_REFS = [  # (event, default branch, ref)
    ("pull_request", "main", f"{QUEUE}main/pr-7-{SHA}"), ("push", "main", f"{QUEUE}main/pr-7-{SHA}"),
    ("workflow_dispatch", "main", f"{QUEUE}main/pr-7-{SHA}"), ("", "main", f"{QUEUE}main/pr-7-{SHA}"),
    ("merge_group", "", f"{QUEUE}/pr-7-{SHA}"), ("merge_group", "main", ""), ("merge_group", "main", "refs/heads/main"),
    ("merge_group", "main", f"{QUEUE}other/pr-7-{SHA}"), ("merge_group", "m*n", f"{QUEUE}main/pr-7-{SHA}"),
    ("merge_group", "main", f"refs/heads/x/gh-readonly-queue/main/pr-7-{SHA}"),
    ("merge_group", "main", f"gh-readonly-queue/main/pr-7-{SHA}"), ("merge_group", "main", f"pr-7-{SHA}"),
    *(("merge_group", "main", f"{QUEUE}main/{tail}") for tail in [
        "", f"pr--{SHA}", f"pr-0-{SHA}", f"pr-07-{SHA}", f"pr-x-{SHA}", f"pr--7-{SHA}", f"pr-7 8-{SHA}", f"pr-7-8-{SHA}", "pr-7-", "pr-7",
        f"pr-7-{SHA}x", f"pr-7-{SHA[:-1]}", f"pr-7-{SHA.upper()}", f"x/pr-7-{SHA}", f"pr-9999999999-{SHA}", f"pr-7-{SHA}\nnumber=8",
        f"pr-7\nnumber=8-{SHA}", f"pr-7-{SHA}:refs/heads/main", f"pr-$(touch PWNED)-{SHA}", f"pr-`touch PWNED`-{SHA}",
        f"pr-7;touch PWNED;-{SHA}", f"pr-7-{SHA};touch PWNED", f'pr-7"; touch PWNED; "-{SHA}', f"pr-7'$(touch PWNED)'-{SHA}",
        f"pr-a[$(touch PWNED)]-{SHA}", f"pr-7-{SHA}&&touch PWNED", f"pr-../../8-{SHA}"])]


@functools.lru_cache(maxsize=None)
def group_step_faults(script):
    out = []
    with tempfile.TemporaryDirectory() as d:
        for default, ref, want in GOOD_REFS:
            rc, got, log = bash_e(script, d, clean_env(d, EVENT="merge_group", REF=ref, DEFAULT=default))
            if rc != 0 or got != {"number": want}:
                out.append(f"group step: good ref {ref!r} gave exit {rc}, {got} ({log.strip()})")
        for event, default, ref in BAD_REFS:
            rc, got, _ = bash_e(script, d, clean_env(d, EVENT=event, REF=ref, DEFAULT=default))
            if rc == 0 or got:
                out.append(f"group step: accepted event {event!r}, default {default!r}, ref {ref!r}: exit {rc}, {got}")
        if sorted(os.listdir(d)):
            out.append(f"group step: a ref's text was executed: {os.listdir(d)}")
    return out


# ---- the leak check's base and head, against real git ---------------------------------------------------------------------

def git(cwd, *args):
    r = subprocess.run([GIT, "-c", "core.hooksPath=/dev/null", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       cwd=cwd, env=clean_env(cwd), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


@pytest.fixture(scope="module")
def origin(tmp_path_factory):
    """A stand-in for github.com/owner/name: main, PRs 6 and 7, and the merge groups the queue could make of them."""
    root = tmp_path_factory.mktemp("queue")
    o = root / "origin"
    o.mkdir()
    git(o, "init", "-q", "-b", "main")

    def commit(name, *parents):
        (o / name).write_text(name + "\n")
        git(o, "add", name)
        return git(o, "commit-tree", git(o, "write-tree"), *(x for p in parents for x in ("-p", p)), "-m", name)
    old = commit("old")
    main = commit("main", old)
    pr6, pr7 = commit("pr6", old), commit("pr7", old)
    one = commit("one", main, pr7)                  # what the queue makes of PR 7 alone
    first = commit("first", main, pr6)
    heads = {"one": one, "two": commit("two", first, pr7), "squash": commit("squash", main), "rebase": commit("rebase", commit("r1", main)),
             "swapped": commit("swapped", pr7, main), "other-pr": first, "octopus": commit("octopus", main, pr7, pr6),
             "pr-only": pr7, "extra": commit("extra", one)}
    git(o, "update-ref", "refs/heads/main", main)
    git(o, "update-ref", "refs/pull/6/head", pr6)
    git(o, "update-ref", "refs/pull/7/head", pr7)
    for name, sha in heads.items():
        git(o, "update-ref", f"refs/heads/gh-readonly-queue/{name}", sha)
    git(root, "clone", "-q", "--no-hardlinks", str(o), "work")
    return {"root": root, "url": o.as_uri(), "work": root / "work", "main": main, "old": old, "first": first, "heads": heads}


def github_env(origin, **extra):
    """git's own `insteadOf`, so the step's `https://github.com/owner/name.git` is the stand-in; no other address is allowed."""
    return clean_env(origin["root"], REPO="owner/name", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{origin['url']}.insteadOf",
                     GIT_CONFIG_VALUE_0="https://github.com/owner/name.git", **extra)


def base_step_faults(script, origin):
    out = []
    for name, sha, want in [("main's tip", origin["main"], True), ("an older main commit", origin["old"], False),
                            ("another queued group's head", origin["first"], False), ("no base", "", False), ("a branch name", "main", False)]:
        rc, _, log = bash_e(script, origin["root"], github_env(origin, BASE_SHA=sha, DEFAULT="main"))
        if (rc == 0) is not want:
            out.append(f"base step: {name} gave exit {rc} ({log.strip()})")
    rc, _, _ = bash_e(script, origin["root"], {**github_env(origin, BASE_SHA=origin["main"], DEFAULT="main"), "REPO": "owner/unreachable"})
    if rc == 0:
        out.append("base step: passed with no answer from the server")
    return out


def fetch_step_faults(script, origin):
    out, work, main, heads = [], origin["work"], origin["main"], origin["heads"]

    def run(head, base=main, at=main, group=None, number="7"):
        git(work, "checkout", "-q", "--detach", at)
        return bash_e(script, work, github_env(origin, NUMBER=number, BASE_SHA=base, HEAD_SHA=head, REF=f"refs/heads/gh-readonly-queue/{group}"))
    rc, _, log = run(heads["one"], group="one")
    if rc != 0:
        out.append(f"fetch step: one PR merged onto main gave exit {rc} ({log.strip()})")
    for name in ("two", "squash", "rebase", "swapped", "other-pr", "octopus", "pr-only", "extra"):
        if run(heads[name], group=name)[0] == 0:
            out.append(f"fetch step: accepted a group head that is not one merge of PR 7 onto main: {name}")
    for name, kw in {"a head that is not the queue branch's": {"head": heads["one"], "group": "extra"}, "no head": {"head": "", "group": "one"},
                     "a missing queue branch": {"head": heads["one"], "group": "gone"}, "a missing PR": {"head": heads["one"], "group": "one", "number": "8"},
                     "a checkout that is not the base": {"head": heads["one"], "group": "one", "at": heads["one"]}}.items():
        if run(**kw)[0] == 0:
            out.append(f"fetch step: accepted {name}")
    return out


# ---- the whole judgement --------------------------------------------------------------------------------------------------

def advisory_violations(wf):
    jobs = wf["jobs"]
    adv = [k for k, j in jobs.items() if "advisory" in k]
    if adv != ["render-x86-advisory"]:
        return [f"expected exactly one advisory job render-x86-advisory, found {adv}"]
    out = [f"job {k} needs the advisory job" for k, j in jobs.items() if "render-x86-advisory" in needs(j)]
    if "strategy" in jobs["render"]:
        out.append("the gating render job has a matrix")
    if jobs["render"]["runs-on"] != "ubuntu-24.04-arm":
        out.append("the gating render job is not the ARM runner")
    a = jobs["render-x86-advisory"]
    if a.get("if") != ON_PR:
        out.append("the advisory job does not run on pull_request only")
    if a.get("continue-on-error") is not True:
        out.append("the advisory job lacks job-level continue-on-error: true")
    uploads = [s for s in a["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact")]
    if not uploads or "!cancelled()" not in str(uploads[0].get("if", "")):
        out.append("the advisory job does not always upload its artifacts")
    if not any("ADVISORY FAIL" in str(s.get("run", "")) for s in a["steps"]):
        out.append("the advisory job prints no ADVISORY FAIL summary")
    return out


def shape_violations(wf):
    """Anything that could change what a step does without changing the step: a key, shell, environment, action or checkout."""
    out = []

    def rule(ok, msg):
        if not ok:
            out.append(msg)
    rule(set(wf) <= WORKFLOW_KEYS, f"the workflow sets {sorted(map(str, set(wf) - WORKFLOW_KEYS))}")
    rule(wf.get("concurrency") == CONCURRENCY, f"concurrency is {wf.get('concurrency')}")
    for k, j in wf["jobs"].items():
        extra = set(j) - JOB_KEYS - ({"continue-on-error"} if k == ADVISORY else set())
        rule(not extra, f"job {k} sets {sorted(extra)}")
        rule(j.get("name") == ("render (x86_64, advisory)" if k == ADVISORY else k), f"job {k} is named {j.get('name')!r}")
        rule(j.get("env") == JOB_ENV.get(k), f"job {k} env is {j.get('env')}")
        rule(isinstance(j.get("timeout-minutes"), int), f"job {k} has no timeout-minutes")
        for s in j["steps"]:
            what = f"job {k}, step {s.get('name') or s.get('uses')!r}"
            rule(set(s) <= STEP_KEYS, f"{what} sets {sorted(set(s) - STEP_KEYS)}")
            rule(s.get("shell") in SHELLS, f"{what} has the shell {s.get('shell')!r}")
            rule("env" not in s or (k, s.get("id")) in STEP_ENV or k == ADVISORY, f"{what} has an env")
            rule(s.get("uses") in (None, CHECKOUT, UPLOAD), f"{what} uses an action or version that is not listed here")
            if s.get("uses") == CHECKOUT:
                options = {x: v for x, v in s["with"].items() if x != "ref"}
                want = {"persist-credentials": False, **({} if k == "merge-gate" else {"fetch-depth": 0})}
                rule(options == want, f"{what} checks out with {options}")
    return out


def once(origin, faults, script):
    """``faults(script, origin)``, run once for each different script."""
    key = (faults.__name__, script)
    if key not in origin:
        origin[key] = faults(script, origin)
    return origin[key]


def violations(text, origin):
    wf = yaml.safe_load(text)
    jobs, out = wf["jobs"], []

    def rule(ok, msg):
        if not ok:
            out.append(msg)
    out += shape_violations(wf)
    on = wf.get("on", wf.get(True))  # YAML 1.1 reads the key `on` as true
    rule(on == {"pull_request": None, "merge_group": {"types": ["checks_requested"]}}, f"triggers are {on}")
    rule(wf.get("permissions") == {}, "the top-level permissions are not empty")
    rule(sorted(jobs) == sorted([*HOSTED, ADVISORY, "leakcheck", "merge-gate"]), f"jobs are {sorted(jobs)}")
    for k, j in jobs.items():
        perms = j.get("permissions")
        rule(isinstance(perms, dict) and set(perms.values()) <= {"read"}, f"job {k} permissions are {perms}")
        rule((j["runs-on"] == RUNNER) if k == "leakcheck" else (isinstance(j["runs-on"], str) and j["runs-on"].startswith("ubuntu-")),
             f"job {k} runs on {j['runs-on']}")
        rule(k == "render-x86-advisory" or not (j.get("continue-on-error") or any(s.get("continue-on-error") for s in j["steps"])),
             f"job {k} has continue-on-error: its failure would read as success")
        for s in j["steps"]:
            rule("${{" not in str(s.get("run", "")), f"job {k}: an expression inside a shell line: {s.get('name')}")
            rule("uses" not in s or re.fullmatch(r"actions/(checkout|upload-artifact)@[0-9a-f]{40}", s["uses"]), f"job {k}: not pinned: {s.get('uses')}")
            rule(not str(s.get("uses", "")).startswith("actions/checkout") or s["with"].get("persist-credentials") is False,
                 f"job {k}: the checkout keeps its token")
        checkouts = [s["with"].get("ref") for s in j["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
        want = BASE if k in ("leakcheck", "merge-gate") else EVENT_HEAD
        rule(checkouts == [want], f"job {k} checks out {checkouts}, not {want}")
    secrets = re.findall(r"secrets\s*[.\[]\s*['\"]?(\w*)", text)
    rule(secrets == ["GITHUB_TOKEN"] and "github.token" not in text, f"secrets read: {secrets}")
    for k in HOSTED:
        rule("if" not in jobs[k] and not needs(jobs[k]), f"job {k} does not run on both events")
        out += hosted_job_faults(k, jobs[k])
    installs = [[s["run"] for s in jobs[k]["steps"] if "skia-python==" in str(s.get("run"))] for k in ("render", "python")]
    rule(len(installs[0]) == 1 and installs[0] == installs[1], "the python job does not install what the render job installs")
    out += advisory_violations(wf)

    leak, gate = jobs["leakcheck"], jobs["merge-gate"]
    rule(leak.get("if") == ON_GROUP, f"leakcheck runs if {leak.get('if')!r}, not on merge_group only")
    rule(leak.get("outputs") == {"number": NUMBER, "pr_text_sha256": "${{ steps.scan.outputs.pr_text_sha256 }}"}, "leakcheck's outputs changed")
    order = [s.get("id") or s.get("uses", "").split("@")[0] for s in leak["steps"]]
    rule(order == ["group", "base", "actions/checkout", "fetch", "scan"], f"leakcheck's steps are {order}")
    rule(not any("if" in s or "shell" in s for s in leak["steps"]), "a leakcheck step is conditional or sets a shell")
    rule(step(leak, "scan").get("run") == SCAN, "leakcheck's scan is not main's queue_leakcheck.py over the group's head")
    rule(gate.get("name") == "merge-gate" and str(gate.get("if")) == "always()", f"merge-gate: name {gate.get('name')!r}, if {gate.get('if')!r}")
    rule(sorted(needs(gate)) == sorted([*HOSTED, "leakcheck"]), f"merge-gate needs {needs(gate)}")
    rule([(s.get("id"), s.get("if")) for s in gate["steps"]] == [(None, ON_GROUP), ("text", ON_GROUP), ("decide", None)],
         "merge-gate's steps or their conditions changed")
    for (job, sid), env in STEP_ENV.items():
        got = step(jobs[job], sid).get("env")
        rule(got == env, f"{job}/{sid} env is {got}")

    got = passing(step(gate, "decide").get("run", "exit 1"))
    rule(got == ALLOWED, f"merge-gate's decision: {len(got - ALLOWED)} combination(s) wrongly green, e.g. {sorted(got - ALLOWED)[:2]}; "
                         f"{len(ALLOWED - got)} wrongly red")
    out += group_step_faults(step(leak, "group").get("run", "exit 1"))
    out += once(origin, base_step_faults, step(leak, "base").get("run", "exit 1"))
    out += once(origin, fetch_step_faults, step(leak, "fetch").get("run", "exit 1"))
    return out


def test_the_workflow_has_no_violation(origin):
    assert violations(WORKFLOW.read_text(encoding="utf-8"), origin) == []


def test_the_gate_passes_only_the_allowed_combinations():
    """The real step over EVERY combination, shared among one bash for each processor."""
    decide = step(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["merge-gate"], "decide")["run"]
    every, n = list(itertools.product(*FIELDS)), os.cpu_count() or 1
    assert len(every) == 6 * 5**5 * 5 and set(NEAR) < set(every)
    with concurrent.futures.ThreadPoolExecutor(n) as pool:
        got = set().union(*pool.map(lambda i: passing(decide, tuple(every[i::n])), range(n)))
    assert got == ALLOWED and len(got) == 6


# (name, text to replace, replacement, what the caught violation must say)
FAULTS = [
    ("skipped leakcheck accepted on merge_group", '[ "$LEAK" = success ] && [ "$TEXT_SAME" = true ]', '[ "$LEAK" != failure ] && [ "$TEXT_SAME" = true ]', "wrongly green"),
    ("changed PR text accepted", '[ "$LEAK" = success ] && [ "$TEXT_SAME" = true ]', '[ "$LEAK" = success ]', "wrongly green"),
    ("suite not read", '[ "$SUITE" = success ] && [ "$RENDER"', '[ "$RENDER"', "wrongly green"),
    ("render not read", '[ "$RENDER" = success ] && ', "", "wrongly green"),
    ("python not read", '[ "$PYTHON" = success ] && ', "", "wrongly green"),
    ("plugins not read", ' && [ "$PLUGINS" = success ]', "", "wrongly green"),
    ("a skipped plugins accepted", '[ "$PLUGINS" = success ]', '[ "$PLUGINS" != failure ]', "wrongly green"),
    ("the test jobs not read on merge_group", '[ "$tests" = GREEN ] && [ "$LEAK" = success ]', '[ "$LEAK" = success ]', "wrongly green"),
    ("any event judged as pull_request", "            pull_request)\n", "            *)\n", "wrongly green"),
    ("the verdict is printed, not returned", '          test "$verdict" = GREEN\n', "", "wrongly green"),
    ("leakcheck dropped from needs", "plugins, leakcheck]", "plugins]", "merge-gate needs"),
    ("the advisory job in needs", "plugins, leakcheck]", "plugins, leakcheck, render-x86-advisory]", "needs the advisory job"),
    ("python dropped from needs", "render, python, plugins", "render, plugins", "merge-gate needs"),
    ("plugins dropped from needs", "python, plugins, leakcheck]", "python, leakcheck]", "merge-gate needs"),
    ("the gate can be skipped (GitHub reads that as passed)", "if: always()", "if: success()", "merge-gate: name"),
    ("the gate reads the wrong job", "LEAK: ${{ needs.leakcheck.result }}", "LEAK: ${{ needs.suite.result }}", "merge-gate/decide env"),
    ("the gate reads suite for plugins", "PLUGINS: ${{ needs.plugins.result }}", "PLUGINS: ${{ needs.suite.result }}", "merge-gate/decide env"),
    ("leakcheck's failure reads as success", "    name: leakcheck\n", "    name: leakcheck\n    continue-on-error: true\n", "continue-on-error"),
    ("leakcheck runs on pull_request too", f"    name: leakcheck\n    if: {ON_GROUP}\n", "    name: leakcheck\n", "not on merge_group only"),
    ("the event check removed", '          if [ "$EVENT" != merge_group ]; then refuse "the event is not merge_group"; fi\n', "", "accepted event 'push'"),
    ("the ref check removed", '          if [ "$rest" = "$REF" ]; then refuse "the ref is not under the default branch\'s merge queue"; fi\n', "", "group step: accepted"),
    ("a loose PR number", "shape='^pr-([1-9][0-9]{0,8})-[0-9a-f]{40}$'", "shape='^pr-(.+)-'", "group step: accepted"),
    ("the ref evaluated as shell", 'rest="${REF#"$prefix"}"', 'eval "rest=${REF#"$prefix"}"', "a ref's text was executed"),
    ("leakcheck checks out the head in place of the base", f"          ref: {BASE}\n          persist-credentials: false\n          fetch-depth: 0\n",
     f"          ref: {HEAD}\n          persist-credentials: false\n          fetch-depth: 0\n", "job leakcheck checks out"),
    ("the base need not be main's tip", 'if [ "$tip" != "$BASE_SHA" ]; then', 'if [ -z "$tip" ]; then', "another queued group's head"),
    ("no answer from the server accepted", 'if [ "$tip" != "$BASE_SHA" ]; then', 'if [ -n "$tip" ] && [ "$tip" != "$BASE_SHA" ]; then', "no answer from the server"),
    ("the workflow's default shell never runs a step", "permissions: {}\n", "permissions: {}\ndefaults:\n  run:\n    shell: 'true {0}'\n", "the workflow sets ['defaults']"),
    ("another vocabulary through the workflow's env", "permissions: {}\n", "permissions: {}\nenv:\n  COMPOSEIO_LEAKCHECK_PRIVATE: /tmp/x\n", "the workflow sets ['env']"),
    ("merge group runs cancel each other", "cancel-in-progress: ${{ github.event_name == 'pull_request' }}", "cancel-in-progress: true", "concurrency is"),
    ("one concurrency group for everything", "group: merge-queue-${{ github.event.pull_request.number || github.ref }}", "group: merge-queue", "concurrency is"),
    ("the group may hold two PRs", 'if [ "$(git rev-list --parents -n 1 "$HEAD_SHA")" != "$HEAD_SHA $BASE_SHA $(git rev-parse refs/leakcheck/pr)" ]; then',
     "if false; then", "not one merge of PR 7 onto main: two"),
    ("the fetched head is not the event's", 'if [ "$(git rev-parse refs/leakcheck/group)" != "$HEAD_SHA" ]; then', "if false; then", "accepted a head that is not"),
    ("suite on the self-hosted runner", "    name: suite\n    runs-on: ubuntu-latest\n", "    name: suite\n    runs-on: [self-hosted, macOS, composeio-private-vocab]\n", "job suite runs on"),
    ("suite tests another commit than the event's", f"  suite:\n    name: suite\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    permissions:\n      contents: read\n    steps:\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        with:\n          ref: {EVENT_HEAD}\n",
     f"  suite:\n    name: suite\n    runs-on: ubuntu-latest\n    timeout-minutes: 15\n    permissions:\n      contents: read\n    steps:\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        with:\n          ref: {BASE}\n", "job suite checks out"),
    ("pull_request_target comes back", "on:\n  pull_request:\n", "on:\n  pull_request_target:\n  pull_request:\n", "triggers are"),
    ("workflow_dispatch comes back", "on:\n  pull_request:\n", "on:\n  workflow_dispatch:\n  pull_request:\n", "triggers are"),
    ("a write permission", "      pull-requests: read\n", "      pull-requests: read\n      statuses: write\n", "permissions are"),
    ("the event's text in a shell line", 'echo "leakcheck: REFUSED: the event names no base commit"', 'echo "${{ github.event.merge_group.head_commit.message }}"', "an expression inside a shell line"),
    ("a token on the self-hosted runner", "          RUNNER_PRECONDITIONS: ", "          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n          RUNNER_PRECONDITIONS: ", "secrets read"),
]


CHECKOUT_OPTIONS = "          persist-credentials: false\n          fetch-depth: 0\n"
PIPE_EXIT = '; exit "${PIPESTATUS[0]}"\n'
# (job, name, text to replace in that job, replacement, what the caught violation must say)
JOB_FAULTS = [
    ("merge-gate", "the job's default shell never runs a step", "    timeout-minutes: 5\n", "    timeout-minutes: 5\n    defaults:\n      run:\n        shell: 'true {0}'\n", "job merge-gate sets ['defaults']"),
    ("merge-gate", "the deciding step's shell never runs it", "      - id: decide\n", "      - id: decide\n        shell: 'true {0}'\n", "has the shell 'true {0}'"),
    ("merge-gate", "a matrix changes the check's name", "    timeout-minutes: 5\n", "    timeout-minutes: 5\n    strategy:\n      matrix:\n        x: [1]\n", "job merge-gate sets ['strategy']"),
    (ADVISORY, "a second job named merge-gate", "    name: render (x86_64, advisory)\n", "    name: merge-gate\n", "job render-x86-advisory is named 'merge-gate'"),
    ("leakcheck", "another vocabulary through the job's env", "    timeout-minutes: 15\n", "    timeout-minutes: 15\n    env:\n      COMPOSEIO_LEAKCHECK_PRIVATE: /tmp/x\n", "job leakcheck env is"),
    ("leakcheck", "the checkout is another repository", CHECKOUT_OPTIONS, CHECKOUT_OPTIONS + "          repository: someone/else\n", "checks out with"),
    ("leakcheck", "the checkout takes submodules", CHECKOUT_OPTIONS, CHECKOUT_OPTIONS + "          submodules: recursive\n", "checks out with"),
    ("leakcheck", "the checkout action at an unknown commit", "actions/checkout@11d5960a326750d5838078e36cf38b85af677262", "actions/checkout@" + "0" * 40, "not listed here"),
    ("suite", "a failing pytest is swallowed", "-p no:cacheprovider tests\n", "-p no:cacheprovider tests || true\n", "green although this failed: python -m pytest"),
    ("suite", "the composebus tests are not run", ' && "$RUNNER_TEMP/venv/bin/python" -m pytest -q -p no:cacheprovider tests\n', "\n", "job suite runs"),
    ("suite", "the negative control is not run", "python3 -I tests/leakcheck/negative_control.py --synthetic", "echo skipped", "job suite runs"),
    ("suite", "a container runs the steps", "    timeout-minutes: 15\n", "    timeout-minutes: 15\n    container: someone/image\n", "job suite sets ['container']"),
    ("render", "the suite's exit code is dropped", 'render-suite.txt"' + PIPE_EXIT, 'render-suite.txt"\n', "own exit code is not the step's"),
    ("render", "the suite's exit code is dropped, without pipefail", 'render-suite.txt"' + PIPE_EXIT + "        shell: bash\n", 'render-suite.txt"\n', "green although this failed: python -m pytest"),
    ("render", "the conformance check never runs", "shows both results.\n        if: ${{ !cancelled() }}\n", "shows both results.\n        if: ${{ failure() }}\n", "it runs only if"),
    ("render", "another platform's golden accepted", '|| { echo "render: the ratified platform golden was not the one compared"; exit 1; }', "|| true", "green without 'pattern_translucent_xform"),
    ("python", "its exit code is dropped, without pipefail", PIPE_EXIT + "        shell: bash\n", "\n", "green although this failed: python -m pytest"),
    ("python", "the folder left out is too large", "--ignore=tests/render", "--ignore=tests", "job python runs"),
    ("python", "no limit for one test", "-o faulthandler_exit_on_timeout=true ", "", "job python runs"),
    ("python", "skips are not printed", "pytest -q -rfEs", "pytest -q", "job python runs"),
    ("python", "another skia-python than the render job's", "skia-python==144.0.post2", "skia-python==144.0", "does not install what the render job installs"),
    ("python", "it does not run on a merge group", "    name: python\n", f"    name: python\n    if: {ON_PR}\n", "job python does not run on both events"),
    ("python", "it tests another commit than the event's", f"          ref: {EVENT_HEAD}\n", f"          ref: {BASE}\n", "job python checks out"),
    ("plugins", "a failing suite is swallowed", PIPE_EXIT, " || true\n", "green although this failed: python -m pytest"),
    ("plugins", "it runs one file", "compose_plugins/tests \\\n", "compose_plugins/tests/test_version.py \\\n", "job plugins runs"),
    ("plugins", "its failure reads as success", "    name: plugins\n", "    name: plugins\n    continue-on-error: true\n", "continue-on-error"),
    ("plugins", "no limit for the job", "    timeout-minutes: 30\n", "", "job plugins has no timeout-minutes"),
]


def plant(text, old, new):
    assert text.count(old) == 1, "the fault was not planted: its text is not there exactly once"
    return text.replace(old, new)


@pytest.mark.parametrize("old,new,must_say", [f[1:] for f in FAULTS], ids=[f[0] for f in FAULTS])
def test_NEG_a_planted_fault_is_caught(origin, old, new, must_say):
    found = violations(plant(WORKFLOW.read_text(encoding="utf-8"), old, new), origin)
    assert any(must_say in v for v in found), found


@pytest.mark.parametrize("job,old,new,must_say", [(f[0], *f[2:]) for f in JOB_FAULTS], ids=[f"{f[0]}: {f[1]}" for f in JOB_FAULTS])
def test_NEG_a_fault_planted_in_one_job_is_caught(origin, job, old, new, must_say):
    parts = re.split(r"(?m)^(?=  [a-z][a-z0-9-]*:\n)", WORKFLOW.read_text(encoding="utf-8"))
    [i] = [n for n, part in enumerate(parts) if part.startswith(f"  {job}:\n")]
    parts[i] = plant(parts[i], old, new)
    found = violations("".join(parts), origin)
    assert any(must_say in v for v in found), found


# ---- tools/queue_leakcheck.py over a merge commit -------------------------------------------------------------------------

def _negative_control():
    spec = importlib.util.spec_from_file_location("_negctl_for_queue", REPO / "tests" / "leakcheck" / "negative_control.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("where,hit", [(None, None), ("change", "notes.txt:1"), ("pr-text", "pr-text.txt:3"), ("merge-message", "commit-messages.txt")])
def test_the_leak_check_reads_the_whole_merge_group(tmp_path, where, hit):
    """A PR merged onto main, scanned from main's checkout with a SYNTHETIC vocabulary. gitleaks and the negative control are
    stubbed here (they need a download and have their own tests); the term scan and its wiring are the real ones."""
    nc = _negative_control()
    term = nc.SYNTHETIC_VOCAB.splitlines()[1].split("\t")[1]
    text = {w: (f"names {term}" if w == where else "clean") for w in ("change", "pr-text", "merge-message")}
    private, repo = tmp_path / "private", tmp_path / "repo"
    private.mkdir()
    (private / "publish-vocabulary.tsv").write_text(nc.SYNTHETIC_VOCAB)
    (private / "disclosure-denylist.tsv").write_text(nc.SYNTHETIC_DENY)
    shutil.copytree(REPO / "tools", repo / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "tests" / "leakcheck").mkdir(parents=True)
    for stub in (repo / "tools" / "ci_gitleaks.py", repo / "tests" / "leakcheck" / "negative_control.py"):
        stub.write_text("raise SystemExit(0)\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main")
    git(repo, "checkout", "-q", "-b", "change")
    (repo / "notes.txt").write_text(text["change"] + "\n")
    git(repo, "add", "notes.txt")
    git(repo, "commit", "-q", "-m", "a change")
    git(repo, "checkout", "-q", "main")
    tree = git(repo, "rev-parse", "change^{tree}")
    head = git(repo, "commit-tree", tree, "-p", "main", "-p", "change", "-m", f"Merge pull request #7\n\n{text['merge-message']}")
    (tmp_path / "pr.txt").write_text(f"title\n\n{text['pr-text']}\n")
    r = subprocess.run([shutil.which("python3"), "-I", str(repo / "tools" / "queue_leakcheck.py"), "--local-probe", "--head", head, "--pr-text",
                        str(tmp_path / "pr.txt"), "--private-dir", str(private), "--output", str(tmp_path / "out")],
                       cwd=tmp_path, env=clean_env(tmp_path, TMPDIR=str(tmp_path)), capture_output=True, text=True, timeout=120)
    log = r.stdout + r.stderr
    assert r.returncode == (1 if where else 0), log
    assert ("2 commit(s), 1 added or changed path(s)" in log) and (where is None or hit in log), log
    assert term not in log
