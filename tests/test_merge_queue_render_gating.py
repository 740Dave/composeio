"""merge-queue.yml: what may turn the one required check, `merge-gate`, green, and what may reach the self-hosted runner.

`violations(text)` judges a workflow TEXT: it reads the structure (triggers, conditions, needs, permissions, checkouts) and
it RUNS the shell steps that decide, taken from the YAML, under `bash -e` (what Actions uses when a step sets no `shell:`):
  - the gate's `decide` step, over every combination of event, job results and text answer;
  - the leak check's `group` step (event, ref, PR number), over good and hostile refs;
  - its `base` step (the base must be the default branch's tip) and its `fetch` step (the group is exactly one merge of that
    PR), against real git repositories in the test's own folder that stand in for github.com.
The real file must have no violation, and every planted fault must be caught by the rule it breaks. What GitHub itself does
(event payloads, the queue's refs and merge commits, branch rules) is not proven here.
"""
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
                               "RENDER": "${{ needs.render.result }}", "LEAK": "${{ needs.leakcheck.result }}",
                               "TEXT_SAME": "${{ steps.text.outputs.same }}"},
}
SCAN = 'python3 -I tools/queue_leakcheck.py --head "$HEAD_SHA" --pr "$NUMBER" --repo "$REPO" --output "$GITHUB_OUTPUT"'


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
COMBINATIONS = list(itertools.product(EVENTS, RESULTS, RESULTS, RESULTS, TEXTS))
ALLOWED = ({("pull_request", "success", "success", "skipped", t) for t in TEXTS}
           | {("merge_group", "success", "success", "success", "true")})


@functools.lru_cache(maxsize=None)
def passing(decide):
    """-> the set of combinations for which the `decide` step exits 0. Each runs in its own `set -e` subshell of one bash."""
    driver = ("while IFS='|' read -r EVENT SUITE RENDER LEAK TEXT_SAME; do\n"
              '  ( set -e; . "$STEP" ) >/dev/null 2>&1\n  echo $?\ndone\n')
    with tempfile.TemporaryDirectory() as d:
        f = pathlib.Path(d, "decide.sh")
        f.write_text(decide, encoding="utf-8")
        r = subprocess.run([BASH, "-c", driver], input="".join("|".join(c) + "\n" for c in COMBINATIONS), cwd=d,
                           env=clean_env(d, STEP=str(f)), capture_output=True, text=True, timeout=300)
    codes = r.stdout.split()
    assert len(codes) == len(COMBINATIONS), r.stderr
    return frozenset(c for c, rc in zip(COMBINATIONS, codes) if rc == "0")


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
    rc, _, _ = bash_e(script, origin["root"], {**github_env(origin, BASE_SHA="", DEFAULT="main"), "REPO": "owner/unreachable"})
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


def violations(text, origin):
    wf = yaml.safe_load(text)
    jobs, out = wf["jobs"], []

    def rule(ok, msg):
        if not ok:
            out.append(msg)
    on = wf.get("on", wf.get(True))  # YAML 1.1 reads the key `on` as true
    rule(on == {"pull_request": None, "merge_group": {"types": ["checks_requested"]}}, f"triggers are {on}")
    rule(wf.get("permissions") == {}, "the top-level permissions are not empty")
    rule(sorted(jobs) == ["leakcheck", "merge-gate", "render", "render-x86-advisory", "suite"], f"jobs are {sorted(jobs)}")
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
    for k in ("suite", "render"):
        rule("if" not in jobs[k] and not needs(jobs[k]), f"job {k} does not run on both events")
    out += advisory_violations(wf)

    leak, gate = jobs["leakcheck"], jobs["merge-gate"]
    rule(leak.get("if") == ON_GROUP, f"leakcheck runs if {leak.get('if')!r}, not on merge_group only")
    rule(leak.get("outputs") == {"number": NUMBER, "pr_text_sha256": "${{ steps.scan.outputs.pr_text_sha256 }}"}, "leakcheck's outputs changed")
    order = [s.get("id") or s.get("uses", "").split("@")[0] for s in leak["steps"]]
    rule(order == ["group", "base", "actions/checkout", "fetch", "scan"], f"leakcheck's steps are {order}")
    rule(not any("if" in s or "shell" in s for s in leak["steps"]), "a leakcheck step is conditional or sets a shell")
    rule(step(leak, "scan").get("run") == SCAN, "leakcheck's scan is not main's queue_leakcheck.py over the group's head")
    rule(gate.get("name") == "merge-gate" and str(gate.get("if")) == "always()", f"merge-gate: name {gate.get('name')!r}, if {gate.get('if')!r}")
    rule(sorted(needs(gate)) == ["leakcheck", "render", "suite"], f"merge-gate needs {needs(gate)}")
    rule([(s.get("id"), s.get("if")) for s in gate["steps"]] == [(None, ON_GROUP), ("text", ON_GROUP), ("decide", None)],
         "merge-gate's steps or their conditions changed")
    for (job, sid), env in STEP_ENV.items():
        got = step(jobs[job], sid).get("env")
        rule(got == env, f"{job}/{sid} env is {got}")

    got = passing(step(gate, "decide").get("run", "exit 1"))
    rule(got == ALLOWED, f"merge-gate's decision: {len(got - ALLOWED)} combination(s) wrongly green, e.g. {sorted(got - ALLOWED)[:2]}; "
                         f"{len(ALLOWED - got)} wrongly red")
    out += group_step_faults(step(leak, "group").get("run", "exit 1"))
    out += base_step_faults(step(leak, "base").get("run", "exit 1"), origin)
    out += fetch_step_faults(step(leak, "fetch").get("run", "exit 1"), origin)
    return out


def test_the_workflow_has_no_violation(origin):
    assert violations(WORKFLOW.read_text(encoding="utf-8"), origin) == []


def test_the_gate_passes_only_the_allowed_combinations():
    got = passing(step(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["merge-gate"], "decide")["run"])
    assert len(COMBINATIONS) == 6 * 5 * 5 * 5 * 5
    assert got == ALLOWED and len(got) == 6


# (name, text to replace, replacement, what the caught violation must say)
FAULTS = [
    ("skipped leakcheck accepted on merge_group", '[ "$LEAK" = success ] && [ "$TEXT_SAME" = true ]', '[ "$LEAK" != failure ] && [ "$TEXT_SAME" = true ]', "wrongly green"),
    ("changed PR text accepted", '[ "$LEAK" = success ] && [ "$TEXT_SAME" = true ]', '[ "$LEAK" = success ]', "wrongly green"),
    ("render not read on merge_group", '[ "$RENDER" = success ] && [ "$LEAK" = success ]', '[ "$LEAK" = success ]', "wrongly green"),
    ("any event judged as pull_request", "            pull_request)\n", "            *)\n", "wrongly green"),
    ("the verdict is printed, not returned", '          test "$verdict" = GREEN\n', "", "wrongly green"),
    ("leakcheck dropped from needs", "needs: [suite, render, leakcheck]", "needs: [suite, render]", "merge-gate needs"),
    ("the advisory job in needs", "needs: [suite, render, leakcheck]", "needs: [suite, render, leakcheck, render-x86-advisory]", "needs the advisory job"),
    ("the gate can be skipped (GitHub reads that as passed)", "if: always()", "if: success()", "merge-gate: name"),
    ("the gate reads the wrong job", "LEAK: ${{ needs.leakcheck.result }}", "LEAK: ${{ needs.suite.result }}", "merge-gate/decide env"),
    ("leakcheck's failure reads as success", "    name: leakcheck\n", "    name: leakcheck\n    continue-on-error: true\n", "continue-on-error"),
    ("leakcheck runs on pull_request too", f"    name: leakcheck\n    if: {ON_GROUP}\n", "    name: leakcheck\n", "not on merge_group only"),
    ("the event check removed", '          if [ "$EVENT" != merge_group ]; then refuse "the event is not merge_group"; fi\n', "", "accepted event 'push'"),
    ("the ref check removed", '          if [ "$rest" = "$REF" ]; then refuse "the ref is not under the default branch\'s merge queue"; fi\n', "", "group step: accepted"),
    ("a loose PR number", "shape='^pr-([1-9][0-9]{0,8})-[0-9a-f]{40}$'", "shape='^pr-(.+)-'", "group step: accepted"),
    ("the ref evaluated as shell", 'rest="${REF#"$prefix"}"', 'eval "rest=${REF#"$prefix"}"', "a ref's text was executed"),
    ("leakcheck checks out the head in place of the base", f"          ref: {BASE}\n          persist-credentials: false\n          fetch-depth: 0\n",
     f"          ref: {HEAD}\n          persist-credentials: false\n          fetch-depth: 0\n", "job leakcheck checks out"),
    ("the base need not be main's tip", 'if [ "$tip" != "$BASE_SHA" ]; then', 'if [ -z "$tip" ]; then', "another queued group's head"),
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


@pytest.mark.parametrize("old,new,must_say", [f[1:] for f in FAULTS], ids=[f[0] for f in FAULTS])
def test_NEG_a_planted_fault_is_caught(origin, old, new, must_say):
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count(old) == 1, "the fault was not planted: its text is not in the workflow exactly once"
    found = violations(text.replace(old, new), origin)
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
