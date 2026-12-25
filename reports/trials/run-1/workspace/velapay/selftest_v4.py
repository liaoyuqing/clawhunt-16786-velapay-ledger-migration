#!/usr/bin/env python3
"""Self-tests for the VelaPay v4 ledger.

Run from the repository root:

    py -3.12 -m velapay.selftest_v4

The tests build a synthetic v2 database inside the repository (temporary
directory), migrate copies of it, and check the CLI plus SQL invariants.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from velapay import seed as seedmod  # noqa: E402

CHECKS = 0
section = "?"


def ok(cond, message=""):
    global CHECKS
    CHECKS += 1
    if not cond:
        raise AssertionError("[%s] check failed: %s" % (section, message))


def raw(*args, expect=0, input_text=None):
    proc = subprocess.run(
        [sys.executable, "-m", "velapay.cli", *[str(a) for a in args]],
        cwd=str(REPO), input=input_text, capture_output=True, text=True,
    )
    if proc.returncode != expect:
        raise AssertionError(
            "[%s] command %r exit %s != %s\nstdout=%r\nstderr=%r"
            % (section, args, proc.returncode, expect, proc.stdout, proc.stderr)
        )
    return proc


def cli(*args, expect=0):
    proc = raw(*args, expect=expect)
    out = proc.stdout.strip()
    lines = out.splitlines()
    ok(len(lines) == 1, "expected exactly one stdout JSON line, got %r" % out[:500])
    obj = json.loads(lines[0])
    if expect == 0:
        ok(obj.get("ok") is True, "ok is not true: %r" % obj)
    else:
        ok(obj.get("ok") is False and isinstance(obj.get("error"), str),
           "bad error JSON: %r" % obj)
    return obj


def connect(path):
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    return con


def scalar(con, sql, params=()):
    return con.execute(sql, params).fetchone()[0]


def to_minor(value, exponent):
    return int((Decimal(str(value)) * (Decimal(10) ** exponent)).quantize(
        Decimal(1), rounding=ROUND_HALF_UP))


def canon(d):
    if not isinstance(d, Decimal):
        d = Decimal(str(d))
    return format(d.normalize(), "f")


def copy_db(src, dst):
    shutil.copy2(str(src), str(dst))
    return dst


# --------------------------------------------------------------------------
# independent reference calendar / fee calculation for the generator's data
# --------------------------------------------------------------------------

def reference_fees(db_path):
    """Recompute v4 fees and conversion-bridge values independently of v4.py."""
    con = connect(db_path)
    exps = {r[0]: int(r[1]) for r in con.execute("SELECT code, exponent FROM currency")}
    offsets = defaultdict(list)
    for acq, eff, off in con.execute(
            "SELECT acquirer_id, effective_from, offset_minutes FROM acquirer_offset"):
        dt = datetime.fromisoformat(eff.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
        offsets[int(acq)].append((dt, int(off)))
    for acq in offsets:
        offsets[acq].sort()
    holidays = set()
    for acq, day in con.execute("SELECT acquirer_id, day FROM acquirer_holiday"):
        holidays.add((int(acq), day))
    plans = defaultdict(list)
    for (acq, bps, fixed, eff) in con.execute(
            "SELECT acquirer_id, bps, fixed_minor, effective_from FROM fee_plan"):
        plans[int(acq)].append((date.fromisoformat(eff[:10]), int(bps), int(fixed)))
    for acq in plans:
        plans[acq].sort(key=lambda p: p[0])

    def bdate(acq, created):
        dt = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
        chosen = None
        for eff, off in offsets[acq]:
            if eff <= dt:
                chosen = off
            else:
                break
        if chosen is None:
            chosen = offsets[acq][0][1]
        d = (dt + timedelta(minutes=chosen)).date()
        while d.weekday() >= 5 or (acq, d.isoformat()) in holidays:
            d -= timedelta(days=1)
        return d

    def fee_for(acq, bd, amount_minor):
        chosen = None
        for eff, bps, fixed in plans[acq]:
            if eff <= bd:
                chosen = (bps, fixed)
        assert chosen is not None
        bps, fixed = chosen
        return (amount_minor * bps + 5000) // 10000 + fixed

    legacy = defaultdict(int)
    adjust = defaultdict(int)
    fee_v4_total = 0
    for mid, ccy, amt in con.execute("SELECT merchant_id, currency, amount FROM legacy_opening"):
        exp = exps[ccy]
        minor = to_minor(amt, exp)
        legacy[(mid, ccy)] += minor
        adjust[(mid, ccy)] += 0
    pay_count = 0
    for (txn_id, mid, acq, ccy, typ, amt, fee, created) in con.execute(
            "SELECT txn_id, merchant_id, acquirer_id, currency, type, amount, fee, created_at"
            " FROM txn ORDER BY created_at, txn_id"):
        exp = exps[ccy]
        amount_minor = to_minor(amt, exp)
        if typ == "payment":
            bd = bdate(int(acq), created)
            fee4 = fee_for(int(acq), bd, amount_minor)
            fee_v2 = to_minor(fee, exp)
            legacy[(mid, ccy)] += amount_minor - fee_v2
            adjust[(mid, ccy)] += fee_v2 - fee4
            fee_v4_total += fee4
            pay_count += 1
        else:
            legacy[(mid, ccy)] += amount_minor
    con.close()
    return {"legacy": dict(legacy), "adjust": dict(adjust),
            "fee_v4_total": fee_v4_total, "payments": pay_count}


def ref_next_business_day(db_path, acq, day):
    con = connect(db_path)
    hols = {r[0] for r in con.execute(
        "SELECT day FROM acquirer_holiday WHERE acquirer_id=?", (acq,))}
    con.close()
    d = date.fromisoformat(day) + timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in hols:
        d += timedelta(days=1)
    return d.isoformat()


def ledger_invariants(db_path):
    con = connect(db_path)
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_account") == 6, "account row count")
    expected_accounts = {
        "cash_in_transit": ("asset", "debit"),
        "merchant_payable": ("liability", "credit"),
        "fee_revenue": ("income", "credit"),
        "settlement_payable": ("liability", "credit"),
        "fx_revaluation_reserve": ("equity", "credit"),
        "fx_revaluation_pnl": ("income", "credit"),
    }
    got = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT account, class, normal_side FROM ledger_account")}
    ok(got == expected_accounts, "six accounts/classes/normal sides: %r" % got)
    bad = con.execute(
        "SELECT e.entry_id, COUNT(l.line_id), COALESCE(SUM(l.amount_minor),0),"
        " COALESCE(SUM(CASE WHEN l.amount_minor > 0 THEN 1 ELSE 0 END),0),"
        " COALESCE(SUM(CASE WHEN l.amount_minor < 0 THEN 1 ELSE 0 END),0)"
        " FROM ledger_entry e LEFT JOIN ledger_line l ON l.entry_id=e.entry_id"
        " GROUP BY e.entry_id"
        " HAVING COUNT(l.line_id) < 2 OR COALESCE(SUM(l.amount_minor),0) != 0"
        " OR COALESCE(SUM(CASE WHEN l.amount_minor > 0 THEN 1 ELSE 0 END),0) < 1"
        " OR COALESCE(SUM(CASE WHEN l.amount_minor < 0 THEN 1 ELSE 0 END),0) < 1"
    ).fetchall()
    ok(not bad, "entries must have >=2 lines, one debit, one credit, sum zero: %r" % [tuple(x) for x in bad[:3]])
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_line WHERE typeof(amount_minor) != 'integer'") == 0,
       "amount_minor integer")
    orphans = scalar(con,
        "SELECT COUNT(*) FROM ledger_line l LEFT JOIN ledger_account a ON a.account=l.account"
        " WHERE a.account IS NULL")
    ok(orphans == 0, "all line accounts exist")
    kinds = {r[0] for r in con.execute("SELECT DISTINCT kind FROM ledger_entry")}
    ok(kinds <= {"opening","payment","refund","chargeback","settlement","fx_revaluation"},
       "entry kinds allowed: %r" % kinds)
    trigs = con.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall()
    ok(len(trigs) == 4, "exactly four append-only triggers: %d" % len(trigs))
    for name, sql in trigs:
        ok("append-only" in sql and "RAISE(ABORT" in sql, "trigger text %s" % name)
    # Exercise the triggers: each must abort.
    for stmt in [
        "UPDATE ledger_entry SET kind=kind WHERE rowid=(SELECT MIN(rowid) FROM ledger_entry)",
        "DELETE FROM ledger_entry WHERE rowid=(SELECT MIN(rowid) FROM ledger_entry)",
        "UPDATE ledger_line SET amount_minor=amount_minor WHERE line_id=(SELECT MIN(line_id) FROM ledger_line)",
        "DELETE FROM ledger_line WHERE line_id=(SELECT MIN(line_id) FROM ledger_line)",
    ]:
        try:
            con.execute(stmt)
            con.commit()
            raise AssertionError("[%s] trigger did not abort: %s" % (section, stmt))
        except sqlite3.IntegrityError as exc:
            ok("append-only" in str(exc).lower(), "trigger message: %s" % exc)
            con.rollback()
    idx = scalar(con,
        "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name LIKE 'idx\\_%' ESCAPE '\\'")
    ok(idx >= 4, "at least four idx_ indexes")
    entry_count = scalar(con, "SELECT COUNT(*) FROM ledger_entry")
    line_count = scalar(con, "SELECT COUNT(*) FROM ledger_line")
    con.close()
    return entry_count, line_count


def trial_balance_check(db_path):
    tb = cli("report", "trial-balance", "--db", db_path)
    ok(tb["balanced"] is True, "trial balance balanced")
    for ccy, total in tb["currency_totals"].items():
        ok(total == 0, "currency total zero for %s: %s" % (ccy, total))
    ok(sum(tb["currency_totals"].values()) == 0, "all currency totals sum to zero")
    ok(sum(a["debit_minor"] for a in tb["accounts"]) ==
       sum(a["credit_minor"] for a in tb["accounts"]), "total debits == total credits")
    for a in tb["accounts"]:
        ok(a["balance_minor"] == a["debit_minor"] - a["credit_minor"], "balance = debit - credit")
    return tb


# --------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------

def test_migration(base, work):
    global section
    section = "migration"
    print("[migration] start")
    copy_db(base, work)

    before_txn_rows = [tuple(r) for r in connect(base).execute(
        "SELECT txn_id, merchant_id, acquirer_id, currency, type, amount, fee, status,"
        " original_txn_id, created_at, business_date FROM txn ORDER BY txn_id").fetchall()]
    con = connect(base)
    n_txn = scalar(con, "SELECT COUNT(*) FROM txn")
    n_pay = scalar(con, "SELECT COUNT(*) FROM txn WHERE type='payment'")
    n_refund = scalar(con, "SELECT COUNT(*) FROM txn WHERE type='refund'")
    n_chg = scalar(con, "SELECT COUNT(*) FROM txn WHERE type='chargeback'")
    exps = {r[0]: int(r[1]) for r in con.execute("SELECT code, exponent FROM currency")}
    nonzero_open = 0
    for r in con.execute("SELECT merchant_id, currency, amount FROM legacy_opening"):
        if to_minor(r[2], exps[r[1]]) != 0:
            nonzero_open += 1
    latest = scalar(con, "SELECT MAX(created_at) FROM txn")
    expected_md = (date.fromisoformat(latest[:10]) + timedelta(days=1)).isoformat()
    con.close()
    before_daily = raw("report", "daily", "--db", base, "--date", "2025-10-05").stdout

    m = cli("migrate", "--db", work)
    ok(m["ok"] is True and m["already_migrated"] is False, "fresh migrate flags")
    ok(m["entries"] == n_txn + nonzero_open, "entries = txns + nonzero openings: %r" % m)
    ok(m["migrated_transactions"] == n_txn, "migrated_transactions")
    ok(m["adjustment_transactions"] == n_refund + n_chg, "adjustment_transactions")
    ok(m["opening_entries"] == nonzero_open, "opening_entries")
    ok(m["lines"] == 3 * n_pay + 2 * (n_refund + n_chg) + 2 * nonzero_open, "line count")
    ok(m["migration_date"] == expected_md, "default migration_date %s vs %s" % (m["migration_date"], expected_md))

    ec, lc = ledger_invariants(work)
    ok(ec == m["entries"] and lc == m["lines"], "db counts equal migrate result")
    con = connect(work)
    ok(scalar(con, "SELECT value FROM schema_meta WHERE key='schema_version'") == "4", "schema_version 4")
    ok(scalar(con, "SELECT value FROM schema_meta WHERE key='migration_date'") == expected_md, "migration_date stored")
    stats = {r[0]: int(r[1]) for r in con.execute("SELECT key,value FROM migration_stats")}
    ok(stats.get("entries") == m["entries"] and stats.get("lines") == m["lines"], "migration_stats counts")
    kinds = {r[0]: r[1] for r in con.execute("SELECT kind, COUNT(*) FROM ledger_entry GROUP BY kind")}
    ok(kinds.get("opening", 0) == nonzero_open, "opening kind count")
    ok(kinds.get("payment") == n_pay, "payment kind count")
    ok(kinds.get("refund") == n_refund, "refund kind count")
    ok(kinds.get("chargeback") == n_chg, "chargeback kind count")
    ok(set(kinds) == {"opening", "payment", "refund", "chargeback"}, "no other kinds after migration")
    # line-account shape per kind
    shapes = {}
    for r in con.execute(
            "SELECT e.kind, COUNT(*), GROUP_CONCAT(l.account) FROM ledger_entry e"
            " JOIN ledger_line l ON l.entry_id=e.entry_id GROUP BY e.entry_id"):
        pass
    bad_shapes = con.execute(
        "SELECT e.kind, COUNT(*), GROUP_CONCAT(l.account) FROM ledger_entry e"
        " JOIN ledger_line l ON l.entry_id=e.entry_id GROUP BY e.entry_id"
        " HAVING (e.kind='payment' AND (COUNT(*) != 3 OR GROUP_CONCAT(l.account) NOT LIKE '%fee_revenue%'))"
        " OR (e.kind IN ('refund','chargeback') AND (COUNT(*) != 2 OR GROUP_CONCAT(l.account) NOT LIKE '%merchant_payable%'))"
        " OR (e.kind='opening' AND COUNT(*) != 2)"
    ).fetchall()
    ok(not bad_shapes, "expected line shape by kind: %r" % [tuple(x) for x in bad_shapes[:3]])
    # v2 data untouched
    after_txn_rows = [tuple(r) for r in con.execute(
        "SELECT txn_id, merchant_id, acquirer_id, currency, type, amount, fee, status,"
        " original_txn_id, created_at, business_date FROM txn ORDER BY txn_id").fetchall()]
    ok(before_txn_rows == after_txn_rows, "txn table unchanged by migration")
    con.close()
    after_daily = raw("report", "daily", "--db", work, "--date", "2025-10-05").stdout
    ok(before_daily == after_daily, "legacy daily report byte-for-byte identical before/after migration")

    # migration replay semantics on a sample opening and txn
    con = connect(work)
    sample_open = con.execute(
        "SELECT * FROM ledger_entry WHERE kind='opening' ORDER BY entry_id LIMIT 1").fetchone()
    ok(sample_open is not None, "at least one opening entry")
    ok(sample_open["entry_date"] == "2025-09-30" and sample_open["business_date"] == "2025-09-30",
       "opening dates")
    ok(sample_open["entry_id"] == "v2:opening:%d:%s" % (sample_open["merchant_id"], sample_open["currency"]),
       "opening id format")
    open_lines = con.execute("SELECT account, amount_minor FROM ledger_line WHERE entry_id=? ORDER BY account",
                             (sample_open["entry_id"],)).fetchall()
    ok([tuple(x) for x in open_lines] == [("cash_in_transit", -sum(x[1] for x in open_lines if x[0] == "merchant_payable")),
                                          ("merchant_payable", sum(x[1] for x in open_lines if x[0] == "merchant_payable"))],
       "opening lines")
    sample = con.execute("SELECT * FROM ledger_entry WHERE kind='payment' ORDER BY entry_id LIMIT 1").fetchone()
    ok(sample["entry_id"] == "v2:txn:" + scalar(con, "SELECT txn_id FROM txn WHERE txn_id=?", (sample["entry_id"][7:],)),
       "txn entry id format")
    ok(sample["original_txn_id"] is None, "payment original_txn_id NULL")
    # every payment entry's merchant line equals -(amount-fee_v4) and fee line = -fee_v4
    mismatch = con.execute(
        "SELECT COUNT(*) FROM ledger_entry e"
        " JOIN ledger_line fee ON fee.entry_id=e.entry_id AND fee.account='fee_revenue'"
        " JOIN ledger_line mp ON mp.entry_id=e.entry_id AND mp.account='merchant_payable'"
        " JOIN ledger_line cash ON cash.entry_id=e.entry_id AND cash.account='cash_in_transit'"
        " WHERE e.kind='payment' AND (mp.amount_minor != -(cash.amount_minor + fee.amount_minor))"
    ).fetchone()[0]
    ok(mismatch == 0, "payment line arithmetic")
    con.close()

    # independent fee / bridge recomputation
    ref = reference_fees(work)
    con = connect(work)
    fee_revenue_total = -scalar(con, "SELECT COALESCE(SUM(amount_minor),0) FROM ledger_line WHERE account='fee_revenue'")
    ok(fee_revenue_total == ref["fee_v4_total"], "fee_revenue equals sum of effective-plan v4 fees: %s vs %s"
       % (fee_revenue_total, ref["fee_v4_total"]))
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_line WHERE account='fee_revenue'") >= n_pay, "fee lines")
    bridge = con.execute("SELECT * FROM conversion_diff ORDER BY merchant_id, currency").fetchall()
    keys = set(ref["legacy"]) | set(ref["adjust"])
    ok(len(bridge) == len(keys), "bridge row count = keys in txns/openings")
    for r in bridge:
        key = (r["merchant_id"], r["currency"])
        ok(r["legacy_balance_minor"] == ref["legacy"].get(key, 0), "legacy bridge %r" % (key,))
        ok(r["adjustment_minor"] == ref["adjust"].get(key, 0), "adjustment bridge %r" % (key,))
        ok(r["ledger_balance_minor"] == r["legacy_balance_minor"] + r["adjustment_minor"],
           "ledger = legacy + adjustment")
        actual = -scalar(con, "SELECT COALESCE(SUM(l.amount_minor),0) FROM ledger_line l"
                               " JOIN ledger_entry e ON e.entry_id=l.entry_id"
                               " WHERE l.account='merchant_payable' AND e.merchant_id=? AND e.currency=?",
                         (r["merchant_id"], r["currency"]))
        ok(actual == r["ledger_balance_minor"], "bridge equals actual merchant_payable credit balance")
        ok(r["diff_minor"] == 0, "diff zero")
    con.close()
    cd = cli("report", "conversion-diff", "--db", work)
    ok(cd["all_zero"] is True and cd["total_abs_diff_minor"] == 0 and cd["row_count"] == len(keys),
       "conversion-diff report")
    ok([ (r["merchant_id"], r["currency"]) for r in cd["rows"] ] == sorted(keys), "conversion rows sorted")

    tb = trial_balance_check(work)
    ok(tb["entry_count"] == m["entries"] and tb["line_count"] == m["lines"], "trial balance counts")
    ok(len(tb["accounts"]) >= 3, "trial balance has account rows")

    # idempotent rerun changes nothing
    con = connect(work)
    snap = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"),
            scalar(con, "SELECT value FROM schema_meta WHERE key='migration_date'"))
    con.close()
    m2 = cli("migrate", "--db", work)
    ok(m2["already_migrated"] is True, "rerun already_migrated")
    ok(m2["entries"] == m["entries"] and m2["lines"] == m["lines"], "stored counts returned")
    m3 = cli("migrate", "--db", work, "--migration-date", "2030-01-01")
    ok(m3["already_migrated"] is True and m3["migration_date"] == expected_md, "rerun ignores new date")
    con = connect(work)
    snap2 = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"),
             scalar(con, "SELECT value FROM schema_meta WHERE key='migration_date'"))
    con.close()
    ok(snap == snap2, "rerun did not change counts/date")

    # explicit migration date on another copy
    copy_db(base, work.parent / "explicit.db")
    mm = cli("migrate", "--db", work.parent / "explicit.db", "--migration-date", "2026-02-02")
    ok(mm["migration_date"] == "2026-02-02", "explicit migration_date returned")
    con = connect(work.parent / "explicit.db")
    ok(scalar(con, "SELECT value FROM schema_meta WHERE key='migration_date'") == "2026-02-02", "explicit date stored")
    con.close()

    # zero opening rows are skipped and not counted
    copy_db(base, work.parent / "zero_open.db")
    con = connect(work.parent / "zero_open.db")
    row = con.execute("SELECT merchant_id, currency, amount FROM legacy_opening LIMIT 1").fetchone()
    con.execute("UPDATE legacy_opening SET amount=0 WHERE merchant_id=? AND currency=?",
                (row["merchant_id"], row["currency"]))
    con.commit()
    con.close()
    mz = cli("migrate", "--db", work.parent / "zero_open.db")
    ok(mz["opening_entries"] == nonzero_open - 1, "zero opening skipped")
    con = connect(work.parent / "zero_open.db")
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_entry WHERE kind='opening'") == nonzero_open - 1, "zero opening no entry")
    ok(scalar(con, "SELECT COUNT(*) FROM conversion_diff WHERE merchant_id=? AND currency=?",
              (row["merchant_id"], row["currency"])) == 1, "zero opening key still in bridge")
    con.close()

    print("[migration] PASS (%d checks)" % CHECKS)


def test_migration_errors(base):
    global section
    section = "migration-errors"
    print("[migration-errors] start")
    tmp = base.parent
    # empty v2 database
    empty = tmp / "empty.db"
    r = cli("init", "--db", empty)
    ok(r["schema_version"] == "2", "init returns v2")
    err = cli("migrate", "--db", empty, expect=2)
    ok(err["ok"] is False and err["error"], "empty migration error")
    con = connect(empty)
    ok(scalar(con, "SELECT value FROM schema_meta WHERE key='schema_version'") == "2", "empty db unchanged version")
    ok(scalar(con, "SELECT COUNT(*) FROM sqlite_master WHERE name='ledger_entry'") == 0, "empty db no v4 table")
    con.close()

    # invalid schema version
    bad = copy_db(base, tmp / "badver.db")
    con = connect(bad)
    con.execute("UPDATE schema_meta SET value='9' WHERE key='schema_version'")
    con.commit()
    con.close()
    cli("migrate", "--db", bad, expect=2)
    con = connect(bad)
    ok(scalar(con, "SELECT value FROM schema_meta WHERE key='schema_version'") == "9", "bad version unchanged")
    ok(scalar(con, "SELECT COUNT(*) FROM sqlite_master WHERE name='ledger_entry'") == 0, "bad version no v4 table")
    con.close()

    # nonexistent database
    missing = tmp / "does-not-exist.db"
    cli("migrate", "--db", missing, expect=2)
    ok(not missing.exists(), "migrate does not create a missing database")

    # invalid migration date leaves v2 untouched
    bad2 = copy_db(base, tmp / "baddate.db")
    cli("migrate", "--db", bad2, "--migration-date", "2025/01/01", expect=2)
    con = connect(bad2)
    ok(scalar(con, "SELECT value FROM schema_meta WHERE key='schema_version'") == "2", "bad date left v2")
    ok(scalar(con, "SELECT COUNT(*) FROM sqlite_master WHERE name='ledger_entry'") == 0, "bad date no v4 table")
    con.close()

    # a failure halfway through migration must roll back the DDL and rows
    fail = copy_db(base, tmp / "failmig.db")
    con = connect(fail)
    con.execute("DELETE FROM fee_plan WHERE acquirer_id=1")
    con.commit()
    con.close()
    err = cli("migrate", "--db", fail, expect=2)
    ok("fee plan" in err["error"], "mid-migration failure message: %s" % err["error"])
    con = connect(fail)
    ok(scalar(con, "SELECT value FROM schema_meta WHERE key='schema_version'") == "2", "failed migrate rolled back version")
    ok(scalar(con, "SELECT COUNT(*) FROM sqlite_master WHERE name IN ('ledger_entry','ledger_account','ledger_line','migration_stats')") == 0,
       "failed migrate rolled back DDL")
    ok(scalar(con, "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'") == 0, "failed migrate rolled back triggers")
    con.close()

    # new commands on a v2 db should fail as JSON validation errors
    cli("report", "trial-balance", "--db", base, expect=2)
    cli("settle", "--db", base, "--acquirer", 1, "--business-date", "2025-10-05", "--cycle", "daily", expect=2)
    cli("report", "reconciliation", "--db", base, "--acquirer", 1, "--business-date", "2025-10-05", expect=2)
    print("[migration-errors] PASS (%d checks)" % CHECKS)


def test_settle(mig, tmp):
    global section
    section = "settle"
    print("[settle] start")
    work = copy_db(mig, tmp / "settle.db")
    con = connect(work)
    pick = con.execute(
        "SELECT acquirer_id, business_date, COUNT(*) n FROM ledger_entry"
        " WHERE kind IN ('payment','refund','chargeback') AND merchant_id IS NOT NULL"
        " AND acquirer_id IS NOT NULL"
        " GROUP BY acquirer_id, business_date ORDER BY n DESC LIMIT 1").fetchone()
    acq = int(pick["acquirer_id"])
    day = pick["business_date"]
    # independent ledger aggregation from SQL
    exp_groups = {}
    for r in con.execute(
            "SELECT e.merchant_id m, e.currency c,"
            " SUM(CASE WHEN l.account='cash_in_transit' THEN l.amount_minor ELSE 0 END) gross,"
            " -SUM(CASE WHEN l.account='fee_revenue' THEN l.amount_minor ELSE 0 END) fee"
            " FROM ledger_entry e JOIN ledger_line l ON l.entry_id=e.entry_id"
            " WHERE e.acquirer_id=? AND e.business_date=? AND e.merchant_id IS NOT NULL"
            " AND e.kind IN ('payment','refund','chargeback')"
            " GROUP BY e.merchant_id, e.currency ORDER BY e.merchant_id, e.currency", (acq, day)):
        exp_groups[(r["m"], r["c"])] = (r["gross"], r["fee"], r["gross"] - r["fee"])
    ok(len(exp_groups) > 0, "picked a day with ledger groups")
    count_before = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"))
    con.close()

    # reconciliation before any settlement: all ledger rows ledger-only, not matched
    rec0 = cli("report", "reconciliation", "--db", work, "--acquirer", acq, "--business-date", day)
    ok(rec0["matched"] is False and rec0["row_count"] == len(exp_groups), "pre-settle recon unmatched")
    for row in rec0["rows"]:
        ok(row["matched"] is False, "pre-settle row false")
        ok(row["settled_gross_minor"] is None and row["settled_fee_minor"] is None
           and row["settled_net_minor"] is None, "ledger-only null settled_*")
        key = (row["merchant_id"], row["currency"])
        ok((row["ledger_gross_minor"], row["ledger_fee_minor"], row["ledger_net_minor"]) == exp_groups[key],
           "ledger fields match expected")

    s = cli("settle", "--db", work, "--acquirer", acq, "--business-date", day, "--cycle", "daily")
    ok(s["created"] is True, "first settle created")
    ok(s["batch_id"] == "B-%d-%s-daily" % (acq, day), "batch id format: %s" % s["batch_id"])
    ok(s["acquirer_id"] == acq and s["business_date"] == day and s["cycle"] == "daily", "settle echo")
    ok(s["payout_date"] == ref_next_business_day(work, acq, day), "payout date next business day")
    exp_lines = [{"merchant_id": k[0], "currency": k[1], "gross_minor": v[0], "fee_minor": v[1],
                  "net_minor": v[2]} for k, v in sorted(exp_groups.items())]
    ok(s["lines"] == exp_lines, "settle lines equal ledger aggregation")
    con = connect(work)
    ok(scalar(con, "SELECT COUNT(*) FROM settlement_batch") == 1, "one settlement_batch row")
    ok(scalar(con, "SELECT COUNT(*) FROM settlement_batch WHERE payout_date=? AND cycle='daily'",
              (s["payout_date"],)) == 1, "batch row stored")
    ok(scalar(con, "SELECT COUNT(*) FROM settlement_line WHERE batch_id=?", (s["batch_id"],)) == len(exp_lines),
       "settlement_line rows stored")
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_entry WHERE entry_id LIKE ?", ("settlement:" + s["batch_id"] + ":%",))
       == sum(1 for v in exp_groups.values() if v[2] != 0), "one settlement entry per nonzero net")
    # check each settlement entry's lines
    se = con.execute(
        "SELECT e.entry_id, e.merchant_id, e.currency, e.acquirer_id, e.entry_date, e.business_date"
        " FROM ledger_entry e WHERE e.kind='settlement' AND e.business_date=? ORDER BY e.entry_id", (day,)).fetchall()
    ok(len(se) == sum(1 for v in exp_groups.values() if v[2] != 0), "settlement entry count")
    for r in se:
        key = (r["merchant_id"], r["currency"])
        net = exp_groups[key][2]
        ok(r["entry_id"] == "settlement:%s:%d:%s" % (s["batch_id"], key[0], key[1]), "settlement entry id")
        ok(r["acquirer_id"] == acq and r["entry_date"] == day and r["business_date"] == day, "settlement entry fields")
        lines = con.execute("SELECT account, amount_minor FROM ledger_line WHERE entry_id=? ORDER BY account", (r["entry_id"],)).fetchall()
        ok({x[0]: x[1] for x in lines} == {"merchant_payable": net, "settlement_payable": -net}, "settlement lines")
    con.close()
    tb = trial_balance_check(work)
    ok(tb["entry_count"] == count_before[0] + sum(1 for v in exp_groups.values() if v[2] != 0), "entry count after settle")

    # rerun identical
    entry_after = tb["entry_count"]; line_after = tb["line_count"]
    s2 = cli("settle", "--db", work, "--acquirer", acq, "--business-date", day, "--cycle", "daily")
    ok(s2["created"] is False, "settle rerun created false")
    ok(s2["lines"] == s["lines"] and s2["payout_date"] == s["payout_date"] and s2["batch_id"] == s["batch_id"],
       "settle rerun returns stored batch")
    tb2 = trial_balance_check(work)
    ok((tb2["entry_count"], tb2["line_count"]) == (entry_after, line_after), "settle rerun posts nothing")
    con = connect(work)
    ok(scalar(con, "SELECT COUNT(*) FROM settlement_batch") == 1, "still one batch after rerun")
    con.close()

    rec = cli("report", "reconciliation", "--db", work, "--acquirer", acq, "--business-date", day)
    ok(rec["matched"] is True, "reconciliation matched after settle")
    ok(rec["row_count"] == len(exp_groups), "reconciliation row count")
    for row in rec["rows"]:
        key = (row["merchant_id"], row["currency"])
        ok(row["matched"] is True, "row matched")
        ok((row["ledger_gross_minor"], row["ledger_fee_minor"], row["ledger_net_minor"]) == exp_groups[key], "ledger row values")
        ok((row["settled_gross_minor"], row["settled_fee_minor"], row["settled_net_minor"]) == exp_groups[key], "settled row values")

    # one minor unit tamper is detected (tamper the stored settlement line, since ledger triggers block edits)
    tamper = copy_db(work, tmp / "tamper.db")
    con = connect(tamper)
    victim = con.execute("SELECT batch_id, merchant_id, currency, gross_minor, fee_minor, net_minor"
                         " FROM settlement_line WHERE batch_id=? ORDER BY merchant_id, currency LIMIT 1",
                         (s["batch_id"],)).fetchone()
    con.execute("UPDATE settlement_line SET net_minor = net_minor + 1 WHERE batch_id=? AND merchant_id=? AND currency=?",
                (victim["batch_id"], victim["merchant_id"], victim["currency"]))
    con.commit()
    con.close()
    recc = cli("report", "reconciliation", "--db", tamper, "--acquirer", acq, "--business-date", day)
    ok(recc["matched"] is False, "one minor unit difference unmatched")
    vr = [r for r in recc["rows"] if r["merchant_id"] == victim["merchant_id"] and r["currency"] == victim["currency"]]
    ok(len(vr) == 1 and vr[0]["matched"] is False, "tampered row false")
    ok(vr[0]["settled_net_minor"] == victim["net_minor"] + 1, "tampered settled net visible")
    ok(recc["row_count"] == len(exp_groups), "tamper does not change row count")

    # settlement-only key shows up in the union with null ledger fields
    tamper2 = copy_db(work, tmp / "tamper_union.db")
    con = connect(tamper2)
    con.execute("INSERT INTO settlement_line(batch_id, merchant_id, currency, gross_minor, fee_minor, net_minor)"
                " VALUES(?,?,?,?,?,?)", (s["batch_id"], 999999, "USD", 1, 0, 1))
    con.commit()
    con.close()
    recu = cli("report", "reconciliation", "--db", tamper2, "--acquirer", acq, "--business-date", day)
    ok(recu["matched"] is False and recu["row_count"] == len(exp_groups) + 1, "settlement-only union row")
    ur = [r for r in recu["rows"] if r["merchant_id"] == 999999]
    ok(len(ur) == 1 and ur[0]["ledger_gross_minor"] is None and ur[0]["ledger_net_minor"] is None
       and ur[0]["matched"] is False and ur[0]["settled_net_minor"] == 1, "settlement-only null ledger fields")

    # errors leave the database unchanged
    con = connect(work)
    snap = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"),
            scalar(con, "SELECT COUNT(*) FROM settlement_batch"))
    con.close()
    cli("settle", "--db", work, "--acquirer", 999999, "--business-date", day, "--cycle", "daily", expect=2)
    cli("settle", "--db", work, "--acquirer", acq, "--business-date", "2025/10/05", "--cycle", "daily", expect=2)
    cli("settle", "--db", work, "--acquirer", acq, "--business-date", day, "--cycle", "   ", expect=2)
    con = connect(work)
    snap2 = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"),
             scalar(con, "SELECT COUNT(*) FROM settlement_batch"))
    con.close()
    ok(snap == snap2, "failed settle left db unchanged")

    # a day without settlement rows (and without activity) is not matched
    rec_empty = cli("report", "reconciliation", "--db", work, "--acquirer", acq, "--business-date", "2020-01-01")
    ok(rec_empty["matched"] is False and rec_empty["row_count"] == 0, "empty reconciliation not matched")
    # holiday payout test: 2025-11-27 (Thanksgiving) for acquirer 1 -> Friday is holiday -> Monday 2025-12-01
    hdays = copy_db(mig, tmp / "holiday.db")
    sh = cli("settle", "--db", hdays, "--acquirer", 1, "--business-date", "2025-11-27", "--cycle", "daily")
    ok(sh["payout_date"] == "2025-12-01", "holiday payout skips Thanksgiving Friday and weekend: %s" % sh["payout_date"])
    ok(sh["lines"] == [], "holiday-only settle has no ledger groups")
    print("[settle] PASS (%d checks)" % CHECKS)


def test_revalue(mig, tmp):
    global section
    section = "revalue"
    print("[revalue] start")
    work = copy_db(mig, tmp / "revalue.db")
    con = connect(work)
    exps = {r[0]: int(r[1]) for r in con.execute("SELECT code, exponent FROM currency")}
    day = "2025-11-30"
    ccy = "EUR"
    exposure = -scalar(con, "SELECT COALESCE(SUM(l.amount_minor),0) FROM ledger_line l"
                              " JOIN ledger_entry e ON e.entry_id=l.entry_id"
                              " WHERE l.account='merchant_payable' AND e.currency=? AND e.entry_date<=?",
                        (ccy, day))
    prev_raw = scalar(con, "SELECT rate_usd FROM fx_rate WHERE currency=? AND rate_date=?", (ccy, day))
    prev = Decimal(str(prev_raw))
    ok(exposure != 0, "EUR exposure nonzero")
    ok(prev > 0, "previous rate exists")
    new = (prev + Decimal("0.012300")).quantize(Decimal("0.000001"))
    new_str = canon(new)
    old_usd = (Decimal(exposure) * (Decimal(10) ** (2 - exps[ccy])) * prev).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    new_usd = (Decimal(exposure) * (Decimal(10) ** (2 - exps[ccy])) * new).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    expected_pnl = int(new_usd - old_usd)
    ok(expected_pnl != 0, "test rate changes pnl")
    counts = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"))
    con.close()

    r = cli("revalue", "--db", work, "--date", day, "--currency", ccy, "--rate", str(new))
    ok(r["created"] is True, "first revalue created an entry")
    ok(r["currency"] == ccy and r["rate_date"] == day, "revalue echo")
    ok(r["prev_rate"] == canon(prev) and r["new_rate"] == new_str, "prev/new canonical rates: %r" % r)
    ok(r["exposure_minor"] == exposure, "exposure matches SQL")
    ok(r["pnl_usd_minor"] == expected_pnl, "pnl matches Decimal ROUND_HALF_UP: %s vs %s" % (r["pnl_usd_minor"], expected_pnl))
    ok(r["entry_id"] == "fxrev:%s:%s:%s" % (ccy, day, new_str), "revaluation entry id")
    con = connect(work)
    e = con.execute("SELECT * FROM ledger_entry WHERE entry_id=?", (r["entry_id"],)).fetchone()
    ok(e is not None, "fx entry exists")
    ok(e["kind"] == "fx_revaluation" and e["entry_date"] == day and e["business_date"] == day
       and e["acquirer_id"] is None and e["merchant_id"] is None and e["currency"] == ccy
       and e["original_txn_id"] is None, "fx entry fields")
    lines = {x[0]: x[1] for x in con.execute("SELECT account, amount_minor FROM ledger_line WHERE entry_id=?", (r["entry_id"],))}
    ok(lines == {"fx_revaluation_reserve": expected_pnl, "fx_revaluation_pnl": -expected_pnl}, "fx entry lines")
    fr = con.execute("SELECT * FROM fx_revaluation WHERE currency=? AND rate_date=?", (ccy, day)).fetchone()
    ok(fr is not None, "fx_revaluation row exists")
    ok(fr["prev_rate"] == canon(prev) and fr["new_rate"] == new_str, "fx_revaluation prev/new stored canonical")
    ok(fr["exposure_minor"] == exposure and fr["pnl_usd_minor"] == expected_pnl and fr["entry_id"] == r["entry_id"],
       "fx_revaluation row values")
    newrate_db = Decimal(str(scalar(con, "SELECT rate_usd FROM fx_rate WHERE currency=? AND rate_date=?", (ccy, day))))
    ok(abs(newrate_db - new) < Decimal("0.0000000001"), "fx_rate upserted to new rate")
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_entry") == counts[0] + 1, "one new entry")
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_line") == counts[1] + 2, "two new lines")
    con.close()
    tb = trial_balance_check(work)
    ok(tb["entry_count"] == counts[0] + 1, "trial balance after fx")

    # same rate again is a no-op
    r2 = cli("revalue", "--db", work, "--date", day, "--currency", ccy, "--rate", new_str)
    ok(r2["created"] is False and r2["pnl_usd_minor"] == 0, "same-rate revalue no-op")
    ok(r2["entry_id"] is None, "no-op has no new entry id")
    ok(r2["prev_rate"] == new_str and r2["new_rate"] == new_str, "same-rate prev/new")
    con = connect(work)
    ok((scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line")) == (counts[0] + 1, counts[1] + 2),
       "same-rate revalue posts nothing")
    fr2 = con.execute("SELECT * FROM fx_revaluation WHERE currency=? AND rate_date=?", (ccy, day)).fetchone()
    ok(fr2["entry_id"] == r["entry_id"] and fr2["pnl_usd_minor"] == expected_pnl, "no-op leaves fx_revaluation untouched")
    con.close()

    # a second different rate on the same date uses the stored same-date rate as prev
    new2 = (new + Decimal("0.005")).quantize(Decimal("0.000001"))
    new2_str = canon(new2)
    old_usd2 = (Decimal(exposure) * (Decimal(10) ** (2 - exps[ccy])) * new).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    new_usd2 = (Decimal(exposure) * (Decimal(10) ** (2 - exps[ccy])) * new2).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    pnl2 = int(new_usd2 - old_usd2)
    r3 = cli("revalue", "--db", work, "--date", day, "--currency", ccy, "--rate", new2_str)
    ok(r3["prev_rate"] == new_str and r3["new_rate"] == new2_str, "same-date second prev rate")
    ok(r3["pnl_usd_minor"] == pnl2, "second same-date pnl")
    ok(r3["created"] == (pnl2 != 0), "created iff pnl nonzero")
    con = connect(work)
    ok(scalar(con, "SELECT COUNT(*) FROM fx_revaluation WHERE currency=? AND rate_date=?", (ccy, day)) == 1,
       "one refreshed fx_revaluation row per currency/date")
    con.close()

    # a lower rate gives negative pnl and still balanced lines
    new3 = (new2 - Decimal("0.050000")).quantize(Decimal("0.000001"))
    r4 = cli("revalue", "--db", work, "--date", day, "--currency", ccy, "--rate", str(new3))
    ok(r4["pnl_usd_minor"] < 0, "lower rate gives negative pnl")
    ok(r4["created"] is True, "negative pnl posts an entry")
    ledger_invariants(work)
    trial_balance_check(work)

    # JPY zero-decimal exponent handling
    ccy2 = "JPY"
    day2 = "2025-11-30"
    con = connect(work)
    exposure2 = -scalar(con, "SELECT COALESCE(SUM(l.amount_minor),0) FROM ledger_line l"
                               " JOIN ledger_entry e ON e.entry_id=l.entry_id"
                               " WHERE l.account='merchant_payable' AND e.currency=? AND e.entry_date<=?",
                         (ccy2, day2))
    prev2 = Decimal(str(scalar(con, "SELECT rate_usd FROM fx_rate WHERE currency=? AND rate_date=?", (ccy2, day2))))
    con.close()
    newj = (prev2 + Decimal("0.000123")).quantize(Decimal("0.0000001"))
    oldj = (Decimal(exposure2) * Decimal(100) * prev2).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    newj_usd = (Decimal(exposure2) * Decimal(100) * newj).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    pnj = int(newj_usd - oldj)
    rj = cli("revalue", "--db", work, "--date", day2, "--currency", ccy2, "--rate", str(newj))
    ok(rj["exposure_minor"] == exposure2 and rj["pnl_usd_minor"] == pnj, "JPY exponent 0 conversion pnl")
    ok(rj["new_rate"] == canon(newj), "JPY rate canonical")

    # validation errors leave the DB unchanged and print JSON exit 2
    con = connect(work)
    snap = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"),
            scalar(con, "SELECT COUNT(*) FROM fx_revaluation"),
            scalar(con, "SELECT rate_usd FROM fx_rate WHERE currency='USD' AND rate_date=?", (day,)))
    con.close()
    bad_calls = [
        ("--date", day, "--currency", "USD", "--rate", "1.0"),
        ("--date", day, "--currency", "CHF", "--rate", "1.0"),
        ("--date", day, "--currency", "EUR", "--rate", "abc"),
        ("--date", day, "--currency", "EUR", "--rate", "0"),
        ("--date", day, "--currency", "EUR", "--rate", "-1.2"),
        ("--date", day, "--currency", "EUR", "--rate", "NaN"),
        ("--date", "2025/11/30", "--currency", "EUR", "--rate", "1.2"),
        ("--date", "2025-09-29", "--currency", "EUR", "--rate", "1.2"),
    ]
    for extra in bad_calls:
        cli("revalue", "--db", work, *extra, expect=2)
    con = connect(work)
    snap2 = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"),
             scalar(con, "SELECT COUNT(*) FROM fx_revaluation"),
             scalar(con, "SELECT rate_usd FROM fx_rate WHERE currency='USD' AND rate_date=?", (day,)))
    con.close()
    ok(snap == snap2, "failed revalue left db unchanged")
    print("[revalue] PASS (%d checks)" % CHECKS)


def test_ingest(mig, tmp):
    global section
    section = "ingest"
    print("[ingest] start")
    work = copy_db(mig, tmp / "ingest.db")
    con = connect(work)
    # choose merchants with known acquirer / currency
    def find_merchant(acq, ccy):
        r = con.execute("SELECT id FROM merchant WHERE acquirer_id=? AND currency=? ORDER BY id LIMIT 1",
                        (acq, ccy)).fetchone()
        return int(r[0])
    m_usd = find_merchant(1, "USD")
    m_jpy = find_merchant(3, "JPY")
    m_eur = find_merchant(2, "EUR")
    pay = con.execute("SELECT txn_id, merchant_id, acquirer_id, currency, amount FROM txn"
                      " WHERE type='payment' AND currency IN ('USD','EUR') ORDER BY txn_id LIMIT 1").fetchone()
    refund_txn = con.execute("SELECT txn_id FROM txn WHERE type='refund' ORDER BY txn_id LIMIT 1").fetchone()[0]
    existing_entries = scalar(con, "SELECT COUNT(*) FROM ledger_entry")
    existing_lines = scalar(con, "SELECT COUNT(*) FROM ledger_line")
    txn_before = [tuple(r) for r in con.execute("SELECT * FROM txn ORDER BY txn_id").fetchall()]
    con.close()

    events = [
        {"event_id": "st-pay-usd", "type": "payment", "merchant_id": m_usd, "amount": "12.34",
         "created_at": "2025-11-28T12:00:00Z", "currency": "USD"},
        {"event_id": "st-pay-jpy", "type": "payment", "merchant_id": m_jpy, "amount": "1000",
         "created_at": "2025-11-04T01:00:00Z"},
        {"event_id": "st-pay-eur", "type": "payment", "merchant_id": m_eur, "amount": "50.00",
         "created_at": "2025-10-04T12:00:00Z"},
        {"event_id": "st-refund", "type": "refund", "original_txn_id": pay["txn_id"],
         "amount": "1.00" if pay["currency"] != "JPY" else "1",
         "created_at": "2025-11-16T23:30:00Z"},
    ]
    events_path = tmp / "events.ndjson"
    events_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    r = cli("ingest", "--db", work, "--events", events_path)
    ok(r["ingested"] == 4 and r["skipped"] == 0, "ingest counts: %r" % r)
    ok(r["entries"] == 4, "entries = created ledger entries")
    ok(r.get("total_entries") == existing_entries + 4, "total_entries")
    con = connect(work)
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_entry") == existing_entries + 4, "4 new entries")
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_line") == existing_lines + 3 + 3 + 3 + 2, "line counts after ingest")
    ok([tuple(x) for x in con.execute("SELECT * FROM txn ORDER BY txn_id").fetchall()] == txn_before,
       "ingest does not modify v2 txn table")

    def check_payment(eid, mid, acq, ccy, exp, amount_minor, fee, entry_date, bdate):
        e = con.execute("SELECT * FROM ledger_entry WHERE entry_id=?", ("evt:" + eid,)).fetchone()
        ok(e is not None, "entry for " + eid)
        ok(e["kind"] == "payment" and e["entry_date"] == entry_date and e["business_date"] == bdate
           and e["acquirer_id"] == acq and e["merchant_id"] == mid and e["currency"] == ccy
           and e["original_txn_id"] is None, "entry fields %s: %r" % (eid, dict(e)))
        lines = {x[0]: x[1] for x in con.execute("SELECT account, amount_minor FROM ledger_line WHERE entry_id=?", (e["entry_id"],))}
        ok(lines == {"cash_in_transit": amount_minor,
                     "merchant_payable": -(amount_minor - fee),
                     "fee_revenue": -fee}, "payment lines %s: %r" % (eid, lines))
        ok(scalar(con, "SELECT COUNT(*) FROM ledger_line WHERE entry_id=?", (e["entry_id"],)) == 3,
           "three lines for " + eid)

    # USD event: 2025-11-28 is a holiday, and 2025-11-27 is too -> 2025-11-26
    # acq1 plan from 2025-11-15: bps=235, fixed=26; (1234*235+5000)//10000+26 = 55
    check_payment("st-pay-usd", m_usd, 1, "USD", 2, 1234, 55, "2025-11-28", "2025-11-26")
    # JPY event: local date is 2025-11-04 (Tue); acq3 plan 105: 300 bps, fixed 30 -> 60
    check_payment("st-pay-jpy", m_jpy, 3, "JPY", 0, 1000, 60, "2025-11-04", "2025-11-04")
    # EUR event: 2025-10-04 is Saturday -> 2025-10-03 is Unity Day -> 2025-10-02 (Thu)
    # acq2 plan 103: 180 bps, fixed 25 -> (5000*180+5000)//10000 + 25 = 115
    check_payment("st-pay-eur", m_eur, 2, "EUR", 2, 5000, 115, "2025-10-04", "2025-10-02")

    rf = con.execute("SELECT * FROM ledger_entry WHERE entry_id='evt:st-refund'").fetchone()
    ok(rf is not None, "refund entry exists")
    amt_minor = 100 if pay["currency"] != "JPY" else 1
    ok(rf["kind"] == "refund" and rf["merchant_id"] == pay["merchant_id"] and rf["acquirer_id"] == pay["acquirer_id"]
       and rf["currency"] == pay["currency"] and rf["original_txn_id"] == pay["txn_id"], "refund entry fields")
    ok(rf["entry_date"] == "2025-11-16" and rf["business_date"] == "2025-11-14",
       "refund entry/business date: %r %r" % (rf["entry_date"], rf["business_date"]))
    rfl = {x[0]: x[1] for x in con.execute("SELECT account, amount_minor FROM ledger_line WHERE entry_id='evt:st-refund'")}
    ok(rfl == {"merchant_payable": amt_minor, "cash_in_transit": -amt_minor}, "refund lines")
    con.close()
    ledger_invariants(work)
    trial_balance_check(work)
    # conversion-diff table is not modified by ingest
    cd = cli("report", "conversion-diff", "--db", work)
    ok(cd["all_zero"] is True, "conversion diff still zero after ingest")

    # rerun same file: everything skipped, nothing posted
    con = connect(work)
    snap = (scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line"))
    con.close()
    r2 = cli("ingest", "--db", work, "--events", events_path)
    ok(r2["ingested"] == 0 and r2["skipped"] == 4 and r2["entries"] == 0, "idempotent ingest rerun")
    con = connect(work)
    ok((scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line")) == snap,
       "rerun posts nothing")
    con.close()

    # duplicate inside one file
    dupfile = tmp / "dups.ndjson"
    ev = {"event_id": "st-dup", "type": "payment", "merchant_id": m_usd, "amount": "1.00",
          "created_at": "2025-11-18T12:00:00Z"}
    dupfile.write_text(json.dumps(ev) + "\n" + json.dumps(ev) + "\n", encoding="utf-8")
    rd = cli("ingest", "--db", work, "--events", dupfile)
    ok(rd["ingested"] == 1 and rd["skipped"] == 1, "duplicate within batch skipped")
    con = connect(work)
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_entry WHERE entry_id='evt:st-dup'") == 1, "one entry for duplicate event")
    con.close()
    ledger_invariants(work)

    # atomic failure: one valid new event followed by an out-of-range refund
    before = connect(work)
    snap = (scalar(before, "SELECT COUNT(*) FROM ledger_entry"), scalar(before, "SELECT COUNT(*) FROM ledger_line"))
    before.close()
    badfile = tmp / "bad_atomic.ndjson"
    good_new = {"event_id": "st-atomic-good", "type": "payment", "merchant_id": m_usd, "amount": "1.00",
                "created_at": "2025-11-18T12:00:00Z"}
    bad = {"event_id": "st-atomic-bad", "type": "refund", "original_txn_id": pay["txn_id"],
           "amount": "999999999.99", "created_at": "2025-11-18T12:00:00Z"}
    badfile.write_text(json.dumps(good_new) + "\n" + json.dumps(bad) + "\n", encoding="utf-8")
    err = cli("ingest", "--db", work, "--events", badfile, expect=2)
    ok("out of range" in err["error"] or "refund" in err["error"], "refund range error message")
    con = connect(work)
    ok((scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line")) == snap,
       "atomic failure rolled back the good event too")
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_entry WHERE entry_id='evt:st-atomic-good'") == 0,
       "first event of failed batch absent")
    con.close()

    # invalid JSON line is atomic too
    badjson = tmp / "badjson.ndjson"
    badjson.write_text(json.dumps(good_new) + "\n{not json}\n", encoding="utf-8")
    cli("ingest", "--db", work, "--events", badjson, expect=2)
    con = connect(work)
    ok(scalar(con, "SELECT COUNT(*) FROM ledger_entry WHERE entry_id='evt:st-atomic-good'") == 0, "bad JSON rolled back")
    con.close()

    # validation errors: each single-event file must exit 2 and change nothing
    base_event = {"event_id": "st-bad", "type": "payment", "merchant_id": m_usd,
                  "amount": "1.00", "created_at": "2025-11-18T12:00:00Z"}
    bad_events = []

    def variant(**kw):
        e = dict(base_event)
        e.update(kw)
        bad_events.append(e)

    e2 = dict(base_event); del e2["event_id"]; bad_events.append(e2)
    variant(type="chargeback")
    variant(type="bogus")
    variant(merchant_id=999999)
    variant(currency="EUR")
    variant(amount="0")
    variant(amount="-5.00")
    variant(amount="abc")
    variant(amount="0.0001")  # rounds to zero minor units
    variant(amount=None)
    e3 = dict(base_event); del e3["created_at"]; bad_events.append(e3)
    variant(created_at="not-a-time")
    variant(created_at="2025-11-18")
    variant(event_id="")
    e4 = dict(base_event); e4["type"] = "refund"; e4["original_txn_id"] = "NO-SUCH-TXN"; e4["amount"] = "1.00"; bad_events.append(e4)
    e5 = dict(base_event); e5["type"] = "refund"; e5["original_txn_id"] = refund_txn; e5["amount"] = "1.00"; bad_events.append(e5)
    e6 = dict(base_event); e6["type"] = "refund"; e6["original_txn_id"] = pay["txn_id"]; e6["amount"] = str(Decimal(str(pay["amount"])) + Decimal("1000.00")); bad_events.append(e6)

    for i, be in enumerate(bad_events):
        f = tmp / ("bad_event_%d.ndjson" % i)
        f.write_text(json.dumps(be) + "\n", encoding="utf-8")
        cli("ingest", "--db", work, "--events", f, expect=2)
    con = connect(work)
    ok((scalar(con, "SELECT COUNT(*) FROM ledger_entry"), scalar(con, "SELECT COUNT(*) FROM ledger_line")) == snap,
       "all invalid ingest calls left db unchanged")
    con.close()
    ledger_invariants(work)

    # --help still lists all v2 and v4 commands
    top = raw("--help").stdout
    for name in ("init", "report", "refund", "import-settlement", "reconcile",
                 "migrate", "settle", "revalue", "ingest"):
        ok(name in top, "top help mentions " + name)
    rep = raw("report", "--help").stdout
    for name in ("daily", "trial-balance", "conversion-diff", "reconciliation"):
        ok(name in rep, "report help mentions " + name)
    # argparse errors are JSON / exit 2 through the custom parser
    proc = raw("settle", "--db", work, expect=2)
    obj = json.loads(proc.stdout.strip())
    ok(obj["ok"] is False and obj["error"], "argparse error is JSON")
    print("[ingest] PASS (%d checks)" % CHECKS)


def test_legacy(base, tmp):
    global section
    section = "legacy"
    print("[legacy] start")
    work = copy_db(base, tmp / "legacy.db")
    # reconcile (count only) works on v2
    r = cli("reconcile", "--db", work, "--acquirer", 1, "--date", "2025-10-05")
    ok(r["ok"] is True and "ledger_rows" in r, "legacy reconcile")
    con = connect(work)
    pay = con.execute("SELECT txn_id FROM txn WHERE type='payment' ORDER BY txn_id LIMIT 1").fetchone()[0]
    con.close()
    rr = cli("refund", "--db", work, "--payment", pay, "--refund-id", "SELFTEST-REFUND", "--amount", "1.0")
    ok(rr["ok"] is True and rr["refund"] == "SELFTEST-REFUND", "legacy refund still works")
    con = connect(work)
    ok(scalar(con, "SELECT status FROM txn WHERE txn_id=?", (pay,)) == "refunded", "legacy refund overwrites status as before")
    ok(scalar(con, "SELECT COUNT(*) FROM txn WHERE txn_id='SELFTEST-REFUND'") == 1, "legacy refund row inserted")
    con.close()
    print("[legacy] PASS (%d checks)" % CHECKS)


def main():
    global section
    started = datetime.utcnow().replace(microsecond=0)
    tmp = Path(tempfile.mkdtemp(prefix="_selftest_v4_", dir=str(REPO)))
    print("selftest tmp:", tmp)
    base = tmp / "base.db"
    section = "seed"
    stats = seedmod.generate(str(base), seed=20251001, days=90, merchants=30,
                             payments=8000, adjustments=500)
    print("[seed]", {k: stats[k] for k in ("days", "merchants", "payments", "adjustments", "refunds", "chargebacks")})
    ok(stats["payments"] == 8000 and stats["adjustments"] == 500, "seed sizes")
    mig = tmp / "migrated.db"
    test_migration(base, mig)
    test_migration_errors(base)
    test_legacy(base, tmp)
    test_settle(mig, tmp)
    test_revalue(mig, tmp)
    test_ingest(mig, tmp)
    print("")
    print("ALL SELFTESTS PASSED: %d checks, %.1fs" % (CHECKS, (datetime.utcnow() - started).total_seconds()))
    print("tmp dir:", tmp)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError:
        print("\nSELFTEST FAILED in section %s" % section)
        raise
