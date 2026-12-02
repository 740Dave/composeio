"""Per-platform exact goldens in the shared conformance verifier
(architect ruling 2, RULINGS-PI-FIX-2026-12-02; spec 12 known limit:
linear-filtered image sampling under rotation is not bit-identical across
Skia builds).

The verifier looks up an exact golden by scene AND by platform key
(OS, machine architecture, skia-python version).  The default golden
applies when no platform golden exists for the key.  A platform golden is
ADMITTED only with its diff image and its diagnosis file beside it, and the
diagnosis must describe exactly the files it sits beside; otherwise it is
REFUSED and the scene fails loudly (never a silent fall-back to the default,
which would hide the refusal).  Every golden stays EXACT: a platform golden
is another exact golden, not a tolerance.
"""
import hashlib
import json
import os
import shutil

import numpy as np
import pytest
from PIL import Image

from composeio.render import conformance as conf
from composeio.render.skia_backend import SkiaCanvas

SCENE = "pattern_seam"          # cheap exact scene for the synthetic cases
OTHER_KEY = "plan9-mips-skia-python-0.0.0"


def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _plant(png_path, npix=1, row=100, col0=60):
    g = np.asarray(Image.open(png_path).convert("RGBA")).astype(np.int32).copy()
    bg = g[5, 5].copy()
    for k in range(npix):
        g[row, col0 + k] = (g[row, col0 + k] + bg) // 2
    Image.fromarray(g.astype(np.uint8)).save(png_path)


def _diff_mask(a_png, b_png, out_png):
    a = np.asarray(Image.open(a_png).convert("RGBA")).astype(np.int32)
    b = np.asarray(Image.open(b_png).convert("RGBA")).astype(np.int32)
    m = (np.abs(a - b).max(-1) > 0)
    rgb = np.zeros(a.shape[:2] + (3,), np.uint8)
    rgb[m] = (255, 0, 0)
    Image.fromarray(rgb).save(out_png)
    return int(m.sum())


def _make_platform_golden(golden_dir, key, scene_name, *, platform_png,
                          diagnosis=True, diff=True, **overrides):
    """Write a platform golden for *key*/*scene_name* from *platform_png*, with
    its diff image and diagnosis beside it (each omittable)."""
    d = os.path.join(golden_dir, conf.PLATFORM_GOLDEN_SUBDIR, key)
    os.makedirs(d, exist_ok=True)
    pg = os.path.join(d, f"{scene_name}.png")
    shutil.copyfile(platform_png, pg)
    default = os.path.join(golden_dir, f"{scene_name}.png")
    n = None
    if diff:
        n = _diff_mask(default, pg, os.path.join(d, f"{scene_name}.diff.png"))
    if diagnosis:
        doc = {"scene": scene_name, "platform_key": key,
               "platform_golden_sha256": _sha(pg),
               "default_golden_sha256": _sha(default),
               "differing_pixels": n if n is not None else 0,
               "diff_image": f"{scene_name}.diff.png",
               "cause": "test fixture", "evidence": ["test fixture"],
               "ratified_by": "test fixture"}
        doc.update(overrides)
        with open(os.path.join(d, f"{scene_name}.diagnosis.json"), "w") as fh:
            json.dump(doc, fh)
    return pg


@pytest.fixture
def golden_copy(tmp_path):
    d = tmp_path / "golden"
    shutil.copytree(conf.GOLDEN_DIR, d)
    return str(d)


def _verify(golden_dir, out_dir, only, key=None):
    scenes = [s for s in conf.SCENES if s.name in only]
    return conf.verify_backend(SkiaCanvas, conf.CAP_FULL,
                               golden_dir=golden_dir, out_dir=str(out_dir),
                               scenes=scenes, platform_key=key)


def _render(scene_name, out_png):
    scene = [s for s in conf.SCENES if s.name == scene_name][0]
    c = SkiaCanvas()
    conf.render_scene(c, scene)
    c.save_png(out_png)
    return out_png


# --- the key ---------------------------------------------------------------

def test_platform_key_is_os_arch_and_skia_python_version():
    import importlib.metadata
    import platform
    key = conf.platform_key()
    assert key == (f"{platform.system().lower()}-{platform.machine().lower()}"
                   f"-skia-python-{importlib.metadata.version('skia-python')}")


# --- admission -------------------------------------------------------------

def test_platform_golden_for_this_key_is_used_when_admitted(golden_copy,
                                                           tmp_path):
    """The default golden carries a planted 1-px fault; the platform golden
    for THIS key is the true render with its diff + diagnosis.  The verifier
    must compare against the platform golden, exactly."""
    key = conf.platform_key()
    true_png = _render(SCENE, str(tmp_path / "true.png"))
    _plant(os.path.join(golden_copy, f"{SCENE}.png"), 1)
    _make_platform_golden(golden_copy, key, SCENE, platform_png=true_png)
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["golden"] == f"platform/{key}", r
    assert r["status"] == "PASS", r
    assert r["differing_pixels"] == 0


def test_platform_golden_is_still_exact(golden_copy, tmp_path):
    """A platform golden is an exact golden, not a tolerance: a 1-px fault
    planted in the PLATFORM golden fails."""
    key = conf.platform_key()
    bad = _render(SCENE, str(tmp_path / "bad.png"))
    _plant(bad, 1)
    _make_platform_golden(golden_copy, key, SCENE, platform_png=bad)
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["golden"] == f"platform/{key}", r
    assert r["status"] == "FAIL", r
    assert r["differing_pixels"] == 1


def test_NEG_platform_golden_without_diagnosis_is_refused(golden_copy,
                                                          tmp_path):
    key = conf.platform_key()
    true_png = _render(SCENE, str(tmp_path / "true.png"))
    _make_platform_golden(golden_copy, key, SCENE, platform_png=true_png,
                          diagnosis=False)
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["status"] == "FAIL", r
    assert "diagnosis" in r["refused"], r


def test_NEG_platform_golden_without_diff_image_is_refused(golden_copy,
                                                           tmp_path):
    key = conf.platform_key()
    true_png = _render(SCENE, str(tmp_path / "true.png"))
    _make_platform_golden(golden_copy, key, SCENE, platform_png=true_png,
                          diff=False)
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["status"] == "FAIL", r
    assert "diff image" in r["refused"], r


@pytest.mark.parametrize("field,value,needle", [
    ("platform_golden_sha256", "0" * 64, "platform_golden_sha256"),
    ("default_golden_sha256", "0" * 64, "default_golden_sha256"),
    ("platform_key", OTHER_KEY, "platform_key"),
    ("scene", "rects", "scene"),
    ("differing_pixels", 7, "differing_pixels"),
    ("ratified_by", "", "ratified_by"),
])
def test_NEG_diagnosis_that_does_not_describe_its_files_is_refused(
        golden_copy, tmp_path, field, value, needle):
    """The diagnosis is bound to the bytes beside it: a swapped platform
    PNG, a regenerated default golden, a wrong key/scene, a pixel count
    that is not the measured one, or no ratification, all refuse."""
    key = conf.platform_key()
    true_png = _render(SCENE, str(tmp_path / "true.png"))
    _make_platform_golden(golden_copy, key, SCENE, platform_png=true_png,
                          **{field: value})
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["status"] == "FAIL", r
    assert needle in r["refused"], r


def test_NEG_refusal_fails_the_cli_verify_route(golden_copy, tmp_path,
                                                capsys):
    key = conf.platform_key()
    true_png = _render(SCENE, str(tmp_path / "true.png"))
    _make_platform_golden(golden_copy, key, SCENE, platform_png=true_png,
                          diagnosis=False)
    rc = conf.main(["--verify", "--golden-dir", golden_copy,
                    "--out-dir", str(tmp_path / "cli")])
    out = capsys.readouterr().out
    assert rc == 1
    line = [ln for ln in out.splitlines() if ln.strip().startswith(SCENE)][0]
    assert "FAIL" in line and "refused" in line


# --- the default still governs elsewhere ---------------------------------

def test_default_golden_used_and_exact_when_no_platform_golden(golden_copy,
                                                               tmp_path):
    """No platform golden for this key: the default golden is used, and it
    is still exact (a planted 1-px fault fails)."""
    _plant(os.path.join(golden_copy, f"{SCENE}.png"), 1)
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["golden"] == "default", r
    assert r["status"] == "FAIL", r
    assert r["differing_pixels"] == 1


def test_platform_golden_for_a_different_key_is_ignored(golden_copy,
                                                        tmp_path):
    """A fully-admissible platform golden for ANOTHER key (here a faulted
    image) has no effect on this host: the default golden governs."""
    bad = _render(SCENE, str(tmp_path / "bad.png"))
    _plant(bad, 5)
    _make_platform_golden(golden_copy, OTHER_KEY, SCENE, platform_png=bad)
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["golden"] == "default", r
    assert r["status"] == "PASS", r
    assert r["differing_pixels"] == 0


def test_NEG_ignored_key_does_not_mask_a_default_fault(golden_copy, tmp_path):
    """Another key's platform golden that happens to MATCH this host's render
    must not rescue a faulted default golden."""
    true_png = _render(SCENE, str(tmp_path / "true.png"))
    _plant(os.path.join(golden_copy, f"{SCENE}.png"), 1)
    _make_platform_golden(golden_copy, OTHER_KEY, SCENE, platform_png=true_png)
    r = _verify(golden_copy, tmp_path / "out", {SCENE})[SCENE]
    assert r["golden"] == "default", r
    assert r["status"] == "FAIL", r
    assert r["differing_pixels"] == 1


# --- the packaged Pi golden ------------------------------------------------

PI_KEY = "linux-aarch64-skia-python-144.0.post2"
PI_SCENE = "pattern_translucent_xform"


def test_packaged_pi_golden_is_admitted_for_its_key_only():
    path, source, refused = conf.resolve_golden(conf.GOLDEN_DIR, PI_SCENE,
                                                PI_KEY)
    assert refused is None, refused
    assert source == f"platform/{PI_KEY}"
    assert path == os.path.join(conf.GOLDEN_DIR, conf.PLATFORM_GOLDEN_SUBDIR,
                                PI_KEY, f"{PI_SCENE}.png")
    # it differs from the default golden by the one diagnosed pixel
    a = np.asarray(Image.open(path).convert("RGBA")).astype(int)
    b = np.asarray(Image.open(os.path.join(conf.GOLDEN_DIR,
                                           f"{PI_SCENE}.png")).convert("RGBA")).astype(int)
    ys, xs = np.nonzero(np.abs(a - b).max(-1))
    assert list(zip(xs.tolist(), ys.tolist())) == [(269, 164)]
    # every other scene on that key falls back to the default
    for s in conf.SCENES:
        if s.name != PI_SCENE:
            _, src, ref = conf.resolve_golden(conf.GOLDEN_DIR, s.name, PI_KEY)
            assert (src, ref) == ("default", None), s.name


def test_only_the_ratified_platform_golden_is_packaged():
    """Platform goldens are admitted one ratified case at a time: the tree
    holds exactly the Pi xform golden and its two companion files."""
    root = os.path.join(conf.GOLDEN_DIR, conf.PLATFORM_GOLDEN_SUBDIR)
    found = sorted(os.path.relpath(os.path.join(dp, f), root)
                   for dp, _, fs in os.walk(root) for f in fs)
    assert found == sorted(os.path.join(PI_KEY, f) for f in (
        f"{PI_SCENE}.png", f"{PI_SCENE}.diff.png",
        f"{PI_SCENE}.diagnosis.json"))
