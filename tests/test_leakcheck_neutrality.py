"""The neutrality rules in ComposeIO's leak check: off by decision, honest when asked for.

[CXC-SCL-NEUTRALITY-OFF-UNLESS-ASKED] and [CXC-SCL-NEUTRALITY-OPT-IN-STAYS-HONEST] (corpora/platform-specs/96-composeio-spec-checklist.lts).

What these pin, each against a throwaway git repository and SYNTHETIC ids (no real agent or corpus id appears here):

  DEFAULT OFF, NEVER BY ACCIDENT. `leakcheck.py` loads no neutrality terms unless `--neutrality-terms` names a file. An ambient
  FACTLATTICE_NEUTRALITY_TERMS never loads them (docs/leakcheck/PUBLISHING.md records the owner's decision that agent role names
  are allowed in text). Pinned both ways, so neither removing the strip nor widening it goes unnoticed.

  WHEN ASKED, THE RULES FIRE (the negative controls). A synthetic private corpus id and a synthetic agent id, in a line of added
  text, in an added path, and in a commit message, each make the run RED. A gate fix that only made things pass would fail here.

  WHEN ASKED, THE TWO FALSE-POSITIVE CLASSES ARE GONE, AND NOTHING ELSE WITH THEM.
    - a corpus id whose directory `corpora/<id>/` already ships at the merge base is exempt (its path and a mention of it in text);
      a corpus id with no such directory (a private one, or a new directory the PR adds) still fires.
    - a SHORT agent id (three characters or fewer) is not matched inside the compressed or binary payload of a binary file; it still
      fires in a text file, in a PNG's text chunk, and a LONG id still fires anywhere in a binary file.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import os
import pathlib
import struct
import subprocess
import sys
import zlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
LEAKCHECK = REPO / "tools" / "leakcheck.py"
GUARD = REPO / "tools" / "disclosure_guard.py"

AGENT_LONG = "zz-synthetic-agent"
AGENT_SHORT = "qx"                      # three characters or fewer: matched in UPPER case only (the guard's short-id rule)
CORPUS_PRIVATE = "example-private-corpus"
CORPUS_SHIPPED = "example-shipped-corpus"

SYNTH_VOCAB = "# synthetic\n\\bexample-private-host\\.invalid\\b\texample-private-host.invalid\tsynthetic\tsynthetic-host\n"
SYNTH_DENY = "# synthetic\n(?i)\\bexample corp\\b\tExample Corp\tsynthetic\tsynthetic-org\n"


def _engine_importable() -> bool:
    try:
        for name in ("factlattice.registry", "factlattice_engine.config", "factlattice_engine.privacy"):
            importlib.import_module(name)
    except Exception:  # noqa: BLE001
        return False
    return True


needs_engine = pytest.mark.skipif(not _engine_importable(), reason="the corpus exemption reads the FactLattice engine's registry loader")


def _guard():
    spec = importlib.util.spec_from_file_location("_guard_under_test", GUARD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_terms(path: pathlib.Path, age_seconds: int = 60) -> pathlib.Path:
    g = _guard()
    agents = sorted([AGENT_LONG, AGENT_SHORT])
    corpora = sorted([CORPUS_PRIVATE, CORPUS_SHIPPED])
    stamp = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=age_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = {"_header": {"generated_at": stamp, "generator": "synthetic", "sha256": g._neutrality_digest(agents, corpora, []),
                       "sources": {"hand_additions": {"synthetic": True}}},
           "agent_ids": agents, "corpus_ids": corpora, "word_ids": []}
    path.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
    return path


def git(repo, *args, data=None):
    p = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], capture_output=True, input=data)
    assert p.returncode == 0, p.stderr.decode(errors="replace")
    return p.stdout.decode(errors="replace").strip()


def commit(repo, files: dict, message="change"):
    for rel, content in files.items():
        f = repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        git(repo, "add", rel)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def world(tmp_path):
    """-> (repo, base sha, private dir, terms file). The base ships corpora/<CORPUS_SHIPPED>/a.lts and one clean text file."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    base = commit(repo, {f"corpora/{CORPUS_SHIPPED}/a.lts": "# synthetic public corpus file\n", "README.md": "clean\n"}, "base")
    pdir = tmp_path / "private"
    pdir.mkdir()
    (pdir / "publish-vocabulary.tsv").write_text(SYNTH_VOCAB, encoding="utf-8")
    (pdir / "disclosure-denylist.tsv").write_text(SYNTH_DENY, encoding="utf-8")
    return repo, base, pdir, write_terms(tmp_path / "terms.json")


def run_leakcheck(repo, base, pdir, *extra, env_extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACTLATTICE_")}
    env.update(env_extra or {})
    p = subprocess.run([sys.executable, "-I", str(LEAKCHECK), "diff", "--base", base, "--head", "HEAD", "--repo", str(repo),
                        "--private-dir", str(pdir), *extra], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


def png(chunks: dict, idat: bytes) -> bytes:
    """A syntactically valid PNG: signature, IHDR, the given text chunks, one IDAT holding `idat` verbatim, IEND."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    for kind, body in chunks.items():
        out += chunk(kind.encode("ascii"), body)
    return out + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


# bytes that are NOT valid UTF-8 and hold NULs, with a short id standing alone between non-alphanumerics: the shape of the
# false positive found in a compressed PNG (python/tests/render/reference_images/svg_anim_synthetic_t0_0.png)
COINCIDENCE = b"\x00\x01\xff\xfe\x00 QX \x00\xfe\xff\x00\x02"


# --- the default: off, and not turned on by the environment --------------------------------------------------------

def test_default_run_loads_no_neutrality_terms_and_says_so(world):
    repo, base, pdir, _terms = world
    commit(repo, {"notes.txt": f"mentions {AGENT_LONG} and {CORPUS_PRIVATE}\n"})
    rc, out = run_leakcheck(repo, base, pdir)
    assert rc == 0, out
    assert "NOT LOADED" in out and "RESULT: GREEN" in out


def test_ambient_environment_never_loads_neutrality_terms(world):
    repo, base, pdir, terms = world
    commit(repo, {"notes.txt": f"mentions {AGENT_LONG}\n"})
    rc, out = run_leakcheck(repo, base, pdir, env_extra={"FACTLATTICE_NEUTRALITY_TERMS": str(terms)})
    assert rc == 0, out
    assert "NOT LOADED" in out


# --- asked for: the rules fire (negative controls) -----------------------------------------------------------------

def test_optin_a_real_agent_id_in_added_text_is_red(world):
    repo, base, pdir, terms = world
    commit(repo, {"notes.txt": f"the {AGENT_LONG} wrote this\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "[neutrality-agent-id]" in out and "RESULT: RED" in out


def test_optin_a_private_corpus_id_in_added_text_is_red(world):
    repo, base, pdir, terms = world
    commit(repo, {"notes.txt": f"see {CORPUS_PRIVATE} for details\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "[neutrality-corpus-id]" in out


def test_optin_a_new_directory_named_for_a_private_corpus_is_red(world):
    repo, base, pdir, terms = world
    commit(repo, {f"corpora/{CORPUS_PRIVATE}/x.lts": "# clean content\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "[neutrality-corpus-id]" in out


def test_optin_an_agent_id_in_a_commit_message_is_red(world):
    repo, base, pdir, terms = world
    commit(repo, {"ok.txt": "clean\n"}, message=f"fix by {AGENT_LONG}")
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "commit-messages.txt" in out and "[neutrality-agent-id]" in out


def test_optin_a_stale_terms_file_refuses_and_is_not_green(world, tmp_path):
    repo, base, pdir, _terms = world
    stale = write_terms(tmp_path / "stale.json", age_seconds=7 * 3600)
    commit(repo, {"ok.txt": "clean\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(stale))
    assert rc == 1, out
    assert "stale" in out and "RESULT: GREEN" not in out


def test_optin_a_missing_terms_file_refuses(world, tmp_path):
    repo, base, pdir, _terms = world
    commit(repo, {"ok.txt": "clean\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(tmp_path / "absent.json"))
    assert rc == 1, out


# --- asked for: a corpus that already ships is not a disclosure; a private one still is ----------------------------

@needs_engine
def test_optin_a_file_added_to_a_shipped_corpus_directory_is_green(world):
    repo, base, pdir, terms = world
    commit(repo, {f"corpora/{CORPUS_SHIPPED}/b.lts": "# clean content\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 0, out
    assert "RESULT: GREEN" in out
    assert "1 generated corpus id(s) exempt as shipped corpora" in out


@needs_engine
def test_optin_a_mention_of_a_shipped_corpus_in_text_is_green_but_a_private_one_beside_it_is_red(world):
    repo, base, pdir, terms = world
    commit(repo, {"notes.txt": f"see {CORPUS_SHIPPED}\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 0, out
    commit(repo, {"notes2.txt": f"see {CORPUS_SHIPPED} and {CORPUS_PRIVATE}\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "[neutrality-corpus-id]" in out


@needs_engine
def test_optin_a_directory_that_ships_only_at_head_is_not_exempt(world):
    """The exemption is read at the merge base: a PR cannot add a directory to launder its own id."""
    repo, base, pdir, terms = world
    commit(repo, {f"corpora/{CORPUS_PRIVATE}/x.lts": "# clean\n"})
    commit(repo, {f"corpora/{CORPUS_PRIVATE}/y.lts": "# clean\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out


def test_derived_registry_lists_exactly_the_corpus_directories_at_the_revision(world, tmp_path):
    repo, base, _pdir, _terms = world
    spec = importlib.util.spec_from_file_location("_leakcheck_under_test", LEAKCHECK)
    lc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lc)
    commit(repo, {f"corpora/{CORPUS_PRIVATE}/x.lts": "# clean\n"})            # added after BASE: not listed for BASE
    reg = lc.write_corpus_registry(repo, base, tmp_path / "w")
    doc = json.loads(pathlib.Path(reg).read_text(encoding="utf-8"))
    assert sorted(doc) == [CORPUS_SHIPPED]
    assert pathlib.Path(reg).parent.name == "private"                     # the guard's trunk rule: <trunk>/private/<registry file>


# --- asked for: a short id is not read out of compressed bytes, and still fires where it is real -------------------

def test_optin_a_short_id_coincidence_inside_binary_bytes_is_green(world):
    repo, base, pdir, terms = world
    commit(repo, {"img/a.bin": COINCIDENCE})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 0, out


def test_optin_a_short_id_coincidence_inside_png_pixel_data_is_green(world):
    repo, base, pdir, terms = world
    commit(repo, {"img/a.png": png({}, COINCIDENCE)})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 0, out


def test_optin_a_real_short_id_in_a_text_file_is_red(world):
    repo, base, pdir, terms = world
    commit(repo, {"notes.txt": f"owner: {AGENT_SHORT.upper()}\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "[neutrality-agent-id]" in out


def test_optin_a_real_short_id_in_a_png_text_chunk_is_red(world):
    repo, base, pdir, terms = world
    commit(repo, {"img/a.png": png({"tEXt": b"Author\x00" + AGENT_SHORT.upper().encode()}, COINCIDENCE)})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "[neutrality-agent-id]" in out


def test_optin_a_real_short_id_in_a_compressed_png_text_chunk_is_red(world):
    repo, base, pdir, terms = world
    body = b"Comment\x00\x00" + zlib.compress(f"written by {AGENT_SHORT.upper()} today".encode())
    commit(repo, {"img/a.png": png({"zTXt": body}, COINCIDENCE)})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out


def test_optin_a_long_agent_id_inside_binary_bytes_is_still_red(world):
    repo, base, pdir, terms = world
    commit(repo, {"img/a.bin": b"\x00\xff\xfe" + AGENT_LONG.encode() + b"\x00\xfe"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
    assert "[neutrality-agent-id]" in out


def test_a_text_file_holding_a_nul_byte_does_not_hide_a_short_id(world):
    """Valid UTF-8 with a NUL is still text: adding a NUL must not switch the short-id rule off."""
    repo, base, pdir, terms = world
    commit(repo, {"notes.txt": f"owner: {AGENT_SHORT.upper()}\x00\n"})
    rc, out = run_leakcheck(repo, base, pdir, "--neutrality-terms", str(terms))
    assert rc == 1, out
