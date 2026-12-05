# Publishing to the public ComposeIO repository

Every push to `BurnettZone/composeio` passes all five release gates below before it is pushed. Each gate is judged by its
**exit code**, not by its printed summary: a summary can read green while the process exits non-zero. Record every
gate's exit code in the push's report. A gate that could not run (exit 2) is a failure, never a pass.

In the commands below, `BASE` is the branch the push lands on (normally `origin/main`), and `HEAD` is the commit being
pushed. `PRIVATE_DIR` is the directory that holds the private vocabulary (`publish-vocabulary.tsv`,
`disclosure-denylist.tsv`). That directory is never in this repository.

## The five gates

| # | gate | command | pass |
|---|---|---|---|
| 1 | candidate review | An independent review of `BASE..HEAD`, run on a **different model** than the one that wrote the change. It writes a report with a verdict. | The verdict is PASS (record it as exit 0). FAIL, or no report, is a failure (record it as exit 1). |
| 2 | cleanup | `python3 -I tools/cleanup_check.py --base BASE --head HEAD --scope <the globs the brief declares>` | exit 0 |
| 3 | private-term scan | `python3 -I tools/leakcheck.py diff --base BASE --head HEAD --pr-text <file holding the PR title, a blank line, and the body> --private-dir PRIVATE_DIR` | exit 0, with `RESULT: GREEN`. It scans every added line, every commit message in the range, and the PR title and body. |
| 4 | secret scan | `python3 -I tools/ci_gitleaks.py --tree .` | exit 0 (pinned gitleaks 8.30.1, sha256-checked, built-in rules) |
| 5 | history scan | `python3 -I tools/ci_gitleaks.py --tree . --history-base BASE --require-history` | exit 0. The run scans every commit in `BASE..HEAD` (with `-m`), so a secret added and then removed is still caught. |

Where the gates run besides by hand:

- **Hosted CI** (`ci.yml`) runs gates 4 and 5 (gitleaks over the tree and the PR's commits). It also runs the
  negative control with a **synthetic** vocabulary of made-up terms. That proves the mechanism fires, but CI never
  runs gate 3 with the real vocabulary.
- **The merge queue** (GitHub's own; `merge-queue.yml` on the `merge_group` event) runs gate 3 with the **real**
  vocabulary over the commit that would land, its merge commit's message included, plus main's copy of gitleaks and
  the real-vocabulary negative control. These run only on the self-hosted runner that holds the vocabulary, and
  always from main's copies of the tools, never the PR's (`docs/leakcheck/RUNNER.md`). They do not run when a PR is
  opened, so a PR's own checks being green says nothing about private terms. The branch rules require one check,
  `merge-gate`, which is green on a merge group only when the leak check succeeded there. It also needs the test jobs
  `suite`, `render`, `python`, `plugins` and `limits`, on the PR and on the merge group (the workflow's header says what each runs).

Neither replaces running all five gates by hand before the push.

## Cleanup, for ComposeIO

A pushed change:

- adds or changes no path that `PUBLISH-EXCLUDE` names;
- adds no generated or scratch file:
  - anything under `.qa/`, `__pycache__/`, `.venv/` or any `private/` folder;
  - any file whose name contains `.bak`;
  - any re-rendered `python/tests/render/captures/*.png`;
- keeps its diffstat inside the scope its brief declares. Every changed path, deletions included, must match a
  `--scope` glob.

`tools/cleanup_check.py` checks all three and exits 1 on a violation. The negative-control cases `red-cleanup` and
`green-cleanup` in `tests/leakcheck/fixtures/cases.tsv` prove that it fires.

## Neutrality rules do not apply here

The disclosure guard can also load generic neutrality rules: agent ids and corpus ids, read from
`FACTLATTICE_NEUTRALITY_TERMS`. **They are not used for ComposeIO**, because HoP's selection allows agent role names
in text. The selection is recorded as the project owner's decision (a private record). Quoted verbatim, except for one
company name, which the vocabulary blocks and which is shown here as `[the ZB company]`:

> "Block secrets, private host names and IP addresses, absolute home, Dropbox and drive paths, [the ZB company] names,
> BSG game files and the vendor R503 PDF manuals; allow your name, your project names (BSG, carousel, R503, Haven,
> Gnomon) and agent role names such as Plumb and composeux-architect in text"

The rest of what a neutrality list would cover is blocked by the private vocabulary's `org-zb` rules:

- that company's name;
- its corpus ids, by one prefix rule over the registered id prefixes;
- its product and component names.

These rules are built from named sources, not from a sweep: the corpus registry that the engine loads, and that
company's portfolio overview. The vocabulary file's header names both. A term whose owner or origin is unclear is
left out until it is decided, never added by guess.

The scans therefore run **without** `--require-neutrality-terms`. Every guard run prints this line, and it is
expected:

    ⚠️  neutrality terms: NOT LOADED, no input named (set FACTLATTICE_NEUTRALITY_TERMS or pass --neutrality-terms); the neutrality-agent-id and neutrality-corpus-id rules were NOT checked.

It reports this decision. It is not a failure.

### Asking for them anyway

A run can ask for the neutrality rules, for example before a decision to change the selection above:

    python3 -I tools/leakcheck.py diff --base BASE --head HEAD --private-dir PRIVATE_DIR --neutrality-terms TERMS.json [--neutrality-contexts CTX.json]

`leakcheck.py` never reads `FACTLATTICE_NEUTRALITY_TERMS` (or the contexts or registry variables) from the environment: it removes
them before the guard runs, so a setting left in a shell cannot switch the rules on. The flag runs the guard with
`--require-neutrality-terms`, so a missing, stale (over 6 hours) or unusable file refuses; it never passes. The terms file is
generated at run time by the tool that owns its sources, on the machine that holds them (it goes stale after 6 hours, so it is
never committed and never copied to the self-hosted runner). Two things are different in this mode:

- a corpus id is exempt when `corpora/<id>/` holds a `.lts` file at the merge base (the revision, in `tree` mode). The guard reads
  that through its engine's registry loader, so the FactLattice engine must be importable by the interpreter that runs it;
  when it is not, the guard prints "registry unreadable" and exempts nothing (the public directories then show as findings);
- a short id (an agent id or a corpus id of three characters or fewer) found in the bytes of a binary file is a NEEDS-EYES
  warning, not red and not dropped, because compressed data holds every two-letter token by chance: it is listed by file, byte
  offset and rule name (never the id) in the output and the JSON report, and the RESULT lines state the count. The exit code is
  not changed by it, so a person has to read it. A short id is red in text files and in a PNG's decoded text chunks. Every longer
  id is matched in binary files as before. Not decoded, and so not seen at all (stated limits): compressed PDF streams, gzip and
  UTF-16. In the default run no PNG is parsed; when asked, the bytes a PNG's compressed text chunks may inflate to are capped,
  and a cap that is hit is a NEEDS-EYES line naming the file.

Run this way against the already-public range, an agent role name in a commit message is still a finding. That is the owner's
decision above showing itself, not a defect of the rule: the rules are for a deliberate look, not for the queue.

(Spec: `CXC-SCL-NEUTRALITY-OFF-UNLESS-ASKED` and `CXC-SCL-NEUTRALITY-OPT-IN-STAYS-HONEST`, corpora/platform-specs/96.)
