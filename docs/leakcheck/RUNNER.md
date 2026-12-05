# The self-hosted leak-check runner

The `leakcheck` job of `.github/workflows/merge-queue.yml` runs on a self-hosted runner labelled
`[self-hosted, macOS, composeio-private-vocab]`. It runs only when GitHub's merge queue asks for checks (the
`merge_group` event), never on `pull_request`. That runner's machine holds the private vocabulary of the disclosure
guard (`COMPOSEIO_LEAKCHECK_PRIVATE` in the runner's environment). Any workflow that reaches the runner can read
that directory, so who can start a workflow there decides who can read the vocabulary.

## Preconditions: checked by a script, not a promise

`tools/runner_preconditions.py` reads two repository settings through `gh api`:

1. **Interaction limit**: `collaborators_only`, with at least 7 days left before it expires. The script prints the
   expiry date, so its renewal (every 6 months) is visible. Outside accounts cannot open PRs at all while it holds.
2. **Approval for workflow runs from fork PRs**: `all_external_contributors`. No outside contributor's workflow runs
   until a maintainer approves it.

It exits 0 only when both hold. It exits 1 when one is unmet, and 2 when a setting cannot be read. Exit 2 is never a
pass. Reading these settings needs a token that can read the repository's administration settings.

**The rule:**

- The runner is registered **only after** `tools/runner_preconditions.py` exits 0.
- It is **deregistered** as soon as the script fails, for example when the interaction limit lapses.
- The `leakcheck` job does **not** read the settings itself (see below). It judges the latest recorded result first,
  through `tools/queue_leakcheck.py`, and refuses to scan when that record is missing, stale or not a pass.

## Where the check runs, and how the job sees it without a credential

The runner's account has no GitHub login, and the job's `GITHUB_TOKEN` cannot read either setting (both need admin
read). An admin token stored on the runner or in Actions secrets would be the very exposure these settings guard
against, so none is stored. The work is split:

1. **The live check runs on the maintainer's Mac**, under its own `gh` login, run by git-expert at least every
   12 hours and again just before adding a PR to the merge queue:

       python3 -I tools/runner_preconditions.py --record --publish --repo BurnettZone/composeio

   It reads both settings, then writes a dated JSON record (`checked_at`, `verdict` pass/fail/unreadable, the
   interaction-limit expiry, the fork-PR policy) to the repository's Actions variable `RUNNER_PRECONDITIONS`. A
   failing or unreadable check is recorded too, so a lapse replaces an older pass at once.
2. **The job reads that variable through the `vars` context**, which GitHub injects into the run with no token, and
   runs `runner_preconditions.py --verify-record`. It refuses (no scan) unless the record exists, parses, names this
   repository, says `pass`, is at most 26 hours old and not future-dated, and the interaction limit it saw still has
   at least 7 days left as of now.

**Residual risk, stated plainly.** (a) A setting changed after the last record is not seen for up to 26 hours: an
interaction limit removed by hand, or the fork-PR policy loosened, leaves a passing record in place until it goes
stale. Only a person can change either setting, and the record's age is printed on every run. (b) Anyone who can
write Actions variables (a collaborator, not an outside account and not a PR's `GITHUB_TOKEN`) could write a false
pass; collaborators are already trusted below. (c) If the Mac stops running the check, the queue goes red after 26
hours: fail-closed, not silent.

## Second layer: what the job refuses

Before it scans anything, the `leakcheck` job refuses unless all of these hold:

- the event is `merge_group` and the ref is under `refs/heads/gh-readonly-queue/<default branch>/`;
- that ref names its PR (`pr-<number>-<sha>`). The job reads that PR's title and body;
- the group's base commit is the tip of the default branch. If the queue built two groups at once, the second group's
  base would be the first group's head, a change that has not landed, and its copy of the tools would run here;
- the group's head is exactly one merge of that PR's head onto that base. A group of two or more PRs, or a queue set to
  squash or rebase, is refused, because one PR's text does not cover it.

These checks do not stop a hostile workflow, which would simply leave them out. They make a misrouted run or a wrong
queue setting fail loudly instead of scanning the wrong thing.

The job runs no code of the change. It checks out the group's base, which is main, and fetches the group's head as git
objects without a token. Every check it runs is main's copy: the guard, the diff front end, gitleaks and the negative
control. A PR that edits those tools does not decide its own result.

The term scan runs twice over the group: `leakcheck.py diff` over the net difference (whole new files), the commit
objects and the PR's text, and `leakcheck.py commits` over each commit that the merge makes reachable from main (the
PR's commits and the group's merge commit), because the queue publishes the commits themselves. Both are the shared
publication scan (`docs/leakcheck/SCAN.md`): no patch is parsed, every object is read by its id, and what cannot be
read is refused. See `docs/leakcheck/PUBLISHING.md`, "Every commit is read". It needs the full history, which the
job's checkout (`fetch-depth: 0`) and its fetch of the group's head provide; a shallow or partial clone, a grafts
file or a replace ref on the runner cannot change what is read (the first three are refused, the last is ignored).

The pull request's own commits are public as soon as its branch is pushed (`refs/pull/N/head`): this job protects
main's history, it is not the first disclosure.

## What the queue's settings must be

The job depends on these settings of the merge queue and refuses when they are otherwise: merge method **merge commit**,
build concurrency **1**, and at most **1** PR per merge. The branch rules require the check `merge-gate` from the GitHub
Actions app, and no other check (`ci.yml` does not run on merge groups, so requiring one of its jobs would stall the
queue).

## Residual limit, stated plainly

On `merge_group`, as on `pull_request`, **GitHub uses the workflow file of the change itself.** So a collaborator's
change to `merge-queue.yml` decides its own run: it can drop a check, name this runner's labels, or report a green
`merge-gate`. Neither the preconditions nor the refusals above stop that. Only people with write access can queue a
change, and an outside account's workflow runs only after a maintainer approves it. That is the same trust as before:
collaborators are trusted, the protection is aimed at outside accounts, and a change to the workflow file needs a
person's eyes before it is queued. Removing the limit needs an ephemeral runner per job, or a vocabulary that is never
on a machine a PR's workflow can reach.
