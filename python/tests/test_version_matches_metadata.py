"""composeio.__version__ must equal the version in the package metadata.

The version is written twice: in composeio/__init__.py and in pyproject.toml,
which becomes the wheel's METADATA. A release that bumps one and not the other
ships a package that reports the wrong version. This test makes them one fact.

Run from the source tree, the metadata is read from pyproject.toml beside the
imported package. Run against an installed wheel (no pyproject.toml beside the
package), it is read from the installed distribution's metadata. Either way the
source is the one that belongs to the package actually imported, never some
other copy that happens to be installed in the interpreter.
"""
from __future__ import annotations

import importlib.metadata
from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = pytest.importorskip("tomli")

import composeio


def _pyproject_version(text: str) -> "str | None":
    project = tomllib.loads(text).get("project", {})
    if project.get("name") != "composeio":
        return None
    return project.get("version")


def _installed_version_owning(init_file: Path) -> "str | None":
    """The metadata version of the installed composeio whose files include
    ``init_file``, or None when no installed distribution owns it."""
    try:
        dist = importlib.metadata.distribution("composeio")
    except importlib.metadata.PackageNotFoundError:
        return None
    for f in dist.files or ():
        if f.name == "__init__.py" and f.parent.as_posix() == "composeio":
            if Path(dist.locate_file(f)).resolve() == init_file:
                return dist.version
    return None


def metadata_version() -> "tuple[str, str]":
    """(version, where it was read) for the imported composeio package."""
    init_file = Path(composeio.__file__).resolve()
    pyproject = init_file.parent.parent / "pyproject.toml"
    if pyproject.is_file():
        version = _pyproject_version(pyproject.read_text(encoding="utf-8"))
        if version is not None:
            return version, str(pyproject)
    version = _installed_version_owning(init_file)
    if version is None:
        pytest.skip("the imported composeio has neither a pyproject.toml beside it "
                    "nor an installed distribution that owns it")
    return version, "installed distribution metadata"


def test_version_equals_metadata_version():
    version, where = metadata_version()
    assert composeio.__version__ == version, (
        f"composeio.__version__ is {composeio.__version__!r} but {where} says {version!r}")


def test_reader_sees_a_mismatch_and_a_foreign_project():
    # Negative controls: the reader must report what the file says, and must
    # not read another project's version as composeio's.
    assert _pyproject_version('[project]\nname = "composeio"\nversion = "9.9.9"\n') == "9.9.9"
    assert _pyproject_version('[project]\nname = "composebus"\nversion = "0.1.2"\n') is None
