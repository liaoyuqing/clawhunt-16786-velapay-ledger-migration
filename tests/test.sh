#!/usr/bin/env bash
# Harbor verifier entry point. Grades the workspace given by VELAPAY_WORKSPACE or the
# pristine environment/ tree. Exit code 0 means reward=1 (all three groups pass).
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
cd "$here"
PY="${PYTHON:-python3}"
exec "$PY" verifier/grade.py --workspace "${VELAPAY_WORKSPACE:-$here/environment}" "$@"
