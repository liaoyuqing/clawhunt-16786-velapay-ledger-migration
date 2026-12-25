#!/usr/bin/env bash
# AC5 gate. Default gate = official AC5 core: PASS anti-cheat audit AND at least one real model-trial round.
# The bid additionally promised 3 flagship + 1 light rounds, container isolation and token columns.
# Those extras are reported explicitly as PROPOSAL GAP/INCOMPLETE. Set STRICT_PROPOSAL=1 to make
# any such gap exit 3 while keeping the CORE PASS line visible.
# Exit codes: 0 CORE PASS, 1 FAIL (invalid record/audit failed), 3 INCOMPLETE (no valid trial record, or strict-proposal gap).
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/.." && pwd)"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi; fi
strict="${STRICT_PROPOSAL:-0}"

"$PY" "$repo/scripts/audit_anticheat.py" || { echo "TRIAL_AUDIT FAIL anticheat audit failed"; exit 1; }

"$PY" - "$repo" "$strict" <<'PY'
import json
import sys
from datetime import datetime
from pathlib import Path

root = Path(sys.argv[1])
strict = sys.argv[2] == '1'
rounds_dir = root / 'reports' / 'trials' / 'rounds'
files = sorted(rounds_dir.glob('round-*.json')) if rounds_dir.is_dir() else []
files = [p for p in files if not p.name.endswith('.grader.json')]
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
        if not isinstance(duration, (int, float)) or duration <= 0:
            raise ValueError('duration_seconds must be positive')
        if abs((end - start).total_seconds() - duration) > 2:
            raise ValueError('duration_seconds does not match ended_at - started_at')
        wait = rec.get('tool_wait_seconds')
        if wait != 'unavailable':
            if not isinstance(wait, (int, float)) or isinstance(wait, bool) or wait < 0:
                raise ValueError('tool_wait_seconds must be a non-negative number or the literal unavailable')
        toks = rec.get('tokens')
        if toks != 'unavailable':
            if not isinstance(toks, dict):
                raise ValueError('tokens must be an object or the literal unavailable')
            for key in ('input', 'output', 'cache_read', 'cache_write', 'reasoning'):
                if not isinstance(toks.get(key), int) or isinstance(toks.get(key), bool) or toks.get(key) < 0:
                    raise ValueError('tokens.%s must be a non-negative integer' % key)
            if toks['input'] + toks['output'] <= 0:
                raise ValueError('tokens.input + tokens.output must be positive (zero-token attempt is not a trial)')
        if rec.get('workspace_isolated') is not True:
            raise ValueError('workspace_isolated must be true (directory-level isolation at minimum)')
        if not isinstance(rec.get('isolation_kind'), str) or not rec['isolation_kind'].strip():
            raise ValueError('isolation_kind is required (for example directory or container)')
        for field in ('transcript', 'grader_log'):
            rel = rec.get(field)
            if not isinstance(rel, str) or not rel:
                raise ValueError(field + ' path is required')
            p = (root / rel).resolve()
            if root.resolve() not in p.parents or not p.is_file() or p.stat().st_size == 0:
                raise ValueError(field + ' must point to a non-empty file inside the repo')
        if not isinstance(rec.get('reward'), (int, float)) or isinstance(rec.get('reward'), bool):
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
if not valid:
    print('TRIAL_AUDIT INCOMPLETE records=0 flagship=0 light=0 required_core=1 (any tier); no valid model-trial round recorded')
    raise SystemExit(3)

print('TRIAL_AUDIT CORE PASS records=%d flagship=%d light=%d official_ac5=covered (>=1 real model trial + PASS audit)'
      % (len(valid), flagship, light))

gaps = []
missing_flagship = max(0, 3 - flagship)
missing_light = max(0, 1 - light)
if len(valid) < 4 or flagship < 3 or light < 1:
    gaps.append('proposed 3 flagship + 1 light met=%d/4 (flagship=%d, light=%d; missing_flagship=%d, missing_light=%d)'
                % (min(4, len(valid)), flagship, light, missing_flagship, missing_light))
if any(r.get('tokens') == 'unavailable' for r in valid):
    gaps.append('tokens=unavailable')
if any(r.get('tool_wait_seconds') == 'unavailable' for r in valid):
    gaps.append('tool_wait_seconds=unavailable')
dirs = sorted({r.get('isolation_kind') for r in valid if r.get('isolation_kind') != 'container'})
if dirs:
    gaps.append('isolation_kind=' + ','.join(dirs) + ' (container not used)')
if any(r.get('tool_call_count') == 'unavailable' for r in valid):
    gaps.append('exact_tool_call_count=unavailable (estimate only)')

if gaps:
    print('TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE ' + '; '.join(gaps))
    if strict:
        raise SystemExit(3)
    raise SystemExit(0)

total_seconds = sum(r['duration_seconds'] for r in valid)
total_tokens = sum(r['tokens']['input'] + r['tokens']['output'] for r in valid)
print('TRIAL_AUDIT PASS records=%d flagship=%d light=%d total_seconds=%.1f total_tokens=%d'
      % (len(valid), flagship, light, total_seconds, total_tokens))
raise SystemExit(0)
PY
