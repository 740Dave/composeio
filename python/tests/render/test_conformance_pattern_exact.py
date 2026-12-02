"""[CXC-R-DRAW-PATTERN-SHADER-EVIDENCE] seam-tolerance: the SHARED golden
verifier (`conformance.verify_backend`, the `--verify` route every backend
uses) compares the pattern-shader goldens EXACTLY, through a per-golden exact
flag, and keeps its general near-match threshold for every other golden.

Negative control: a 20-pixel hairline seam planted in a COPY of the
pattern_seam golden scores ~99.97 % near-match, so the general 99.9 % gate
passes it.  The exact flag must make the shared verifier FAIL it.
"""
import os
import shutil

import numpy as np
import pytest
from PIL import Image

from composeio.render import conformance as conf
from composeio.render.skia_backend import SkiaCanvas

EXACT_SCENES = {"pattern_seam", "pattern_circles", "pattern_translucent",
                "pattern_translucent_xform", "pattern_translucent_scaled"}


def _plant_seam(png_path: str, npix: int, row: int = 100, col0: int = 60):
    """A hairline: a run of pixels blended half-way to the background,
    inside the filled rect (the same plant QA used)."""
    g = np.asarray(Image.open(png_path).convert("RGBA")).astype(np.int32).copy()
    bg = g[5, 5].copy()
    for k in range(npix):
        g[row, col0 + k] = (g[row, col0 + k] + bg) // 2
    Image.fromarray(g.astype(np.uint8), "RGBA").save(png_path)


@pytest.fixture
def golden_copy(tmp_path):
    d = tmp_path / "golden"
    shutil.copytree(conf.GOLDEN_DIR, d)
    return str(d)


def _verify(golden_dir, out_dir, only):
    scenes = [s for s in conf.SCENES if s.name in only]
    return conf.verify_backend(SkiaCanvas, conf.CAP_FULL,
                               golden_dir=golden_dir, out_dir=str(out_dir),
                               scenes=scenes)


def test_exact_flag_is_set_on_the_pattern_goldens_only():
    flagged = {s.name for s in conf.SCENES if s.exact}
    assert flagged == EXACT_SCENES


def test_unmodified_pattern_goldens_pass_exactly(tmp_path):
    res = _verify(conf.GOLDEN_DIR, tmp_path, EXACT_SCENES)
    for name in EXACT_SCENES:
        r = res[name]
        assert r["status"] == "PASS", r
        assert r["exact"] is True
        assert r["differing_pixels"] == 0


@pytest.mark.parametrize("npix", [1, 20, 70])
def test_NEG_planted_seam_in_golden_copy_fails_the_shared_verifier(
        golden_copy, tmp_path, npix):
    _plant_seam(os.path.join(golden_copy, "pattern_seam.png"), npix)
    res = _verify(golden_copy, tmp_path / "out", {"pattern_seam"})
    r = res["pattern_seam"]
    print(npix, r)
    # the seam is far inside the general near-match tolerance ...
    assert r["near_match_pct"] >= 99.9
    # ... and the exact flag fails it anyway
    assert r["status"] == "FAIL", r
    assert r["differing_pixels"] == npix


def test_NEG_planted_seam_fails_the_cli_verify_route(golden_copy, tmp_path,
                                                      capsys):
    """`python -m composeio.render.conformance --verify` is the route other
    backends use; it must exit non-zero on the planted seam."""
    _plant_seam(os.path.join(golden_copy, "pattern_seam.png"), 20)
    rc = conf.main(["--verify", "--golden-dir", golden_copy,
                    "--out-dir", str(tmp_path / "cli")])
    out = capsys.readouterr().out
    print(out)
    assert rc == 1
    line = [ln for ln in out.splitlines() if "pattern_seam" in ln][0]
    assert "FAIL" in line and "exact" in line


def test_general_threshold_kept_for_non_exact_goldens(golden_copy, tmp_path):
    """The same 20-pixel plant in an ordinary golden still passes: the
    exact flag is per-golden, not a tightening of the shared gate."""
    _plant_seam(os.path.join(golden_copy, "rects.png"), 20, row=60, col0=40)
    res = _verify(golden_copy, tmp_path / "out", {"rects"})
    r = res["rects"]
    assert r["exact"] is False
    assert r["status"] == "PASS", r
    assert r["near_match_pct"] < 100.0
