"""Completeness test for the ComposeIO block catalog.

The block catalog lives in ``corpora/platform-specs/49-capability-map.lts``:
one node per reusable building block, tagged ``kind: block``, with one
``- source: <repo-relative path>`` line per path the block owns.

This test scans a fixed population of repository paths (the places where
reusable blocks live) and asserts:

* coverage: every scanned path is the ``source`` of some block node;
* no dangling source: every ``source`` exists on disk, except ``source: NONE``,
  which is allowed only on a block whose maturity is ``specd-not-built``;
* no double claim: no path is claimed by two block nodes;
* required facets: every block carries the facets the catalog's model node
  defines, and ``block-kind`` / ``maturity`` take only legal values;
* the scan is not empty: the population is above a floor, so a broken glob
  cannot pass by scanning nothing.

Negative controls at the bottom run the same checks over in-memory fixtures
and show that each check can fail.

The catalog is parsed with the FactLattice parser when it is importable. A
small strict reader is always run as well; it must agree with the parser, and
its own node count must equal the count of bracketed headings, so a line the
parser silently reads as prose cannot pass unnoticed.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG = REPO_ROOT / "corpora" / "platform-specs" / "49-capability-map.lts"

# Measured 71 paths at the commit the catalog was written against; the floor
# leaves a small margin for retirements but still fails an empty or broken scan.
POPULATION_FLOOR = 65

BLOCK_KINDS = frozenset(
    {
        "kernel-plugin",
        "kernel-module",
        "platform-module",
        "composeserver-plugin",
        "service",
        "bridge",
        "framework",
    }
)
MATURITIES = frozenset({"built-tested", "built-untested", "specd-not-built", "legacy"})
REQUIRED_FACETS = (
    "kind",
    "block-kind",
    "purpose",
    "publishes",
    "subscribes",
    "runs-in",
    "ships-in",
    "config",
    "maturity",
    "evidence",
    "source",
    "spec",
    "depends-on-blocks",
    "bus-identity",
)
NONE_SOURCE = "NONE"

NAMED_COMPOSEIO_MODULES = (
    "app",
    "bus_client",
    "source_bus",
    "ns_announce",
    "device_announce",
    "resolve",
    "storage",
    "docstore",
)


# --------------------------------------------------------------------------
# Catalog reading
# --------------------------------------------------------------------------

_HEADING_ANY_BRACKET = re.compile(r"^#{1,6}\s+.*\[")
_HEADING_ID = re.compile(r"^#{1,6}\s+.*?\[(?:[A-Z][A-Z0-9_-]*:)?([A-Z][A-Z0-9_-]*)\]")
_PROPERTY = re.compile(r"^- ([a-z][a-z0-9_-]*): (.*\S)\s*$")
# Anything that LOOKS like a source line, however mangled (bullet style,
# bold, capitals, missing space). Each one must parse as a real property.
_SOURCE_SHAPED = re.compile(r"^\s*[-*–—]\s*\**\s*source\b", re.IGNORECASE)


@dataclass
class CatalogNode:
    id: str
    properties: dict[str, str | list[str]] = field(default_factory=dict)
    raw_lines: list[str] = field(default_factory=list)

    def values(self, key: str) -> list[str]:
        value = self.properties.get(key)
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v) for v in value]
        return [str(value)]


def strip_frontmatter(text: str) -> list[str]:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return [""] * (i + 1) + lines[i + 1 :]
    return lines


def read_catalog_strict(text: str) -> list[CatalogNode]:
    """Read bracketed headings and top-level ``- key: value`` lines.

    Asserts that every heading carrying a bracket minted a node, so a heading
    whose bracket is not id-shaped (and would therefore mint nothing) fails
    here instead of passing its properties to the preceding node.
    """
    nodes: list[CatalogNode] = []
    current: CatalogNode | None = None
    bracketed_headings = 0
    for line in strip_frontmatter(text):
        if line.startswith("#"):
            if _HEADING_ANY_BRACKET.match(line):
                bracketed_headings += 1
            m = _HEADING_ID.match(line)
            if m:
                current = CatalogNode(id=m.group(1))
                nodes.append(current)
            elif re.match(r"^#{1,6}\s", line):
                # An unbracketed section heading ends the previous node.
                current = None
            continue
        if current is None:
            continue
        current.raw_lines.append(line)
        m = _PROPERTY.match(line)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        existing = current.properties.get(key)
        if existing is None:
            current.properties[key] = value
        elif isinstance(existing, list):
            existing.append(value)
        else:
            current.properties[key] = [existing, value]
    assert len(nodes) == bracketed_headings, (
        f"strict reader minted {len(nodes)} nodes but the file has "
        f"{bracketed_headings} headings carrying a bracket; a heading whose "
        f"bracket is not id-shaped mints no node"
    )
    return nodes


def read_catalog_factlattice(path: Path) -> list[CatalogNode] | None:
    """Parse with the repo's FactLattice parser, or return None if absent."""
    try:
        import factlattice  # type: ignore[import-not-found]
    except ImportError:
        return None
    parsed = factlattice.parse_file(str(path))
    out = []
    for node in parsed.nodes:
        props: dict[str, str | list[str]] = {}
        for key, value in dict(node.properties).items():
            if isinstance(value, (list, tuple)):
                props[key] = [str(v) for v in value]
            elif isinstance(value, str):
                props[key] = value
        out.append(CatalogNode(id=node.id, properties=props))
    return out


def block_nodes(nodes: Iterable[CatalogNode]) -> list[CatalogNode]:
    return [n for n in nodes if n.values("kind") == ["block"]]


def assert_no_lost_source_lines(blocks: Iterable[CatalogNode]) -> None:
    """Every source-shaped line in a block must have parsed as ``source``."""
    problems = []
    for node in blocks:
        shaped = [ln for ln in node.raw_lines if _SOURCE_SHAPED.match(ln)]
        parsed = node.values("source")
        if len(shaped) != len(parsed):
            problems.append(
                f"{node.id}: {len(shaped)} source-shaped lines but "
                f"{len(parsed)} parsed source values: {shaped!r}"
            )
    assert not problems, "source lines lost to prose:\n  " + "\n  ".join(problems)


# --------------------------------------------------------------------------
# Population scan
# --------------------------------------------------------------------------


def git_tracked_service_dirs(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "services"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    dirs = set()
    for line in out.splitlines():
        parts = line.split("/")
        if len(parts) >= 3:  # services/<dir>/<something>: keep directories only
            dirs.add(f"services/{parts[1]}")
    return sorted(dirs)


def _rel(root: Path, paths: Iterable[Path]) -> set[str]:
    return {p.relative_to(root).as_posix() for p in paths}


def scan_population(
    root: Path,
    tracked_service_dirs: Callable[[Path], list[str]] = git_tracked_service_dirs,
) -> set[str]:
    """The scanned population P (the paths where reusable blocks live)."""
    py = root / "python"
    bus = py / "composebus" / "composebus"
    cio = py / "composeio"
    pop: set[str] = set()

    def modules(directory: Path, pattern: str = "*.py") -> set[str]:
        return _rel(
            root,
            (p for p in directory.glob(pattern) if p.is_file() and p.name != "__init__.py"),
        )

    pop |= modules(bus)                                   # 1 kernel modules
    pop |= modules(bus / "plugins")                       # 2 kernel plug-ins
    pop |= modules(cio, "transport_*.py")                 # 3 transports
    pop |= modules(cio, "composeserver*.py")              # 4 ComposeServer
    pop |= modules(cio / "plugins")                       # 5 ComposeServer plug-ins
    pop |= modules(cio / "peer")                          # 6 peer relay
    pop |= _rel(                                          # 7 named modules
        root,
        (cio / f"{name}.py" for name in NAMED_COMPOSEIO_MODULES if (cio / f"{name}.py").is_file()),
    )
    pop |= _rel(                                          # 8a adaptors/*/
        root,
        (
            d
            for d in (cio / "adaptors").glob("*")
            if d.is_dir() and not (d.name.startswith("__") or d.name.startswith("."))
        ),
    )
    pop |= modules(cio / "integrations")                  # 8b integrations
    framework = py / "compose_plugins" / "compose_plugins"
    if framework.is_dir():                                # 9 the framework
        pop.add(framework.relative_to(root).as_posix())
    pop |= set(tracked_service_dirs(root))                # 10 tracked services
    return pop


# --------------------------------------------------------------------------
# The checks (each raises AssertionError with a message naming the paths)
# --------------------------------------------------------------------------


def _norm(path: str) -> str:
    return path.strip().rstrip("/")


def claimed_sources(blocks: Iterable[CatalogNode]) -> set[str]:
    return {_norm(s) for n in blocks for s in n.values("source")}


def assert_population_floor(population: set[str], floor: int = POPULATION_FLOOR) -> None:
    assert len(population) >= floor, (
        f"scanned population has {len(population)} paths, below the floor of "
        f"{floor}: the scan is broken or a glob matched nothing"
    )


def assert_coverage(population: set[str], blocks: list[CatalogNode]) -> None:
    claimed = claimed_sources(blocks)
    missing = sorted(population - claimed)
    assert not missing, (
        f"{len(missing)} of {len(population)} scanned paths are not the source "
        f"of any kind: block node:\n  " + "\n  ".join(missing)
    )


def assert_sources_exist(blocks: list[CatalogNode], root: Path) -> None:
    problems = []
    for node in blocks:
        maturity = node.values("maturity")
        for src in node.values("source"):
            if src.strip() == NONE_SOURCE:
                if maturity != ["specd-not-built"]:
                    problems.append(
                        f"{node.id}: source NONE on a block with maturity "
                        f"{maturity or 'absent'} (NONE is allowed only on specd-not-built)"
                    )
                continue
            if not (root / _norm(src)).exists():
                problems.append(f"{node.id}: source does not exist on disk: {src}")
    assert not problems, "dangling block sources:\n  " + "\n  ".join(problems)


def assert_no_double_claim(blocks: list[CatalogNode]) -> None:
    owners: dict[str, list[str]] = {}
    for node in blocks:
        for src in node.values("source"):
            if src.strip() == NONE_SOURCE:
                continue
            owners.setdefault(_norm(src), []).append(node.id)
    doubles = {p: ids for p, ids in owners.items() if len(ids) > 1}
    assert not doubles, "paths claimed more than once:\n  " + "\n  ".join(
        f"{p}: {', '.join(ids)}" for p, ids in sorted(doubles.items())
    )


def assert_required_facets(blocks: list[CatalogNode]) -> None:
    problems = []
    for node in blocks:
        missing = [k for k in REQUIRED_FACETS if not node.values(k)]
        if missing:
            problems.append(f"{node.id}: missing {', '.join(missing)}")
        for key, legal in (("block-kind", BLOCK_KINDS), ("maturity", MATURITIES)):
            vals = node.values(key)
            if len(vals) > 1:
                problems.append(f"{node.id}: {key} given {len(vals)} times: {vals}")
            for v in vals:
                if v not in legal:
                    problems.append(f"{node.id}: illegal {key} {v!r} (legal: {sorted(legal)})")
    assert not problems, "block facet problems:\n  " + "\n  ".join(problems)


def check_catalog(blocks: list[CatalogNode], population: set[str], root: Path) -> None:
    assert blocks, "the catalog has no kind: block nodes"
    assert_population_floor(population)
    assert_coverage(population, blocks)
    assert_sources_exist(blocks, root)
    assert_no_double_claim(blocks)
    assert_required_facets(blocks)


# --------------------------------------------------------------------------
# The real catalog
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def real_blocks() -> list[CatalogNode]:
    assert CATALOG.is_file(), f"catalog not found: {CATALOG}"
    text = CATALOG.read_text(encoding="utf-8")
    strict = read_catalog_strict(text)
    strict_blocks = block_nodes(strict)
    assert_no_lost_source_lines(strict_blocks)

    parsed = read_catalog_factlattice(CATALOG)
    if parsed is None:
        return strict_blocks

    # The parser is the authority; the strict reader must agree with it.
    assert len(parsed) == len(strict), (
        f"FactLattice parsed {len(parsed)} nodes, strict reader {len(strict)}"
    )
    parsed_blocks = block_nodes(parsed)
    by_id = {n.id: n for n in strict_blocks}
    assert {n.id for n in parsed_blocks} == set(by_id), "parser and strict reader disagree on the block set"
    for node in parsed_blocks:
        for key in ("source", "block-kind", "maturity"):
            assert node.values(key) == by_id[node.id].values(key), (
                f"{node.id}: parser read {key}={node.values(key)}, "
                f"strict reader {by_id[node.id].values(key)}"
            )
    return parsed_blocks


def test_real_catalog_is_complete(real_blocks: list[CatalogNode]) -> None:
    population = scan_population(REPO_ROOT)
    print(f"scanned population: {len(population)} paths; block nodes: {len(real_blocks)}")
    check_catalog(real_blocks, population, REPO_ROOT)


def test_untracked_service_dirs_are_not_in_population() -> None:
    population = scan_population(REPO_ROOT)
    tracked = set(git_tracked_service_dirs(REPO_ROOT))
    services = {p for p in population if p.startswith("services/")}
    assert services == tracked


# --------------------------------------------------------------------------
# Negative controls (in-memory fixtures, never the real catalog)
# --------------------------------------------------------------------------


def _block(node_id: str, sources: list[str], maturity: str = "built-tested", **extra: str) -> str:
    lines = [f"#### [{node_id}] Fixture block", "", "- kind: block"]
    facets = {
        "block-kind": "kernel-module",
        "purpose": "fixture",
        "publishes": "NONE",
        "subscribes": "NONE",
        "runs-in": "any bus instance",
        "ships-in": "not packaged",
        "config": "none",
        "maturity": maturity,
        "evidence": "fixture",
        "spec": "NONE",
        "depends-on-blocks": "NONE",
        "bus-identity": "n/a - fixture",
    }
    facets.update(extra)
    lines += [f"- {k}: {v}" for k, v in facets.items()]
    lines += [f"- source: {s}" for s in sources]
    return "\n".join(lines) + "\n\n"


def _fixture_tree(tmp_path: Path) -> Path:
    bus = tmp_path / "python" / "composebus" / "composebus"
    (bus / "plugins").mkdir(parents=True)
    (bus / "__init__.py").write_text("")
    (bus / "alpha.py").write_text("")
    (bus / "plugins" / "beta.py").write_text("")
    return tmp_path


def _no_services(_root: Path) -> list[str]:
    return []


FIXTURE_HEADER = "---\ntitle: fixture\n---\n# Fixture [SPEC:FIXTURE]\n\n## Blocks [FIXTURE-ROOT]\n\n- kind: block-catalog-root\n\n"


def _fixture_blocks(body: str) -> list[CatalogNode]:
    return block_nodes(read_catalog_strict(FIXTURE_HEADER + body))


def test_control_fixture_catalog_passes(tmp_path: Path) -> None:
    """Positive control: the fixture itself is clean, so the failures below
    are caused by the one defect each introduces."""
    root = _fixture_tree(tmp_path)
    population = scan_population(root, _no_services)
    assert population == {
        "python/composebus/composebus/alpha.py",
        "python/composebus/composebus/plugins/beta.py",
    }
    blocks = _fixture_blocks(
        _block("BLOCK-ALPHA", ["python/composebus/composebus/alpha.py"])
        + _block("BLOCK-BETA", ["python/composebus/composebus/plugins/beta.py"])
    )
    assert_coverage(population, blocks)
    assert_sources_exist(blocks, root)
    assert_no_double_claim(blocks)
    assert_required_facets(blocks)


def test_control_missing_path_fails(tmp_path: Path) -> None:
    root = _fixture_tree(tmp_path)
    (root / "python" / "composebus" / "composebus" / "gamma.py").write_text("")
    population = scan_population(root, _no_services)
    blocks = _fixture_blocks(
        _block("BLOCK-ALPHA", ["python/composebus/composebus/alpha.py"])
        + _block("BLOCK-BETA", ["python/composebus/composebus/plugins/beta.py"])
    )
    with pytest.raises(AssertionError, match=r"1 of 3 scanned paths.*\n\s+python/composebus/composebus/gamma\.py"):
        assert_coverage(population, blocks)


def test_control_path_inside_claimed_directory_still_needs_a_claim() -> None:
    population = {"services/svc", "python/composeio/plugins/svc.py"}
    blocks = _fixture_blocks(_block("BLOCK-SVC", ["services/svc", "python/composeio/plugins"]))
    with pytest.raises(AssertionError, match=r"python/composeio/plugins/svc\.py"):
        assert_coverage(population, blocks)


def test_control_duplicate_claim_fails() -> None:
    blocks = _fixture_blocks(
        _block("BLOCK-ONE", ["python/composebus/composebus/alpha.py"])
        + _block("BLOCK-TWO", ["python/composebus/composebus/alpha.py/"])
    )
    with pytest.raises(AssertionError, match=r"alpha\.py: BLOCK-ONE, BLOCK-TWO"):
        assert_no_double_claim(blocks)


def test_control_none_source_on_built_block_fails(tmp_path: Path) -> None:
    blocks = _fixture_blocks(_block("BLOCK-GHOST", [NONE_SOURCE], maturity="built-tested"))
    with pytest.raises(AssertionError, match=r"BLOCK-GHOST: source NONE.*built-tested"):
        assert_sources_exist(blocks, tmp_path)


def test_control_none_source_on_specd_not_built_passes(tmp_path: Path) -> None:
    blocks = _fixture_blocks(_block("BLOCK-PLANNED", [NONE_SOURCE], maturity="specd-not-built"))
    assert_sources_exist(blocks, tmp_path)


def test_control_nonexistent_source_fails(tmp_path: Path) -> None:
    blocks = _fixture_blocks(_block("BLOCK-GONE", ["python/composeio/retired.py"]))
    with pytest.raises(AssertionError, match=r"BLOCK-GONE: source does not exist on disk: python/composeio/retired\.py"):
        assert_sources_exist(blocks, tmp_path)


def test_control_empty_scan_fails_floor(tmp_path: Path) -> None:
    population = scan_population(tmp_path, _no_services)
    assert population == set()
    with pytest.raises(AssertionError, match=r"0 paths, below the floor of 65"):
        assert_population_floor(population)


def test_control_illegal_facet_values_fail() -> None:
    blocks = _fixture_blocks(
        _block("BLOCK-ODD", ["x.py"], maturity="shipped", **{"block-kind": "widget"})
    )
    with pytest.raises(AssertionError, match=r"illegal block-kind 'widget'[\s\S]*illegal maturity 'shipped'"):
        assert_required_facets(blocks)


def test_control_missing_facet_fails() -> None:
    text = _block("BLOCK-BARE", ["x.py"]).replace("- spec: NONE\n", "")
    blocks = _fixture_blocks(text)
    with pytest.raises(AssertionError, match=r"BLOCK-BARE: missing spec"):
        assert_required_facets(blocks)


def test_control_mangled_source_line_is_caught() -> None:
    text = _block("BLOCK-BOLD", ["a.py"]) + ""
    text = text.replace("- source: a.py", "- **source**: a.py")
    blocks = _fixture_blocks(text)
    assert blocks[0].values("source") == []
    with pytest.raises(AssertionError, match=r"BLOCK-BOLD: 1 source-shaped lines but 0 parsed"):
        assert_no_lost_source_lines(blocks)


def test_control_unminted_heading_fails_strict_reader() -> None:
    text = FIXTURE_HEADER + "#### [not an id] Broken heading\n\n- kind: block\n"
    with pytest.raises(AssertionError, match=r"minted 2 nodes but the file has 3 headings"):
        read_catalog_strict(text)
