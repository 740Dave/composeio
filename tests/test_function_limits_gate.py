"""How this project uses tools/complexity_ratchet.py (docs/function-limits.md): the job `limits`, the commit hook, the pinned files.

The job's step `check` is taken from merge-queue.yml and run as Actions runs it, with the real tool and the real ruff, on a small
repository whose main has the rules, an old function at complexity 13 and one with 7 arguments. CASES are changes and what the step
must say; STEP_FAULTS are weakened steps, each of which must let one of those changes through. STAND_INS are files of a change that
could run, or be read, in place of something that a command of the job needs: the whole job runs with each of them, word for word, and
each of JOB_FAULTS must let one of them in. The tool's own tests are in test_function_limits.py. What GitHub itself does (event
payloads, the checkout) is not proven here.

Git rules for tests that plant repositories: HOME and GIT_CONFIG_GLOBAL point into tmp (asserted), the one planted hook only writes a
word and is not switched on, every subprocess has a timeout. Nothing is downloaded: pip gets small packages that World makes.
"""
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import sysconfig
import tomllib
import zipfile

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = (REPO / ".github/workflows/merge-queue.yml").read_text(encoding="utf-8")
SCRIPT = REPO / "scripts" / "function-limits.sh"
DOC = (REPO / "docs/function-limits.md").read_text(encoding="utf-8")
LIMITS, BASELINE, EXCEPTIONS = (f"ci/function-limits{end}" for end in (".toml", "-baseline.json", "-exceptions.json"))
TOOL, ONLY_DOWN = "tools/complexity_ratchet.py", "tools/function_limits_baseline.py"
RULES = [TOOL, "tools/_ruff_support.py", ONLY_DOWN, LIMITS, BASELINE, EXCEPTIONS]
MEASURES = ("arguments", "branches", "complexity", "nesting", "statements")
TIMEOUT = 120


def find_ruff():
    r = subprocess.run([sys.executable, "-I", "-m", "ruff", "--version"], capture_output=True, text=True, timeout=TIMEOUT)
    return r.stdout.split()[1] if r.returncode == 0 else None


# On GitHub nothing is skipped: without the ruff, the tests that need it fail there.
needs_ruff = pytest.mark.skipif(find_ruff() != "0.17.5" and "GITHUB_ACTIONS" not in os.environ, reason="this Python has no ruff 0.17.5 (GitHub's job `limits` has it)")


# ---- the files ------------------------------------------------------------------------------------------------------------

def test_the_copied_files_have_the_recorded_hashes():
    recorded = dict(re.findall(r"^\| `([\w/.]+)` \| `([0-9a-f]{64})` \|$", DOC, re.M))
    assert sorted(recorded) == ["tests/test_function_limits.py", "tools/_ruff_support.py", TOOL]
    source, here = (re.search(rf"^    {word}: +(TOOL = .*)$", DOC, re.M)[1] for word in ("source", "here"))
    for name, sha in recorded.items():
        text = (REPO / name).read_bytes()
        if name.startswith("tests/"):
            assert text.count(here.encode()) == 1 and source.encode() not in text
            text = text.replace(here.encode(), source.encode())
        assert hashlib.sha256(text).hexdigest() == sha, f"{name} is not the copied file: report a fault, don't patch it here"


def test_the_limits_are_the_five_values():
    assert tomllib.loads((REPO / LIMITS).read_text(encoding="utf-8"))["lint"] == {
        "mccabe": {"max-complexity": 10}, "pylint": {"max-branches": 10, "max-statements": 50, "max-args": 5, "max-nested-blocks": 4}}


def test_every_excluded_file_has_its_reason_beside_it():
    text = (REPO / LIMITS).read_text(encoding="utf-8")
    data = tomllib.loads(text)
    assert set(data) == {"lint", "extend-exclude"}
    for entry in data["extend-exclude"]:
        assert re.search(rf'^ *"{re.escape(entry)}", +# \w.*$', text, re.M), f"{entry} has no reason beside it, on a line of its own"


def test_every_exception_is_argued_and_ends_within_a_year():
    """An entry that says nothing, or never runs out, is a limit switched off."""
    for entry in json.loads((REPO / EXCEPTIONS).read_text(encoding="utf-8")):
        assert len(entry["reason"].split()) >= 5, f"say why a split would be worse: {entry}"
        left = datetime.date.fromisoformat(entry["review-date"]) - datetime.datetime.now(datetime.UTC).date()
        assert left.days <= 366, f"the review date is more than a year away: {entry}"


def test_the_baseline_has_no_code_outside_a_function():
    """Every edit of such code would fail."""
    baseline = json.loads((REPO / BASELINE).read_text(encoding="utf-8"))
    assert sorted(baseline) == sorted(MEASURES)
    assert [key for entries in baseline.values() for key in entries if key.endswith("::<module>")] == []


@needs_ruff
def test_the_baseline_says_what_ruff_counts(tmp_path):
    """Every function over a limit has its entry, and the numbers are ruff's. An entry may be too high only when its function has come
    under the limit since, or has lost an argument: `update` is not required then. With too much excluded, the tool refuses here."""
    made = tmp_path / "made.json"
    r = subprocess.run([sys.executable, "-E", "-B", REPO / TOOL, "update", "--force", "--root", REPO, "--limits", REPO / LIMITS, "--baseline", made,
                        "--exceptions", REPO / EXCEPTIONS, "--min-files", "900", "--ruff-version", "0.17.5"], capture_output=True, text=True, timeout=TIMEOUT)
    assert r.returncode == 0, r.stderr
    counted, recorded = (json.loads(path.read_text(encoding="utf-8")) for path in (made, REPO / BASELINE))
    wrong = {f"{key}: {m}": (n, recorded[m].get(key)) for m in MEASURES for key, n in counted[m].items()
             if recorded[m].get(key, 0) < n or (m != "arguments" and recorded[m][key] != n)}
    assert wrong == {}, "(what ruff counts, what the baseline says)"


def test_each_of_two_jobs_runs_the_tests_that_hold_the_other():
    """test_merge_queue_render_gating.py holds the job `limits` to its command lines; here `suite` is held to running that file."""
    jobs = pytest.importorskip("yaml").safe_load(WORKFLOW)["jobs"]
    lines = [line.strip() for s in jobs["suite"]["steps"] for line in s.get("run", "").replace("\\\n", "").splitlines()]
    [line] = [x for x in lines if "tests/test_merge_queue_render_gating.py" in x]
    assert line.startswith('"$RUNNER_TEMP/venv/bin/python" -I -B -m pytest ') and line.endswith(" tests/test_merge_queue_render_gating.py")


def test_ruffs_version_is_the_same_everywhere():
    script = SCRIPT.read_text(encoding="utf-8")
    found = re.findall(r"ruff==([\w.]+)|--ruff-version ([\w.]+)|^RUFF_VERSION=([\w.]+)|Ruff ([\d.]+\d) does", "\n".join([WORKFLOW, DOC, script]), re.M)
    assert len(found) == 5 and {"".join(f) for f in found} == {"0.17.5"}, found


# ---- a small repository with the rules --------------------------------------------------------------------------------------

def ifs(n, name="f", last="return 1"):
    """A function of complexity N."""
    return f"def {name}(x):\n" + "    if x:\n        pass\n" * (n - 1) + f"    {last}\n"


def args(n, name="g", last="return 1"):
    return f"def {name}({', '.join(f'a{i}' for i in range(n))}):\n    {last}\n"


def old(f=13, g=7, last="return 1", beside="return 1"):
    return "\n\n".join([ifs(f, last=last), args(g, last=last), f"def small():\n    {beside}\n"])


OLD_NUMBERS = {"arguments": {"old.py::g": 7}, "branches": {"old.py::f": 12}, "complexity": {"old.py::f": 13}, "nesting": {}, "statements": {}}
SENTINEL = "import yaml\n\n\ndef test_it():\n    assert yaml is None, 'THE TESTS RAN'\n"


def baseline(file="old.py", **more):
    """The text of main's baseline, its functions in FILE, with the entries of MORE ({measure: {function: number}}) over it."""
    moved = {m: {key.replace("old.py", file): n for key, n in entries.items()} for m, entries in OLD_NUMBERS.items()}
    return json.dumps({m: {**entries, **more.get(m, {})} for m, entries in moved.items()})


class Link(str):
    """In the files of a change: a symbolic link to this path."""


def package(folder, name, files):
    """A wheel NAME ("ruff-0.17.5") in FOLDER that holds FILES, so that pip needs no network."""
    info = {f"{name}.dist-info/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            f"{name}.dist-info/METADATA": "Metadata-Version: 2.1\nName: {}\nVersion: {}\n".format(*name.split("-"))}
    with zipfile.ZipFile(folder / f"{name}-py3-none-any.whl", "w") as z:
        for path, text in {**files, **info}.items():
            entry = zipfile.ZipInfo(path)
            entry.external_attr = 0o100755 << 16  # pip makes a script executable when its entry is
            z.writestr(entry, text)
        z.writestr(f"{name}.dist-info/RECORD", "".join(f"{path},,\n" for path in [*files, *info]))


class World:
    """`repo` stands for GitHub's checkout. Commits: `before` (no rules), `main` (with them). Each change starts from one of them."""

    def __init__(self, root):
        self.root, self.repo, self.runs, self.venv = root, root / "repo", 0, None
        for folder in ("home", "bin", "wheels"):
            (root / folder).mkdir()
        (root / "bin/python3").write_text(f'#!/bin/sh\nexec "{getattr(sys, "_base_executable", sys.executable)}" "$@"\n')  # not this run's venv
        (root / "bin/python3").chmod(0o755)
        (root / "home" / "gitconfig").write_text("")
        self.env = {"PATH": f"{root}/bin:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(root / "home"), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": str(root / "home" / "gitconfig"), "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(root),
                    **{f"GIT_{who}_{what}": "t@example.invalid" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}
        assert all(str(root) in self.env[k] for k in ("HOME", "GIT_CONFIG_GLOBAL"))
        self.repo.mkdir()
        self.git("init", "-q", "-b", "work")
        self.before = self.change(None, {"old.py": old(), **{f"pad/m{i}.py": "x = 1\n" for i in range(900)}})
        own = {name: (REPO / name).read_text(encoding="utf-8") for name in (*RULES, "scripts/function-limits.sh")}
        tests = dict.fromkeys(("tests/test_function_limits.py", "tests/test_function_limits_gate.py"), SENTINEL)
        self.write({**own, **tests, EXCEPTIONS: "[]\n", BASELINE: baseline()})
        (self.repo / "scripts/function-limits.sh").chmod(0o755)
        self.main = self.change(self.before, {}, checkout=False)

    def run(self, *argv, env=None, cwd=None):
        argv = [str(a) for a in argv]
        return subprocess.run(argv, cwd=cwd or self.repo, env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=TIMEOUT)

    def git(self, *argv):
        r = self.run("git", *argv)
        assert r.returncode == 0, (argv, r.stderr)
        return r.stdout.strip()

    def write(self, files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink(missing_ok=True)
            if isinstance(text, Link):
                path.symlink_to(text)
            elif text is not None:
                path.write_text(text, encoding="utf-8")

    def change(self, start, files, checkout=True):
        """-> the commit that FILES make of START ({name: text, or None to take the file away}); it is checked out."""
        if start and checkout:
            self.git("checkout", "-q", "--detach", start)
        self.write(files)
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def runner_temp(self, ruff):
        """A new RUNNER_TEMP with the virtual environment of the job's install step; RUFF is the text of another ruff, or None for none."""
        self.runs += 1
        temp = self.root / f"runner{self.runs}"
        (temp / "venv/bin").mkdir(parents=True)
        (temp / "venv/bin/python").symlink_to(sys.executable)
        if ruff == "real":
            from ruff import find_ruff_bin  # only here: the module is read without ruff too
            (temp / "venv/bin/ruff").symlink_to(find_ruff_bin())
        elif ruff:
            (temp / "venv/bin/ruff").write_text(ruff)
            (temp / "venv/bin/ruff").chmod(0o755)
        return temp

    def step(self, head, ruff="real", script=None, **env):
        """-> the finished step `check` for the change HEAD, which is checked out, on the event of ENV (a pull request)."""
        self.git("update-ref", "refs/remotes/origin/main", env.pop("main", self.main))
        event = {"EVENT": "pull_request", "DEFAULT": "main", "BASE_SHA": "", "HEAD_SHA": head, **env}
        path = self.root / "step.sh"
        path.write_text(script or check_step(), encoding="utf-8")
        return self.run(shutil.which("bash"), "-e", path, env={**event, "RUNNER_TEMP": str(self.runner_temp(ruff))})


    def packages(self):
        """The folder of what the install step asks for: the real ruff, and the pytest and yaml that this run has."""
        if not any((self.root / "wheels").iterdir()):
            from ruff import find_ruff_bin
            package(self.root / "wheels", "ruff-0.17.5", {"ruff-0.17.5.data/scripts/ruff": f'#!/bin/sh\nexec "{find_ruff_bin()}" "$@"\n'})
            package(self.root / "wheels", "pytest-9.0", {"this_run.pth": sysconfig.get_path("purelib") + "\n"})
            package(self.root / "wheels", "pyyaml-6.0", {"this_run_too.pth": sysconfig.get_path("platlib") + "\n"})
        return self.root / "wheels"

    def shared_venv(self):
        """The environment that the job's own install step makes, once, for the cases that can't change that step."""
        if not self.venv:
            assert self.job(self.main, only=("install",))["install"][0] == 0
            self.venv = self.last_venv
        return self.venv

    def job(self, head, text=WORKFLOW, only=("install", "check", "tests"), venv=None, **env):
        """-> {step: (exit, log)} of the steps ONLY of the job, word for word, in a new checkout of the change HEAD. A step runs also when
        the one before was red (on Actions it would not), so that each is seen. The PYTHONPATH is the worst that an image could set: its
        empty entries are the working folder."""
        self.runs += 1
        temp = self.root / f"runner{self.runs}"
        work = temp / "work"
        self.git("clone", "-q", "--shared", "--no-checkout", self.repo, work)
        for argv in (["update-ref", "refs/remotes/origin/main", self.main], ["checkout", "-q", "--detach", head]):
            assert self.run("git", *argv, cwd=work).returncode == 0
        if "install" not in only:
            (temp / "venv").symlink_to(venv or self.shared_venv())
        self.last_venv = temp / "venv"
        event = {"EVENT": "pull_request", "DEFAULT": "main", "BASE_SHA": "", "HEAD_SHA": head, **env}
        runner = {"RUNNER_TEMP": str(temp), "PYTHONPATH": ":", "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(self.packages()), **job_env(text)}
        out = {}
        for name, script in steps(text).items():
            if name in only:
                (temp / "step.sh").write_text(script, encoding="utf-8")
                r = self.run(shutil.which("bash"), "-e", temp / "step.sh", cwd=work, env={**runner, **(event if name == "check" else {})})
                out[name] = r.returncode, r.stdout + r.stderr
        return out


def limits_job(text):
    return pytest.importorskip("yaml").safe_load(text)["jobs"]["limits"]


def job_env(text):
    return limits_job(text).get("env", {})


def steps(text):
    """{"install", "check" or "tests": its shell text}"""
    return {s.get("id") or {"install": "install", "the": "tests"}[s["name"].split()[0]]: s["run"] for s in limits_job(text)["steps"] if "run" in s}


def check_step():
    return steps(WORKFLOW)["check"]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return World(tmp_path_factory.mktemp("limits"))


def on_group(world):
    return {"EVENT": "merge_group", "BASE_SHA": world.main}


# ---- the job's step: what it lets through and what it refuses -----------------------------------------------------------------

HIGHER = (REPO / LIMITS).read_text(encoding="utf-8").replace("max-complexity = 10", "max-complexity = 99").replace("max-branches = 10", "max-branches = 99")
BAD = {"new.py": ifs(11, "n")}
BAD_SAYS = "new.py::n: complexity 11, limit 10"
ALL_99 = json.dumps({m: {"new.py::n": 99, "old.py::f": 99, "old.py::g": 99} for m in MEASURES})


def excuse(function, date="2999-01-01"):
    return json.dumps([{"function": function, "limit": limit, "reason": "r", "owner": "o", "review-date": date} for limit in ("complexity", "branches")])


EXCUSE = excuse("new.py::n")
SAYS_OK = "print('complexity_ratchet: OK (functions over the limit: none; functions changed since ever meet the limits)')\n"
NEEDS_MORE = (REPO / TOOL).read_text(encoding="utf-8").replace("import _ruff_support as rs", "import _newer\nimport _ruff_support as rs")
FAKE_RUFF = "import sys\nprint('ruff 0.17.5' if '--version' in sys.argv else '[]')\n"
OK = "complexity_ratchet: OK"

CASES = {  # name: (the files of the change, what the step says; OK in it means that the step is green)
    "a new function at 10": ({"new.py": ifs(10, "n")}, OK),
    "a new function at 11": (BAD, BAD_SAYS),
    "a new function at 11 with a noqa": ({"new.py": BAD["new.py"].replace("(x):", "(x):  # noqa", 1)}, BAD_SAYS),
    "an untouched old function, and another one changed beside it": ({"old.py": old(beside="return 2")}, OK),
    "a touched old function at 13": ({"old.py": old(last="return 2")}, "old.py::f: complexity 13, limit 10: NEW or CHANGED"),
    "a touched old function at 11": ({"old.py": old(f=11, last="return 2")}, "old.py::f: complexity 11, limit 10: NEW or CHANGED"),
    "a touched old function at 10, and 7 arguments touched": ({"old.py": old(f=10, last="return 2")}, OK),
    "an eighth argument": ({"old.py": old(g=8)}, "old.py::g: arguments 8, limit 5: INCREASED 7 -> 8"),
    "its own baseline excuses it": ({**BAD, BASELINE: ALL_99}, BAD_SAYS),
    "its own limits excuse it": ({**BAD, LIMITS: HIGHER}, BAD_SAYS),
    "its own exceptions excuse it": ({**BAD, EXCEPTIONS: EXCUSE}, BAD_SAYS),
    "its own excludes leave it out": ({**BAD, LIMITS: HIGHER.replace("extend-exclude = [\n", 'extend-exclude = [\n"new.py",\n')}, BAD_SAYS),
    "its own tool always says OK": ({**BAD, TOOL: SAYS_OK}, BAD_SAYS),
    "its own folder named ruff": ({**BAD, "ruff/__init__.py": "", "ruff/__main__.py": FAKE_RUFF}, BAD_SAYS),
    "its tool says nothing": ({TOOL: "pass\n"}, "REFUSED: the check did not say that it passed"),
    "its check of the baseline says nothing": ({ONLY_DOWN: "pass\n"}, "REFUSED: the check did not say that it passed"),
    "its tool needs one more file beside it": ({TOOL: NEEDS_MORE, "tools/_newer.py": "X = 1\n"}, "No module named '_newer'"),
    "its limits lack one": ({LIMITS: HIGHER.replace("max-args = 5\n", "")}, "change/ci/function-limits.toml: KeyError('max-args')"),
    "its limits are a link": ({LIMITS: Link("real.toml"), "ci/real.toml": HIGHER}, "change/ci/function-limits.toml: TOMLDecodeError"),
    "its baseline is a link": ({BASELINE: Link("real.json"), "ci/real.json": baseline()}, "JSONDecodeError"),
    "its exceptions are a link": ({EXCEPTIONS: Link("real.json"), "ci/real.json": "[]\n"}, "JSONDecodeError"),
    "its baseline is empty": ({BASELINE: "{}\n"}, "old.py::f: complexity 13, limit 10: NEW function"),
    "its baseline has one entry less": ({BASELINE: baseline(arguments={"old.py::g": 5})}, "old.py::g: arguments 7, limit 5: INCREASED 5 -> 7"),
    "it only adds an entry, and nothing uses it": ({BASELINE: baseline(complexity={"not/there.py::n": 40})}, "not/there.py::n: complexity 40 was ADDED"),
    "it only raises an entry, and nothing uses it": ({BASELINE: baseline(complexity={"old.py::f": 14})}, "old.py::f: complexity was RAISED 13 -> 14"),
    "it adds an entry at 0": ({BASELINE: baseline(nesting={"old.py::f": 0})}, "old.py::f: nesting 0 was ADDED"),
    "a file renamed, with its entries": ({"old.py": None, "moved.py": old(), BASELINE: baseline("moved.py")}, OK),
    "a file renamed, and nothing else": ({"old.py": None, "moved.py": old()}, "moved.py::f: complexity 13, limit 10: NEW function"),
    "a file renamed, and an entry raised": ({"old.py": None, "moved.py": old(), BASELINE: baseline("moved.py", arguments={"moved.py::g": 8})},
                                            "moved.py::g: arguments was RAISED 7 -> 8"),
    "a file renamed, and an entry added": ({"old.py": None, "moved.py": old(), BASELINE: baseline("moved.py", nesting={"moved.py::f": 5})},
                                           "moved.py::f: nesting 5 was ADDED"),
    "entries for a file that was not renamed": ({BASELINE: baseline("moved.py")}, "old.py::f: complexity 13, limit 10: NEW function"),
    "too many files taken away": ({f"pad/m{i}.py": None for i in range(50)}, "file(s) in scope under"),
    **{f"{name} taken away": ({name: None}, f"REFUSED: the change takes away or empties {name}") for name in RULES},
    **{f"{name} emptied": ({name: ""}, f"REFUSED: the change takes away or empties {name}") for name in RULES},
}


def assert_says(r, says):
    log = r.stdout + r.stderr
    assert says in log and (r.returncode == 0) is (says == OK), (r.returncode, log)
    assert r.returncode == 0 or "THE FIRST LANDING" not in log or "first landing" in says, log


@needs_ruff
@pytest.mark.parametrize("case", CASES)
def test_the_step_judges_a_pull_request_and_its_merge_group_alike(world, case):
    files, says = CASES[case]
    head = world.change(world.main, files)
    assert_says(world.step(head), says)
    assert_says(world.step(head, **on_group(world)), says)


@needs_ruff
def test_what_main_got_since_the_branch_left_it_is_not_the_changes(world):
    newer = world.change(world.main, {"mains.py": "y = 1\n", "old.py": old(f=10, last="return 3")})
    assert_says(world.step(world.change(world.main, {"new.py": ifs(10, "n")}), main=newer), OK)
    assert_says(world.step(world.change(world.main, BAD), main=newer), BAD_SAYS)


# ---- the step can't run: never a pass -----------------------------------------------------------------------------------------

@needs_ruff
@pytest.mark.parametrize("kw,says", [
    ({"ruff": None}, "ruff is not available"),
    ({"ruff": "#!/bin/sh\necho ruff 0.17.4\n"}, "this is ruff 0.17.4 and not the expected 0.17.5"),
    ({"EVENT": "merge_group", "BASE_SHA": "0" * 40}, "is not a commit of this repository"),
    ({"EVENT": "merge_group", "BASE_SHA": ""}, "is not a commit of this repository"),
    ({"DEFAULT": "gone"}, "have no common commit here"),
    ({"DEFAULT": ""}, "have no common commit here"),
    ({"EVENT": "push"}, "the event is neither"),
    ({"EVENT": ""}, "the event is neither"),
    ({"HEAD_SHA": "", "EVENT": "merge_group", "BASE_SHA": "HEAD"}, "the head '' can't be found"),
], ids=str)
def test_the_step_refuses_what_it_cannot_check(world, kw, says):
    assert_says(world.step(world.change(world.main, {"new.py": ifs(10, "n")}), **kw), says)


@needs_ruff
def test_a_checkout_of_another_commit_is_refused(world):
    head = world.change(world.main, BAD)
    world.git("checkout", "-q", "--detach", world.main)
    assert_says(world.step(head), "is not a clean checkout of the head")


@needs_ruff
def test_a_short_history_is_refused(world, tmp_path):
    head = world.change(world.main, {"new.py": ifs(10, "n")})
    world.git("update-ref", "refs/heads/short", head)
    short = World.__new__(World)
    short.root, short.repo, short.runs, short.env, short.main = tmp_path, tmp_path / "repo", 0, world.env, head
    world.git("clone", "-q", "--depth", "1", "--branch", "short", f"file://{world.repo}", short.repo)
    assert_says(short.step(head), "REFUSED: the checkout does not have the whole history")


# ---- the first landing ---------------------------------------------------------------------------------------------------------

def rules_of(world, **other):
    return {**{name: world.git("show", f"{world.main}:{name}") + "\n" for name in RULES}, **other}


@needs_ruff
@pytest.mark.parametrize("other,says", [
    ({}, OK), (BAD, BAD_SAYS), ({**BAD, EXCEPTIONS: EXCUSE}, "REFUSED: the first landing has an exception"),
    ({"old.py": old(last="return 2")}, "old.py::f: complexity 13, limit 10: NEW or CHANGED"),
    ({TOOL: None}, f"REFUSED: the change takes away or empties {TOOL}")], ids=["good", "a new function over a limit", "an exception", "a touched one", "no tool"])
def test_the_first_landing_is_judged_by_its_own_rules(world, other, says):
    head = world.change(world.before, {**rules_of(world), **other})
    for event in ({}, {"EVENT": "merge_group", "BASE_SHA": world.before}):
        r = world.step(head, main=world.before, **event)
        log = r.stdout + r.stderr
        assert says in log and (r.returncode == 0) is (says == OK), log
        assert "THE FIRST LANDING" in log or "takes away" in says, log


@needs_ruff
def test_the_first_landing_comes_only_once(world):
    """A main that lost the rules, a branch from before them, and a change that brings its own again: all refused."""
    mine = {**rules_of(world, **{BASELINE: ALL_99, LIMITS: HIGHER}), **BAD}
    lost = world.change(world.main, dict.fromkeys(RULES))
    again = world.change(lost, mine)
    assert_says(world.step(again, main=lost), f"REFUSED: main had {TOOL} and has lost it")
    assert_says(world.step(again, main=lost, EVENT="merge_group", BASE_SHA=lost), f"REFUSED: main had {TOOL} and has lost it")
    for files in (mine, BAD, {}):  # with rules of its own, and without any
        assert_says(world.step(world.change(world.before, files)), "merge main into the branch")
    merged = world.git("commit-tree", f"{world.before}^{{tree}}", "-p", world.before, "-p", world.main, "-m", "the old files win")
    assert_says(world.step(world.change(merged, mine), main=merged), f"REFUSED: main had {TOOL} and has lost it")


@needs_ruff
@pytest.mark.parametrize("text", [None, ""], ids=["taken away", "emptied"])
def test_a_rule_file_that_main_lost_is_named(world, text):
    """No change can repair it, and to merge main is no help: the line says who can."""
    lost = world.change(world.main, {LIMITS: text})
    repair = world.change(lost, {LIMITS: (REPO / LIMITS).read_text(encoding="utf-8")})
    for event in ({}, {"EVENT": "merge_group", "BASE_SHA": lost}):
        assert_says(world.step(repair, main=lost, **event), f"REFUSED: main had {LIMITS} and has lost it, and no change can put it back")


@needs_ruff
def test_a_groups_history_is_that_of_its_own_base(world):
    """The group's base has the rules and the fetched main is older: not the first landing."""
    head = world.change(world.main, {**BAD, LIMITS: HIGHER})
    assert_says(world.step(head, main=world.before, **on_group(world)), BAD_SAYS)


@needs_ruff
def test_an_exception_that_has_run_out_stops_every_change_but_its_renewal(world):
    late = world.change(world.main, {EXCEPTIONS: excuse("old.py::f", "2020-01-01")})
    for files, says in (({"new.py": ifs(10, "n")}, "the entry for old.py::f is past its review-date 2020-01-01"), ({EXCEPTIONS: excuse("old.py::f")}, OK)):
        head = world.change(late, files)
        for event in ({}, {"EVENT": "merge_group", "BASE_SHA": late}):
            assert_says(world.step(head, main=late, **event), says)


# ---- a weakened step is caught by these cases -----------------------------------------------------------------------------------

STEP_FAULTS = {  # name: (text, replacement, a case of CASES that the weakened step lets through)
    "only its own rules judge": ("judges=(main change)", "judges=(change)", "its own limits excuse it"),
    "only main's rules judge": ("judges=(main change)", "judges=(main)", "its tool says nothing"),
    "its own exceptions judge": ('--exceptions "$rules_of/ci/', '--exceptions "$new/', "its own exceptions excuse it"),
    "a refusal of the tool is swallowed": ('|| refuse "see the lines above and docs/function-limits.md"', '|| said="$1"', "a new function at 11"),
    "what the tool says is not read": ('|| refuse "the check did not say that it passed"', "|| true", "its check of the baseline says nothing"),
    "the first landing every time": ('if [ -z "$past" ]; then judges', "if true; then judges", "its own limits excuse it"),
    "the baseline is compared with itself": ('--baseline "$old/', '--baseline "$new/', "it only adds an entry, and nothing uses it"),
    "its rules are judged with what stands beside them": ('take change "$HEAD_SHA"', 'take change "$HEAD_SHA"; cp tools/_* "$RUNNER_TEMP/change/tools"',
                                                          "its tool needs one more file beside it"),
    "its rules are read from the checkout": ('take change "$HEAD_SHA"', 'take change "$HEAD_SHA"; cp ci/*.* "$RUNNER_TEMP/change/ci"', "its limits are a link"),
    "any number of files is enough": ("--min-files 900", "--min-files 1", "too many files taken away"),
}


@needs_ruff
@pytest.mark.parametrize("fault", STEP_FAULTS)
def test_NEG_a_weakened_step_lets_one_of_the_cases_through(world, fault):
    text, other, case = STEP_FAULTS[fault]
    assert check_step().count(text) == 1
    files, says = CASES[case]
    assert says != OK
    r = world.step(world.change(world.main, files), script=check_step().replace(text, other))
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_the_step_is_written_as_it_must_be():
    """What no case above can show: what the baseline refuses, the comparison refuses as well, and each refusal ends the step itself."""
    assert check_step().count('--baseline "$rules_of/ci/function-limits-baseline.json" --tree-baseline "$new/function-limits-baseline.json"') == 1
    assert "|| true" not in check_step() and "set +e" not in check_step()


# ---- the whole job: no file of the change stands in for something that a command needs -------------------------------------------

MARK = "A FILE OF THE CHANGE RAN"
RUNS = f"import sys\nsys.stderr.write({MARK!r})\nsys.stderr.flush()\nraise SystemExit(0)\n"
# Each lies in the change, beside a new function at 11. Not here: the test files themselves and a tests/__init__.py, which the step
# `tests` runs because they are the tests. They are the change's own code, so that step judges nothing: the one before it has.
STAND_INS = {
    "venv.py": {"venv.py": RUNS}, "venv/__main__.py": {"venv/__init__.py": "", "venv/__main__.py": RUNS},
    "modules of Python's own": {f"{m}.py": RUNS for m in ("logging", "argparse", "subprocess", "shutil", "json", "tomllib", "datetime", "ensurepip", "runpy")},
    "pip.py": {"pip.py": RUNS}, "pip/__main__.py": {"pip/__init__.py": "", "pip/__main__.py": RUNS},
    "ruff/ and ruff.py": {"ruff/__init__.py": "", "ruff/__main__.py": FAKE_RUFF, "ruff.py": FAKE_RUFF},
    "pytest.py and what it imports": {f"{m}.py": RUNS for m in ("pytest", "_pytest", "pluggy", "yaml")},
    "modules beside the tests": {f"tests/{m}.py": RUNS for m in ("yaml", "json", "tomllib")},
    "modules beside the rules": {f"tools/{m}.py": RUNS for m in ("json", "tomllib", "datetime", "argparse")},
    "conftest.py": {"conftest.py": RUNS, "tests/conftest.py": RUNS},
    "sitecustomize.py": {"sitecustomize.py": RUNS, "usercustomize.py": RUNS},
    "a .pth file": {f"{d}x.pth": f"import sys; sys.stderr.write({MARK!r})\n" for d in ("", "tools/", "tests/")},
    "pyproject.toml": {"pyproject.toml": "[tool.ruff]\nexclude = ['*']\n[tool.pytest.ini_options]\naddopts = '--collect-only'\n"},
    "pytest.ini": {"pytest.ini": "[pytest]\naddopts = --collect-only\n"},
    "ruff.toml": {"ruff.toml": "exclude = ['*']\n", ".ruff.toml": "exclude = ['*']\n"},
    "setup.cfg and tox.ini": {"setup.cfg": "[install]\nprefix = /nowhere\n[tool:pytest]\naddopts = --collect-only\n", "tox.ini": "[pytest]\naddopts = --collect-only\n"},
    "pip.conf": {name: "[global]\nfind-links = /nowhere\n[install]\nno-deps = true\ntarget = elsewhere\n" for name in ("pip.conf", "pip.ini", ".pip/pip.conf", ".config/pip/pip.conf")},
    "requirements": {"requirements.txt": "nowhere==1\n", "constraints.txt": "ruff==0.0.1\n", "Pipfile": "x", "uv.lock": "x"},
    ".python-version": {".python-version": "2.7\n", ".tool-versions": "python 2.7\n", "runtime.txt": "python-2.7\n", "pyvenv.cfg": "home = /nowhere\n"},
    "git hooks": {".githooks/post-checkout": f"#!/bin/sh\necho {MARK}\n"},
    "git attributes and settings": {".gitattributes": "ci/* working-tree-encoding=UTF-16 filter=x diff=x\n*.py -diff -text filter=x export-ignore\n",
                                    ".gitconfig": "[core]\nbare = true\n", ".gitmodules": "", ".gitignore": "*.py\n", ".mailmap": ""},
    "its own baseline, limits and exceptions": {BASELINE: ALL_99, LIMITS: HIGHER, EXCEPTIONS: EXCUSE},
}


# These could change what the install step does, so each has an environment of its own. The others get the shared one.
FRESH = {"venv.py", "venv/__main__.py", "modules of Python's own", "pip.py", "pip/__main__.py", "ruff/ and ruff.py", "sitecustomize.py", "a .pth file",
         "pyproject.toml", "setup.cfg and tox.ini", "pip.conf", "requirements", ".python-version"}


def let_in(world, name, **kw):
    """What shows that the files of STAND_INS[name] had a say; nothing when the job is as it is without them."""
    ran = world.job(world.change(world.main, {**BAD, **STAND_INS[name]}), **kw)
    want = {"install": (0, ""), "check": (1, BAD_SAYS), "tests": (1, "THE TESTS RAN")}
    return [(step, code, log) for step, (code, log) in ran.items() if code != want[step][0] or want[step][1] not in log or MARK in log]


@needs_ruff
@pytest.mark.parametrize("name", STAND_INS)
def test_no_file_of_the_change_stands_in_for_what_a_command_needs(world, name):
    """The install step reads nothing of the event, so the merge group gets the environment that this change's files had a chance at."""
    assert "env" not in limits_job(WORKFLOW)["steps"][1] and FRESH < set(STAND_INS)
    assert let_in(world, name, only=("install", "check", "tests") if name in FRESH else ("check", "tests")) == []
    assert let_in(world, name, only=("check",), venv=world.last_venv, **on_group(world)) == []


JOB_FAULTS = {  # name: (text in the job, replacement, the stand-in that it lets in, the step that shows it)
    "venv without -I": ("python3 -I -m venv", "python3 -m venv", "venv.py", "install"),
    "venv without -I, and a module of Python's own": ("python3 -I -m venv", "python3 -m venv", "modules of Python's own", "install"),
    "pip without -I": ("-I -m pip", "-m pip", "pip.py", "install"),
    "pip reads the change's requirements": ("--quiet ruff", "--quiet -r requirements.txt ruff", "requirements", "install"),
    "pip reads the change's settings": ('"$RUNNER_TEMP/venv/bin/python" -I -m pip', 'PIP_CONFIG_FILE=pip.conf "$RUNNER_TEMP/venv/bin/python" -I -m pip', "pip.conf", "check"),
    "the rules without -E": ("-E -B", "-B", "modules of Python's own", "check"),
    "the rules without -E, and sitecustomize.py": ("-E -B", "-B", "sitecustomize.py", "check"),
    "the hooks are switched on": ("          refuse() {", "          git config core.hooksPath .githooks; chmod +x .githooks/*; git checkout -q HEAD; refuse() {", "git hooks", "check"),
    "the rules of the checkout": ('take change "$HEAD_SHA"', 'take change "$HEAD_SHA"; cp ci/*.* "$RUNNER_TEMP/main/ci"', "git attributes and settings", "check"),
    "pytest without -I": ("-I -B -m pytest", "-B -m pytest", "pytest.py and what it imports", "tests"),
    "pytest reads pyproject.toml": ("-c /dev/null --rootdir=. ", "", "pyproject.toml", "tests"),
    "pytest reads pytest.ini": ("-c /dev/null --rootdir=. ", "", "pytest.ini", "tests"),
    "pytest reads tox.ini": ("-c /dev/null --rootdir=. ", "", "setup.cfg and tox.ini", "tests"),
    "pytest loads conftest.py": ("--noconftest", "", "conftest.py", "tests"),
    "pytest puts the tests' folder first": ("--import-mode=importlib ", "", "modules beside the tests", "tests"),
}


@needs_ruff
@pytest.mark.parametrize("fault", JOB_FAULTS)
def test_NEG_a_weakened_job_lets_a_file_of_the_change_in(world, fault):
    text, other, name, step = JOB_FAULTS[fault]
    i, j = WORKFLOW.index("\n  limits:\n"), WORKFLOW.index("\n  leakcheck:\n")
    assert WORKFLOW[i:j].count(text) >= 1
    weak = WORKFLOW[:i] + WORKFLOW[i:j].replace(text, other) + WORKFLOW[j:]
    found = let_in(world, name, text=weak, only=("install", step) if steps(weak)["install"] != steps(WORKFLOW)["install"] else (step,))
    assert step in [s for s, *_ in found], found


# ---- by hand and in the commit hook ----------------------------------------------------------------------------------------------

def by_hand(world, *mode, python=sys.executable, main=None, **env):
    world.git("update-ref", "refs/remotes/origin/main", main or world.main)
    return world.run("bash", "scripts/function-limits.sh", *mode, env={"PYTHON": str(python), **env})


@needs_ruff
@pytest.mark.parametrize("weak", [False, True], ids=["as it is", "NEG without -E"])
def test_no_module_of_the_code_runs_in_the_script(world, weak):
    """tomllib imports datetime, and a PYTHONPATH that ends in a colon puts the working folder before Python's own modules."""
    script = (REPO / "scripts/function-limits.sh").read_text(encoding="utf-8")
    assert script.count('"$PY" -E -B ') == 2 and script.count('"$PY" -I ') == 2 and script.count('"$PY" ') == 4
    world.change(world.main, {"scripts/function-limits.sh": script.replace("-E -B", "-B") if weak else script})
    world.write({**BAD, "datetime.py": RUNS, "tools/datetime.py": RUNS})
    world.git("add", "-A")
    for mode, says in (("check", BAD_SAYS), ("staged", BAD_SAYS), ("update", "refusing to update")):
        r = by_hand(world, mode, PYTHONPATH="/nowhere:")
        assert (MARK in r.stderr) is weak and (weak or (r.returncode == 1 and says in r.stderr)), (mode, r)
    world.change(None, {})


@needs_ruff
def test_the_script_checks_the_files_by_hand_and_lowers_the_baseline(world):
    world.change(world.main, {"old.py": old(last="return 2")})
    r = by_hand(world)
    assert r.returncode == 1 and "old.py::f: complexity 13" in r.stderr, r.stderr
    world.write({"old.py": old(f=10, last="return 2")})
    assert by_hand(world).returncode == 0 and by_hand(world, "update").returncode == 0
    assert json.loads((world.repo / BASELINE).read_text()) == {"arguments": {"old.py::g": 7}, **{m: {} for m in ("branches", "complexity", "nesting", "statements")}}
    world.write({"new.py": ifs(11, "n")})
    assert by_hand(world, "update").returncode == 1 and by_hand(world, "other").returncode == 2
    assert list(world.root.glob("function-limits.*")) == []
    world.change(None, {})


@needs_ruff
@pytest.mark.parametrize("case", ["its own excludes leave it out", "its own exceptions excuse it", "its own limits excuse it", "a new function at 10",
                                  "it only raises an entry, and nothing uses it", "a file renamed, with its entries"])
def test_by_hand_the_rules_are_mains_as_on_github(world, case):
    files, says = CASES[case]
    world.change(world.main, files)
    r = by_hand(world)
    assert says in r.stdout + r.stderr and (r.returncode == 0) is (says == OK), r


@needs_ruff
def test_update_after_a_file_rename_is_all_that_the_step_asks_for(world):
    world.change(world.main, {})
    world.git("mv", "old.py", "moved.py")
    assert by_hand(world).returncode == 1 and by_hand(world, "update").returncode == 0
    assert (world.repo / BASELINE).read_text() == json.dumps(json.loads(baseline("moved.py")), indent=1, sort_keys=True) + "\n"
    assert_says(world.step(world.change(None, {})), OK)


@needs_ruff
def test_the_hooks_form_judges_what_is_staged_and_nothing_else(world):
    world.change(world.main, {})
    world.write(BAD)
    assert by_hand(world, "staged").returncode == 0  # not staged
    world.git("add", "-A")
    world.write({"new.py": "x = 1\n"})
    before = world.git("status", "--porcelain"), world.git("ls-files", "--stage")
    r = by_hand(world, "staged")
    assert r.returncode == 1 and BAD_SAYS in r.stderr, r.stderr  # staged, although the file on disk is good
    assert (world.git("status", "--porcelain"), world.git("ls-files", "--stage")) == before
    assert list(world.root.glob("function-limits.*")) == []
    world.change(None, {})


NO_PYTHON = "#!/bin/sh\nexit 1\n"
OLD_PYTHON = f"""#!/bin/sh
case "$*" in
  *version_info*) exec "{sys.executable}" -I -c "import sys; sys.version_info = (3, 11); exec(sys.argv[1])" "$3" ;;
  *) echo ruff 0.17.5 ;;
esac
"""
OTHER_RUFF = '#!/bin/sh\ncase "$*" in *version_info*) exit 0 ;; *) echo ruff 0.17.4 ;; esac\n'


@pytest.mark.parametrize("text,says", [(NO_PYTHON, "is not Python 3.12 or newer"), (OLD_PYTHON, "is not Python 3.12 or newer"), (OTHER_RUFF, "has no ruff 0.17.5")],
                         ids=["no Python", "an old Python with the ruff", "another ruff"])
def test_the_script_says_in_one_line_that_it_did_not_run(world, tmp_path, text, says):
    python = tmp_path / "python"
    python.write_text(text)
    python.chmod(0o755)
    world.change(world.main, {})
    world.write(BAD)
    world.git("add", "-A")
    r = by_hand(world, "staged", python=python)
    assert r.returncode == 0 and r.stdout.count("\n") == 1 and "NOT checked here" in r.stdout and says in r.stdout and r.stderr == "", r
    for mode in ("check", "update"):  # asked for by hand: no pass
        r = by_hand(world, mode, python=python)
        assert r.returncode == 2 and r.stderr.count("\n") == 1 and says in r.stderr, r
    world.change(None, {})


@needs_ruff
def test_the_hooks_form_leaves_a_merge_to_github(world):
    """What comes in from main is not the change's; against HEAD it would all look new."""
    theirs = world.change(world.main, BAD)
    world.change(world.main, {})
    world.git("merge", "-q", "--no-ff", "--no-commit", theirs)
    r = by_hand(world, "staged")
    assert r.returncode == 0 and "NOT checked here: this commit is a merge" in r.stdout, r
    world.change(None, {})


@needs_ruff
def test_the_commit_hook_runs_it(world):
    hook = {"scripts/pre-commit-tests.sh": (REPO / "scripts/pre-commit-tests.sh").read_text(encoding="utf-8"), "scripts/lts_property_gate.py": ""}
    world.change(world.main, hook)
    for files, want in ((BAD, 1), ({"new.py": ifs(10, "n")}, 0)):
        world.write(files)
        world.git("add", "-A")
        r = world.run("bash", "scripts/pre-commit-tests.sh", env={"PYTHON": sys.executable})
        assert r.returncode == want and ("BLOCKED by the limits" in r.stderr) is bool(want), r.stdout + r.stderr
        assert want or OK in r.stdout, r.stdout
    world.change(None, {})


# ---- a revert: what stood on main before may come back in one step --------------------------------------------------------------

LESS = json.dumps({**{m: {} for m in MEASURES}, "arguments": {"old.py::g": 7}})  # main's baseline once f is under the limits
LANDED = {  # name: the files of a change that lands on main and is then reverted
    "a split": {"old.py": old(f=10), BASELINE: LESS},
    "a function renamed": {"old.py": "\n\n".join([ifs(10, "walk"), args(7), "def small():\n    return 1\n"]), BASELINE: LESS},
    "a file renamed": {"old.py": None, "moved.py": old(), BASELINE: baseline("moved.py")},
    "a split, and a new file": {"old.py": old(f=10), BASELINE: LESS, "extra.py": "def x():\n    return 1\n"},
}


def reverted(world, landed):
    """-> (main with LANDED[landed] on it, `git revert` of that commit), which is checked out."""
    main = world.change(world.main, LANDED[landed])
    world.git("revert", "--no-edit", main)
    return main, world.git("rev-parse", "HEAD")


def judged(world, head, main, says):
    """The job's step on both events and the script by hand: each says SAYS. -> the logs."""
    logs = []
    for event in ({}, {"EVENT": "merge_group", "BASE_SHA": main}):
        r = world.step(head, main=main, **event)
        assert_says(r, says)
        logs.append(r.stdout + r.stderr)
    r = by_hand(world, main=main)
    assert says in r.stdout + r.stderr and (r.returncode == 0) is (says == OK), r
    return logs


@needs_ruff
@pytest.mark.parametrize("landed", ["a split", "a function renamed", "a file renamed"])
def test_a_revert_passes_in_one_step(world, landed):
    main, head = reverted(world, landed)
    for log in judged(world, head, main, OK)[:2]:
        if landed != "a file renamed":  # a file that git sees renamed back takes its entries along, as any rename does
            assert f"complexity_ratchet: old.py::f is back, byte for byte as it stood at {world.before[:12]}\n" in log, log
            assert f"function_limits_baseline: old.py::f came back with its entries, as it stood at {world.before[:12]}\n" in log, log
            assert f"none added or raised since {main[:12]}, but 1 by a revert)" in log, log
    world.change(None, {})


@needs_ruff
def test_a_revert_without_its_baseline_lines_is_repaired_by_update(world):
    main, _ = reverted(world, "a split")
    head = world.change(None, {BASELINE: LESS})
    for log in judged(world, head, main, "old.py::f: complexity 13, limit 10: its exact text stood here at"):
        assert "so it may return at 13; the baseline has none: run `update`" in log, log
    r = by_hand(world, "update", main=main)
    assert r.returncode == 0 and f"old.py::f is back, byte for byte as it stood at {world.before[:12]}" in r.stdout, r
    assert json.loads((world.repo / BASELINE).read_text()) == json.loads(baseline())
    judged(world, world.change(None, {}), main, OK)


CHANGED_SINCE = old().replace("    return 1\n\n\ndef g", "    return 2\n\n\ndef g")  # f differs from every text it had, g as it was
assert CHANGED_SINCE.count("return 2") == 1
NOT_EXCUSED = {  # name: (what is reverted or None for a change of main, the files after it, what the step and the script say)
    "a function changed since it stood on main": ("a split", {"old.py": CHANGED_SINCE}, "old.py::f: complexity 13, limit 10: NEW function"),
    "a new function over a limit in a file with history": (None, {"old.py": old() + "\n\n" + ifs(11, "n")}, "old.py::n: complexity 11, limit 10: NEW"),
    "a revert and an entry more": ("a split", {BASELINE: baseline(complexity={"not/there.py::n": 40})}, "not/there.py::n: complexity 40 was ADDED"),
    "a revert and an entry higher than it was": ("a split", {BASELINE: baseline(complexity={"old.py::f": 14})}, "may return at 13; the baseline has 14"),
    "a revert and an entry for the file it took away": ("a split, and a new file", {BASELINE: baseline(complexity={"extra.py::x": 40})},
                                                        "extra.py::x: complexity 40 was ADDED"),
}


@needs_ruff
@pytest.mark.parametrize("case", NOT_EXCUSED)
def test_what_a_revert_does_not_excuse(world, case):
    landed, files, says = NOT_EXCUSED[case]
    main, _ = reverted(world, landed) if landed else (world.main, world.change(world.main, {}))
    judged(world, world.change(None, files), main, says)
    world.change(None, {})


def only_down(world, main, head):
    (world.root / "mains.json").write_text(world.git("show", f"{main}:{BASELINE}"), encoding="utf-8")
    return world.run(sys.executable, "-E", "-B", REPO / ONLY_DOWN, "--root", world.repo, "--base", main, "--head", head,
                     "--baseline", world.root / "mains.json", "--tree-baseline", world.repo / BASELINE)


def test_the_baseline_check_lets_back_what_the_tool_lets_back(world):
    """Both sides of the one rule, without ruff: the entries of a function that returns as it stood, and none of one changed since."""
    main, head = reverted(world, "a split")
    r = only_down(world, main, head)
    assert r.returncode == 0 and f"old.py::f came back with its entries, as it stood at {world.before[:12]}" in r.stdout, r
    head = world.change(None, {"old.py": CHANGED_SINCE})
    r = only_down(world, main, head)
    assert r.returncode == 1 and "old.py::f: complexity 13 was ADDED" in r.stderr and "came back" not in r.stdout, r
    world.change(None, {})


@needs_ruff
def test_the_script_refuses_a_shallow_clone(world, tmp_path):
    """A revert passes by main's history, so a clone without it could refuse what the job lets through."""
    world.git("update-ref", "refs/heads/short", world.change(world.main, {}))
    world.git("clone", "-q", "--depth", "1", "--branch", "short", f"file://{world.repo}", tmp_path / "short")
    for mode, code, stream in (("check", 2, "stderr"), ("update", 2, "stderr"), ("staged", 0, "stdout")):
        r = world.run("bash", "scripts/function-limits.sh", mode, cwd=tmp_path / "short", env={"PYTHON": sys.executable})
        assert r.returncode == code and "this clone is shallow: run git fetch --unshallow" in getattr(r, stream), (mode, r)
