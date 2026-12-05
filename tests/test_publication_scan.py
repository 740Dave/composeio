"""The shared publication scan by itself: tools/publication_scan.py (the scanning) and tools/publication_read.py (the reading).

They are shared code: other projects copy the two files unchanged and call them with their own terms. So these tests call
the scan with no ComposeIO file at all (two made-up terms files, a scratch repository), and pin what makes the files shareable:
only git and the standard library, no project's name in them, exit 0 for a pass and one sentence for anything else.
"""
from __future__ import annotations

import ast
import base64
import gzip
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import zipfile

import pytest

HERE = pathlib.Path(__file__).resolve().parent


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


R = _load(HERE / "_leakcheck_repo.py", "_composeio_leakcheck_repo_for_scan")
TOOLS = R.REPO / "tools"
SCAN, READ_FILE = TOOLS / "publication_scan.py", TOOLS / "publication_read.py"
READ = _load(READ_FILE, "_publication_read_under_test")
T, TERM, PHRASE, UMLAUT = R.T, R.TERM, R.PHRASE, R.UMLAUT
LINE = b"x " + T + b"\n"


class Run:
    def __init__(self, proc, report):
        self.rc, self.out = proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
        self.doc = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}

    @property
    def places(self):
        return [(c["commit"], f["where"], f["rule"]) for c in self.doc.get("commits", []) for f in c["findings"]] + [
            (None, f["where"], f["rule"]) for f in self.doc.get("findings", [])]


def scan(s, *args, terms=None, env=None):
    private = R.private_dir(s.tmp)
    report = s.tmp / "scan-report.json"
    if report.exists():
        report.unlink()
    files = terms if terms is not None else [private / "publish-vocabulary.tsv", private / "disclosure-denylist.tsv"]
    cmd = [sys.executable, "-I", str(SCAN), "--repo", str(s.path), "--report", str(report), *args]
    for f in files:
        cmd += ["--terms", str(f)]
    return Run(subprocess.run(cmd, capture_output=True, env=env or s.env, timeout=300), report)


def assert_refused(run, terms=(TERM,)):
    assert run.rc != 0, run.out
    assert run.doc.get("result") == "refused", run.out
    last = [ln for ln in run.out.splitlines() if ln.strip()][-1]
    assert last.startswith("REFUSED: ") and last.endswith("."), run.out
    assert run.out.count("REFUSED: ") == 1 and "PASS" not in run.out and "Traceback" not in run.out, run.out
    assert not any(t.lower() in (run.out + json.dumps(run.doc)).lower() for t in terms), run.out


# ---- the contract: exit 0 is a pass, anything else a refusal with one sentence ------------------------------------------------

def test_a_clean_range_passes_with_exit_0_and_says_what_it_read(tmp_path):
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": b"clean\n"})
    run = scan(s, "--base", s.base, "--head", b)
    assert run.rc == 0 and run.doc["result"] == "pass", run.out
    assert run.out.strip().startswith("PASS: 2 commit(s), 1 path(s)") and "REFUSED" not in run.out, run.out
    assert run.doc["read"]["commits"] == 2 and run.doc["kinds"] == {"text": 1}, run.doc


def test_a_planted_term_is_a_refusal_with_one_sentence_and_the_place(tmp_path):
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"docs/n.txt": b"clean\n" + LINE})
    run = scan(s, "--base", s.base, "--head", b)
    assert_refused(run)
    assert (a, "path #1 docs/n.txt:2", "made-up-term") in run.places, run.places
    assert f"commit {a[:12]} (against parent {s.base[:12]}): path #1 docs/n.txt:2  [made-up-term]" in run.out, run.out


def test_the_net_difference_and_one_tree_can_be_scanned(tmp_path):
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": LINE})
    assert_refused(scan(s, "--base", s.base, "--head", a, "--net"))
    assert scan(s, "--base", s.base, "--head", b, "--net").rc == 0                 # the net difference of the whole range is clean
    tree = scan(s, "--tree", a)
    assert_refused(tree)
    assert tree.doc["read"]["paths"] == 2 and tree.doc["read"]["commits"] == 0, tree.doc    # the whole tree, no commit object
    assert scan(s, "--tree", b).rc == 0


def test_all_history_reads_the_first_commit_too(tmp_path):
    s = R.Scratch(tmp_path, base_files={b"README": LINE})
    tip = s.commit({b"README": b"clean\n"}, [s.base])
    assert scan(s, "--base", s.base, "--head", tip).rc == 0
    run = scan(s, "--head", tip, "--all-history")
    assert_refused(run)
    assert any(c == s.base for c, _w, _r in run.places), run.places


def test_the_arguments_must_name_a_range_or_a_tree(tmp_path):
    s = R.Scratch(tmp_path)
    for args in ([], ["--head", s.base], ["--base", s.base, "--head", s.base, "--tree", s.base], ["--head", s.base, "--net", "--all-history"]):
        assert scan(s, *args).rc == 2
    assert_refused(scan(s, "--base", "no-such-ref", "--head", s.base))
    assert_refused(scan(s, "--base", s.base, "--head", s.base))                     # a range with no commit


# ---- the terms files ----------------------------------------------------------------------------------------------------------------

GOOD = "(?i)zorblaxcorp\tZorblaxCorp\tmade up\tmade-up-term\n"
BAD_TERMS = {
    "empty": ("", "empty"),
    "comments only": ("# a comment\n\n", "empty"),
    "not UTF-8": (b"\xff\xfe\x00", "cannot be read"),
    "a bad pattern": (GOOD + "(secretpat\tsecretpat\twhy\n", "line 2: bad regular expression"),
    "a rule that misses its control": ("abc\txyz\twhy\n", "does not match its own control"),
    "a row with two fields": (GOOD + "onlypattern\tcontrol\n", "line 2: malformed row"),
}


@pytest.mark.parametrize("name", sorted(BAD_TERMS))
def test_a_terms_file_that_cannot_be_used_is_a_refusal_that_quotes_no_rule(tmp_path, name):
    content, must_say = BAD_TERMS[name]
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": b"clean\n"})
    bad = tmp_path / "bad.tsv"
    bad.write_bytes(content if isinstance(content, bytes) else content.encode())
    good = tmp_path / "good.tsv"
    good.write_text("(?i)flimflamhost\tflimflamhost\tmade up\tmade-up-host\n")
    run = scan(s, "--base", s.base, "--head", b, terms=[good, bad])
    assert_refused(run, terms=("secretpat", "xyz", "onlypattern"))
    assert "terms file 2" in run.out and must_say in run.out, run.out


def test_a_missing_terms_file_no_terms_file_and_two_equal_ones_are_refusals(tmp_path):
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": b"clean\n"})
    good = tmp_path / "good.tsv"
    good.write_text(GOOD)
    same = tmp_path / "same.tsv"
    same.write_text(GOOD)
    locked = tmp_path / "locked.tsv"
    locked.write_text(GOOD + "# other\n")
    os.chmod(locked, 0)
    cases = [([good, tmp_path / "none.tsv"], "terms file 2: cannot be read"), ([], "no terms file"), ([good, same], "the same content")]
    if os.geteuid() != 0:                       # the administrator reads a file without permission, so that case proves nothing there
        cases.append(([good, locked], "terms file 2: cannot be read"))
    for files, must_say in cases:
        run = scan(s, "--base", s.base, "--head", b, terms=files)
        assert_refused(run)
        assert must_say in run.out, run.out


def test_a_rule_without_a_name_is_named_by_its_line_and_matches_without_regard_to_case(tmp_path):
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": b"x ZORBLAXCORP\n"})
    terms = tmp_path / "t.tsv"
    terms.write_text("# first line\nzorblaxcorp\tzorblaxcorp\tmade up\n")
    run = scan(s, "--base", s.base, "--head", b, terms=[terms])
    assert_refused(run)
    assert {r for _c, _w, r in run.places} == {"rule-2"}, run.places


# ---- the same findings as the guard that matched until now ----------------------------------------------------------------------

def test_the_scan_and_the_guard_give_the_same_findings_over_the_same_objects(tmp_path):
    """The scan matches the terms itself. tools/disclosure_guard.py, which matched them until now, is run over the very folder
    of numbered objects that the scan wrote: for the files and the table of paths, both must name the same lines and rules."""
    s = R.Scratch(tmp_path)
    files = {b"a.txt": b"clean\n" + LINE + b"clean\rname flimflamhost\x0cQuux Widgets " + T + b"\n",
             b"docs/" + T + b".md": b"clean\n", b"b.bmp": b"BM\0\xff " + T + b"\nflimflamhost\n" + b"\0" * 30,
             b"l": (b"120000", b"../" + T), b"c.txt": ("x " + UMLAUT + "\n").encode(), b"d.txt": b"caf\xe9 " + T + b"\n",
             b"e.txt": b"/" + b"Users/" + b"jdoe/checkout\n"}
    a, b = s.planted(files)
    work = tmp_path / "work"
    private = R.private_dir(tmp_path)
    run = scan(s, "--base", s.base, "--head", a, "--work", str(work))
    assert run.rc == 1, run.out
    env = {**s.env, "FACTLATTICE_PUBLISH_VOCAB": str(private / "publish-vocabulary.tsv"), "FACTLATTICE_DISCLOSURE_RULES": str(private / "disclosure-denylist.tsv")}
    report = tmp_path / "guard.json"
    subprocess.run([sys.executable, "-I", str(TOOLS / "disclosure_guard.py"), "--publication", str(work / "raw"), "--report", str(report)],
                   env=env, capture_output=True, timeout=120)
    guard = json.loads(report.read_text())
    assert guard["result"] == "red", guard
    labels = run.doc["objects"]
    theirs = set()
    for f in guard["findings"]:
        if f["rule"].startswith("absolute-"):
            continue                                             # the guard's own structural rules: the caller adds them as a terms file
        name = f["path"]
        if name == "paths":
            theirs.add((f"path #{f['line']}", 0, f["rule"]))
        elif labels[int(name[1:]) - 1].startswith("path #"):
            theirs.add((labels[int(name[1:]) - 1].split(" ")[1], f["line"], f["rule"]))
    ours = set()
    for _c, where, rule in run.places:
        if where.startswith("path #") and "(" not in where:          # a reading in brackets is one the guard does not make
            number, _space, rest = where[len("path "):].partition(" ")
            line = int(rest.rsplit(":", 1)[1])
            ours.add((f"path {number}" if line == 0 else number, line, rule))
    assert theirs and ours == theirs, (sorted(ours), sorted(theirs))
    assert len(ours) >= 9, sorted(ours)


# ---- a list of cases from another project's gate (each must be refused) --------------------------------------------------------

def _zip(body, method):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        z.writestr("a.txt", body)
    return buf.getvalue()


def _png(kind, body):
    import struct
    import zlib

    def chunk(k, b):
        return struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b))
    packed = b"Comment\0\0" + zlib.compress(body) if kind == b"zTXt" else b"Comment\0" + body
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"\0\0\0\1\0\0\0\1\x08\0\0\0\0") + chunk(kind, packed) + chunk(b"IEND", b"")


TWO = PHRASE.encode()
UM = UMLAUT.encode()
CASE_LIST = {
    "0 control, a plain file": ({b"n.txt": LINE}, {}),
    "0 control, a two-word term on one line": ({b"n.txt": b"by " + TWO + b"\n"}, {}),
    "0 control, a non-ASCII term in UTF-8": ({b"n.txt": b"by " + UM + b"\n"}, {}),
    "1a a name with a space": ({b"my notes.txt": LINE}, {}),
    "1b a non-ASCII letter in the name": ({"n\u00f6tes.txt".encode(): LINE}, {}),
    "2a a lone CR": ({b"n.txt": b"a\rname " + T + b"\n"}, {}),
    "2b U+2028": ({b"n.txt": "a\u2028name ".encode() + T + b"\n"}, {}),
    "3 two plus signs, the term on the line": ({b"n.txt": b"++ " + T + b"\n"}, {}),
    "3 two plus signs, the term on the next line": ({b"n.txt": b"++ x\n" + T + b"\n"}, {}),
    "3 two dashes, the term on the line": ({b"n.txt": b"-- " + T + b"\n"}, {}),
    "3 two dashes, the term on the next line": ({b"n.txt": b"-- x\n" + T + b"\n"}, {}),
    "3e two plus signs, appended to a file that exists": ({b"README": b"clean\n++ " + T + b"\n"}, {}),
    "3f two dashes, appended to a file that exists": ({b"README": b"clean\n-- x\n" + T + b"\n"}, {}),
    "4a UTF-16 with a mark": ({b"n.txt": ("x " + TERM + "\n").encode("utf-16")}, {}),
    "4b UTF-16 little endian, no mark": ({b"n.txt": ("a line\nx " + TERM + "\n").encode("utf-16-le")}, {}),
    "4b UTF-16 big endian, no mark": ({b"n.txt": ("a line\nx " + TERM + "\n").encode("utf-16-be")}, {}),
    "4c latin-1, an ASCII term": ({b"n.txt": b"caf\xe9 " + T + b"\n"}, {}),
    "4d latin-1, a term with a non-ASCII letter": ({b"n.txt": b"by " + UMLAUT.encode("latin-1") + b"\n"}, {}),
    "4e UTF-16 with a mark, a term with a non-ASCII letter": ({b"n.txt": ("by " + UMLAUT + "\n").encode("utf-16")}, {}),
    "5a a zip, deflated": ({b"a.zip": _zip(LINE * 9, zipfile.ZIP_DEFLATED)}, {}),
    "5a a zip, stored": ({b"a.zip": _zip(LINE, zipfile.ZIP_STORED)}, {}),
    "5b gzip": ({b"a.gz": gzip.compress(LINE * 9)}, {}),
    "5c a PNG's tEXt": ({b"a.png": _png(b"tEXt", T)}, {}),
    "5c2 a PNG's zTXt": ({b"a.png": _png(b"zTXt", T * 5)}, {}),
    "6a a two-word term wraps": ({b"n.txt": b"made by Quux\nWidgets for us\n"}, {}),
    "6b it wraps, with a comment mark on line 2": ({b"n.txt": b"# made by Quux\n# Widgets for us\n"}, {}),
    "7a a term only in a commit message": ({}, {"msg": b"about " + T + b"\n"}),
    "7b a term only in a file name": ({b"docs/" + T + b".txt": b"clean\n"}, {}),
    "7c the middle commit, the last removes it": ({b"n.txt": LINE}, {}),
}


@pytest.mark.parametrize("name", sorted(CASE_LIST))
def test_each_case_of_the_shared_list_is_refused(tmp_path, name):
    files, how = CASE_LIST[name]
    s = R.Scratch(tmp_path)
    a, b = s.planted(files, **how)
    run = scan(s, "--base", s.base, "--head", b)
    assert_refused(run, terms=(TERM, PHRASE, UMLAUT, "llerzorb"))
    assert any(c == a for c, _w, _r in run.places), run.places


def test_case_0_a_clean_file_passes_and_case_8_a_file_only_in_a_merge_is_refused(tmp_path):
    s = R.Scratch(tmp_path)
    left = s.commit({**s.clean, b"l.txt": b"clean\n"}, [s.base])
    right = s.commit({**s.clean, b"r.txt": b"clean\n"}, [s.base], when=b"1700000001")
    assert scan(s, "--base", s.base, "--head", left).rc == 0
    merge = s.commit({**s.clean, b"l.txt": b"clean\n", b"r.txt": b"clean\n", b"only-in-the-merge.txt": LINE}, [left, right])
    tip = s.commit(s.clean, [merge])
    run = scan(s, "--base", s.base, "--head", tip)
    assert_refused(run)
    assert {c for c, _w, _r in run.places} == {merge}, run.places


def test_case_9_an_object_that_is_broken_is_refused(tmp_path):
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": b"clean and long enough to be damaged\n" * 20})
    oid = s.blob(b"clean and long enough to be damaged\n" * 20).decode()
    path = s.path / ".git" / "objects" / oid[:2] / oid[2:]
    os.chmod(path, 0o644)
    path.write_bytes(path.read_bytes()[:20])
    assert_refused(scan(s, "--base", s.base, "--head", b))
    path.write_bytes(b"not an object")
    assert_refused(scan(s, "--base", s.base, "--head", b))


# ---- refusals that only plumbing can stage -----------------------------------------------------------------------------------------

def test_a_longer_range_than_the_limit_is_refused(tmp_path):
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": b"clean\n"})
    c = s.commit({**s.clean, b"m.txt": b"clean\n"}, [b])
    assert scan(s, "--base", s.base, "--head", c, "--max-commits", "3").rc == 0
    run = scan(s, "--base", s.base, "--head", c, "--max-commits", "2")
    assert_refused(run)
    assert "3 commits, more than 2" in run.out, run.out
    assert _load(SCAN, "_publication_scan_limit").MAX_COMMITS == 200


WHO_LINE = b"x <y> 1 +0000\n"
BAD_COMMITS = {
    "no author": b"tree TREE\nparent BASE\ncommitter " + WHO_LINE + b"\nm\n",
    "an author line that is not one": b"tree TREE\nparent BASE\nauthor a b c\ncommitter " + WHO_LINE + b"\nm\n",
    "two authors": b"tree TREE\nparent BASE\nauthor " + WHO_LINE + b"author " + WHO_LINE + b"committer " + WHO_LINE + b"\nm\n",
    "a parent that is not there": b"tree TREE\nparent " + b"1" * 40 + b"\nauthor " + WHO_LINE + b"committer " + WHO_LINE + b"\nm\n",
    "a parent that is a file": b"tree TREE\nparent BLOB\nauthor " + WHO_LINE + b"committer " + WHO_LINE + b"\nm\n",
    "no header end": b"tree TREE",
}


@pytest.mark.parametrize("name", sorted(BAD_COMMITS))
def test_a_commit_that_cannot_be_read_as_one_is_refused(tmp_path, name):
    s = R.Scratch(tmp_path)
    tree = s.git("rev-parse", s.base + "^{tree}").encode()
    raw = BAD_COMMITS[name].replace(b"TREE", tree).replace(b"BASE", s.base.encode()).replace(b"BLOB", s.blob(b"clean\n"))
    head = s.git("hash-object", "-t", "commit", "-w", "--stdin", "--literally", data=raw)
    run = scan(s, "--base", s.base, "--head", head)
    assert run.rc != 0 and "PASS" not in run.out and "Traceback" not in run.out, run.out


def test_the_base64_of_a_signature_is_read_as_the_bytes_it_holds(tmp_path):
    """Random base64 would match a short rule by chance, and a term inside a signature's packets would not be seen. Only a whole
    signature is read so: base64 letters that are none are matched as they stand too (test_publication_nothing_lost.py)."""
    s = R.Scratch(tmp_path)

    def signed(body):
        return b"gpgsig -----BEGIN PGP SIGNATURE-----\n \n " + body + b"\n -----END PGP SIGNATURE-----\n"

    def packet(body):
        return base64.b64encode(b"\x88" + bytes([len(body) + 1]) + b"\x04" + body)
    letters = (TERM + "x").encode()                                   # 12 base64 letters that spell the term: not a finding
    assert len(letters) % 4 == 0 and letters in packet(base64.b64decode(letters) * 3)
    chance = s.commit(s.clean, [s.base], extra=signed(packet(base64.b64decode(letters) * 3)))
    assert scan(s, "--base", s.base, "--head", chance).rc == 0
    inside = s.commit(s.clean, [s.base], extra=signed(packet(b" issuer " + T + b" \x00\x02")))
    run = scan(s, "--base", s.base, "--head", inside)
    assert_refused(run)
    assert any(w.startswith("gpgsig") for _c, w, _r in run.places), run.places
    broken = s.commit(s.clean, [s.base], extra=signed(b"not base64 at all: " + T))
    assert_refused(scan(s, "--base", s.base, "--head", broken))


def test_held_paths_a_noted_path_and_the_allowed_committer_are_the_callers_to_name(tmp_path):
    s = R.Scratch(tmp_path, base_files={b"README": b"c\n", b"HELD": b"kept/   # why\n#PENDING later/  # not yet\nexact.txt\n"})
    a, b = s.planted({b"kept/a.txt": b"clean\n", b"later/b.txt": b"clean\n", b"exact.txt": b"clean\n", b"exact.txt.bak": b"clean\n", b"watched.py": b"clean\n"})
    plain = scan(s, "--base", s.base, "--head", b)
    assert plain.rc == 0 and plain.doc["noted_paths"] == {}, plain.out
    run = scan(s, "--base", s.base, "--head", b, "--held-paths-file", "HELD", "--held-paths-rule", "must-not-cross", "--note-path", "watched.py")
    assert_refused(run)
    held = [w for _c, w, r in run.places if r == "must-not-cross"]
    assert len(held) == 2 and all(set(w.split(" ")[2].split(":")[0]) <= {"*", "/"} for w in held), run.places
    assert "kept" not in run.out and "exact" not in json.dumps(run.doc["commits"]), run.out
    assert run.doc["noted_paths"] == {"watched.py": [a[:12]]}, run.doc["noted_paths"]
    side = s.commit({**s.clean, b"f": b"c\n"}, [s.base])
    merge = s.commit({**s.clean, b"f": b"c\n"}, [s.base, side], committer=(b"GitHub", R.GITHUB_ADDRESS.encode()))
    assert scan(s, "--base", s.base, "--head", merge).rc == 1
    assert scan(s, "--base", s.base, "--head", merge, "--allow-merge-committer", f"GitHub <{R.GITHUB_ADDRESS}>").rc == 0


class _Answers:
    """A git that gives the sizes of two objects, and then `batch` for their bytes."""

    def __init__(self, sizes, batch):
        self.sizes, self.batch = sizes, batch

    def read(self, _command, how, data):
        return self.sizes if how == "--batch-check" else self.batch


@pytest.mark.parametrize("second", ["right", "another object of the same size", "bytes moved from one object to the next"])
def test_each_object_is_the_one_asked_for_and_has_its_own_size(second):
    """The length of the whole answer is right in every case here, so only the check of each single object can refuse."""
    one, two, other = "1" * 40, "2" * 40, "3" * 40
    batch = {"right": f"{one} blob 3\nabc\n{two} blob 3\ndef\n",
             "another object of the same size": f"{one} blob 3\nabc\n{other} blob 3\ndef\n",
             "bytes moved from one object to the next": f"{one} blob 3\nabcd\n{two} blob 3\nef\n"}[second]
    git = _Answers(f"{one} blob 3\n{two} blob 3\n".encode(), batch.encode())
    if second == "right":
        assert [body for _oid, _kind, body in READ.objects(git, [one, two])] == [b"abc", b"def"]
        return
    with pytest.raises(READ.Refused, match="other bytes"):
        list(READ.objects(git, [one, two]))


# ---- what makes the two files shareable ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", [SCAN, READ_FILE], ids=["scan", "read"])
def test_the_shared_files_need_only_the_standard_library_and_name_no_project(path):
    source = path.read_text(encoding="utf-8")
    assert source.isascii()
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= set(sys.stdlib_module_names), sorted(imported - set(sys.stdlib_module_names))
    low = source.lower()
    for word in ("composeio", "leakcheck", "publish-exclude", "github", "disclosure_guard", "factlattice", "/users/", "/volumes/"):
        assert word not in low, word


def test_the_scan_loads_only_its_own_sibling(tmp_path):
    """Copied alone into an empty folder, the two files run: nothing else of this repository is needed."""
    for f in (SCAN, READ_FILE):
        (tmp_path / f.name).write_bytes(f.read_bytes())
    s = R.Scratch(tmp_path)
    a, b = s.planted({b"n.txt": LINE})
    private = R.private_dir(tmp_path)
    p = subprocess.run([sys.executable, "-I", str(tmp_path / SCAN.name), "--repo", str(s.path), "--base", s.base, "--head", b,
                        "--terms", str(private / "publish-vocabulary.tsv")], capture_output=True, text=True, env=s.env, cwd=tmp_path, timeout=120)
    assert p.returncode == 1 and p.stdout.strip().endswith("."), p.stdout + p.stderr
    assert "REFUSED: 1 finding(s)" in p.stdout, p.stdout


# ---- the reading, from bytes -----------------------------------------------------------------------------------------------------

def test_packed_content_over_the_limit_is_unreadable_and_within_it_is_read():
    data = gzip.compress(b"clean " * 4000)
    small = READ.Budget(limit=1000)
    with pytest.raises(READ.Unreadable, match="over the limit"):
        READ.members(data, "gzip", small)
    budget = READ.Budget()
    assert READ.members(data, "gzip", budget)[0][1] == b"clean " * 4000 and budget.left == READ.LIMIT - 24000
    assert READ.LIMIT == 200 * 1024 * 1024 and READ.MAX_DEPTH == 3


def test_every_character_that_ends_a_line_for_some_program_ends_one_here():
    text = "a\nb\rc\r\nd\x0be\x0cf\x1cg\x1dh\x1ei\x85j\u2028k\u2029l"
    assert READ.split_lines(text) == list("abcdefghijkl")


def test_two_lines_are_joined_with_and_without_the_marks_between_them():
    assert READ.joined(["made by Quux", "Widgets"]) == [(1, "made by Quux Widgets")]
    assert (1, "# made by Quux Widgets for us") in READ.joined(["# made by Quux", "#   Widgets for us"])
    assert (1, 'x = ("made by Quux Widgets")') in READ.joined(['x = ("made by Quux "', '     "Widgets")'])
    assert READ.joined(["one", "", "two"]) == []
    assert len(READ.joined(["a" * 5000, "b" * 5000])[0][1]) == 2 * READ.SIDE + 1


def test_other_forms_are_made_only_for_lines_that_differ():
    assert READ.other_forms(["plain", "also plain"]) == []
    assert (1, "zorb") in READ.other_forms(["zor\u200bb"]) and (1, "m\u00fcller") in READ.other_forms(["mu\u0308ller"])


def test_the_kind_of_content_is_named_or_refused():
    assert READ.kind_of(b"plain text\n") == "text" and READ.kind_of("x".encode("utf-16")) == "text"
    assert READ.kind_of(gzip.compress(b"x")) == "gzip" and READ.kind_of(_zip(b"x", zipfile.ZIP_STORED)) == "zip"
    assert READ.kind_of(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") == "png" and READ.kind_of(b"\0\1\0\0" + b"\0" * 20) == "truetype or opentype font"
    for refused in (b"\0\1\2 no format", b"7z\xbc\xaf\x27\x1c\0", b"%PDF-1.4\n", b"wOF2\0\1\0\0"):
        with pytest.raises(READ.Unreadable):
            READ.kind_of(refused)
