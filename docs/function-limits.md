# Limits for functions

Short, flat functions are easier to change and to review. So every Python function that a change **adds or touches** meets
five limits. The old functions that are over a limit stay as they are until somebody touches them.

| limit | at most | what counts |
|---|---|---|
| complexity | 10 | the ways through the function: 1, and 1 more for each `if`, `elif`, loop, `except`, `case` and nested function; `and`, `or` and comprehensions add nothing |
| branches | 10 | the arms of `if`, loops, `try` and `match`; `else` counts too |
| statements | 50 | the statements in the body, about 60 lines |
| arguments | 5 | the parameters without `self`, `cls`, `*args`, `**kwargs` and names that start with `_` |
| nesting | 4 | how deep blocks stand inside each other |

The values are in `ci/function-limits.toml`. Ruff 0.17.5 does the counting (its rules C901, PLR0912, PLR0915, PLR0913 and
PLR1702). A `noqa` comment changes nothing.

## What "adds or touches" means

- A function is touched when its code differs from the version your branch started from: the decorators, the parameters, the
  docstring or the body. Comments, layout and a new place in the same file are no change.
- A change inside a nested function is a change of the function around it too. A method is touched by itself, not with its class.
- A function that you rename, or move to another file, is a new one.
- **Arguments are milder.** A function that already has more than 5 may be touched and keep its number, because cutting it would
  change every caller. It may not get one more.

Example: you fix a line in a function with complexity 13. In the same change it comes down to 10, usually by giving a part of
it a name of its own. A function with complexity 13 in the same file that you don't touch is left alone.

## Run the check by hand

You need Python 3.12 or newer and exactly this ruff, because another version can count differently:

    python3 -m venv ~/venvs/limits
    ~/venvs/limits/bin/pip install ruff==0.17.5
    PYTHON=~/venvs/limits/bin/python scripts/function-limits.sh

It compares your files, committed or not, with the commit where your branch left `origin/main`, so run `git fetch` first. It
takes about 2 seconds and names each function that is over a limit, with its number. The rules are that commit's, as on
GitHub, so an exception, an exclude or a limit that you have just edited has no effect yet.

The commit hook runs the same check over what is staged when its Python has that ruff (`PYTHON=... git commit`). When it has
not, it prints one line and lets the commit go. The job `limits` in `.github/workflows/merge-queue.yml` decides: it runs on the
pull request and again in the merge queue, and a change that fails it can't land.

## The baseline

`ci/function-limits-baseline.json` lists the old functions that are over a limit, with their numbers. A change may lower a
number or take an entry out. A change that adds an entry or raises a number is refused, also when no function needs it, and the
refusal names the entry. After you have brought functions down, write the lower numbers:

    PYTHON=~/venvs/limits/bin/python scripts/function-limits.sh update

Commit the file with your change. It isn't required, because a touched function is held to the limits with or without its
entry, but it keeps the list true. When two branches lower it and git reports a conflict, take main's copy and run `update` again.

**After a file rename**, `update` is required: it moves the file's entries to the new name, with their numbers. That is the only
way in which a name can come into the list. Without it, the old functions in the renamed file count as new. It works when git
sees a rename, so rename the file in one change and rewrite it in another. A single function that moves to another file has no
such way: bring it down to the limits as you move it.

Since nothing goes up, some changes have to wait for the functions that they concern. A newer ruff that counts a function higher,
a limit with a lower value, and the end of an exclude can each land only after those functions meet the limits or have an
exception.

## When a revert is refused

`git revert` of a change that split a large function brings the large function back. For the check it is a function that this
change touches, and one that is over a limit without an entry in the baseline. So the revert is refused, although the same
code stood on main before. The check doesn't know reverts yet.

If main is broken and the revert is the quickest repair, don't change the job and don't split the function again in a hurry. Ask
a maintainer for a registered exception for each function and limit that the refusal names: see the next part. The entry must be
on main before the revert, and the function must exist there, so this takes two changes. Take the entries out again
when the functions are back under the limits. Where a small forward repair is as quick, it is the better way.

The revert can also bring back lines of the baseline that your split had removed, and these are refused too, with the exceptions
on main. Run `scripts/function-limits.sh update` in the revert and commit the result with it.

A revert that brings back a deleted or renamed function has no quick way yet, because an exception needs a function that exists
on main. Repair forward instead.

## Ask for an exception

An exception is only for code that is shaped like a table, where splitting would make it harder to read: a parser, a state
machine, a dispatch table. The other use is a revert (above). There is none today.

1. Open a pull request that only adds an entry to `ci/function-limits-exceptions.json`, and say in its text why a split would
   be worse. The function must exist already.

       [
        {"function": "python/example/parser.py::Parser.step", "limit": "complexity", "reason": "a state machine, one case for each state",
         "owner": "the maintainer's GitHub name", "review-date": "2027-06-30"}
       ]

2. When it has landed, the change that needs it can follow. An exception in the same change doesn't count.

An entry is for one function and one limit. The reason is a sentence, of five words at least, and the review date is at most a year
away. After that date every change fails until a change renews or removes the entry, so give a date that somebody will keep.

**A new function that is shaped like a table** can't have an exception before it exists. So it takes three changes: the function
with its first few cases, under the limits; then the exception; then the other cases.

**Generated code** is held to the limits like any other. Let the generator write a table of data and one small function that reads
it. When that isn't possible, the way of the new function above is open to it.

## Leave third-party code out

`ci/function-limits.toml` has a list of files to leave out. It is only for packaged third-party code, a copy of another project's
files that we don't edit, with the reason beside each entry. Like an exception, the entry lands first, in a change of its own.
The files follow in the next one.

## What judges a change

A change is judged by the rules of the commit it starts from, not by its own copies. The rules are these six files:
`tools/complexity_ratchet.py`, `tools/_ruff_support.py`, `tools/function_limits_baseline.py` and the three `ci/function-limits*`
files. So a change can't give itself a higher limit, a higher baseline or an exception. It is then judged once more by its own
copies, so that rules that don't work can't land.

Both times the six files stand alone in a folder of their own. A rule that reads a seventh file is refused, also when the change
brings that file. To give the rules one more file, land it first by itself, and then, in one change, the rule that reads it
and its name in the lists: `rules` in the job, `RULES` in `scripts/function-limits.sh` and in the tests.

What the job says, and what to do:

- **"merge main into the branch"**: the branch is older than these rules. Merge main into it once.
- **"the change takes away or empties ..."**: put the file back.
- **"main had ... and has lost it"**: a rule file is gone from main itself, which only a push past the merge queue can do. Every
  change is refused then, the repair too. An administrator puts the file back the way it went.
- **"only N file(s) in scope"**: the check refuses when it finds fewer than 900 Python files, because then it probably looks at the
  wrong thing. A change that moves many files out lowers that number in the job and in `scripts/function-limits.sh`.
- **"ruff can't parse ..."**: the job reads Python 3.12. A file with newer syntax is refused, and so is a file that is broken on
  purpose, for a test: give it another ending than `.py`, or let the test write it.

Not covered: JavaScript and other languages, code outside any function unless it nests too deep, and code in files that don't
end in `.py` or `.pyi`. The job is part of the workflow file, and GitHub runs the workflow file of the change itself, so a
change to `merge-queue.yml` needs a reviewer who reads that job.

## The copied files

Three files come from another project and are used there unchanged. Don't edit them here: report a fault in an issue, and it is
fixed at the source. `tests/test_function_limits_gate.py` fails when one of them differs from this table.

| file here | sha256 of the source file |
|---|---|
| `tools/complexity_ratchet.py` | `055ff054a00f41e555d70cff191c0f90f4bf68c41daeb28606ea797714005e20` |
| `tools/_ruff_support.py` | `1d8fc0ed80d1c79c93404b78f72bb0196f204bbddc84dbf2188a130a3d53a581` |
| `tests/test_function_limits.py` | `0faf5ff738096216fd9ca9b71beb3d07a63338b0605d5804cdebec7b7b03bc7b` |

The two tools are the source files byte for byte, so a few of their comments name files that are not here (`uv.lock`,
`tools/ruff_baseline.py`). In the test file one line differs, the one that finds the tool:

    source:  TOOL = Path(__file__).resolve().parents[2] / "tools" / "complexity_ratchet.py"
    here:    TOOL = Path(__file__).resolve().parents[1] / "tools" / "complexity_ratchet.py"
