#!/usr/bin/env python3
"""Five limits for every new and changed function, with a baseline of the old ones that can only go down.

    complexity_ratchet.py check  ...            default; see --help for the arguments
    complexity_ratchet.py update ...            drops fixed entries, lowers reduced ones, REFUSES to add or raise (but see A REVERT)
    complexity_ratchet.py update ... --force    an explicit, reviewed act: re-record everything as it is now
    complexity_ratchet.py report ...            print counts

Needs ruff, git and the standard library; _ruff_support.py stands beside it. Every value of a project is an argument, so projects can share
this file unchanged. The TREE under test is --root; the limits, the baseline and the exceptions are the GATE's, and may come from another
checkout, so that a pull request can't edit the rules that judge it.

THE LIMITS (complexity, branches, statements, arguments, nesting) are ruff's own options in the TOML file --limits. Ruff measures;
`--ignore-noqa` is passed, so a noqa comment hides nothing. The files are git's, without the excludes of the gate (--limits or --excludes):
no setting in the tree, and no built-in exclude of ruff, takes a file out.

`check` FAILS for a function over a limit that
(a) is not in the baseline: it is new, or it grew past the limit, or it was moved or renamed (a rename is the cheap way to dodge a
    ratchet). Only a FILE that git reports as renamed takes its entries along; `update` writes them under the new name;
(b) is in the baseline with a lower number;
(c) differs from the commit --base, with or without a baseline entry. Arguments are the one exception: a changed function that is already
    over keeps its count and may not gain one, because cutting it changes every caller.
WHAT A CHANGE IS: the parsed source of the two versions differs (decorators, signature, docstring, body). Moving a function in its file, its
layout and comments are no change. A nested function is part of what encloses it, as in ruff's numbers, so its change is a change of both; a
class is no function, so a changed method leaves its siblings alone.

A REVERT stays one step: a function that the change adds or changes passes when its exact text, from its first decorator to its end, stood
in the same file under the same name at an earlier commit of the base's own line: --base and its first parents, where a merge commit counts
with its result and not with the commits that it brought. The check names the function and the commit. The old number has to be back in the
baseline, and no other: `update` with --base writes it. History is read only for a function that would be refused; a shallow clone is then
a refusal.

NESTING is reported by ruff at the outermost block. A block outside any function that nests a function too deep is named `file::<module>`.

EXCEPTIONS, only for code shaped like a table (a parser, a state machine, a dispatch table): a JSON list of
{"function": "file::name", "limit": "complexity", "reason", "owner", "review-date": "YYYY-MM-DD"}. Only the gate's file excuses, so the
entry lands first, in a change of its own, while the function exists and is in the baseline or under the limit. The tree's copy
(--tree-exceptions) can only take an entry away, and is the one held to the rules (every field, a review date not past, a function that
exists), so that a change can renew or remove an entry that has run out.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import functools
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

import _ruff_support as rs  # its folder is sys.path[0] when this file is run as a script

MEASURES = {  # name: (ruff rule, its section and option under [tool.ruff.lint])
    "complexity": ("C901", "mccabe", "max-complexity"),
    "branches": ("PLR0912", "pylint", "max-branches"),
    "statements": ("PLR0915", "pylint", "max-statements"),
    "arguments": ("PLR0913", "pylint", "max-args"),
    "nesting": ("PLR1702", "pylint", "max-nested-blocks"),
}
PREVIEW_RULE = "PLR1702"  # in its own run: --preview can change how other rules behave
NAME_OF = {rule: name for name, (rule, _, _) in MEASURES.items()}
NUMBER = re.compile(r"\((\d+) > \d+\)")
EXCEPTION_FIELDS = ("function", "limit", "reason", "owner", "review-date")
Numbers = dict[str, dict[str, int]]  # {measure: {"file::qualname": number}}, only functions over the limit


def ruff_section(path: Path) -> dict:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return data.get("tool", {}).get("ruff", data)  # a pyproject.toml, or a file in the form of a ruff.toml


def read_limits(path: Path) -> dict[str, int]:
    try:
        lint = ruff_section(path)["lint"]
        return {name: lint[section][option] for name, (_, section, option) in MEASURES.items()}
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"complexity_ratchet: FAIL: the limits can't be read from {path}: {exc!r}")


def excluded(file: str, patterns: list[str]) -> bool:
    """As ruff reads them: a pattern fits the path or a folder above it, from the root or by its last name alone."""
    above = [file, *(p.as_posix() for p in PurePosixPath(file).parents)]
    return any(fnmatchcase(path, p.rstrip("/")) or fnmatchcase(path.rpartition("/")[2], p.rstrip("/")) for path in above for p in patterns)


def files_in_scope(root: Path, excludes: Path) -> list[str]:
    """What git lists (tracked, or untracked and not ignored) without the excludes of the rules' side."""
    section = ruff_section(excludes)
    patterns = [*section.get("exclude", []), *section.get("extend-exclude", [])]
    listed = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py", "*.pyi").split("\0")
    return sorted({file for file in listed if file and (root / file).is_file() and not excluded(file, patterns)})


def functions(text: str) -> dict[str, ast.AST]:
    """{qualified name: node} of every function in source order (repeats of one name get #2, #3); empty when TEXT does not parse."""
    out: dict[str, ast.AST] = {}
    for scope in sorted(rs.scopes(text), key=lambda s: s.start):
        if isinstance(scope.node, ast.ClassDef):
            continue
        key, i = scope.name, 2
        while key in out:
            key, i = f"{scope.name}#{i}", i + 1
        out[key] = scope.node
    return out


def functions_of(path: Path) -> dict[str, ast.AST]:
    return functions(path.read_text(encoding="utf-8", errors="replace")) if path.is_file() else {}


def measure(root: Path, limits: dict[str, int], ruff: list[str], files: list[str]) -> Numbers:
    python = f"py{sys.version_info.major}{sys.version_info.minor}"  # the syntax that this interpreter reads, as the comparison does
    args = ["--ignore-noqa", "--isolated", "--no-respect-gitignore", "--config", f"target-version = '{python}'"]
    for name, (_, section, option) in MEASURES.items():
        args += ["--config", f"lint.{section}.{option} = {limits[name]}"]
    stable = ",".join(rule for rule in NAME_OF if rule != PREVIEW_RULE)
    findings = rs.run_ruff_json(root, [*args, "--select", stable], ruff, files)
    findings += rs.run_ruff_json(root, [*args, "--select", PREVIEW_RULE, "--preview"], ruff, files)
    nodes: dict[str, dict[str, ast.AST]] = {}
    out: Numbers = {name: {} for name in MEASURES}
    for f in findings:
        name, number, file, row = NAME_OF.get(f["code"]), NUMBER.search(f["message"]), f["filename"], f["location"]["row"]
        if not name or not number:
            sys.exit(f"complexity_ratchet: FAIL: ruff can't parse {file}, so its functions were not measured: row {row}: {f['message']}")
        if file not in nodes:
            nodes[file] = functions_of(root / file)
        around = [(n.lineno, qualname) for qualname, n in nodes[file].items() if n.lineno <= row <= n.end_lineno]
        key = f"{file}::{max(around)[1] if around else '<module>'}"
        out[name][key] = max(int(number[1]), out[name].get(key, 0))
    return out


# ---- what differs from the base --------------------------------------------------------------------------------------------
def commit(root: Path, which: str, given: str) -> str:
    proc = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{given}^{{commit}}"], cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:
        shallow = git(root, "rev-parse", "--is-shallow-repository").strip() == "true"
        why = "its history is too short (a shallow clone): fetch all of it" if shallow else "fetch it, or give another one"
        sys.exit(f"complexity_ratchet: FAIL: the {which} '{given}' can't be found in this repository; {why}")
    return proc.stdout.strip()


@functools.cache  # functions of one file look at the same old versions
def git(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if proc.returncode != 0:
        why = " ".join(proc.stderr.decode(errors="replace").split())
        sys.exit(f"complexity_ratchet: FAIL: git {' '.join(args)} (exit {proc.returncode}): {why}")
    return proc.stdout.decode("utf-8", errors="replace")


class Strip(ast.NodeTransformer):
    def visit_FunctionDef(self, node: ast.AST) -> None:
        return None

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef


def outside(text: str) -> str:
    """The parsed source of TEXT without its functions and classes (comments and layout are not in it); empty when it does not parse."""
    try:
        return ast.dump(Strip().visit(ast.parse(text)))
    except SyntaxError:
        return ""


def source(text: str, node: ast.AST) -> bytes:
    """The exact text of the function NODE of TEXT, from the line of its first decorator to its end."""
    first = min(part.lineno for part in (node, *node.decorator_list))
    *lines, last = text.encode().splitlines(keepends=True)[first - 1 : node.end_lineno]
    return b"".join([*lines, last[: node.end_col_offset]])


def argument_count(node: ast.AST) -> int:
    a = node.args
    return sum(not arg.arg.startswith("_") for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs))  # ruff's count: a _name is a dummy


class Changes:
    """The commit HEAD, or the working tree (untracked files too), against the commit BASE."""

    def __init__(self, root: Path, base: str, head: str | None):
        self.root, self.base = root, commit(root, "base", base)
        if head is not None and git(root, "diff", "--name-only", commit(root, "head", head), "--"):
            sys.exit(
                f"complexity_ratchet: FAIL: --root is not a clean checkout of the head '{head}', so its numbers would be another tree's"
            )
        self.before: dict[str, str | None] = {}  # {changed file: its name in BASE, None when it is new}
        fields = iter(git(root, "diff", "--name-status", "--find-renames", "--relative", "-z", self.base, "--").split("\0")[:-1])
        for status in fields:
            old = next(fields)
            self.before[next(fields) if status[0] == "R" else old] = None if status == "A" else old
        if head is None:
            for path in git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
                self.before.setdefault(path, None)
        self.parsed: dict[str, tuple[dict, dict]] = {}
        self.returned: dict[str, str | None] = {}  # {function: the commit where its text stood, None when there is none}

    def versions(self, file: str) -> tuple[dict[str, ast.AST], dict[str, ast.AST]]:
        if file not in self.parsed:
            old = self.before[file]
            before = functions(git(self.root, "show", f"{self.base}:./{old}")) if old else {}
            self.parsed[file] = before, functions_of(self.root / file)
        return self.parsed[file]

    def module_code(self, file: str) -> bool:
        """True when the code outside functions and classes of FILE is the same in BASE and now."""
        old = self.before[file]
        text = git(self.root, "show", f"{self.base}:./{old}") if old else None
        return text is not None and outside(text) == outside((self.root / file).read_text(encoding="utf-8", errors="replace"))

    def carried(self, baseline: Numbers) -> Numbers:
        """BASELINE with the entries of a file that git reports as renamed under its new name too."""
        new_name = {old: new for new, old in self.before.items() if old and old != new}
        out: Numbers = {}
        for name, numbers in baseline.items():
            entries = [(key.partition("::"), n) for key, n in numbers.items()]
            out[name] = {f"{new_name[file]}::{q}": n for (file, _, q), n in entries if file in new_name} | numbers
        return out

    def fault(self, name: str, key: str) -> str | None:
        """Why the function KEY, which is over the limit NAME, may not stay so in this change; None when it may."""
        file, _, qualname = key.partition("::")
        if file not in self.before:
            return None
        if qualname == "<module>":
            return None if self.module_code(file) else "CHANGED code outside functions and classes: a block there meets the limit"
        before, now = self.versions(file)
        node = now.get(qualname)
        same_name = [n for q, n in before.items() if q.partition("#")[0] == qualname.partition("#")[0]]
        if node and ast.dump(node) in map(ast.dump, same_name):
            return None
        if name != "arguments" or qualname not in before:
            return "NEW or CHANGED function: what you add or touch meets the limit; split it in this change"
        was = argument_count(before[qualname])
        return f"GAINED an argument, from {was}: a function over the limit may not; take one away" if argument_count(node) > was else None

    def stood(self, name: str, key: str) -> str | None:
        """The latest commit on the base's own line with the exact text of KEY, a function that this change may not leave as it is."""
        if not self.fault(name, key):
            return None
        if key not in self.returned:
            self.returned[key] = self.find(key)
        return self.returned[key]

    def find(self, key: str) -> str | None:
        file, _, qualname = key.partition("::")
        text = (self.root / file).read_bytes().decode("utf-8", errors="replace")
        node = functions(text).get(qualname)
        if node is None:
            return None
        if git(self.root, "rev-parse", "--is-shallow-repository").strip() != "false":
            sys.exit(
                f"complexity_ratchet: FAIL: {key} is over a limit, and whether its text stood there before can't be read: "
                "this is a shallow clone; fetch all of its history"
            )
        wanted, same_name = source(text, node), qualname.partition("#")[0]
        for commit_id, old in self.earlier(file):
            if wanted in old.encode():
                named = [n for q, n in functions(old).items() if q.partition("#")[0] == same_name]
                if wanted in [source(old, n) for n in named]:
                    return commit_id
        return None

    def earlier(self, file: str) -> Iterator[tuple[str, str]]:
        """(commit, text) of FILE at every commit of the base's own line that changed it, the latest first."""
        for commit_id in git(self.root, "rev-list", "--first-parent", "--full-history", self.base, "--", f":(literal){file}").split():
            if git(self.root, "ls-tree", commit_id, "--", file):  # else this commit removed it
                yield commit_id, git(self.root, "show", f"{commit_id}:./{file}")


# ---- exceptions ------------------------------------------------------------------------------------------------------------
def exception_fault(entry: dict, root: Path) -> str | None:
    for field in EXCEPTION_FIELDS:
        if not str(entry.get(field) or "").strip():
            return f"has no {field}: add it"
    if entry["limit"] not in MEASURES:
        return f"has the limit {entry['limit']!r}: use one of {', '.join(MEASURES)}"
    file, _, qualname = entry["function"].partition("::")
    if qualname not in functions_of(root / file):
        return "names a function that does not exist: correct the name or remove the entry"
    try:
        expired = dt.date.fromisoformat(entry["review-date"]) < dt.datetime.now(dt.UTC).date()
    except ValueError:
        return f"has the review-date {entry['review-date']!r}: write YYYY-MM-DD"
    return f"is past its review-date {entry['review-date']}: bring the function down, or have the entry renewed" if expired else None


def read_exceptions(gate_file: Path, tree_file: Path, root: Path) -> tuple[set[tuple[str, str]], list[str]]:
    """({(measure, function)} that the gate's file and the tree's both excuse, the faults of the tree's file)."""
    tree, gate = rs.load_json(tree_file, []), rs.load_json(gate_file, [])
    faults = [(e.get("function"), exception_fault(e, root)) for e in tree]
    lines = [f"{tree_file.name}: the entry for {function} {fault}" for function, fault in faults if fault]
    return {(e.get("limit"), e.get("function")) for e in tree} & {(e.get("limit"), e.get("function")) for e in gate}, lines


# ---- modes -----------------------------------------------------------------------------------------------------------------
def read_baseline(path: Path, changes: Changes | None, tree_copy: Path | None = None) -> Numbers:
    """The gate's entries, under the new name where a file was renamed; with TREE_COPY only those that the tree's own baseline has too, at
    the lower of the two numbers: a change can lower an entry at once, and can't add or raise one."""
    gate = rs.load_json(path, {})
    gate = changes.carried(gate) if changes else gate
    if not tree_copy:
        return gate
    tree = rs.load_json(tree_copy, {})
    return {name: {k: min(n, tree[name][k]) for k, n in numbers.items() if k in tree.get(name, {})} for name, numbers in gate.items()}


def baseline_fault(recorded: int | None, n: int) -> str | None:
    if recorded is None:
        return (
            "NEW function over the limit (moved, renamed or grown past it is new): split it; if git says its file was renamed, run `update`"
        )
    return f"INCREASED {recorded} -> {n}: bring it back" if n > recorded else None


def return_fault(recorded: int | None, n: int, commit_id: str) -> str | None:
    if recorded == n:
        return None
    return f"its exact text stood here at {commit_id[:12]}, so it may return at {n}; the baseline has {recorded or 'none'}: run `update`"


def print_returned(changes: Changes | None) -> None:
    for key, commit_id in (changes.returned if changes else {}).items():
        if commit_id:
            print(f"complexity_ratchet: {key} is back, byte for byte as it stood at {commit_id[:12]}")


def check(over: Numbers, limits: dict[str, int], args: argparse.Namespace, changes: Changes | None, problems: list[str]) -> int:
    if not args.baseline.exists():
        print(f"complexity_ratchet: FAIL: baseline {args.baseline} is missing", file=sys.stderr)
        return 2
    baseline, own = read_baseline(args.baseline, changes, args.tree_baseline), rs.load_json(args.tree_baseline or args.baseline, {})
    for name, key, n in ((name, key, n) for name, numbers in over.items() for key, n in sorted(numbers.items())):
        fault = baseline_fault(baseline.get(name, {}).get(key), n) if name in args.baseline_measures else None
        fault = fault or (changes.fault(name, key) if changes else None)
        if fault and changes and (commit_id := changes.stood(name, key)):
            fault = return_fault(own.get(name, {}).get(key) if name in args.baseline_measures else n, n, commit_id)
        if fault:
            problems.append(f"{key}: {name} {n}, limit {limits[name]}: {fault}")
    print_returned(changes)
    if problems:
        print(f"complexity_ratchet: FAIL: {len(problems)} problem(s):", *problems, sep="\n  ", file=sys.stderr)
        return 1
    scope = f"functions changed since {changes.base[:12]} meet the limits" if changes else "changed functions NOT checked (no --base)"
    print(f"complexity_ratchet: OK ({counts(over)}; {scope})")
    return 0


def update(over: Numbers, args: argparse.Namespace, changes: Changes | None) -> int:
    over = {name: numbers for name, numbers in over.items() if name in args.baseline_measures}
    if args.baseline.exists() and not args.force:
        old = read_baseline(args.baseline, changes)
        higher = [(name, key, n) for name in over for key, n in over[name].items() if n > old.get(name, {}).get(key, 0)]
        worse = [f"{key} ({name} {n})" for name, key, n in higher if not (changes and changes.stood(name, key))]
        if worse:
            print(f"complexity_ratchet: refusing to update: would add/raise {', '.join(sorted(worse)[:10])} (use --force)", file=sys.stderr)
            return 1
    print_returned(changes)
    rs.dump_json(args.baseline, over)
    print(f"complexity_ratchet: recorded {counts(over)} -> {args.baseline}")
    return 0


def counts(over: Numbers) -> str:
    return "functions over the limit: " + ", ".join(f"{name} {len(numbers)}" for name, numbers in over.items())


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", default="check", choices=["check", "update", "report"])
    ap.add_argument("--root", type=Path, required=True, help="the tree under test")
    ap.add_argument("--min-files", type=int, required=True, help="fail if ruff would scan fewer files than this")
    ap.add_argument("--limits", type=Path, required=True, help="the TOML file with the five values (pyproject.toml or ruff.toml form)")
    ap.add_argument("--excludes", type=Path, default=None, help="the TOML file with ruff's exclude and extend-exclude (default: --limits)")
    ap.add_argument("--baseline", type=Path, required=True, help="the gate's baseline file")
    ap.add_argument("--exceptions", type=Path, required=True, help="the gate's exceptions file")
    ap.add_argument("--tree-exceptions", type=Path, default=None, help="the tree's own copy of it (default: the same file)")
    ap.add_argument("--tree-baseline", type=Path, default=None, help="the tree's own copy of the baseline: it must hold what passes")
    ap.add_argument("--base", default=None, help="the commit that changed functions are found against")
    ap.add_argument("--head", default=None, help="the commit to compare with it, checked out in --root (default: the working tree)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument(
        "--baseline-measures", nargs="+", choices=list(MEASURES), default=list(MEASURES), help="the measures that the baseline holds"
    )
    ap.add_argument("--ruff", default=None, help="the ruff to run (default: the one of the running interpreter's environment)")
    ap.add_argument("--ruff-version", default=None, help="refuse another version than this")
    args = ap.parse_args(argv)
    if args.mode == "check" and args.base is None and len(set(args.baseline_measures)) < len(MEASURES):
        ap.error("a measure without a baseline is held for changed functions only: give --base")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = args.root.resolve()
    ruff = rs.ruff_cmd(args.ruff, args.ruff_version)
    limits = read_limits(args.limits)
    files = files_in_scope(root, args.excludes or args.limits)
    if len(files) < max(args.min_files, 1):
        sys.exit(
            f"complexity_ratchet: FAIL: only {len(files)} file(s) in scope under {root} (minimum {args.min_files}): nothing was checked"
        )
    excused, faults = read_exceptions(args.exceptions, args.tree_exceptions or args.exceptions, root)
    measured = measure(root, limits, ruff, files)
    over = {name: {k: n for k, n in numbers.items() if (name, k) not in excused} for name, numbers in measured.items()}
    if args.mode == "report":
        print(counts(over))
        return 0
    changes = None if args.base is None else Changes(root, args.base, args.head)
    return update(over, args, changes) if args.mode == "update" else check(over, limits, args, changes, faults)


if __name__ == "__main__":
    sys.exit(main())
