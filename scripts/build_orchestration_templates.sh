#!/usr/bin/env bash
#
# Build the Baton and the committee (multisig) into seed/templates/, named by the versions their sources name, on
# pinned tools only: see scripts/build_orchestration.py, which does the work. Committed artifacts let sheets reference
# them without rebuilding on every deploy; an artifact already committed is never overwritten with other code.
#
# Usage:  scripts/build_orchestration_templates.sh [--check]
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$REPO_ROOT/scripts/build_orchestration.py" "$@"
