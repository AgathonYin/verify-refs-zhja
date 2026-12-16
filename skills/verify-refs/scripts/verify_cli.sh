#!/usr/bin/env bash
# Wrapper around verify_refs.py that picks the project root for you.
# Usage: verify_cli.sh <manuscript.docx|.md|.txt|.bib|.tsv> [--plan | --evidence FILE | --offline | --strict]
# Exit codes are those of verify_refs.py: 0 clean, 1 problems, 2 usage error, 3 no references.

set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: verify_cli.sh <manuscript> [--offline]" >&2
  exit 2
fi

MANUSCRIPT="$1"; shift || true
EXTRA_ARGS=()
if [ $# -gt 0 ]; then
  EXTRA_ARGS=("$@")
fi

if [ ! -f "$MANUSCRIPT" ]; then
  echo "Not found: $MANUSCRIPT" >&2
  exit 2
fi

ABS="$(cd "$(dirname "$MANUSCRIPT")" && pwd)/$(basename "$MANUSCRIPT")"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Resolve project root: nearest ancestor whose path contains /submission/,
# otherwise the manuscript's parent directory.
PROJECT_ROOT=""
dir="$(dirname "$ABS")"
while [ "$dir" != "/" ] && [ -n "$dir" ]; do
  case "$dir" in
    */submission|*/submission/*)
      PROJECT_ROOT="${dir%/submission*}/submission/$(basename "$(dirname "$dir")")"
      [ -d "$PROJECT_ROOT" ] || PROJECT_ROOT="$dir"
      break
      ;;
  esac
  dir="$(dirname "$dir")"
done
if [ -z "$PROJECT_ROOT" ]; then
  PROJECT_ROOT="$(dirname "$ABS")"
fi

set +e
python3 "$SCRIPT_DIR/verify_refs.py" "$ABS" --project-root "$PROJECT_ROOT" ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
EXIT_CODE=$?
set -e

AUDIT="$PROJECT_ROOT/qc"
echo "[verify-refs] exit=$EXIT_CODE; output in $AUDIT" >&2
exit "$EXIT_CODE"
