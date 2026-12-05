#!/usr/bin/env bash
# The five limits for functions, on your own machine (docs/function-limits.md). GitHub's job `limits` decides, not this.
#
#   scripts/function-limits.sh          your files against the commit where your branch left origin/main, by that commit's rules
#   scripts/function-limits.sh update   the same, and write the lower numbers to the baseline; it adds or raises one only for a
#                                       function that a revert brings back as it stood on main
#   scripts/function-limits.sh staged   what is staged, against HEAD: the commit hook's form. When it can't run it says so
#                                       in one line and lets the commit go.
#
# It needs Python 3.12 or newer with the ruff of RUFF_VERSION; PYTHON names another one than python3.
set -euo pipefail
RUFF_VERSION=0.17.5
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PY="${PYTHON:-python3}"
mode="${1:-check}"
BASELINE=ci/function-limits-baseline.json
EXCEPTIONS=ci/function-limits-exceptions.json
RULES="tools/complexity_ratchet.py tools/_ruff_support.py tools/function_limits_baseline.py ci/function-limits.toml $BASELINE $EXCEPTIONS"

why_not() {   # why the check can't run here; nothing when it can. -I: no module of this folder stands in for one of Python's
  if ! "$PY" -I -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then echo "$PY is not Python 3.12 or newer"
  elif [ "$("$PY" -I -m ruff --version 2>/dev/null)" != "ruff $RUFF_VERSION" ]; then echo "$PY has no ruff $RUFF_VERSION"; fi
}

not_here() {
  echo "function-limits: NOT checked here: $1. GitHub checks it on the pull request (docs/function-limits.md)."
  exit 0
}

# The rules run from $tmp/rules, which holds nothing else, and with -E (no PYTHONPATH): so no module of the code that they judge
# stands in for one of Python's.
limits() {   # $1 = the folder of the code, the rest = the mode, the base and what else differs
  local root="$1"; shift
  "$PY" -E -B "$tmp/rules/tools/complexity_ratchet.py" --root "$root" --min-files 900 --ruff-version "$RUFF_VERSION" \
    --limits "$tmp/rules/ci/function-limits.toml" --baseline "$tmp/rules/$BASELINE" --exceptions "$tmp/rules/$EXCEPTIONS" "$@"
}

rules_of() {   # the rule files of the commit $1 into $tmp/rules; false when it lacks one
  local f
  for f in $RULES; do git cat-file blob "$1:$f" > "$tmp/rules/$f" 2>/dev/null || return 1; done
}

own_rules() {   # the rule files of the folder $1 into $tmp/rules
  local f
  for f in $RULES; do cp "$1/$f" "$tmp/rules/$f"; done
}

check() {   # $1 = the folder of the code, $2 = the commit to compare with: its rules judge, as on GitHub
  if ! rules_of "$2"; then own_rules "$1"; echo "function-limits: the commit $2 has no such rules, so your own judge"; fi
  limits "$1" check --base "$2" --tree-baseline "$1/$BASELINE" --tree-exceptions "$1/$EXCEPTIONS"
  "$PY" -E -B "$tmp/rules/tools/function_limits_baseline.py" --root "$1" --base "$2" --baseline "$tmp/rules/$BASELINE" --tree-baseline "$1/$BASELINE"
}

staged() {
  local git_dir
  if git rev-parse --verify --quiet MERGE_HEAD >/dev/null; then not_here "this commit is a merge"; fi
  # A folder that holds exactly what is staged, with a copy of the index beside it: your own files and index are not touched.
  git_dir="$(git rev-parse --absolute-git-dir)"
  cp "$(git rev-parse --path-format=absolute --git-path index)" "$tmp/index"
  export GIT_INDEX_FILE="$tmp/index" GIT_DIR="$git_dir" GIT_WORK_TREE="$tmp/tree"
  mkdir "$tmp/tree"
  git checkout-index --all --prefix="$tmp/tree/"
  check "$tmp/tree" HEAD
}

case "$mode" in check|update|staged) ;; *) echo "usage: scripts/function-limits.sh [check|update|staged]" >&2; exit 2 ;; esac
# A revert passes by main's history (docs/function-limits.md), so a clone without all of it could refuse what GitHub lets through.
why="$(why_not)"
if [ -z "$why" ] && [ "$(git rev-parse --is-shallow-repository)" != false ]; then why="this clone is shallow: run git fetch --unshallow"; fi
if [ -n "$why" ] && [ "$mode" = staged ]; then not_here "$why"; fi
if [ -n "$why" ]; then echo "function-limits: NOT checked: $why (docs/function-limits.md)" >&2; exit 2; fi
tmp="$(mktemp -d "${TMPDIR:-/tmp}/function-limits.XXXXXX")"   # with a template, so that TMPDIR counts on macOS too
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/rules/tools" "$tmp/rules/ci"
case "$mode" in
  check) check "$PWD" "$(git merge-base origin/main HEAD)" ;;
  update) own_rules "$PWD"; limits "$PWD" update --base "$(git merge-base origin/main HEAD)" --baseline "$PWD/$BASELINE" ;;
  staged) staged ;;
esac
