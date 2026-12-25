#!/usr/bin/env python3
"""Independent milestone checkpoints for the VelaPay bundle.

Usage:  python checkpoints/check.py m3 /path/to/solved/tree
Each milestone builds its own small seeded database (or inspects its own
artefacts) and exits 0 only when its checkpoint holds.  No checkpoint depends
on the output of another one.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261111


def child_env(tree):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(tree)
    env["PYTHONHASHSEED"] = "0"
    return env


def run_cli(tree, db, *args):
    proc = subprocess.run([sys.executable, "-m", "velapay.cli"] + list(args) + ["--db", str(db)],
                          cwd=str(tree), env=child_env(tree), capture_output=True, text=True, timeout=600)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        out = None
    return proc.returncode, out, proc.stdout, proc.stderr


def seed_small(tree, tmp, name="cp.db"):
    db = Path(tmp) / name
    cmd = [sys.executable, "-m", "velapay.seed", "--db", str(db), "--seed", str(SEED), "--days", "20",
           "--merchants", "10", "--payments", "264", "--adjustments", "24", "--quiet"]
    proc = subprocess.run(cmd, cwd=str(tree), env=child_env(tree), capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise AssertionError("seed failed: " + proc.stdout[-400:] + proc.stderr[-400:])
    return db


def q(db, sql, params=()):
    conn = sqlite3.connect(str(db))
    try:
        return [tuple(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def minor(value, exponent):
    return int(Decimal(str(value)).scaleb(exponent).quantize(Decimal(1), rounding=ROUND_HALF_UP))


class Rules:
    """Small independent re-implementation of the published calendar/fee rules."""

    def __init__(self, db):
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        self.exp = {r["code"]: r["exponent"] for r in conn.execute("SELECT code, exponent FROM currency")}
        self.offsets = {}
        for r in conn.execute("SELECT acquirer_id, effective_from, offset_minutes FROM acquirer_offset ORDER BY effective_from"):
            self.offsets.setdefault(r["acquirer_id"], []).append((r["effective_from"], r["offset_minutes"]))
        self.holidays = {}
        for r in conn.execute("SELECT acquirer_id, day FROM acquirer_holiday"):
            self.holidays.setdefault(r["acquirer_id"], set()).add(r["day"])
        self.plans = {}
        for r in conn.execute("SELECT acquirer_id, effective_from, bps, fixed_minor FROM fee_plan ORDER BY effective_from"):
            self.plans.setdefault(r["acquirer_id"], []).append((r["effective_from"], r["bps"], r["fixed_minor"]))
        conn.close()

    def business_date(self, acq, created_at):
        off = 0
        for eff, minutes in self.offsets.get(acq, []):
            if eff <= created_at:
                off = minutes
        d = (datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ") + timedelta(minutes=off)).date()
        while d.weekday() >= 5 or d.isoformat() in self.holidays.get(acq, set()):
            d -= timedelta(days=1)
        return d.isoformat()

    def fee(self, acq, bdate, amount_minor):
        chosen = None
        for eff, bps, fixed in self.plans.get(acq, []):
            if eff <= bdate:
                chosen = (bps, fixed)
        if chosen is None:
            raise AssertionError("no fee plan")
        return (amount_minor * chosen[0] + 5000) // 10000 + chosen[1]


# ---------------------------------------------------------------------------
def m0(tree, tmp):
    db = seed_small(tree, tmp)
    assert q(db, "SELECT value FROM schema_meta WHERE key='schema_version'")[0][0] == "2"
    n = q(db, "SELECT COUNT(*) FROM txn")[0][0]
    assert n > 0
    code, out, so, se = run_cli(tree, db, "report", "daily", "--date", "2025-10-05")
    assert code == 0 and out and out["ok"] and out["count"] > 0, (so, se)
    proc = subprocess.run([sys.executable, "-m", "velapay.cli", "--help"], cwd=str(tree), env=child_env(tree),
                          capture_output=True, text=True)
    assert proc.returncode == 0 and "refund" in proc.stdout and "reconcile" in proc.stdout
    assert not q(db, "SELECT name FROM sqlite_master WHERE name='ledger_entry'")
    return "starter seeds %d txns, v2 daily report and legacy help work, no v4 objects" % n


def m1(tree, tmp):
    db = seed_small(tree, tmp)
    code, out, so, se = run_cli(tree, db, "migrate")
    assert code == 0 and out and out["ok"], (so, se)
    assert q(db, "SELECT COUNT(*) FROM ledger_account")[0][0] == 6
    assert q(db, "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND lower(sql) LIKE '%append-only%'")[0][0] >= 4
    bad = q(db, "SELECT COUNT(*) FROM (SELECT entry_id FROM ledger_line GROUP BY entry_id HAVING SUM(amount_minor)<>0)")
    assert bad[0][0] == 0
    code, tb, so, se = run_cli(tree, db, "report", "trial-balance")
    assert code == 0 and tb["balanced"] and set(tb["currency_totals"].values()) == {0}
    return "double-entry kernel: 6 accounts, >=4 append-only triggers, balanced trial balance"


def m2(tree, tmp):
    db = seed_small(tree, tmp)
    n_txn = q(db, "SELECT COUNT(*) FROM txn")[0][0]
    n_adj = q(db, "SELECT COUNT(*) FROM txn WHERE type<>'payment'")[0][0]
    n_open = q(db, "SELECT COUNT(*) FROM legacy_opening")[0][0]
    code, out, so, se = run_cli(tree, db, "migrate")
    assert code == 0 and out and out["ok"], (so, se)
    assert out["migrated_transactions"] == n_txn and out["adjustment_transactions"] == n_adj
    assert out["entries"] == q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
    assert out["lines"] == q(db, "SELECT COUNT(*) FROM ledger_line")[0][0]
    assert out["opening_entries"] <= n_open and out["opening_entries"] > 0
    assert q(db, "SELECT COUNT(*) FROM ledger_entry WHERE entry_id LIKE 'v2:txn:%'")[0][0] == n_txn
    assert q(db, "SELECT DISTINCT entry_date FROM ledger_entry WHERE kind='opening'") == [("2025-09-30",)]
    bad = q(db, "SELECT COUNT(*) FROM txn t LEFT JOIN ledger_entry e ON e.entry_id='v2:txn:'||t.txn_id "
                "WHERE e.entry_id IS NULL OR e.kind<>t.type")[0][0]
    assert bad == 0
    return "replayed %d txns (%d adjustments) into %d entries with openings intact" % (n_txn, n_adj, out["entries"])


def m3(tree, tmp):
    db = seed_small(tree, tmp)
    rules = Rules(db)
    expected = {}
    for mid, acq, ccy, typ, amount, created in q(db, "SELECT merchant_id, acquirer_id, currency, type, amount, created_at FROM txn WHERE type='payment'"):
        amt = minor(amount, rules.exp[ccy])
        fee = rules.fee(acq, rules.business_date(acq, created), amt)
        expected[ccy] = expected.get(ccy, 0) + fee
    code, out, so, se = run_cli(tree, db, "migrate")
    assert code == 0 and out and out["ok"], (so, se)
    got = {r[0]: r[1] for r in q(db, "SELECT e.currency, -SUM(l.amount_minor) FROM ledger_line l JOIN ledger_entry e ON e.entry_id=l.entry_id "
                                     "WHERE l.account='fee_revenue' GROUP BY e.currency")}
    assert got == expected, (got, expected)
    code, diff, so, se = run_cli(tree, db, "report", "conversion-diff")
    assert code == 0 and diff["all_zero"] and diff["total_abs_diff_minor"] == 0 and diff["row_count"] > 0
    assert q(db, "SELECT COUNT(*) FROM ledger_line WHERE typeof(amount_minor)<>'integer'")[0][0] == 0
    return "fee revenue equals effective-plan oracle in %d currencies; conversion diff all zero over %d rows" % (len(got), diff["row_count"])


def m4(tree, tmp):
    db = seed_small(tree, tmp)
    code, first, so, se = run_cli(tree, db, "migrate")
    assert code == 0 and first and first["ok"], (so, se)
    n_entries = q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
    code, second, so, se = run_cli(tree, db, "migrate")
    assert code == 0 and second["already_migrated"] and q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0] == n_entries
    acq, bdate = q(db, "SELECT acquirer_id, business_date FROM ledger_entry WHERE kind='payment' ORDER BY business_date DESC, acquirer_id LIMIT 1")[0]
    code, s1, so, se = run_cli(tree, db, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
    assert code == 0 and s1["created"], (so, se)
    after = q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
    code, s2, so, se = run_cli(tree, db, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
    assert code == 0 and not s2["created"] and q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0] == after
    ccy = "EUR"
    rate_date, prev = q(db, "SELECT rate_date, rate_usd FROM fx_rate WHERE currency=? ORDER BY rate_date LIMIT 1", (ccy,))[0]
    new_rate = str((Decimal(str(prev)) * Decimal("1.03")).quantize(Decimal("0.000001")))
    code, r1, so, se = run_cli(tree, db, "revalue", "--date", rate_date, "--currency", ccy, "--rate", new_rate)
    assert code == 0 and r1["ok"], (so, se)
    after = q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
    code, r2, so, se = run_cli(tree, db, "revalue", "--date", rate_date, "--currency", ccy, "--rate", new_rate)
    assert code == 0 and not r2["created"] and r2["pnl_usd_minor"] == 0
    assert q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0] == after
    return "migrate/settle/revalue replays are no-ops (entries stay %d)" % after


def m5(tree, tmp):
    db = seed_small(tree, tmp)
    code, out, so, se = run_cli(tree, db, "migrate")
    assert code == 0 and out and out["ok"], (so, se)
    acq, bdate = q(db, "SELECT acquirer_id, business_date FROM ledger_entry WHERE kind='payment' GROUP BY 1,2 ORDER BY COUNT(*) DESC LIMIT 1")[0]
    code, s1, so, se = run_cli(tree, db, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
    assert code == 0 and s1["created"], (so, se)
    code, rec, so, se = run_cli(tree, db, "report", "reconciliation", "--acquirer", str(acq), "--business-date", bdate)
    assert code == 0 and rec["matched"] and rec["row_count"] > 0, rec
    # one minor unit tamper on a copy must be noticed
    tampered = Path(tmp) / "tampered.db"
    shutil.copyfile(db, tampered)
    conn = sqlite3.connect(str(tampered))
    rowid = conn.execute("SELECT rowid FROM settlement_line WHERE batch_id=? ORDER BY rowid LIMIT 1", (s1["batch_id"],)).fetchone()[0]
    conn.execute("UPDATE settlement_line SET net_minor = net_minor + 1 WHERE rowid=?", (rowid,))
    conn.commit()
    conn.close()
    code, rec2, so, se = run_cli(tree, tampered, "report", "reconciliation", "--acquirer", str(acq), "--business-date", bdate)
    assert code == 0 and not rec2["matched"]
    # an unsettled business day is never a match
    other = q(db, "SELECT DISTINCT business_date FROM ledger_entry WHERE acquirer_id=? AND business_date<>? ORDER BY business_date LIMIT 1", (acq, bdate))[0][0]
    code, rec3, so, se = run_cli(tree, db, "report", "reconciliation", "--acquirer", str(acq), "--business-date", other)
    assert code == 0 and not rec3["matched"]
    return "reconciliation matches %d groups, flags a 1-minor-unit tamper and an unsettled day" % rec["row_count"]


def m6(tree, tmp):
    proc = subprocess.run([sys.executable, str(ROOT / "verifier" / "grade.py"), "--workspace", str(tree)],
                          cwd=str(ROOT), capture_output=True, text=True, timeout=1500)
    tail = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
    assert proc.returncode == 0 and "WORKSPACE PASS" in tail, tail + proc.stderr[-500:]
    return "verifier grades this tree: " + tail


def m7(tree, tmp):
    required = ["docs/milestones.md", "docs/dependency-graph.svg", "docs/provenance.md", "docs/trial-audit.md",
                "docs/sha256-manifest.json", "README.md", "LICENSE", "THIRD_PARTY.md", "NOTICE.md",
                "reports/ac3/mutation-summary.json", "reports/ac2/reference.log", "reports/ac2/empty.log",
                "reports/ac1/check-env.log", "solution/reference/solution.patch", "scripts/mutation.sh",
                "scripts/check_sources.py", "scripts/trial_audit.sh"]
    missing = [r for r in required if not (ROOT / r).exists()]
    assert not missing, "missing " + ", ".join(missing)
    summary = json.loads((ROOT / "reports" / "ac3" / "mutation-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["killed"] == 14, summary["killed"]
    assert "REFERENCE PASS" in (ROOT / "reports" / "ac2" / "reference.log").read_text(encoding="utf-8", errors="replace")
    assert "EMPTY FAIL" in (ROOT / "reports" / "ac2" / "empty.log").read_text(encoding="utf-8", errors="replace")
    assert "HARBOR_BUNDLE PASS" in (ROOT / "reports" / "ac1" / "check-env.log").read_text(encoding="utf-8", errors="replace")
    db = seed_small(tree, tmp)
    code, out, so, se = run_cli(tree, db, "migrate")
    assert code == 0 and out and out["ok"], (so, se)
    return "delivery pack complete: 14/14 mutants killed, reference/empty/bundle logs present, tree migrates"


CHECKS = {"m0": m0, "m1": m1, "m2": m2, "m3": m3, "m4": m4, "m5": m5, "m6": m6, "m7": m7}


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in CHECKS:
        print("usage: check.py m0..m7 TREE")
        return 2
    key, tree = sys.argv[1], Path(sys.argv[2]).resolve()
    tmp = tempfile.mkdtemp(prefix="velapay-cp-")
    try:
        detail = CHECKS[key](tree, tmp)
        print("%s PASS %s" % (key.upper(), detail))
        return 0
    except Exception as exc:  # noqa: BLE001
        print("%s FAIL %s" % (key.upper(), str(exc).replace("\n", " ")[:500]))
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
