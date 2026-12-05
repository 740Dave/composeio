"""tools/complexity_ratchet.py: five limits for every new and changed function, and a baseline of the old ones that can only go down.

Every test runs the real tool on a small throwaway repository with its own pyproject.toml; nothing of the project around this file is read
but the tool itself (TOOL), so another project can copy the file with the tool. GATE holds the baseline and the exceptions that judge TREE,
a git repository that stands on `feature`, as in a merge queue.

Git rules for tests that plant repos: HOME and GIT_CONFIG_GLOBAL point into tmp (asserted), no hook is ever created, every subprocess has a
timeout. Ruff is the real ruff of this interpreter.
"""

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "complexity_ratchet.py"
TIMEOUT = 120
LIMITS = {"complexity": 10, "branches": 10, "statements": 50, "arguments": 5, "nesting": 4}
PYPROJECT = """[tool.ruff.lint.mccabe]
max-complexity = 10
[tool.ruff.lint.pylint]
max-args = 5
max-branches = 10
max-nested-blocks = 4
max-statements = 50
"""

pytestmark = pytest.mark.skipif(
    subprocess.run([sys.executable, "-m", "ruff", "--version"], capture_output=True, timeout=TIMEOUT).returncode != 0,
    reason="ruff not installed in this interpreter (run `uv sync`)",
)


# ---- one function for each measure, over no other limit ----------------------------------------------------------------------------
def complexity(n, name="f"):  # a nested function adds 1 to the complexity of what encloses it, and no branch
    return f"def {name}():\n" + "".join(f"    def g{i}():\n        pass\n\n" for i in range(n - 1)) + "    return 1\n"


def branches(n, name="f"):  # `else` is a branch but adds no complexity
    tail = "    if x:\n        pass\n" * (n % 2)
    return f"def {name}(x):\n" + "    if x:\n        pass\n    else:\n        pass\n" * (n // 2) + tail


def statements(n, name="f"):
    return f"def {name}():\n" + "    x = 1\n" * n


def arguments(n, name="f", body="pass"):
    return f"def {name}({', '.join(f'a{i}' for i in range(n))}):\n    {body}\n"


def nesting(n, name="f"):
    return f"def {name}(x):\n" + "".join("    " * (i + 1) + f"for i{i} in x:\n" for i in range(n)) + "    " * (n + 1) + "pass\n"


MAKE = {"complexity": complexity, "branches": branches, "statements": statements, "arguments": arguments, "nesting": nesting}


def entry(**changes):
    future = (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=30)).isoformat()
    e = {"function": "mod.py::f", "limit": "complexity", "reason": "a dispatch table", "owner": "someone", "review-date": future}
    return {**e, **changes}


class Pair:
    """GATE and TREE; TREE has a branch `trunk` (the base) and stands on `feature`."""

    def __init__(self, tmp_path):
        self.tmp, self.gate, self.tree = tmp_path, tmp_path / "gate", tmp_path / "tree"
        self.python = [sys.executable]
        home = tmp_path / "home"
        for d in (home, self.gate, self.tree):
            d.mkdir()
        (home / "gitconfig").write_text("")
        self.env = {
            "HOME": str(home),
            "GIT_CONFIG_GLOBAL": str(home / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            **{f"GIT_{who}_{what}": "t@t" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")},
        }
        assert str(tmp_path) in self.env["HOME"] and str(tmp_path) in self.env["GIT_CONFIG_GLOBAL"]
        self.write(PYPROJECT, "pyproject.toml")
        self.git("init", "-q", "-b", "trunk")

    def run(self, *argv, **env):
        argv = [str(a) for a in argv]
        return subprocess.run(argv, cwd=self.tree, capture_output=True, text=True, env={**self.env, **env}, timeout=TIMEOUT)

    def tool(self, mode, *args, gate=None, **env):
        gate = gate or self.gate
        files = ["--limits", self.tree / "pyproject.toml", "--baseline", gate / "baseline.json", "--exceptions", gate / "exceptions.json"]
        files += ["--tree-exceptions", self.tree / "exceptions.json"]
        return self.run(*self.python, TOOL, mode, "--root", self.tree, "--min-files", "1", *files, *args, **env)

    def git(self, *args):
        r = self.run("git", *args)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def write(self, text, name="mod.py"):
        (self.tree / name).write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def base(self, text="x = 1\n"):
        """TEXT is mod.py of the base, GATE's baseline records it, and the work goes on on `feature`."""
        self.write(text)
        self.commit()
        r = self.update("--force")
        assert r.returncode == 0, r.stdout + r.stderr
        self.git("checkout", "-q", "-b", "feature")

    def update(self, *args):
        return self.tool("update", *args)

    def exceptions(self, entries, roots=None):
        for root in roots or (self.gate, self.tree):
            (root / "exceptions.json").write_text(json.dumps(entries))

    def check(self, *args, base="trunk", **kw):
        return self.tool("check", "--base", base, *args, **kw)

    def ok(self, **kw):
        r = self.check(**kw)
        assert r.returncode == 0 and "complexity_ratchet: OK" in r.stdout, r.stdout + r.stderr
        return r

    def ok_with(self, *args):
        r = self.check(*args)
        assert r.returncode == 0 and "complexity_ratchet: OK" in r.stdout, r.stdout + r.stderr

    def red(self, *words, more=(), **kw):
        """The check fails, and ONE line of it holds every one of WORDS."""
        r = self.check(*more, **kw)
        assert r.returncode == 1, (r.returncode, r.stdout + r.stderr)
        assert any(all(w in line for w in words) for line in r.stderr.splitlines()), r.stderr
        return r


@pytest.fixture
def pair(tmp_path):
    return Pair(tmp_path)


# ---- each limit alone ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("measure", LIMITS)
def test_a_new_function_over_one_limit_is_refused_and_at_the_limit_passes(pair, measure):
    pair.base()
    limit = LIMITS[measure]
    pair.write(MAKE[measure](limit), "new.py")
    pair.commit()
    pair.ok()
    pair.write(MAKE[measure](limit + 1), "new.py")
    pair.commit()
    r = pair.red("new.py::f", f"{measure} {limit + 1}", f"limit {limit}")
    assert r.stderr.count("new.py::") == 1, r.stderr  # no other measure: each limit is held by itself


@pytest.mark.parametrize("measure", LIMITS)
def test_a_noqa_comment_hides_nothing(pair, measure):
    pair.base()
    text = MAKE[measure](LIMITS[measure] + 1)
    pair.write("# ruff: noqa\n" + "".join(f"{line}  # noqa\n" for line in text.splitlines()), "new.py")
    pair.red("new.py::f", measure)


# ---- changed functions -----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("measure", ["complexity", "branches", "statements", "nesting"])
def test_a_changed_function_meets_the_limit_although_the_baseline_has_it(pair, measure):
    over = LIMITS[measure] + 3
    text = MAKE[measure](over)
    pair.base(text)
    pair.ok()
    pair.write(text + "\n\ndef other():\n    return 1\n")  # the same file, another function
    pair.ok()
    pair.write(text.replace("pass", "...", 1).replace("x = 1", "x = 2", 1))  # the same number, another body
    pair.red("mod.py::f", "CHANGED", f"{measure} {over}", f"limit {LIMITS[measure]}")
    pair.write(MAKE[measure](LIMITS[measure]))
    pair.ok()


def test_a_function_that_rose_is_refused(pair):
    pair.base(complexity(13))
    pair.write(complexity(14))
    pair.red("mod.py::f", "INCREASED 13 -> 14")


def test_a_function_over_the_arguments_limit_keeps_its_count_and_gains_none(pair):
    pair.base(arguments(7))
    pair.write(arguments(7, body="return 1"))
    pair.ok()
    pair.write(arguments(8))
    pair.red("mod.py::f", "arguments 8", "7")


def test_arguments_gained_below_a_stale_baseline_number_are_refused(pair):
    pair.base(arguments(9))
    pair.write(arguments(7))
    pair.commit()
    pair.git("branch", "-f", "trunk", "feature")  # main went down to 7, and its baseline still says 9
    pair.write(arguments(8))
    pair.red("mod.py::f", "arguments 8", "from 7")


def test_moving_a_function_in_its_file_or_changing_what_stands_beside_it_is_no_change(pair):
    text = complexity(13)
    pair.base("def a():\n    return 1\n\n\n" + text)
    pair.write("# one\n\n" + text.replace("    return 1", "    # a comment\n\n    return 1  # another") + "\n\ndef a():\n    return 2\n")
    pair.ok()


def test_a_renamed_or_moved_function_is_new(pair):
    pair.base(complexity(13))
    pair.write(complexity(13, "g"))
    pair.red("mod.py::g", "NEW")
    pair.write("x = 1\n")
    pair.write(complexity(13), "elsewhere.py")
    pair.red("elsewhere.py::f", "NEW")


def test_the_functions_of_a_renamed_file_are_not_new(pair):
    """Same qualified name, same source: unchanged, and the baseline entry goes with it when the number is equal or lower."""
    text = complexity(13) + "\n\n" + arguments(7, "g")
    pair.base(text)
    pair.git("mv", "mod.py", "renamed.py")
    pair.ok()
    pair.write(text.replace("pass", "...", 1), "renamed.py")  # the source changed with the rename
    pair.red("renamed.py::f", "CHANGED")
    pair.write(text.replace("    pass\n", "    return 2\n").replace("        return 2", "        pass"), "renamed.py")  # only g, at its 7
    pair.ok()
    pair.write(complexity(14) + "\n\n" + arguments(7, "g"), "renamed.py")
    pair.red("renamed.py::f", "INCREASED 13 -> 14")


def test_update_carries_the_entries_of_a_renamed_file_over_and_the_trees_own_baseline_must_have_them(pair):
    pair.base(complexity(13))
    own = pair.tree / "own-baseline.json"
    own.write_text((pair.gate / "baseline.json").read_text())
    pair.git("mv", "mod.py", "renamed.py")
    r = pair.check("--tree-baseline", own)
    assert r.returncode == 1 and "renamed.py::f" in r.stderr and "run `update`" in r.stderr, r.stdout + r.stderr
    assert pair.update().returncode == 1  # without the base nothing says that it was a rename
    assert pair.update("--base", "trunk").returncode == 0
    assert json.loads((pair.gate / "baseline.json").read_text())["complexity"] == {"renamed.py::f": 13}
    own.write_text((pair.gate / "baseline.json").read_text())
    r = pair.check("--tree-baseline", own)
    assert r.returncode == 0, r.stdout + r.stderr
    pair.write(complexity(14), "renamed.py")
    assert pair.update("--base", "trunk").returncode == 1


def test_an_entry_counts_only_when_both_baselines_have_it_at_the_lower_number(pair):
    pair.base(complexity(13))
    own = pair.tree / "own-baseline.json"
    for number, ok in ((13, True), (99, True), (12, False), (None, False)):
        own.write_text(json.dumps({"complexity": {} if number is None else {"mod.py::f": number}}))
        r = pair.check("--tree-baseline", own)
        assert (r.returncode == 0) is ok and ("mod.py::f: complexity 13" in r.stderr) is not ok, (number, r.stdout + r.stderr)
    own.write_text(json.dumps({"complexity": {"mod.py::f": 99}}))
    pair.write(complexity(14))
    pair.red("INCREASED 13 -> 14", more=["--tree-baseline", own])  # the tree's 99 raises nothing


def test_an_untracked_file_is_new_although_a_stale_baseline_entry_fits_it(pair):
    pair.base(complexity(13))
    pair.git("rm", "-q", "mod.py")
    pair.commit()
    pair.git("branch", "-f", "trunk", "feature")
    pair.write(complexity(13).replace("return 1", "return 2"))  # never added
    pair.red("mod.py::f", "CHANGED")


def test_a_change_in_a_nested_function_is_a_change_of_what_encloses_it(pair):
    text = complexity(13)
    pair.base(text)
    pair.write(text.replace("pass", "return 5", 1))
    pair.red("mod.py::f", "CHANGED")


def test_a_change_in_a_method_is_no_change_of_its_siblings(pair):
    body = "".join("    " + line + "\n" if line else "\n" for line in complexity(13).splitlines())
    pair.base("class K:\n    def a(self):\n        return 1\n\n" + body)
    pair.write("class K:\n    def a(self):\n        return 2\n\n" + body)
    pair.ok()


def test_a_second_function_of_one_name_put_before_an_untouched_one_is_no_change_of_it(pair):
    text = complexity(13)
    pair.base(text + "\n\n" + text.replace("return 1", "return 2"))
    pair.write(text.replace("return 1", "return 2") + "\n\n" + text)
    pair.ok()


@pytest.mark.parametrize("head", ["", "class K:\n"])
def test_a_block_outside_any_function_that_nests_one_too_deep_is_refused(pair, head):
    pair.base()
    block = "for a in x:\n    for b in a:\n        " + nesting(3).replace("\n", "\n        ").rstrip()
    pair.write(head + "".join("    " * bool(head) + line + "\n" for line in block.splitlines()))
    pair.red("mod.py::<module>", "nesting 5")


# ---- the base ------------------------------------------------------------------------------------------------------------------------
def refused(r, *words):
    """Not 0, no pass, no finding, no traceback: ONE line, which says it."""
    assert r.returncode != 0 and "OK" not in r.stdout and len(r.stderr.strip().splitlines()) == 1, (r.returncode, r.stdout + r.stderr)
    assert all(w in r.stderr for w in words), r.stderr


def test_a_base_or_head_that_cannot_be_found_is_refused(pair):
    pair.base()
    for commit in ("", "no-such-ref", "0" * 40):
        refused(pair.check(base=commit), f"the base '{commit}' can't be found")
    refused(pair.check("--head", "no-such-ref"), "the head 'no-such-ref' can't be found")


def test_a_history_that_is_too_short_is_refused(pair):
    pair.base()
    base = pair.git("rev-parse", "trunk")
    pair.write("y = 2\n")
    pair.commit()
    full, pair.tree = pair.tree, pair.tmp / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{full}", pair.tree], env=pair.env, check=True, timeout=TIMEOUT)
    refused(pair.check(base=base), base, "shallow clone")


@pytest.mark.parametrize("content", [b"def f(:\n", b'x = "\xe9"\n'], ids=["syntax", "encoding"])
def test_a_file_that_ruff_cannot_parse_is_refused(pair, content):
    pair.base()
    (pair.tree / "broken.py").write_bytes(content)
    refused(pair.check(), "broken.py", "can't parse")


def test_a_missing_ruff_is_refused(pair):
    pair.base()
    bare = pair.tmp / "bare"  # an interpreter of its own that has no ruff (PYTHONPATH can't hide one: ruff is started with -I)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(bare)], check=True, capture_output=True, timeout=TIMEOUT)
    pair.python = [bare / "bin" / "python"]
    refused(pair.check(PATH="/usr/bin:/bin"), "ruff is not available")


def test_the_comparison_is_between_the_given_base_and_head(pair):
    """The base is the commit given, not a merge base with it; and a tree that isn't the head given would be measured for another one."""
    pair.base(complexity(13))
    pair.write(complexity(13).replace("return 1", "return 2"))
    pair.commit()
    pair.git("tag", "touched")
    pair.write("y = 1\n", "other.py")
    pair.commit()
    r = pair.check("--head", "feature", base="touched")
    assert r.returncode == 0, r.stderr
    r = pair.check("--head", "feature")
    assert r.returncode == 1 and "CHANGED" in r.stderr, r.stdout + r.stderr
    refused(pair.check("--head", "trunk", base="trunk"), "--root is not a clean checkout of the head 'trunk'")


def test_a_check_without_a_base_says_that_it_did_not_look_at_changed_functions(pair):
    pair.base(complexity(13))
    pair.write(complexity(13).replace("return 1", "return 2"))
    r = pair.tool("check")
    assert r.returncode == 0 and "changed functions NOT checked" in r.stdout, r.stdout + r.stderr


def test_the_merged_result_is_judged_by_what_the_pull_request_changed_and_not_by_what_main_changed(pair):
    """The queue's form: HEAD is the merge commit of the base's tip and the branch, so the merge base is that tip."""
    text = complexity(13)
    pair.base(text)
    pair.write("y = 1\n", "branch.py")
    pair.commit()
    pair.git("checkout", "-q", "trunk")
    pair.write(text.replace("return 1", "return 2"))  # main's own change, from before the rule
    pair.commit()
    pair.git("checkout", "-q", "--detach", "trunk")
    pair.git("merge", "-q", "--no-ff", "-m", "m", "feature")
    pair.ok()
    pair.write(text.replace("return 1", "return 3"))
    pair.red("mod.py::f", "CHANGED")


# ---- the baseline ----------------------------------------------------------------------------------------------------------------------
def test_update_lowers_and_drops_but_never_adds_or_raises(pair):
    pair.base(complexity(13) + "\n\n" + arguments(7, "g"))
    path = pair.gate / "baseline.json"
    before = path.read_text()
    assert json.loads(before) == {
        "arguments": {"mod.py::g": 7},
        "branches": {},
        "complexity": {"mod.py::f": 13},
        "nesting": {},
        "statements": {},
    }
    for text, word in ((complexity(14), "mod.py::f"), (complexity(13) + "\n\n" + nesting(5, "n"), "mod.py::n")):
        pair.write(text)
        r = pair.update()
        assert r.returncode == 1 and word in r.stderr and path.read_text() == before, r.stdout + r.stderr
    pair.write(complexity(12))
    assert pair.update().returncode == 0
    now = json.loads(path.read_text())
    assert now["complexity"] == {"mod.py::f": 12} and now["arguments"] == {}
    pair.write("x = 1\n")
    assert pair.update().returncode == 0
    pair.write(complexity(12))
    r = pair.update()  # an EMPTY baseline is a baseline: it takes no new entry either
    assert r.returncode == 1 and "mod.py::f" in r.stderr, r.stdout + r.stderr


# ---- a function that returns as it stood before --------------------------------------------------------------------------------------
TEXT = "def deco(x):\n    return x\n\n\n@deco\n" + complexity(13).replace("        pass", "        pass  # caf\u00e9", 1)
SMALL = "def deco(x):\n    return x\n\n\n" + complexity(3)


def landed(pair, *texts):
    """TEXTS are mod.py of the base, one commit after another; the baseline is the last one's. Their commits."""
    commits = []
    for text in texts[:-1]:
        pair.write(text)
        pair.commit()
        commits.append(pair.git("rev-parse", "HEAD"))
    pair.base(texts[-1])
    return [*commits, pair.git("rev-parse", "HEAD")]


def returned(pair, commit, key="mod.py::f"):
    """`update` takes the old number back, the check passes, and ONE line of each names the function and the commit."""
    for r in (pair.update("--base", "trunk"), pair.check()):
        assert r.returncode == 0, r.stdout + r.stderr
        lines = [line for line in r.stdout.splitlines() if key in line]
        assert len(lines) == 1 and commit[:12] in lines[0], (commit, r.stdout)


def not_returned(pair, key="mod.py::f"):
    """Neither `update` nor a baseline that holds the number already (a change can write it) lets the function pass."""
    path = pair.gate / "baseline.json"
    before = path.read_text()
    r = pair.update("--base", "trunk")
    assert r.returncode == 1 and key in r.stderr and path.read_text() == before, r.stdout + r.stderr
    path.write_text(json.dumps({m: {key: 99} for m in LIMITS}))
    r = pair.red(key, "NEW or CHANGED")
    assert key not in r.stdout, r.stdout
    path.write_text(before)


@pytest.mark.parametrize("measure", LIMITS)
def test_a_function_whose_exact_text_stood_on_the_base_earlier_passes_with_its_old_number(pair, measure):
    over = LIMITS[measure] + 3
    first, _ = landed(pair, MAKE[measure](over), MAKE[measure](2))
    path = pair.gate / "baseline.json"
    old = path.read_text()
    pair.write("# moved down\n\n" + MAKE[measure](over))
    pair.red("mod.py::f", f"{measure} {over}", first[:12], "run `update`")  # else the baseline would lack it after the merge
    assert pair.update().returncode == 1 and path.read_text() == old  # without a base there is no history to look into
    returned(pair, first)
    assert json.loads(path.read_text())[measure] == {"mod.py::f": over}


def test_one_different_character_is_another_text(pair):
    first, _ = landed(pair, TEXT, SMALL)
    pair.write(TEXT)
    returned(pair, first)
    (pair.gate / "baseline.json").write_text("{}")
    for old, new in (("return 1", "return 2"), ("caf\u00e9", "cafe"), ("@deco", "@deco "), ("@deco\n", ""), ("pass\n\n", "pass\n\n\n")):
        assert TEXT.count(old) >= 1
        pair.write(TEXT.replace(old, new, 1))
        not_returned(pair)


def test_text_that_stood_only_on_a_side_branch_does_not_count(pair):
    """The base's own line is its first parents: a merge commit is on it with its result, the commits that it brought are not."""
    side, merged = complexity(14), complexity(13)
    pair.write(SMALL)
    pair.commit()
    for texts in ((side, SMALL + "x = 1\n"), (merged,)):
        pair.git("checkout", "-q", "-b", f"side{len(texts)}")
        for text in texts:
            pair.write(text)
            pair.commit()
        pair.git("checkout", "-q", "trunk")
        pair.git("merge", "-q", "--no-ff", "-m", "m", f"side{len(texts)}")
    merge = pair.git("rev-parse", "HEAD")
    pair.base(SMALL)
    pair.write(side)
    not_returned(pair)
    pair.write(merged)
    returned(pair, merge)


def test_the_same_text_in_another_file_or_under_another_name_does_not_count(pair):
    method = "class K:\n" + "".join(f"    {line}\n" for line in TEXT.splitlines())
    first, second, _ = landed(pair, TEXT, method, SMALL)
    for text, commit, key in ((TEXT, first, "mod.py::f"), (method, second, "mod.py::K.f")):
        pair.write(text)
        returned(pair, commit, key)
    (pair.gate / "baseline.json").write_text("{}")
    pair.write(TEXT.replace("def f(", "def g("))
    not_returned(pair, "mod.py::g")
    pair.write(method.replace("class K", "class L"))
    not_returned(pair, "mod.py::L.f")
    pair.write(SMALL)
    pair.write(TEXT, "elsewhere.py")
    not_returned(pair, "elsewhere.py::f")


def test_a_file_that_was_removed_returns(pair):
    pair.write(TEXT, "gone.py")
    pair.commit()
    first = pair.git("rev-parse", "HEAD")
    pair.git("rm", "-q", "gone.py")
    pair.base()
    pair.write(TEXT, "gone.py")
    returned(pair, first, "gone.py::f")


def test_a_baseline_rises_only_for_the_function_that_returns_and_only_to_its_old_number(pair):
    """The queue's form: the gate's baseline is the base's, the tree's own is the change's."""
    first, _ = landed(pair, TEXT, SMALL)
    own = pair.tree / "own-baseline.json"
    pair.write(TEXT)
    for number, ok in ((13, True), (14, False), (12, False), (None, False)):
        own.write_text(json.dumps({"complexity": {} if number is None else {"mod.py::f": number}}))
        r = pair.check("--tree-baseline", own)
        assert (r.returncode == 0) is ok and (first[:12] in r.stdout), (number, r.stdout + r.stderr)
        assert ok or "run `update`" in r.stderr, r.stderr
    own.write_text(json.dumps({"complexity": {"mod.py::f": 13, "mod.py::g": 13}}))
    pair.write(TEXT + "\n\n" + complexity(13, "g"))
    r = pair.red("mod.py::g", "complexity 13", more=["--tree-baseline", own])
    assert "mod.py::f: complexity" not in r.stderr, r.stderr
    before = (pair.gate / "baseline.json").read_text()
    r = pair.update("--base", "trunk")  # one that may not rise stops all of it
    assert r.returncode == 1 and "mod.py::g" in r.stderr and "mod.py::f" not in r.stderr, r.stdout + r.stderr
    assert (pair.gate / "baseline.json").read_text() == before


def test_a_function_that_the_change_does_not_touch_gets_no_entry_by_this_route(pair):
    landed(pair, TEXT, SMALL, TEXT)
    path = pair.gate / "baseline.json"
    path.write_text("{}")
    assert pair.update("--base", "trunk").returncode == 1 and path.read_text() == "{}"
    pair.red("mod.py::f", "NEW function over the limit")
    pair.git("checkout", "-q", "-B", "feature", "trunk~1")
    pair.write(TEXT)
    assert pair.update("--base", "trunk~1").returncode == 0  # control: the same text, as a change


def test_a_function_changed_and_reverted_twice_passes_each_time(pair):
    commits = landed(pair, TEXT, SMALL, TEXT, SMALL)
    pair.write(TEXT)
    returned(pair, commits[2])  # the latest time that it stood


def test_a_shallow_clone_never_says_that_a_text_stood_there_before(pair):
    first, *_ = landed(pair, TEXT, "x = 1\n", SMALL)
    pair.write(TEXT)
    returned(pair, first)
    pair.git("checkout", "-q", "mod.py")
    (pair.gate / "baseline.json").write_text("{}")
    full, pair.tree = pair.tree, pair.tmp / "shallow"
    clone = ["git", "clone", "-q", "--depth", "2", "--branch", "trunk", f"file://{full}", pair.tree]
    subprocess.run(clone, env=pair.env, check=True, timeout=TIMEOUT)
    pair.write("y = 1\n", "other.py")
    pair.ok()  # a change that nothing refuses needs no history
    pair.write(TEXT)
    for r in (pair.check(), pair.update("--base", "trunk")):
        refused(r, "mod.py::f", "shallow clone", "fetch all")


def test_a_history_that_cannot_be_read_is_refused(pair):
    first, *_ = landed(pair, TEXT, "x = 1\n", SMALL)
    pair.write(TEXT)
    returned(pair, first)
    (pair.gate / "baseline.json").write_text("{}")
    (pair.tree / ".git" / "objects" / first[:2] / first[2:]).rename(pair.tmp / "lost")
    for r in (pair.check(), pair.update("--base", "trunk")):
        refused(r, "git rev-list", first)


# ---- exceptions ------------------------------------------------------------------------------------------------------------------------
def test_a_right_exception_lets_its_function_pass_for_its_limit_only(pair):
    pair.base()
    pair.write(complexity(13))
    pair.red("mod.py::f", "complexity 13")
    pair.exceptions([entry()])
    pair.ok()
    pair.exceptions([entry(limit="branches")])
    pair.red("mod.py::f", "complexity 13")


@pytest.mark.parametrize(
    "changes, words",
    [
        ({"review-date": "2020-01-31"}, ["review-date", "2020-01-31"]),
        ({"review-date": "soon"}, ["review-date", "soon"]),
        ({"function": "mod.py::gone"}, ["mod.py::gone", "does not exist"]),
        ({"function": "gone.py::f"}, ["gone.py::f", "does not exist"]),
        ({"limit": "length"}, ["limit", "length"]),
        *[({field: None}, [f"no {field}"]) for field in ("function", "limit", "reason", "owner", "review-date")],
        ({"owner": "  "}, ["no owner"]),
    ],
)
def test_an_expired_incomplete_or_orphaned_exception_fails(pair, changes, words):
    pair.base(complexity(13))
    pair.exceptions([entry()])
    pair.ok()
    pair.exceptions([{k: v for k, v in entry(**changes).items() if v is not None}])
    pair.red("exceptions.json", *words)


def test_the_trees_own_exceptions_and_baseline_give_it_nothing(pair):
    """A pull request that writes its own exception and raises its own baseline is judged by the gate's."""
    pair.base()
    pair.write(complexity(13))
    pair.exceptions([entry()], roots=[pair.tree])
    (pair.tree / "baseline.json").write_text(json.dumps({m: {"mod.py::f": 99} for m in LIMITS}))
    pair.ok(gate=pair.tree)  # control: judged by its own files it passes
    pair.red("mod.py::f", "complexity 13", "limit 10")


def test_a_change_can_renew_or_remove_an_exception_that_the_gate_still_holds_as_expired(pair):
    pair.base()
    pair.write(complexity(13))
    pair.exceptions([entry(**{"review-date": "2020-01-31"})])
    pair.red("review-date")
    pair.exceptions([entry()], roots=[pair.tree])  # renewed in the tree; the gate's copy is still the old one
    pair.ok()
    pair.exceptions([], roots=[pair.tree])  # taken out while the function is still over: nothing excuses it any more
    pair.red("mod.py::f", "complexity 13")
    pair.write("x = 1\n")
    pair.ok()


# ---- what a project sets ---------------------------------------------------------------------------------------------------------------
def test_the_limits_may_stand_in_another_file_in_the_form_of_a_ruff_toml(pair):
    pair.base()
    (pair.tree / "pyproject.toml").rename(pair.tree / "limits.toml")
    pair.write(PYPROJECT.replace("tool.ruff.", "").replace("max-complexity = 10", "max-complexity = 12"), "limits.toml")
    pair.write(complexity(13))
    pair.red("complexity 13", "limit 12", more=["--limits", pair.tree / "limits.toml"])


def test_the_limits_are_those_of_the_file_given_and_a_missing_one_fails(pair):
    pair.base()
    pair.write(complexity(12))
    pair.red("mod.py::f", "complexity 12", "limit 10")
    pair.write(PYPROJECT.replace("max-complexity = 10", "max-complexity = 12"), "pyproject.toml")
    pair.ok()
    pair.write(PYPROJECT.replace("max-args = 5\n", ""), "pyproject.toml")
    refused(pair.check(), "max-args")


@pytest.mark.parametrize("where", ["pyproject.toml", "sub/ruff.toml", "sub/.ruff.toml", ".gitignore", "built-in"])
def test_nothing_in_the_tree_takes_a_file_out_of_the_check(pair, where):
    """The excludes are the rules' side's: not those of the tree's own settings, nor ruff's built-in ones (build, dist, venv)."""
    pair.base()
    folder = pair.tree / ("build" if where == "built-in" else "sub")
    folder.mkdir()
    rules = pair.gate / "limits.toml"
    rules.write_text(PYPROJECT)
    (folder / "new.py").write_text(complexity(11))
    pair.commit()
    text = {
        "pyproject.toml": PYPROJECT.replace(
            "[tool.ruff.lint.mccabe]", '[tool.ruff]\nforce-exclude = true\nextend-exclude = ["sub"]\n[tool.ruff.lint.mccabe]'
        ),
        ".gitignore": "sub\n",
    }
    if where != "built-in":
        pair.write(text.get(where, 'force-exclude = true\nexclude = ["new.py"]\n[lint]\nexclude = ["new.py"]\n'), where)
    pair.red(f"{folder.name}/new.py::f", "complexity 11", more=["--limits", rules])


@pytest.mark.parametrize("pattern", ["sub", "sub/new.py", "new.py", "s*/new.*"])
def test_the_excludes_of_the_rules_side_are_taken_off(pair, pattern):
    pair.base()
    (pair.tree / "sub").mkdir()
    (pair.tree / "sub" / "new.py").write_text(complexity(11))
    pair.red("sub/new.py::f")
    rules = pair.gate / "limits.toml"
    for option in ("exclude", "extend-exclude"):
        rules.write_text(f'[tool.ruff]\n{option} = ["{pattern}"]\n{PYPROJECT}')
        pair.ok_with("--limits", rules)
    pair.ok_with("--excludes", rules)  # a file of their own
    rules.write_text(f'extend-exclude = ["other"]\n{PYPROJECT.replace("tool.ruff.", "")}')
    pair.red("sub/new.py::f", more=["--limits", rules])


def test_a_scan_of_fewer_files_than_given_is_refused(pair):
    pair.base()
    pair.ok_with("--min-files", "1")
    refused(pair.check("--min-files", "2"), "only 1 file(s) in scope", "minimum 2")


def test_a_folder_that_git_does_not_know_is_refused(pair):
    (pair.tree / ".git").rename(pair.tmp / "git-away")
    refused(pair.tool("report"), "git ls-files")


def test_syntax_of_the_running_python_is_read(pair):
    pair.base()
    pair.write("type A[T] = list[T]\n\n\ndef f[T](x: T) -> str:\n    return f\"{x!r:{'>'}{10}} {'a' + \"b\"}\"\n", "new.py")
    pair.ok()


def test_the_ruff_of_another_version_is_refused(pair):
    pair.base()
    version = pair.run(sys.executable, "-m", "ruff", "--version").stdout.split()[1]
    pair.ok_with("--ruff-version", version)
    refused(pair.check("--ruff-version", "0.0.1"), version, "0.0.1")
    refused(pair.check("--ruff-version", ""), version)


def test_the_ruff_given_is_the_one_that_runs(pair):
    pair.base()
    log, own = pair.tmp / "ran", pair.tmp / "my-ruff"
    own.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexec "{sys.executable}" -m ruff "$@"\n')
    own.chmod(0o755)
    pair.ok_with("--ruff", own)
    runs = log.read_text().splitlines()
    assert (
        all("--ignore-noqa" in r for r in runs if "--select" in r)
        and len([r for r in runs if "--preview" in r]) == 1
        and len([r for r in runs if "C901" in r]) == 1
    ), runs
    assert all("PLR1702" in r and "C901" not in r for r in runs if "--preview" in r), runs
    refused(pair.check("--ruff", pair.tmp / "none"), "ruff is not available")


def test_only_the_changed_functions_and_the_arguments_baseline(pair):
    """For a project that has a ratchet for the rest: the other measures have no baseline, and hold only what a change touches."""
    pair.base(complexity(13) + "\n\n" + arguments(7, "g"))
    only = ("--baseline-measures", "arguments")
    (pair.gate / "baseline.json").write_text("{}")
    assert pair.update("--force", *only).returncode == 0
    assert json.loads((pair.gate / "baseline.json").read_text()) == {"arguments": {"mod.py::g": 7}}
    pair.ok_with(*only)
    pair.write(complexity(13).replace("return 1", "return 2") + "\n\n" + arguments(7, "g"))
    pair.red("mod.py::f", "complexity 13", more=only)
    pair.write(complexity(13) + "\n\n" + arguments(8, "g"))
    pair.red("mod.py::g", "INCREASED 7 -> 8", more=only)
    pair.write(complexity(13) + "\n\n" + arguments(7, "g"))
    pair.write(complexity(11, "n"), "new.py")
    pair.red("new.py::n", "complexity 11", more=only)
    r = pair.tool("check", *only)  # without a base nothing would hold the other four
    assert r.returncode != 0 and "--base" in r.stderr, r.stdout + r.stderr


@pytest.mark.parametrize("missing", ["--root", "--limits", "--baseline", "--exceptions", "--min-files"])
def test_the_tool_has_no_projects_values_of_its_own(pair, missing):
    given = {"--root": pair.tree, "--limits": "l.toml", "--baseline": "b.json", "--exceptions": "e.json", "--min-files": "1"}
    r = pair.run(sys.executable, TOOL, "check", *[a for k, v in given.items() if k != missing for a in (k, v)])
    assert r.returncode == 2 and f"required: {missing}" in r.stderr, r.stderr


# ---- the tree under test does not run its own ruff -----------------------------------------------------------------------------------
STAND_IN = 'import sys\nprint("ruff 9.9.9" if "--version" in sys.argv else "[]")\n'  # a ruff that finds nothing, whatever the code holds


@pytest.mark.parametrize("plant", ["ruff-package", "ruff-module", "module-of-ruffs-own-start"])
def test_the_tree_does_not_get_to_run_its_own_ruff(pair, plant):
    """Python searches the working folder first; with PYTHONPATH ending in a colon it does so also under -P. The tool itself is started
    with -E (as ci_checks.sh does), so what is under test is only the start of ruff."""
    pair.python = [sys.executable, "-E"]
    mark = pair.tmp / "planted-code-ran"
    if plant == "ruff-package":
        (pair.tree / "ruff").mkdir()
        (pair.tree / "ruff" / "__init__.py").write_text("")
        (pair.tree / "ruff" / "__main__.py").write_text(STAND_IN)
    elif plant == "ruff-module":
        pair.write(STAND_IN, "ruff.py")
    else:  # ruff's own start imports sysconfig
        pair.write(f"open({str(mark)!r}, 'w').write('x')\n{STAND_IN}", "sysconfig.py")
    pair.base()
    pair.write(complexity(12), "new.py")
    pair.commit()
    r = pair.red("new.py::f", "complexity 12", "limit 10", PYTHONPATH=":")
    assert not mark.exists(), "the planted module ran inside ruff's start: " + r.stderr


def test_the_code_outside_functions_and_classes_decides_whether_a_block_there_is_changed(pair):
    block = "for a in x:\n    for b in a:\n        " + nesting(3).replace("\n", "\n        ").rstrip() + "\n"
    text = block + "\n\ndef g():\n    return 1\n\n\nclass K:\n    k = 1\n\n    def m(self):\n        return 1\n"
    pair.base(text)
    assert "mod.py::<module>" in (pair.gate / "baseline.json").read_text()
    pair.write(text.replace("return 1", "return 2").replace("k = 1", "k = 2"))  # a function and a class changed: the block is not
    pair.ok()
    pair.write(text + "\n\n# a comment\n")  # comments and layout are no change
    pair.ok()
    pair.write(text + "\nz = 1\n")  # code outside functions and classes
    pair.red("mod.py::<module>", "nesting 5", "CHANGED")
    pair.write(text.replace("for b in a:", "for b in a + a:"))
    pair.red("mod.py::<module>", "nesting 5", "CHANGED")
