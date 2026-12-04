"""Every extra that installs the MCP SDK must refuse version 2.

composeio.transport_mcp uses the version 1 server interface (`@server.list_tools()`), which mcp 2 removed. With only a
floor, a fresh install takes mcp 2 and the MCP connector cannot start. The requirement is written twice (`mcp` and `all`).
"""
from __future__ import annotations

from pathlib import Path

import pytest
from packaging.requirements import Requirement  # pytest itself depends on packaging

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = pytest.importorskip("tomli")

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


@pytest.mark.parametrize("extra", ["mcp", "all"])
def test_the_extra_takes_mcp_1_and_refuses_mcp_2(extra):
    extras = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    [mcp] = [r for r in map(Requirement, extras[extra]) if r.name == "mcp"]
    assert mcp.specifier.contains("1.25.0"), str(mcp)
    for version in ("2.0.0rc1", "2.0.0", "2.3.0", "3.0.0"):
        assert not mcp.specifier.contains(version, prereleases=True), f"extra {extra!r}: {mcp} allows mcp {version}"
