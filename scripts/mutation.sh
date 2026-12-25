#!/usr/bin/env bash
# Run the 14-mutant campaign; writes reports/ac3/mutation-summary.json
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/.." && pwd)"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi; fi
exec "$PY" "$here/mutate.py" "$@"
