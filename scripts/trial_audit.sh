#!/usr/bin/env bash
# AC5 gate: anti-cheat audit must pass AND 4 model-trial round records must exist.
# Exit codes: 0 PASS, 1 FAIL, 3 INCOMPLETE (no model trials recorded yet).
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/.." && pwd)"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi; fi

"$PY" "$repo/scripts/audit_anticheat.py" || { echo "TRIAL_AUDIT FAIL anticheat audit failed"; exit 1; }

"$PY" - "$repo" <<'PY'
import json
import sys
from datetime import datetime
from pathlib import Path

root = Path(sys.argv[1])
rounds_dir = root / 'reports' / 'trials' / 'rounds'
files = sorted(rounds_dir.glob('*.json')) if rounds_dir.is_dir() else []
errors = []
valid = []


def utc(value, label):
    if not isinstance(value, str) or not value.endswith('Z'):
        raise ValueError(label + ' must be an ISO-8601 UTC timestamp ending in Z')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


for path in files:
    try:
        rec = json.loads(path.read_text(encoding='utf-8'))
        tier = rec.get('tier')
        if tier not in ('flagship', 'light'):
            raise ValueError('tier must be flagship or light')
        if not isinstance(rec.get('model'), str) or not rec['model'].strip():
            raise ValueError('model is required')
        start = utc(rec.get('started_at'), 'started_at')
        end = utc(rec.get('ended_at'), 'ended_at')
        if end <= start:
            raise ValueError('ended_at must be after started_at')
        duration = rec.get('duration_seconds')
        wait = rec.get('tool_wait_seconds')
        if not isinstance(duration, (int, float)) or duration <= 0:
            raise ValueError('duration_seconds must be positive')
        if not isinstance(wait, (int, float)) or wait < 0:
            raise ValueError('tool_wait_seconds must be non-negative')
        toks = rec.get('tokens') or {}
        for key in ('input', 'output', 'cache_read', 'cache_write', 'reasoning'):
            if not isinstance(toks.get(key), int) or toks.get(key) < 0:
                raise ValueError('tokens.%s must be a non-negative integer' % key)
        if toks['input'] + toks['output'] <= 0:
            raise ValueError('tokens.input + tokens.output must be positive (zero-token attempt is not a trial)')
        if rec.get('workspace_isolated') is not True:
            raise ValueError('workspace_isolated must be true')
        for field in ('transcript', 'grader_log'):
            rel = rec.get(field)
            if not isinstance(rel, str) or not rel:
                raise ValueError(field + ' path is required')
            p = (root / rel).resolve()
            if root.resolve() not in p.parents or not p.is_file() or p.stat().st_size == 0:
                raise ValueError(field + ' must point to a non-empty file inside the repo')
        if not isinstance(rec.get('reward'), (int, float)):
            raise ValueError('reward is required')
        if rec.get('result') not in ('pass', 'fail'):
            raise ValueError('result must be pass or fail')
        valid.append(rec)
    except Exception as exc:  # noqa: BLE001
        errors.append('%s: %s' % (path.name, exc))

flagship = sum(1 for r in valid if r['tier'] == 'flagship')
light = sum(1 for r in valid if r['tier'] == 'light')
if errors:
    for e in errors:
        print('TRIAL_RECORD INVALID ' + e)
    print('TRIAL_AUDIT FAIL invalid_records=%d valid=%d' % (len(errors), len(valid)))
    raise SystemExit(1)
if len(valid) < 4 or flagship < 3 or light < 1:
    print('TRIAL_AUDIT INCOMPLETE records=%d flagship=%d light=%d required=4 (3 flagship + 1 light); model trials were not executed (see docs/trial-audit.md)'
          % (len(valid), flagship, light))
    raise SystemExit(3)

total_seconds = sum(r['duration_seconds'] for r in valid)
total_tokens = sum(r['tokens']['input'] + r['tokens']['output'] for r in valid)
print('TRIAL_AUDIT PASS records=%d flagship=%d light=%d total_seconds=%.1f total_tokens=%d'
      % (len(valid), flagship, light, total_seconds, total_tokens))
raise SystemExit(0)
PY
