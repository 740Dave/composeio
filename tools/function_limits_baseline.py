#!/usr/bin/env python3
"""The baseline of the function limits only goes down: a change may lower or drop an entry, and may not add or raise one.

complexity_ratchet.py ignores an entry that the change adds or raises, so such an entry can't excuse anything in that change. But it would
land, and judge the later ones. This file refuses it. A file that git reports as renamed since --base takes its entries along, by the
tool's own rule, so what its `update` writes after a rename passes.

A REVERT is the one way up: an entry may be added or raised for a function that the tool lets back, because its exact text stood in the
same file under the same name at an earlier commit of the base's own line. That is the tool's own decision (Changes.stood), so both say
the same; the tool also holds the number to what the function measures now.

It stands beside complexity_ratchet.py, whose reading of renames and reverts it uses: start it with `python -E`. Exit code 0 is a pass.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import complexity_ratchet as ratchet  # its folder is sys.path[0] when this file is run as a script

Back = Callable[[str, str], "str | None"]  # (measure, function) -> the commit where its text stood, None when it is no revert


def never(measure: str, function: str) -> None:
    return None


def grown(old: ratchet.Numbers, new: ratchet.Numbers, back: Back = never) -> Iterator[str]:
    """A line for each entry of NEW that OLD doesn't have, or has with a lower number, unless BACK names the commit it returns from."""
    for measure, entries in sorted(new.items()):
        for function, n in sorted(entries.items()):
            was = old.get(measure, {}).get(function)
            if (was is not None and n <= was) or back(measure, function):
                continue
            if was is None:
                yield f"{function}: {measure} {n} was ADDED: the function meets the limit instead"
            else:
                yield f"{function}: {measure} was RAISED {was} -> {n}: put {was} back, or a lower number"


def returns(changes: ratchet.Changes) -> Back:
    """The tool's own rule for a revert. An entry for a file that the change does not have is never one."""

    def back(measure: str, function: str) -> str | None:
        file = function.partition("::")[0]
        return changes.stood(measure, function) if (changes.root / file).is_file() else None

    return back


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, required=True, help="the checkout of the change")
    ap.add_argument("--base", required=True, help="the commit that the change starts from")
    ap.add_argument("--head", default=None, help="the commit of the change, checked out in --root (default: the working tree)")
    ap.add_argument("--baseline", type=Path, required=True, help="the baseline as the base has it")
    ap.add_argument("--tree-baseline", type=Path, required=True, help="the baseline as the change has it")
    args = ap.parse_args()
    old, new = (json.loads(path.read_text(encoding="utf-8")) for path in (args.baseline, args.tree_baseline))
    changes = ratchet.Changes(args.root.resolve(), args.base, args.head)
    lines = list(grown(changes.carried(old), new, returns(changes)))
    if lines:
        print(f"function_limits_baseline: FAIL: the baseline went up, {len(lines)} problem(s):", *lines, sep="\n  ", file=sys.stderr)
        return 1
    back = [f"{function} came back with its entries, as it stood at {c[:12]}" for function, c in sorted(changes.returned.items()) if c]
    for line in back:
        print(f"function_limits_baseline: {line}")
    but = f", but {len(back)} by a revert" if back else ""
    print(f"function_limits_baseline: OK ({sum(map(len, new.values()))} entries, none added or raised since {args.base[:12]}{but})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
