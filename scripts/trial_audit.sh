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
import hashlib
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
            for key in ('input', 'cache_read', 'output', 'total'):
                if not isinstance(toks.get(key), int) or isinstance(toks.get(key), bool) or toks.get(key) < 0:
                    raise ValueError('tokens.%s must be a non-negative integer' % key)
            if toks['total'] != toks['input'] + toks['cache_read'] + toks['output']:
                raise ValueError('tokens.total must equal input + cache_read + output')
            if toks['input'] + toks['output'] <= 0:
                raise ValueError('tokens.input + tokens.output must be positive (zero-token attempt is not a trial)')
        calls = rec.get('tool_call_count')
        if calls != 'unavailable':
            if not isinstance(calls, int) or isinstance(calls, bool) or calls < 0:
                raise ValueError('tool_call_count must be a non-negative integer or the literal unavailable')
        host = rec.get('host_metrics')
        if host is not None:
            if not isinstance(host, dict):
                raise ValueError('host_metrics must be an object when present')
            for key in ('steps',):
                if not isinstance(host.get(key), int) or isinstance(host.get(key), bool) or host.get(key) < 0:
                    raise ValueError('host_metrics.%s must be a non-negative integer' % key)
            if not isinstance(host.get('step_seconds'), (int, float)) or isinstance(host.get('step_seconds'), bool) or host['step_seconds'] < 0:
                raise ValueError('host_metrics.step_seconds must be non-negative')
        if 'transcript_metrics' in rec:
            rel_metrics = rec['transcript_metrics']
            if not isinstance(rel_metrics, str) or not rel_metrics:
                raise ValueError('transcript_metrics path is required')
            mp = (root / rel_metrics).resolve()
            if root.resolve() not in mp.parents or not mp.is_file() or mp.stat().st_size == 0:
                raise ValueError('transcript_metrics must point to a non-empty file inside the repo')
            raw = mp.read_bytes()
            if rec.get('transcript_metrics_sha256') != hashlib.sha256(raw).hexdigest():
                raise ValueError('transcript_metrics_sha256 does not match the metrics file')
            mj = json.loads(raw.decode('utf-8'))
            if mj.get('turn_start_utc') != rec.get('started_at') or mj.get('turn_end_utc') != rec.get('ended_at'):
                raise ValueError('started_at/ended_at must match transcript_metrics turn bounds')
            if abs(float(mj.get('wall_seconds')) - duration) > 0.002:
                raise ValueError('duration_seconds must match transcript_metrics wall_seconds')
            mt = mj['totals']
            if isinstance(toks, dict):
                expected = {'input': mt['input_tokens'], 'cache_read': mt['cache_read_tokens'],
                            'output': mt['output_tokens'], 'total': mt['total_tokens']}
                if toks != expected:
                    raise ValueError('tokens must match transcript_metrics totals')
            if wait != 'unavailable' and abs(float(wait) - float(mj['top_level_tool_calls']['wall_seconds'])) > 0.002:
                raise ValueError('tool_wait_seconds must match transcript_metrics top_level_tool_calls.wall_seconds')
            if calls != 'unavailable' and calls != mj['top_level_tool_calls']['count']:
                raise ValueError('tool_call_count must match transcript_metrics top_level_tool_calls.count')
            if host is not None:
                if host.get('steps') != len(mj['steps']):
                    raise ValueError('host_metrics.steps must match transcript_metrics steps length')
                sum_steps = sum(float(step['duration_s']) for step in mj['steps'])
                if abs(float(host.get('step_seconds')) - sum_steps) > 0.01:
                    raise ValueError('host_metrics.step_seconds must match the sum of step durations')
                if sum(step['total_tokens'] for step in mj['steps']) != mt['total_tokens']:
                    raise ValueError('transcript metrics step total tokens do not sum to totals.total_tokens')
            if 'step_table' in rec:
                sp = (root / rec['step_table']).resolve()
                if root.resolve() not in sp.parents or not sp.is_file() or sp.stat().st_size == 0:
                    raise ValueError('step_table must point to a non-empty file inside the repo')
                if len(sp.read_text(encoding='utf-8').splitlines()) != len(mj['steps']) + 1:
                    raise ValueError('step_table must have one header plus one row per step')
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

def compact(value):
    if isinstance(value, float):
        return ('%.3f' % value).rstrip('0').rstrip('.')
    return str(value)


for rec in valid:
    if isinstance(rec.get('tokens'), dict):
        t = rec['tokens']
        hm = rec.get('host_metrics') or {}
        inner = hm.get('inner_ptc_dispatches') or {}
        jobs = hm.get('pwsh_jobs') or {}
        print('TRIAL_METRICS round=%s steps=%s step_seconds=%s wall_seconds=%s tokens_total=%d input_tokens=%d cache_read_tokens=%d output_tokens=%d tool_call_count=%s tool_wait_seconds=%s inner_dispatch_count=%s inner_dispatch_wall_seconds=%s pwsh_jobs=%s pwsh_job_wait_seconds=%s'
              % (rec.get('round'), hm.get('steps'), compact(hm.get('step_seconds')), compact(rec.get('duration_seconds')),
                 t['total'], t['input'], t['cache_read'], t['output'], rec.get('tool_call_count'),
                 compact(rec.get('tool_wait_seconds')), inner.get('count'), compact(inner.get('wall_seconds')),
                 jobs.get('count'), compact(jobs.get('wall_seconds'))))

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
    gaps.append('exact_tool_call_count=unavailable')
if any(r.get('container_image_built') is not True for r in valid):
    gaps.append('docker_image_not_built (no container-level evidence)')

if gaps:
    print('TRIAL_AUDIT PROPOSAL GAP/INCOMPLETE ' + '; '.join(gaps))
    if strict:
        raise SystemExit(3)
    raise SystemExit(0)

total_seconds = sum(r['duration_seconds'] for r in valid)
total_tokens = sum(r['tokens']['total'] for r in valid)
print('TRIAL_AUDIT PASS records=%d flagship=%d light=%d total_seconds=%.1f total_tokens=%d'
      % (len(valid), flagship, light, total_seconds, total_tokens))
raise SystemExit(0)
PY
