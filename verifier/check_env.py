#!/usr/bin/env python3
"""Self-check of the VelaPay Harbor bundle.

Verifies the four components (instruction, environment, solution patch,
verifier), scans the starter for answer leaks and non-stdlib imports, then
performs three cold starts of the synthetic data generator from a fresh
database path and compares their content hashes.
"""
import ast
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / "environment"
sys.path.insert(0, str(ROOT / "verifier"))
import grade  # noqa: E402

COMPONENTS = {}


def component_instruction():
    text = (ROOT / "instruction.md").read_text(encoding="utf-8")
    ok = len(text) > 5000 and all(k in text for k in ("migrate", "settle", "revalue", "ingest", "trial-balance", "reconciliation"))
    ok = ok and (ROOT / "task.toml").is_file() and (ROOT / "Dockerfile").is_file()
    return ok


def component_environment():
    required = ["velapay/__init__.py", "velapay/cli.py", "velapay/db.py", "velapay/legacy.py", "velapay/seed.py", "requirements.txt"]
    if not all((ENV / r).is_file() for r in required):
        return False, "missing starter file"
    std = set(sys.stdlib_module_names)
    for py in ENV.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in std and top != "velapay":
                        return False, "non-stdlib import %s in %s" % (top, py.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue
                top = (node.module or "").split(".")[0]
                if top not in std and top != "velapay":
                    return False, "non-stdlib import %s in %s" % (top, py.name)
    # the starter must not contain the answer
    if (ENV / "velapay" / "v4.py").exists():
        return False, "v4.py already present in environment"
    for p in ENV.rglob("*"):
        if p.is_file() and p.suffix in (".py", ".md", ".txt", ".toml", ".json", ".sh", ".patch"):
            blob = p.read_text(encoding="utf-8", errors="replace")
            for token in ("ledger_entry", "ledger_line", "settlement_batch", "fx_revaluation", "append-only"):
                if token in blob:
                    return False, "answer leak token %r in %s" % (token, p.relative_to(ROOT))
    for bad in ("tests", "solution", "verifier", "reports"):
        if (ENV / bad).exists():
            return False, "grading material inside environment/"
    return True, "stdlib-only starter, no answer tokens"


def component_solution():
    patch = ROOT / "solution" / "reference" / "solution.patch"
    if not patch.is_file() or patch.stat().st_size < 5000:
        return False
    tmp = Path(tempfile.mkdtemp(prefix="velapay-envcheck-"))
    try:
        n = grade.materialize_reference(tmp / "solved")
        solved = tmp / "solved"
        return n >= 2 and (solved / "velapay" / "v4.py").is_file() and "migrate" in (solved / "velapay" / "cli.py").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def component_verifier():
    needed = ["verifier/grade.py", "tests/__init__.py", "tests/common.py", "tests/test_contract.py",
              "tests/test_invariants.py", "tests/test_regression.py", "tests/test.sh"]
    if not all((ROOT / n).is_file() for n in needed):
        return False
    text = (ROOT / "tests" / "test.sh").read_text(encoding="utf-8")
    return "verifier/grade.py" in text


def cold_start(tmp, index):
    db = tmp / ("cold-%d.db" % index)
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONPATH"] = str(ENV)
    cmd = [sys.executable, "-m", "velapay.seed", "--db", str(db), "--seed", "424242", "--days", "15",
           "--merchants", "12", "--payments", "300", "--adjustments", "30", "--quiet"]
    proc = subprocess.run(cmd, cwd=str(ENV), env=env, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError("seed failed: " + proc.stdout + proc.stderr)
    conn = sqlite3.connect(str(db))
    try:
        lines = list(conn.iterdump())
        txn = conn.execute("SELECT COUNT(*) FROM txn").fetchone()[0]
        meta = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
    finally:
        conn.close()
    digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    return {"dump_sha256": digest, "rows": txn, "schema_version": meta}


def main():
    ok_instr = component_instruction()
    env_ok, env_detail = component_environment()
    ok_sol = component_solution()
    ok_ver = component_verifier()
    flags = [ok_instr, env_ok, ok_sol, ok_ver]
    COMPONENTS["instruction"] = ok_instr
    COMPONENTS["environment"] = env_ok
    COMPONENTS["solution"] = ok_sol
    COMPONENTS["verifier"] = ok_ver
    print("components instruction=%s environment=%s solution=%s verifier=%s" % tuple(str(x).lower() for x in flags))
    if not env_ok:
        print("ENVIRONMENT DETAIL:", env_detail)
    tmp = Path(tempfile.mkdtemp(prefix="velapay-coldstart-"))
    try:
        starts = []
        for i in range(3):
            try:
                starts.append(cold_start(tmp, i))
            except Exception as exc:  # noqa: BLE001
                print("COLD START %d FAILED: %s" % (i, exc))
                return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    digests = {s["dump_sha256"] for s in starts}
    identical = len(digests) == 1 and all(s["rows"] > 0 for s in starts)
    print("cold_starts=%d identical=%s seed_sha256=%s rows=%s" % (len(starts), str(identical).lower(), starts[0]["dump_sha256"], starts[0]["rows"]))
    if all(flags) and identical:
        print("HARBOR_BUNDLE PASS components=4 cold_starts=3 identical=true")
        return 0
    print("HARBOR_BUNDLE FAIL components=%d cold_starts=3 identical=%s" % (sum(1 for f in flags if f), str(identical).lower()))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
