"""Shared helpers for tools/ruff_baseline.py and tools/complexity_ratchet.py.

Stdlib only. Runs ruff (the version pinned by uv.lock) and maps every finding to a stable key that survives line shifts.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple


def ruff_cmd(path: str | None = None, version: str | None = None) -> list[str]:
    """The ruff at PATH, else `python -m ruff` of the running interpreter; a loud stop without one, or with another VERSION than given.
    -I: it reads neither the working folder (the tree under test) nor PYTHONPATH, whose empty entry is that folder."""
    cmd = [path] if path else [sys.executable, "-I", "-m", "ruff"]
    try:
        probe = subprocess.run([*cmd, "--version"], capture_output=True, text=True)
        found = probe.stdout.split()[1:2] if probe.returncode == 0 else []
    except OSError:
        found = []
    if not found:
        sys.exit(f"FAIL: ruff is not available as `{' '.join(cmd)}`, so nothing was checked: install it there")
    if version is not None and found != [version]:
        sys.exit(f"FAIL: this is ruff {found[0]} and not the expected {version or '(no version given)'}, so nothing was checked")
    return cmd


MIN_FILES_DEFAULT = 100  # the real tree has ~860 .py files; far fewer means ruff scanned the wrong thing (a broad exclude, a wrong root)


def require_scanned_files(root: Path, extra_args: list[str], min_files: int) -> int:
    """Fail loud unless ruff would scan at least MIN_FILES files in ROOT (a gate that sees zero files is green for the wrong reason)."""
    proc = subprocess.run(ruff_cmd() + ["check", "--show-files", "--no-cache", *extra_args, "."], cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f"ruff --show-files failed (exit {proc.returncode}):\n{proc.stderr[-2000:]}")
    n = sum(1 for line in proc.stdout.splitlines() if line.strip().endswith((".py", ".pyi")))  # --show-files also lists pyproject.toml
    if n == 0 or n < min_files:
        sys.exit(f"FAIL: ruff would scan only {n} file(s) under {root} (minimum {min_files}): refusing to report a gate result on that")
    return n


def run_ruff_json(root: Path, extra_args: list[str], ruff: list[str] | None = None, files: list[str] | None = None) -> list[dict]:
    """Run `ruff check` in ROOT and return findings with `filename` made root-relative (posix). Fails loud on a ruff error."""
    cmd = [*(ruff or ruff_cmd()), "check", "--output-format", "json", "--no-cache", "--exit-zero", *extra_args, "--", *(files or ["."])]
    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:  # --exit-zero: anything non-zero is ruff itself failing (bad config, crash)
        sys.exit(f"ruff failed (exit {proc.returncode}):\n{proc.stderr[-2000:]}")
    unread = [line for line in proc.stderr.splitlines() if "Failed to " in line]  # a file that isn't UTF-8: only a warning, and no finding
    if unread:
        sys.exit(f"ruff can't parse {len(unread)} file(s), so they were not checked: {unread[0]}")
    try:
        findings = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        sys.exit(f"ruff produced unparseable JSON ({exc}):\n{proc.stdout[:500]}")
    real_root = os.path.realpath(root)
    for f in findings:
        f["filename"] = Path(os.path.relpath(os.path.realpath(f["filename"]), real_root)).as_posix()
    return findings


class Scope(NamedTuple):
    start: int
    end: int
    name: str  # qualified: Class.method, outer.inner
    node: ast.AST


def scopes(text: str) -> list[Scope]:
    """Every function and class of a source text, outer ones first; empty when it does not parse."""
    out: list[Scope] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qn = f"{prefix}{child.name}"
                out.append(Scope(child.lineno, child.end_lineno or child.lineno, qn, child))
                walk(child, qn + ".")
            else:
                walk(child, prefix)

    try:
        walk(ast.parse(text), "")
    except SyntaxError:
        return []
    return out


class FileInfo:
    """Source lines plus a line -> innermost enclosing qualified scope map for one file."""

    def __init__(self, path: Path):
        text = path.read_text(encoding="utf-8", errors="replace")
        self.lines = text.splitlines()
        self.scopes = scopes(text)

    def _build(self) -> None:
        self._line_scope: dict[int, str] = {}
        # outer scopes first, so inner (smaller) scopes overwrite them: the innermost wins
        for start, end, qn, _ in sorted(self.scopes, key=lambda s: s[0] - s[1]):
            for row in range(start, end + 1):
                self._line_scope[row] = qn

    def scope_at(self, row: int) -> str:
        if not hasattr(self, "_line_scope"):
            self._build()
        return self._line_scope.get(row, "<module>")

    def line_text(self, row: int) -> str:
        return re.sub(r"\s+", " ", self.lines[row - 1]).strip() if 1 <= row <= len(self.lines) else ""


def load_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def dump_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")


def short_hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:10]
