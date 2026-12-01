"""The in-process corpus seat honours the public-first split.

Four out-of-repo corpora are FROZEN copies (each holds a FROZEN.md); their live
copy is the repo's ``corpora/<name>``.  ``intelligence-console`` is SPLIT: private
files stay out of the repo, public files live in the repo.  ``repo_corpus_roots``
must therefore seat the repo copy for a frozen corpus, both halves for a split one,
and leave every other corpus alone.
"""
from __future__ import annotations

import os
import sys

import pytest

_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _PY not in sys.path:
    sys.path.insert(0, _PY)

from composeio import bootstrap_paths  # noqa: E402
from composeio.decision_ops import _corpusseat  # noqa: E402


def _touch(path, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


@pytest.fixture
def seat(tmp_path, monkeypatch):
    out = tmp_path / "out" / "corpora"
    repo = tmp_path / "repo"
    # frozen: out-of-repo copy has FROZEN.md, repo has the live copy
    _touch(str(out / "frozen-one" / "FROZEN.md"))
    _touch(str(out / "frozen-one" / "stale.lts"))
    _touch(str(repo / "corpora" / "frozen-one" / "live.lts"))
    # unfrozen, private only
    _touch(str(out / "private-only" / "p.lts"))
    # split: private files out, public files in repo
    _touch(str(out / "split-one" / "private-a.lts"))
    _touch(str(out / "split-one" / "private-b.lts"))
    _touch(str(out / "split-one" / "notes.txt"))
    _touch(str(repo / "corpora" / "split-one" / "public.lts"))
    # frozen but the repo copy is absent (installed package): old behaviour
    _touch(str(out / "frozen-norepo" / "FROZEN.md"))
    _touch(str(out / "frozen-norepo" / "keep.lts"))
    monkeypatch.setattr(bootstrap_paths, "CORPORA_DIR", out)
    monkeypatch.setattr(bootstrap_paths, "DEFECTS_DIR", out.parent / "defects")
    monkeypatch.setattr(bootstrap_paths, "REPO_ROOT", repo)
    return _corpusseat.repo_corpus_roots(), out, repo


def test_frozen_corpus_seats_repo_copy_only(seat):
    roots, out, repo = seat
    assert [r["path"] for r in roots["frozen-one"]] == [str(repo / "corpora" / "frozen-one")]
    assert all("only_file" not in r for r in roots["frozen-one"])


def test_unfrozen_private_corpus_unchanged(seat):
    roots, out, _ = seat
    assert roots["private-only"] == [{"path": str(out / "private-only"), "area": None}]


def test_split_corpus_seats_private_files_and_public_dir(seat):
    roots, out, repo = seat
    specs = roots["split-one"]
    assert {"path": str(repo / "corpora" / "split-one"), "area": None} in specs
    pinned = sorted(r["only_file"] for r in specs if r["path"] == str(out / "split-one"))
    assert pinned == ["private-a.lts", "private-b.lts"]
    # no private root is seated whole (that would be unpinned)
    assert not any(r["path"] == str(out / "split-one") and "only_file" not in r for r in specs)


def test_frozen_without_repo_copy_keeps_old_behaviour(seat):
    roots, out, _ = seat
    assert roots["frozen-norepo"] == [{"path": str(out / "frozen-norepo"), "area": None}]
