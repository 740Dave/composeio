#!/usr/bin/env python3
"""ComposeIO's leak check: the PR-shaped and tree-shaped front end over the two ported gates.

    leakcheck.py diff --base REF [--head REF] [--repo DIR] [--pr-text FILE] [--private-dir DIR] [--report FILE] [--neutrality-terms FILE]
    leakcheck.py tree [--repo DIR] [--rev REF] [--private-dir DIR] [--report FILE] [--neutrality-terms FILE]
        exit 0 green; 1 red or refused (the guard fails closed); 2 the check could not run (bad ref, not a git repo)

WHY A FRONT END AND NOT A NEW CHECK. The two gates are FactLattice's, ported unchanged: `tools/ci_gitleaks.py` (secrets) and
`tools/disclosure_guard.py --publication` (private terms; mechanism public, vocabulary private). This file decides only WHAT
they are pointed at, so every rule, control and fail-closed behaviour stays the guard's own.

WHAT `diff` SCANS. FactLattice runs its term scan over an export tree at publication. ComposeIO publishes on every merge, and
its public history already holds lines the vocabulary blocks, so a whole-tree scan is red on every PR for reasons the PR did
not cause (the gate the guard's own docstring warns gets switched off). `diff` therefore builds a scratch tree holding ONLY
what the PR adds, and runs `--publication` on it:
  - every line added in merge-base(BASE, HEAD)..HEAD, written at its own line number in a file at its own path (so a finding
    reads `path:line` of the real file, and a rule that matches a PATH fires on an added or renamed file);
  - an added binary file, whole (the guard decodes it with replacement and also matches its path);
  - `_leakcheck_pr/commit-messages.txt`: the message of every commit in the range (a leak in a commit message is published too);
  - `_leakcheck_pr/pr-text.txt`: the PR title and body, when --pr-text names a file holding them.
WHAT `tree` SCANS: `git archive` of one revision, whole (the shape of a snapshot before it lands; step 5 of the cutover).

PUBLISH-EXCLUDE IS A REFUSAL HERE, NOT A SKIP. The guard skips the paths PUBLISH-EXCLUDE names. In a repository that IS the
publication, a skip would let a PR hide a file by naming it there, so neither mode copies PUBLISH-EXCLUDE into the scanned
tree under its own name (its content is scanned as `PUBLISH-EXCLUDE.scanned`), and an added (diff) or present (tree) path
that an entry of BASE's or HEAD's PUBLISH-EXCLUDE names is a finding of its own, `publish-exclude-path`. The file then
records, with a reason per line, what never crosses into this repository.

THE VOCABULARY. --private-dir, else $COMPOSEIO_LEAKCHECK_PRIVATE, else `<repo>/private/` (gitignored). The two files are the
guard's: `publish-vocabulary.tsv` and `disclosure-denylist.tsv`. They are passed to the guard through its own environment
variables; a missing or empty one is the guard's refusal (exit 1), never a pass. In CI the vocabulary exists only on the
self-hosted runner (merge-queue.yml), so it never reaches a GitHub secret, a hosted runner or a public log: the guard prints
rule NAMES and `path:line`, never a pattern, a control or the matched text.

NEUTRALITY TERMS ARE OFF UNLESS A RUN ASKS ([CXC-SCL-NEUTRALITY-OFF-UNLESS-ASKED]). The guard can also load generated agent ids and corpus ids
(`neutrality-agent-id`, `neutrality-corpus-id`). The project owner's recorded selection for this repository allows agent role names and
project names in text (docs/leakcheck/PUBLISHING.md, "Neutrality rules do not apply here"), so a default run loads none, and the guard's
own line "neutrality terms: NOT LOADED" is the expected one. That is why run_guard() REMOVES FACTLATTICE_NEUTRALITY_TERMS,
FACTLATTICE_NEUTRALITY_CONTEXTS and FACTLATTICE_CORPUS_CONFIG from the guard's environment: a variable left in a shell or on a runner
must not switch the rules on (or feed the guard another deployment's registry). It is deliberate; a test pins it.
`--neutrality-terms FILE` asks for them ([CXC-SCL-NEUTRALITY-OPT-IN-STAYS-HONEST]): the guard then runs with --require-neutrality-terms,
so a missing, stale (over 6 hours) or unusable file refuses and is never a pass. The file is generated at run time by the tool that owns
its sources, on the machine that holds them; it is never committed and never copied to a runner. `--neutrality-contexts FILE` names its
false-positive table (default: neutrality-term-contexts.json in the private dir, when present). In this mode leakcheck also writes the
registry the guard's corpus exemption reads: one entry per directory `corpora/<id>/` that holds a `.lts` file at the merge base (the
revision, for `tree`), so a corpus that already ships is not a finding and a corpus id with no such directory still is. In `diff` mode an
empty `.lts` marker stands for each such directory the PR does not touch (the guard asks the scanned tree whether a corpus ships); its name is made
fresh for the run and handed to the guard (`--exempt-marker`), which does not scan it, so a marker is never a finding on a path the PR did not change.
A short generated id (agent or corpus, three characters or fewer) in the bytes of a binary file is a NEEDS-EYES warning, not red and not dropped: the
guard lists it by file and byte offset, and this tool's RESULT line states the count (docs: the guard's NEUTRALITY TERMS section).
The guard imports the FactLattice engine to read that registry; with no engine it says "registry unreadable" and exempts nothing.

KNOWN LIMITS. A lexical tripwire catches only the terms somebody wrote down. The guard exempts its own file
(tools/disclosure_guard.py) from the scan by design; a change to that file is read by a person.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import secrets
import subprocess
import sys
import tarfile

HERE = pathlib.Path(__file__).resolve().parent
GUARD = HERE / "disclosure_guard.py"
VOCAB, DENY = "publish-vocabulary.tsv", "disclosure-denylist.tsv"
EXCLUDE = "PUBLISH-EXCLUDE"
PR_DIR = "_leakcheck_pr"
# set by an operator or a runner, never by this tool unless a run asks (see NEUTRALITY TERMS in the module docstring)
AMBIENT_NEUTRALITY_ENV = ("FACTLATTICE_NEUTRALITY_TERMS", "FACTLATTICE_NEUTRALITY_CONTEXTS", "FACTLATTICE_CORPUS_CONFIG")
CONTEXTS_FILE = "neutrality-term-contexts.json"
MARKER_PREFIX = "_shipped-at-base-"      # a marker's full name ends in a fresh random token: see add_shipped_markers
UNSAFE_PATH = re.compile(r'["\\\x00-\x1f\x7f]')
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class CouldNotRun(Exception):
    pass


def git(repo, *args, text=True):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=text)
    if p.returncode != 0:
        err = p.stderr if text else p.stderr.decode(errors="replace")
        raise CouldNotRun(f"git {' '.join(args[:3])}: {err.strip()}")
    return p.stdout


def rev(repo, ref):
    try:
        return git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    except CouldNotRun:
        raise CouldNotRun(f"{ref!r} does not resolve to a commit (fetch-depth 0 needed)") from None


def private_dir(repo, given):
    d = given or os.environ.get("COMPOSEIO_LEAKCHECK_PRIVATE") or str(pathlib.Path(repo) / "private")
    return pathlib.Path(d).expanduser().resolve()


def exclude_entries(repo, revision):
    """-> the PUBLISH-EXCLUDE entries at `revision` (none when the file is absent). Same grammar as the guard's loader."""
    try:
        text = git(repo, "show", f"{revision}:{EXCLUDE}")
    except CouldNotRun:
        return []
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#PENDING "):
            continue  # undecided: the guard scans it, so it refuses nothing here either
        if not line or line.startswith("#"):
            continue
        path = line.partition("#")[0].strip()
        if path:
            out.append(path)
    return out


def excluded(rel, entries):
    return any(rel.startswith(e) if e.endswith("/") else rel == e for e in entries)


def write_at(root, rel, lines):
    """Write {lineno: text} as a file whose line N holds the added line N and whose other lines are blank."""
    dst = root / ("PUBLISH-EXCLUDE.scanned" if rel == EXCLUDE else rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    top = max(lines) if lines else 0
    dst.write_text("".join((lines.get(n, "") + "\n") for n in range(1, top + 1)), encoding="utf-8", errors="surrogateescape")


def build_diff_tree(repo, base, head, root, pr_text):
    """-> (added paths, commit count). Fills `root` with what the range adds (see the module docstring)."""
    mb = git(repo, "merge-base", base, head).strip()
    names = git(repo, "diff", "--name-status", "-z", "-M", "--diff-filter=ACMRT", mb, head)
    parts = [p for p in names.split("\0") if p]
    added_paths, i = [], 0
    while i < len(parts):
        status = parts[i]
        if status[0] in "RC":
            added_paths.append(parts[i + 2])
            i += 3
        else:
            added_paths.append(parts[i + 1])
            i += 2
    numstat = git(repo, "diff", "--numstat", "-z", "-M", "--diff-filter=ACMRT", mb, head)
    binary = set()
    toks = [t for t in numstat.split("\0")]
    j = 0
    while j < len(toks):
        t = toks[j]
        if not t:
            j += 1
            continue
        fields = t.split("\t")
        if len(fields) == 3 and fields[2] == "":  # a rename: the two paths follow as their own tokens
            path = toks[j + 2]
            j += 3
        else:
            path = fields[2]
            j += 1
        if fields[0] == "-" and fields[1] == "-":
            binary.add(path)
    diff = git(repo, "-c", "core.quotePath=false", "diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-textconv", "-M",
               "--diff-filter=ACMRT", "--src-prefix=a/", "--dst-prefix=b/", mb, head)
    per_file, path, n = {}, None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
            if path is not None:
                per_file.setdefault(path, {})
        elif raw.startswith("@@"):
            m = HUNK.match(raw)
            n = int(m.group(1)) if m else 0
        elif raw.startswith("+") and path is not None:
            per_file[path][n] = raw[1:]
            n += 1
    for rel in added_paths:
        if rel in binary:
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(git(repo, "show", f"{head}:{rel}", text=False))
        elif rel not in per_file and UNSAFE_PATH.search(rel):
            # git quotes such a path in the diff header, so its added lines were not attributed above: scan the whole file
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(git(repo, "show", f"{head}:{rel}", text=False))
        else:
            write_at(root, rel, per_file.get(rel, {}))  # a pure rename adds no line: the empty file still carries its path
    log = git(repo, "log", "--format=commit %H%n%B", f"{mb}..{head}")
    count = len(git(repo, "rev-list", f"{mb}..{head}").split())
    (root / PR_DIR).mkdir(exist_ok=True)
    (root / PR_DIR / "commit-messages.txt").write_text(log + "\n", encoding="utf-8")
    if pr_text:
        (root / PR_DIR / "pr-text.txt").write_text(pathlib.Path(pr_text).read_text(encoding="utf-8") + "\n", encoding="utf-8")
    return added_paths, count, mb


def build_full_tree(repo, revision, root):
    """-> every path of `revision`, exported with `git archive` into root (PUBLISH-EXCLUDE renamed so it is scanned, not obeyed)."""
    tar = root.parent / "export.tar"
    with open(tar, "wb") as fh:
        p = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", revision], stdout=fh, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise CouldNotRun(f"git archive {revision}: {p.stderr.decode(errors='replace').strip()}")
    with tarfile.open(tar) as t:
        for m in t.getmembers():
            rel = pathlib.PurePosixPath(m.name)
            if rel.is_absolute() or ".." in rel.parts:
                raise CouldNotRun(f"git archive {revision}: unsafe member name {m.name!r}")
            dst = root.joinpath(*rel.parts)
            if m.isdir():
                dst.mkdir(parents=True, exist_ok=True)
            elif m.issym() or m.islnk():
                # a link ships as its target STRING (an absolute target is itself a disclosure): write it as text, never follow it
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(m.linkname + "\n", encoding="utf-8", errors="surrogateescape")
            elif m.isfile():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(t.extractfile(m).read())
    if (root / EXCLUDE).exists():
        (root / EXCLUDE).rename(root / "PUBLISH-EXCLUDE.scanned")
    return [x for x in git(repo, "ls-tree", "-r", "-z", "--name-only", revision).split("\0") if x]


def shipped_corpus_dirs(repo, revision):
    """-> sorted names of the directories `corpora/<name>/` that hold at least one .lts file at `revision` (what already ships)."""
    names = set()
    for path in git(repo, "ls-tree", "-r", "-z", "--name-only", revision, "--", "corpora/").split("\0"):
        parts = path.split("/")
        if len(parts) >= 3 and parts[0] == "corpora" and path.endswith(".lts") and not parts[1].startswith(".") and not UNSAFE_PATH.search(parts[1]):
            names.add(parts[1])
    return sorted(names)


def write_corpus_registry(repo, revision, work):
    """-> the path of a registry file for the guard's corpus exemption: one entry per directory that ships at `revision`.
    Written as <work>/neutrality-registry/private/corpus-config.json, because the guard takes the trunk of a registry to be the folder
    above the `private/` folder that holds it, and each root to lie inside that trunk at the same relative path as in the scanned tree."""
    trunk = pathlib.Path(work) / "neutrality-registry"
    (trunk / "private").mkdir(parents=True, exist_ok=True)
    doc = {name: {"roots": [str(trunk / "corpora" / name)]} for name in shipped_corpus_dirs(repo, revision)}
    path = trunk / "private" / "corpus-config.json"
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return path


def new_marker_name():
    """A marker file name made fresh for one run. The guard is told it (`--exempt-marker`) and does not scan a file of that name, so a marker
    can never be a finding on a path the PR did not change; a file of the PR cannot carry it, as it did not exist when the PR was written."""
    return f"{MARKER_PREFIX}{secrets.token_hex(8)}.lts"


def add_shipped_markers(root, names, marker):
    """diff mode: the scanned tree holds only what the PR adds, and the guard asks it whether a corpus ships. For each shipped
    directory the PR does not touch, write one empty .lts marker named `marker`, so a mention of that corpus is judged against what is public."""
    for name in names:
        d = pathlib.Path(root) / "corpora" / name
        if not any(d.rglob("*.lts")):
            d.mkdir(parents=True, exist_ok=True)
            (d / marker).write_text("", encoding="utf-8")


def run_guard(root, pdir, report, neutrality=None, marker=None):
    """`neutrality` is None (the default: no terms) or (terms file, contexts file or None, registry file): then the guard is told to
    load them and REQUIRES them, so an unusable file refuses. `marker` is the name of the empty marker files of a diff run (not scanned)."""
    env = dict(os.environ)
    env["FACTLATTICE_PUBLISH_VOCAB"] = str(pdir / VOCAB)
    env["FACTLATTICE_DISCLOSURE_RULES"] = str(pdir / DENY)
    for k in AMBIENT_NEUTRALITY_ENV:      # deliberate: an ambient setting must never turn the rules on (module docstring)
        env.pop(k, None)
    cmd = [sys.executable, "-I", str(GUARD), "--publication", str(root), "--report", str(report)]
    if neutrality:
        terms, contexts, registry = neutrality
        env["FACTLATTICE_CORPUS_CONFIG"] = str(registry)
        cmd += ["--neutrality-terms", str(terms), "--require-neutrality-terms"]
        if contexts:
            cmd += ["--neutrality-contexts", str(contexts)]
        if marker:
            cmd += ["--exempt-marker", marker]
    p = subprocess.run(cmd, env=env, capture_output=True, text=True)
    sys.stdout.write(p.stdout)
    sys.stderr.write(p.stderr)
    try:
        doc = json.loads(pathlib.Path(report).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {"result": "refused", "exit_code": p.returncode or 1, "findings": [], "refusals": ["no report written"]}
    return p.returncode, doc


WORK_PREFIX = "leakcheck-"


def load_workdir():
    """tools/workdir.py, loaded by path from this script's own folder (the gates run under `python -I`, so it is not on sys.path)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_composeio_workdir", pathlib.Path(__file__).resolve().parent / "workdir.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    d = sub.add_parser("diff")
    d.add_argument("--base", required=True)
    d.add_argument("--head", default="HEAD")
    d.add_argument("--pr-text")
    t = sub.add_parser("tree")
    t.add_argument("--rev", default="HEAD")
    for s in (d, t):
        s.add_argument("--repo", default=".")
        s.add_argument("--private-dir")
        s.add_argument("--report", help="write the combined JSON report here")
        s.add_argument("--neutrality-terms", metavar="FILE",
                       help="ask for the neutrality rules: a freshly generated terms file (off otherwise; the environment never turns them on)")
        s.add_argument("--neutrality-contexts", metavar="FILE", help="its table of false-positive contexts (default: <private dir>/" + CONTEXTS_FILE + ")")
        s.add_argument("--keep", action="store_true", help="keep the work folder (the scan tree is its scan/ subfolder) and print its path")
    a = ap.parse_args(argv)
    repo = pathlib.Path(a.repo).resolve()
    pdir = private_dir(repo, a.private_dir)
    # The work folder holds a copy of the scanned tree (private-derived): tools/workdir.py removes it on every exit unless --keep or
    # COMPOSEIO_KEEP_WORK=1 asks to keep it (it used to be left in TMPDIR on every run).
    return load_workdir().run_in_work_dir(WORK_PREFIX, "leakcheck", lambda w: _check(a, repo, pdir, pathlib.Path(w)), keep=a.keep)


def _eyes_note(eyes):
    return f"NEEDS-EYES: {eyes['count']} hit(s) in {eyes['files']} file(s) (not red; listed above, a person looks)"


def _check(a, repo, pdir, work):
    """main()'s body, run inside the work folder main() owns."""
    root = work / "scan"
    root.mkdir()
    try:
        if a.mode == "diff":
            base, head = rev(repo, a.base), rev(repo, a.head)
            paths, ncommits, mb = build_diff_tree(repo, base, head, root, a.pr_text)
            entries = sorted(set(exclude_entries(repo, base)) | set(exclude_entries(repo, head)))
            scope = f"diff {mb[:12]}..{head[:12]}: {ncommits} commit(s), {len(paths)} added or changed path(s)"
        else:
            r = rev(repo, a.rev)
            paths = build_full_tree(repo, r, root)
            entries = exclude_entries(repo, r)
            scope = f"tree {r[:12]}: {len(paths)} path(s)"
    except CouldNotRun as e:
        print(f"[leakcheck] COULD NOT RUN: {e}")
        return 2
    print(f"[leakcheck] {scope}; private dir: {'present' if pdir.is_dir() else 'MISSING'}", flush=True)
    neutrality, marker = None, None
    if a.neutrality_terms:
        try:
            registry = write_corpus_registry(repo, mb if a.mode == "diff" else r, work)
            if a.mode == "diff":
                marker = new_marker_name()
                add_shipped_markers(root, shipped_corpus_dirs(repo, mb), marker)
        except CouldNotRun as e:
            print(f"[leakcheck] COULD NOT RUN: {e}")
            return 2
        contexts = a.neutrality_contexts or (str(pdir / CONTEXTS_FILE) if (pdir / CONTEXTS_FILE).is_file() else None)
        neutrality = (pathlib.Path(a.neutrality_terms).expanduser().resolve(), contexts, registry)
    elif a.neutrality_contexts:
        print("[leakcheck] COULD NOT RUN: --neutrality-contexts needs --neutrality-terms")
        return 2
    rc, doc = run_guard(root, pdir, work / "guard-report.json", neutrality, marker)
    held = [p for p in paths if excluded(p, entries)]
    for p in held:
        print(f"  {p}:0  [publish-exclude-path]")
    if held:
        print(f"[leakcheck] RED: {len(held)} path(s) named in PUBLISH-EXCLUDE are in this {a.mode}; they never cross into this repository")
    result = doc.get("result", "refused")
    if held and result == "green":
        result = "red"
    final = 0 if (rc == 0 and not held) else 1
    if a.report:
        out = {"schema": "composeio-leakcheck-report/1", "mode": a.mode, "scope": scope, "result": result, "exit_code": final,
               "guard": doc, "publish_exclude_findings": [{"path": p, "line": 0, "rule": "publish-exclude-path"} for p in held]}
        pathlib.Path(a.report).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    nfind = len(doc.get("findings", [])) + len(held)
    eyes = doc.get("needs_eyes") or {}
    note = f", {_eyes_note(eyes)}" if eyes.get("count") else ""
    print(f"[leakcheck] RESULT: {result.upper()} ({nfind} finding(s)), exit {final}{note}")
    return final


if __name__ == "__main__":
    sys.exit(main())
