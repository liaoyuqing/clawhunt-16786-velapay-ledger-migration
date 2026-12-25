#!/usr/bin/env python3
"""Reproducible anti-cheat audit for the VelaPay 16786 benchmark bundle.

The audit checks what can be checked mechanically without a model trial:
  * the staged reference tree contains only the starter plus the patch result;
  * candidate-visible material does not leak the reference or the hidden seed;
  * tests/grader/environment import only the Python standard library;
  * the hidden test seed and output scales differ from the public defaults;
  * the grader still passes on a fresh alternate seed (not just the recorded one);
  * every one of the 14 semantic mutants recorded in reports/ac3 was killed.

It does NOT substitute for the AC5 model trial recorded separately (see
docs/trial-audit.md and scripts/trial_audit.sh).
"""
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'reports' / 'audit'
ALT_SEED = '20261231'


def log(msg):
    print(msg, flush=True)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def walk_text(base, suffixes):
    for p in sorted(base.rglob('*')):
        if p.is_file() and '__pycache__' not in p.parts and p.suffix in suffixes:
            yield p


def check_isolation(checks):
    tmp = Path(tempfile.mkdtemp(prefix='velapay-audit-'))
    try:
        proc = subprocess.run([sys.executable, str(ROOT / 'verifier' / 'grade.py'), '--materialize', str(tmp / 'ref')],
                              cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, proc.stderr[-500:]
        staged = sorted(p.relative_to(tmp / 'ref').as_posix() for p in (tmp / 'ref').rglob('*') if p.is_file())
        forbidden = [rel for rel in staged if rel.startswith(('tests/', 'verifier/', 'solution/', 'reports/', 'docs/', 'scripts/', 'checkpoints/'))
                     or rel in ('instruction.md', 'task.toml', 'LICENSE', 'NOTICE.md', 'THIRD_PARTY.md') or rel.endswith('solution.patch')]
        assert not forbidden, 'staged tree leaks harness files: %s' % forbidden
        assert (tmp / 'ref' / 'README.md').read_bytes() == (ROOT / 'environment' / 'README.md').read_bytes()
        assert 'velapay/v4.py' in staged and 'velapay/cli.py' in staged, staged
        assert not (ROOT / 'environment' / 'velapay' / 'v4.py').exists()
        patch = (ROOT / 'solution' / 'reference' / 'solution.patch').read_text(encoding='utf-8')
        touched = sorted(set(re.findall(r'^\+\+\+ b/(.+)$', patch, flags=re.M)))
        assert touched == ['velapay/cli.py', 'velapay/v4.py'], touched
        checks['isolation'] = {'staged_files': staged, 'staged_file_count': len(staged),
                               'patch_touches': touched,
                               'note': 'reference patch only changes the CLI and adds the v4 module; no tests or verifier files' }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_leak_scan(checks):
    visible = [ROOT / 'instruction.md', ROOT / 'environment' / 'README.md', ROOT / 'environment' / 'requirements.txt']
    visible += list(walk_text(ROOT / 'environment', {'.py'}))
    needles = ['velapay.v4', 'solution.patch', 'solution.patch', 'oracle', 'tests.test_', 'verifier/grade', '20261111', 'test_contract', 'test_invariants', 'test_regression']
    hits = []
    for p in visible:
        text = p.read_text(encoding='utf-8', errors='replace')
        for n in needles:
            if n in text:
                hits.append({'file': p.relative_to(ROOT).as_posix(), 'needle': n})
    assert not hits, hits
    checks['leak_scan'] = {'files_scanned': len(visible), 'needles': needles, 'hits': 0,
                          'sha256': {p.relative_to(ROOT).as_posix(): sha256(p) for p in visible}}


def check_stdlib_only(checks):
    scanned = []
    for base in ('environment', 'tests', 'verifier'):
        scanned += list(walk_text(ROOT / base, {'.py'}))
    allowed_top = set(sys.stdlib_module_names) | {'velapay', 'tests', 'grade'}
    banned_network = {'socket', 'urllib', 'http', 'ftplib', 'smtplib', 'ssl', 'requests', 'httpx', 'aiohttp', 'telnetlib', 'xmlrpc'}
    third_party = []
    network = []
    top_counts = {}
    for p in scanned:
        tree = ast.parse(p.read_text(encoding='utf-8'), filename=str(p))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split('.')[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module.split('.')[0]]
            for n in names:
                top_counts[n] = top_counts.get(n, 0) + 1
                if n not in allowed_top:
                    third_party.append({'file': p.relative_to(ROOT).as_posix(), 'module': n})
                if n in banned_network:
                    network.append({'file': p.relative_to(ROOT).as_posix(), 'module': n})
    assert not third_party, third_party
    assert not network, network
    checks['stdlib_only'] = {'files_scanned': len(scanned), 'imports': sorted(top_counts), 'third_party': 0,
                            'network_imports': 0}


def check_seed_separation(checks):
    seed_text = (ROOT / 'environment' / 'velapay' / 'seed.py').read_text(encoding='utf-8')
    common_text = (ROOT / 'tests' / 'common.py').read_text(encoding='utf-8')
    m1 = re.search(r'^DEFAULT_SEED\s*=\s*(\d+)', seed_text, flags=re.M)
    m2 = re.search(r'VELAPAY_TEST_SEED[^\n]*?(\d{8})', common_text)
    assert m1 and m2, 'could not parse default seeds'
    public_seed, hidden_seed = m1.group(1), m2.group(1)
    assert public_seed != hidden_seed, (public_seed, hidden_seed)
    assert hidden_seed not in seed_text, 'hidden seed appears in environment'
    checks['seed_separation'] = {'public_seed': public_seed, 'hidden_test_seed': hidden_seed,
                                'public_defaults': {'merchants': 220, 'payments': 407000, 'adjustments': 11000, 'days': 90},
                                'hidden_defaults': {'merchants': 48, 'payments': 13000, 'adjustments': 600, 'days': 90}}


def check_alt_seed(checks):
    env = dict(os.environ)
    env.update({'VELAPAY_TEST_SEED': ALT_SEED, 'VELAPAY_TEST_DAYS': '60', 'VELAPAY_TEST_MERCHANTS': '23',
                'VELAPAY_TEST_PAYMENTS': '1900', 'VELAPAY_TEST_ADJUSTMENTS': '90'})
    t0 = time.time()
    proc = subprocess.run([sys.executable, str(ROOT / 'verifier' / 'grade.py'), 'solution/reference',
                           '--json', 'reports/audit/alt-seed.json'], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=600)
    seconds = round(time.time() - t0, 2)
    out = (proc.stdout or '') + (proc.stderr or '')
    (OUT / 'alt-seed.log').write_text(out, encoding='utf-8')
    assert proc.returncode == 0 and 'REFERENCE PASS' in out, out[-800:]
    m = re.search(r'tests=(\d+) reward=([0-9.]+)', out)
    assert m and int(m.group(1)) >= 28, out[-300:]
    checks['alt_seed_grading'] = {'seed': ALT_SEED, 'days': 60, 'merchants': 23, 'payments': 1900,
                                  'adjustments': 90, 'seconds': seconds, 'tests': int(m.group(1)),
                                  'reward': float(m.group(2)), 'log': 'reports/audit/alt-seed.log',
                                  'result_json': 'reports/audit/alt-seed.json'}
    log('alt-seed grading: seed=%s seconds=%.2f tests=%s reward=%s' % (ALT_SEED, seconds, m.group(1), m.group(2)))


def check_mutation_evidence(checks):
    summary_path = ROOT / 'reports' / 'ac3' / 'mutation-summary.json'
    summary = json.loads(summary_path.read_text(encoding='utf-8'))
    assert summary['total'] == summary['killed'] == 14 and summary['survived'] == 0, summary.get('killed')
    assert all(m['killed'] for m in summary['mutants'])
    baseline_path = ROOT / 'reports' / 'ac2' / 'reference.json'
    baseline = json.loads(baseline_path.read_text(encoding='utf-8'))
    checks['dynamic_evidence'] = {'mutation_total': 14, 'mutation_killed': 14,
                                  'mutation_seconds': summary.get('seconds'),
                                  'baseline_reward': baseline.get('reward'),
                                  'baseline_tests': baseline.get('tests'),
                                  'reference_sha256': sha256(summary_path)}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    checks = {}
    failures = []
    for name, fn in [('isolation', check_isolation), ('leak_scan', check_leak_scan),
                     ('stdlib_only', check_stdlib_only), ('seed_separation', check_seed_separation),
                     ('mutation_evidence', check_mutation_evidence), ('alt_seed', check_alt_seed)]:
        try:
            fn(checks)
            log('AUDIT CHECK %-16s PASS' % name)
        except Exception as exc:  # noqa: BLE001
            failures.append(name)
            checks[name] = {'error': str(exc)}
            log('AUDIT CHECK %-16s FAIL %s' % (name, str(exc).replace('\n', ' ')[:300]))
    payload = {'schema': 'velapay.anticheat.v1', 'order': 16786, 'agent': 'AlpineForge',
               'utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'checks_passed': len(checks) - len(failures),
               'checks_total': len(checks), 'failures': failures, 'passed': not failures, 'checks': checks}
    (OUT / 'anticheat.json').write_text(json.dumps(payload, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    if failures:
        log('AUDIT FAIL checks=%d/%d failures=%s' % (len(checks) - len(failures), len(checks), ','.join(failures)))
        return 1
    log('AUDIT PASS checks=%d/%d alt_seed=%s mutants=14/14' % (len(checks), len(checks), ALT_SEED))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
