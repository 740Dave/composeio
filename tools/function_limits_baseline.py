#!/usr/bin/env python3
"""The baseline of the function limits only goes down: a change may lower or drop an entry, and may not add or raise one.

complexity_ratchet.py ignores an entry that the change adds or raises, so such an entry can't excuse anything in that change. But it would
land, and judge the later ones. This file refuses it. A file that git reports as renamed since --base takes its entries along, by the
tool's own rule, so what its `update` writes after a rename passes.

It stands beside complexity_ratchet.py, whose reading of renames it uses: start it with `python -E`. Exit code 0 is a pass.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path

import complexity_ratchet as ratchet  # its folder is sys.path[0] when this file is run as a script


def grown(old: ratchet.Numbers, new: ratchet.Numbers) -> Iterator[str]:
    """A line for each entry of NEW that OLD doesn't have, or has with a lower number."""
    for measure, entries in sorted(new.items()):
        for function, n in sorted(entries.items()):
            was = old.get(measure, {}).get(function)
            if was is None:
                yield f"{function}: {measure} {n} was ADDED: the function meets the limit instead"
            elif n > was:
                yield f"{function}: {measure} was RAISED {was} -> {n}: put {was} back, or a lower number"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, required=True, help="the checkout of the change")
    ap.add_argument("--base", required=True, help="the commit that the change starts from")
    ap.add_argument("--head", default=None, help="the commit of the change, checked out in --root (default: the working tree)")
    ap.add_argument("--baseline", type=Path, required=True, help="the baseline as the base has it")
    ap.add_argument("--tree-baseline", type=Path, required=True, help="the baseline as the change has it")
    args = ap.parse_args()
    old, new = (json.loads(path.read_text(encoding="utf-8")) for path in (args.baseline, args.tree_baseline))
    lines = list(grown(ratchet.Changes(args.root.resolve(), args.base, args.head).carried(old), new))
    if lines:
        print(f"function_limits_baseline: FAIL: the baseline went up, {len(lines)} problem(s):", *lines, sep="\n  ", file=sys.stderr)
        return 1
    print(f"function_limits_baseline: OK ({sum(map(len, new.values()))} entries, none added or raised since {args.base[:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
