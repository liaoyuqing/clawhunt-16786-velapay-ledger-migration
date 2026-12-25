#!/usr/bin/env python3
"""VelaPay Harbor bundle grader.

Modes
-----
  python verifier/grade.py solution/reference   copy environment, apply the
                                                reference patch, run the hidden-seed
                                                suites -> REFERENCE PASS
  python verifier/grade.py solution/empty       pristine starter tree -> EMPTY FAIL
  python verifier/grade.py --workspace TREE     grade a prepared tree in place
  python verifier/grade.py --materialize DEST   write the reference-solved tree

Only stdlib is used.  The suites drive the public CLI and inspect the SQLite
database; the oracle in tests/common.py recomputes expected values from the v2
tables without importing candidate ledger code.
"""
import argparse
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
ENVIRONMENT = ROOT / "environment"
GROUPS = [
    ("contract", "tests.test_contract"),
    ("invariants", "tests.test_invariants"),
    ("regression", "tests.test_regression"),
]
# Hidden grading seed: different from the published default seed in seed.py.
HIDDEN = {
    "VELAPAY_TEST_SEED": "20261111",
    "VELAPAY_TEST_DAYS": "90",
    "VELAPAY_TEST_MERCHANTS": "48",
    "VELAPAY_TEST_PAYMENTS": "13000",
    "VELAPAY_TEST_ADJUSTMENTS": "600",
}


# ---------------------------------------------------------------------------
# Minimal unified-diff applier (no git dependency)
# ---------------------------------------------------------------------------
def apply_patch(root, patch_text):
    """Apply a unified diff with a/ b/ prefixes relative to root (stdlib only)."""
    lines = patch_text.splitlines(keepends=True)
    i = 0
    changed = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("--- "):
            i += 1
            continue
        old_path = line[4:].strip().split("\t")[0]
        plus = lines[i + 1]
        if not plus.startswith("+++ "):
            raise ValueError("malformed patch: missing +++ after %r" % line)
        new_path = plus[4:].strip().split("\t")[0]
        i += 2
        hunks = []
        while i < len(lines) and not lines[i].startswith("--- "):
            if lines[i].startswith("@@ "):
                m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[i])
                if not m:
                    raise ValueError("bad hunk header: %r" % lines[i])
                old_start = int(m.group(1))
                old_len = int(m.group(2) or 1)
                new_len = int(m.group(4) or 1)
                i += 1
                body = []
                seen_old = 0
                while i < len(lines) and (seen_old < old_len or len(body) < old_len + new_len):
                    hl = lines[i]
                    if hl.startswith("\\"):
                        i += 1
                        continue
                    if hl[:1] not in (" ", "+", "-", "\n"):
                        break
                    if hl.startswith("\n"):
                        hl = " " + hl  # tolerate an empty context line
                    body.append(hl)
                    if hl[:1] in (" ", "-"):
                        seen_old += 1
                    elif hl[:1] == "+":
                        pass
                    i += 1
                    if seen_old == old_len and sum(1 for b in body if b[:1] in (" ", "+")) == new_len:
                        break
                hunks.append((old_start, old_len, new_len, body))
            else:
                i += 1
        old_rel = old_path[2:] if old_path.startswith("a/") else old_path
        new_rel = new_path[2:] if new_path.startswith("b/") else new_path
        target = root / new_rel
        if old_path == "/dev/null":
            src = []
        else:
            src = (root / old_rel).read_text(encoding="utf-8").splitlines(keepends=True)
        out = []
        pos = 0
        for old_start, old_len, new_len, body in hunks:
            start = old_start - 1
            if old_start == 0 and old_len == 0:
                start = 0
            out.extend(src[pos:start])
            pos = start
            for hl in body:
                tag = hl[:1]
                text = hl[1:]
                if tag == " ":
                    if src[pos] != text:
                        raise ValueError("context mismatch in %s at line %d" % (new_rel, pos + 1))
                    out.append(src[pos])
                    pos += 1
                elif tag == "-":
                    if src[pos] != text:
                        raise ValueError("removal mismatch in %s at line %d" % (new_rel, pos + 1))
                    pos += 1
                elif tag == "+":
                    out.append(text if text.endswith("\n") else text + "\n")
        out.extend(src[pos:])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(out), encoding="utf-8", newline="")
        changed += 1
    return changed


def materialize_reference(dest):
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(ENVIRONMENT, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.db"))
    patch = ROOT / "solution" / "reference" / "solution.patch"
    n = apply_patch(dest, patch.read_text(encoding="utf-8"))
    return n


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------
def run_group(root, tree, module, timeout):
    env = dict(os.environ)
    env.update(HIDDEN)
    env["VELAPAY_WORKSPACE"] = str(tree)
    env["PYTHONPATH"] = str(root)
    env["PYTHONHASHSEED"] = "0"
    started = time.time()
    try:
        proc = subprocess.run([sys.executable, "-m", "unittest", module, "-v"], cwd=str(root), env=env,
                              capture_output=True, text=True, timeout=timeout)
        code = proc.returncode
        output = (proc.stderr or "") + (proc.stdout or "")
    except subprocess.TimeoutExpired as exc:
        code = 124
        output = "TIMEOUT after %ss\n%s" % (timeout, (exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
    took = round(time.time() - started, 2)
    m = re.search(r"Ran (\d+) tests? in", output)
    tests = int(m.group(1)) if m else 0
    passed = code == 0 and bool(re.search(r"^OK\b", output, re.M))
    return {"passed": passed, "exit_code": code, "tests": tests, "seconds": took,
            "output_tail": output[-6000:]}, output


def grade_tree(root, tree, timeout, keep_output=False):
    groups = {}
    outputs = {}
    n_passed = 0
    tests = 0
    for name, module in GROUPS:
        result, raw = run_group(root, tree, module, timeout)
        groups[name] = result
        outputs[name] = raw
        tests += result["tests"]
        if result["passed"]:
            n_passed += 1
    reward = 1 if n_passed == len(GROUPS) else 0
    summary = {
        "schema": "velapay.grade.v1",
        "hidden_seed": HIDDEN,
        "groups": groups,
        "groups_passed": n_passed,
        "groups_total": len(GROUPS),
        "tests": tests,
        "reward": reward,
    }
    return summary, outputs


def main(argv=None):
    ap = argparse.ArgumentParser(description="VelaPay Harbor bundle grader")
    ap.add_argument("candidate", nargs="?", help="solution/reference, solution/empty or a workspace with velapay/")
    ap.add_argument("--workspace", default=None, help="grade this prepared tree directly")
    ap.add_argument("--materialize", default=None, help="write the reference-solved tree to this directory and exit")
    ap.add_argument("--json", dest="json_path", default=None)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--print-output", action="store_true", help="echo full unittest output")
    args = ap.parse_args(argv)

    if args.materialize:
        n = materialize_reference(args.materialize)
        print("MATERIALIZED %s files=%d" % (args.materialize, n))
        return 0

    started = time.time()
    temp_root = None
    try:
        if args.workspace:
            tree = Path(args.workspace).resolve()
            mode = "workspace"
            expectation = None
        else:
            if not args.candidate:
                ap.error("give a candidate directory, --workspace or --materialize")
            cand = Path(args.candidate)
            if not cand.is_absolute():
                cand = ROOT / cand
            if (cand / "solution.patch").exists():
                temp_root = Path(tempfile.mkdtemp(prefix="velapay-grade-"))
                tree = temp_root / "tree"
                materialize_reference(tree)
                mode = "reference"
                expectation = "pass"
            elif (cand / "velapay").is_dir():
                tree = cand.resolve()
                mode = "workspace"
                expectation = None
            else:
                temp_root = Path(tempfile.mkdtemp(prefix="velapay-grade-"))
                tree = temp_root / "tree"
                shutil.copytree(ENVIRONMENT, tree, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.db"))
                mode = "empty"
                expectation = "fail"

        summary, outputs = grade_tree(ROOT, tree, args.timeout)
        summary["mode"] = mode
        summary["candidate"] = str(tree)
        summary["seconds"] = round(time.time() - started, 2)
        if expectation:
            summary["expected"] = expectation
            summary["expectation_met"] = (summary["reward"] == 1) if expectation == "pass" else (summary["reward"] == 0)
        if args.json_path:
            Path(args.json_path).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json_path).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if args.print_output:
            for name, raw in outputs.items():
                print("===== %s =====" % name)
                print(raw)

        tail = "groups=%d/%d tests=%d reward=%d seconds=%s" % (
            summary["groups_passed"], summary["groups_total"], summary["tests"], summary["reward"], summary["seconds"])
        if mode == "reference":
            ok = summary["reward"] == 1
            print(("REFERENCE PASS " if ok else "REFERENCE FAIL ") + tail)
            return 0 if ok else 1
        if mode == "empty":
            ok = summary["reward"] == 0
            print(("EMPTY FAIL " if ok else "EMPTY UNEXPECTED-PASS ") + tail)
            return 0 if ok else 1
        ok = summary["reward"] == 1
        print(("WORKSPACE PASS " if ok else "WORKSPACE FAIL ") + tail)
        return 0 if ok else 1
    finally:
        if temp_root is not None:
            shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
