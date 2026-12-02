"""A scene with no golden to compare against is NOT verified: the shared
verifier must FAIL it (not report NO_GOLDEN and pass the run).

Architect ruling 1 after the Pi QA, 2026-12-02: a pass that compares nothing
is an instrument that can only report success.  A missing default golden
(and no admitted platform golden) fails the scene, is named in the CLI
output, counts as a failure in the summary, and the CLI exits non-zero.

Negative: remove one default golden in a COPY of the golden dir.
Control: every other scene in that same copy still passes.
"""
import os
import shutil

import pytest

from composeio.render import conformance as conf
from composeio.render.skia_backend import SkiaCanvas

# a scene with no platform golden on any committed key, so only the default
# governs it
REMOVED = "rects"


@pytest.fixture
def golden_copy_missing_one(tmp_path):
    d = tmp_path / "golden"
    shutil.copytree(conf.GOLDEN_DIR, d)
    os.remove(d / f"{REMOVED}.png")
    assert not any((d / conf.PLATFORM_GOLDEN_SUBDIR).glob(f"*/{REMOVED}.png"))
    return str(d)


def test_NEG_missing_default_golden_fails_the_scene(golden_copy_missing_one,
                                                    tmp_path):
    res = conf.verify_backend(SkiaCanvas, conf.CAP_FULL,
                              golden_dir=golden_copy_missing_one,
                              out_dir=str(tmp_path / "out"))
    r = res[REMOVED]
    assert r["status"] == "FAIL", r
    assert r.get("missing_golden"), r
    # control: the other scenes in the same copy still pass
    others = {k: v["status"] for k, v in res.items() if k != REMOVED}
    assert others and all(s == "PASS" for s in others.values()), others
    assert len(res) == len(conf.SCENES)


def test_NEG_missing_default_golden_fails_the_cli(golden_copy_missing_one,
                                                  tmp_path, capsys):
    rc = conf.main(["--verify", "--golden-dir", golden_copy_missing_one,
                    "--out-dir", str(tmp_path / "cli")])
    out = capsys.readouterr().out
    print(out)
    assert rc == 1
    line = [ln for ln in out.splitlines()
            if ln.strip().startswith(REMOVED + " ")][0]
    assert "FAIL" in line and "no golden" in line
    n = len(conf.SCENES)
    assert f"FAIL: {n - 1}/{n} scenes conformant" in out


def test_NEG_platform_golden_without_default_still_fails(tmp_path):
    """No default but a platform golden present: the platform golden cannot
    be admitted (nothing to diagnose against) -> FAIL, never a pass."""
    d = tmp_path / "golden"
    shutil.copytree(conf.GOLDEN_DIR, d)
    pdir = d / conf.PLATFORM_GOLDEN_SUBDIR / "test-key"
    pdir.mkdir(parents=True)
    shutil.move(str(d / f"{REMOVED}.png"), str(pdir / f"{REMOVED}.png"))
    scenes = [s for s in conf.SCENES if s.name == REMOVED]
    res = conf.verify_backend(SkiaCanvas, conf.CAP_FULL, golden_dir=str(d),
                              out_dir=str(tmp_path / "out"), scenes=scenes,
                              platform_key="test-key")
    assert res[REMOVED]["status"] == "FAIL", res[REMOVED]


def test_control_all_goldens_present_cli_passes(tmp_path, capsys):
    rc = conf.main(["--verify", "--out-dir", str(tmp_path / "cli")])
    out = capsys.readouterr().out
    n = len(conf.SCENES)
    assert rc == 0, out
    assert f"PASS: {n}/{n} scenes conformant" in out
