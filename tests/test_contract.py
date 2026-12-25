"""Contract tests: the public v4 CLI, schema, calendar, fees and reports."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from decimal import Decimal

from tests.common import (Oracle, connect, minor, run_cli, seed_db, usd_value)

from tests.common import DAYS

FLOW = ("payment", "refund", "chargeback")


def _rows(conn, sql, params=()):
    return [tuple(r) for r in conn.execute(sql, params).fetchall()]


def _canon(value):
    return format(Decimal(str(value)).normalize(), "f")


class MigratedContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="velapay-contract-")
        cls.v2 = os.path.join(cls.tmp, "v2.db")
        seed_db(cls.v2)
        cls.oracle = Oracle(cls.v2)
        cls.mig = os.path.join(cls.tmp, "migrated.db")
        shutil.copyfile(cls.v2, cls.mig)
        code, out, so, se = run_cli(cls.mig, "migrate")
        assert code == 0 and out and out.get("ok"), (code, so, se)
        cls.mig_result = out

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def fresh(self):
        path = os.path.join(self.tmp, "copy-%s.db" % self._testMethodName)
        shutil.copyfile(self.mig, path)
        return path

    def q(self, path, sql, params=()):
        conn = connect(path)
        try:
            return [tuple(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    # -- migration -------------------------------------------------------
    def test_migrate_counts_match_database(self):
        out = self.mig_result
        n_pay = sum(1 for t in self.oracle.txns if t["type"] == "payment")
        n_adj = sum(1 for t in self.oracle.txns if t["type"] != "payment")
        n_open = sum(1 for o in self.oracle.openings if minor(o["amount"], self.oracle.exp[o["currency"]]) != 0)
        self.assertEqual(out["migrated_transactions"], len(self.oracle.txns))
        self.assertEqual(out["adjustment_transactions"], n_adj)
        self.assertEqual(out["opening_entries"], n_open)
        self.assertEqual(out["migration_date"], self.oracle.migration_date)
        self.assertEqual(out["entries"], self.q(self.mig, "SELECT COUNT(*) FROM ledger_entry")[0][0])
        self.assertEqual(out["lines"], self.q(self.mig, "SELECT COUNT(*) FROM ledger_line")[0][0])
        kinds = dict(self.q(self.mig, "SELECT kind, COUNT(*) FROM ledger_entry GROUP BY kind"))
        self.assertEqual(kinds.get("payment", 0), n_pay)
        self.assertEqual(kinds.get("refund", 0) + kinds.get("chargeback", 0), n_adj)
        self.assertEqual(kinds.get("opening", 0), n_open)

    def test_second_migrate_is_idempotent(self):
        path = self.fresh()
        before = self.q(path, "SELECT COUNT(*) FROM ledger_entry")[0][0]
        code, out, so, se = run_cli(path, "migrate")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["ok"])
        self.assertTrue(out["already_migrated"])
        self.assertEqual(self.q(path, "SELECT COUNT(*) FROM ledger_entry")[0][0], before)

    def test_schema_v4_tables_and_version(self):
        tables = {r[0] for r in self.q(self.mig, "SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ("ledger_entry", "ledger_line", "ledger_account", "settlement_batch", "settlement_line",
                     "conversion_diff", "fx_revaluation"):
            self.assertIn(name, tables)
        self.assertEqual(self.q(self.mig, "SELECT value FROM schema_meta WHERE key='schema_version'")[0][0], "4")
        cols = {r[1] for r in self.q(self.mig, "PRAGMA table_info(ledger_entry)")}
        for c in ("entry_id", "kind", "entry_date", "business_date", "acquirer_id", "merchant_id", "currency",
                  "original_txn_id", "recorded_at"):
            self.assertIn(c, cols)
        lcols = {r[1] for r in self.q(self.mig, "PRAGMA table_info(ledger_line)")}
        self.assertTrue({"line_id", "entry_id", "account", "amount_minor"} <= lcols)
        self.assertEqual(self.q(self.mig, "SELECT COUNT(*) FROM ledger_account")[0][0], 6)
        idx = self.q(self.mig, "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'")[0][0]
        self.assertGreaterEqual(idx, 4)

    def test_every_entry_is_balanced_and_complete(self):
        bad = self.q(self.mig, "SELECT entry_id, SUM(amount_minor) FROM ledger_line GROUP BY entry_id HAVING SUM(amount_minor) <> 0")
        self.assertEqual(bad, [])
        short = self.q(self.mig, "SELECT e.entry_id, COUNT(l.line_id) c FROM ledger_entry e LEFT JOIN ledger_line l ON l.entry_id=e.entry_id GROUP BY e.entry_id HAVING c < 2")
        self.assertEqual(short, [])
        unknown = self.q(self.mig, "SELECT DISTINCT l.account FROM ledger_line l LEFT JOIN ledger_account a ON a.account=l.account WHERE a.account IS NULL")
        self.assertEqual(unknown, [])
        self.assertEqual(self.q(self.mig, "SELECT COUNT(*) FROM ledger_line WHERE typeof(amount_minor) <> 'integer'")[0][0], 0)

    def test_business_dates_follow_acquirer_calendar(self):
        got = {r[0]: r[1] for r in self.q(self.mig, "SELECT entry_id, business_date FROM ledger_entry WHERE kind IN ('payment','refund','chargeback')")}
        mismatches = []
        shifted = 0
        for t in self.oracle.txns:
            expected = self.oracle.business_date(t["acquirer_id"], t["created_at"])
            if got.get("v2:txn:" + t["txn_id"]) != expected:
                mismatches.append((t["txn_id"], got.get("v2:txn:" + t["txn_id"]), expected))
            if expected != t["created_at"][:10]:
                shifted += 1
        self.assertEqual(mismatches[:5], [])
        self.assertEqual(len(got), len(self.oracle.txns))
        self.assertGreater(shifted, 100, "timezone rollover boundary was not exercised")
        bad_days = self.q(
            self.mig,
            "SELECT COUNT(*) FROM ledger_entry e WHERE e.kind IN ('payment','refund','chargeback') AND ("
            "CAST(strftime('%w', e.business_date) AS INTEGER) IN (0,6) OR EXISTS ("
            "SELECT 1 FROM acquirer_holiday h WHERE h.acquirer_id=e.acquirer_id AND h.day=e.business_date))")
        self.assertEqual(bad_days[0][0], 0, "entry landed on a weekend or acquirer holiday")

    def test_fee_revenue_matches_effective_plan(self):
        expected = self.oracle.expected_migrated()["fee_revenue"]
        got = {r[0]: r[1] for r in self.q(
            self.mig, "SELECT e.currency, -SUM(l.amount_minor) FROM ledger_line l JOIN ledger_entry e ON e.entry_id=l.entry_id "
                      "WHERE l.account='fee_revenue' GROUP BY e.currency")}
        self.assertEqual(got, expected)
        changed = None
        for t in self.oracle.txns:
            if t["type"] != "payment":
                continue
            amt = self.oracle.txn_minor(t)
            fee = self.oracle.txn_fee_v4(t)
            fee_v2 = minor(t["fee"], self.oracle.exp[t["currency"]])
            if fee != fee_v2:
                changed = (t, amt, fee)
                break
        self.assertIsNotNone(changed, "no transaction exercises a fee version difference")
        t, amt, fee = changed
        lines = {r[0]: r[1] for r in self.q(self.mig, "SELECT account, amount_minor FROM ledger_line WHERE entry_id=?", ("v2:txn:" + t["txn_id"],))}
        self.assertEqual(lines, {"cash_in_transit": amt, "merchant_payable": -(amt - fee), "fee_revenue": -fee})

    def test_opening_balances_are_migrated(self):
        expected = sum(minor(o["amount"], self.oracle.exp[o["currency"]]) for o in self.oracle.openings)
        rows = self.q(self.mig, "SELECT l.account, SUM(l.amount_minor) FROM ledger_line l JOIN ledger_entry e ON e.entry_id=l.entry_id "
                                "WHERE e.kind='opening' GROUP BY l.account")
        got = dict(rows)
        self.assertEqual(got.get("cash_in_transit"), expected)
        self.assertEqual(got.get("merchant_payable"), -expected)
        dates = self.q(self.mig, "SELECT DISTINCT entry_date FROM ledger_entry WHERE kind='opening'")
        self.assertEqual(dates, [("2025-09-30",)])

    def test_refunds_and_chargebacks_replay_without_rewriting_history(self):
        n_adj = 0
        for t in self.oracle.txns:
            if t["type"] == "payment":
                continue
            n_adj += 1
            amt = self.oracle.txn_minor(t)
            eid = "v2:txn:" + t["txn_id"]
            rows = {r[0]: r[1] for r in self.q(self.mig, "SELECT account, amount_minor FROM ledger_line WHERE entry_id=?", (eid,))}
            self.assertEqual(rows, {"merchant_payable": -amt, "cash_in_transit": amt})
            meta = self.q(self.mig, "SELECT kind, original_txn_id, acquirer_id, merchant_id, currency FROM ledger_entry WHERE entry_id=?", (eid,))[0]
            self.assertEqual(tuple(meta), (t["type"], t["original_txn_id"], t["acquirer_id"], t["merchant_id"], t["currency"]))
        self.assertGreater(n_adj, 0)
        n_pay = self.q(self.mig, "SELECT COUNT(*) FROM ledger_entry WHERE kind='payment'")[0][0]
        self.assertEqual(n_pay, sum(1 for t in self.oracle.txns if t["type"] == "payment"))
        statuses = self.q(self.mig, "SELECT COUNT(*) FROM txn WHERE status IN ('refunded','chargeback')")[0][0]
        self.assertGreater(statuses, 0, "v2 status overwrite rows should stay untouched as legacy data")

    def test_conversion_diff_is_zero_and_matches_oracle(self):
        code, out, so, se = run_cli(self.mig, "report", "conversion-diff")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["ok"])
        self.assertTrue(out["all_zero"])
        self.assertEqual(out["total_abs_diff_minor"], 0)
        self.assertEqual(out["row_count"], len(out["rows"]))
        expected = self.oracle.expected_migrated()["payable"]
        seen = set()
        for row in out["rows"]:
            key = (row["merchant_id"], row["currency"])
            seen.add(key)
            self.assertEqual(row["diff_minor"], 0)
            self.assertEqual(row["ledger_balance_minor"], row["legacy_balance_minor"] + row["adjustment_minor"])
            self.assertEqual(row["ledger_balance_minor"], expected.get(key, 0), key)
        oracle_keys = {(t["merchant_id"], t["currency"]) for t in self.oracle.txns}
        oracle_keys |= {(o["merchant_id"], o["currency"]) for o in self.oracle.openings}
        self.assertTrue(oracle_keys <= seen)
        self.assertGreater(len(out["rows"]), 0)

    def test_trial_balance_report_matches_ledger(self):
        code, out, so, se = run_cli(self.mig, "report", "trial-balance")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["balanced"])
        self.assertEqual(set(out["currency_totals"].values()), {0})
        self.assertEqual(out["entry_count"], self.q(self.mig, "SELECT COUNT(*) FROM ledger_entry")[0][0])
        self.assertEqual(out["line_count"], self.q(self.mig, "SELECT COUNT(*) FROM ledger_line")[0][0])
        for ccy, total in out["currency_totals"].items():
            debit = sum(a["debit_minor"] for a in out["accounts"] if a["currency"] == ccy)
            credit = sum(a["credit_minor"] for a in out["accounts"] if a["currency"] == ccy)
            self.assertEqual(debit, credit)
            self.assertEqual(total, 0)
        balances = {(a["account"], a["currency"]): a["balance_minor"] for a in out["accounts"]}
        sql = {(r[0], r[1]): r[2] for r in self.q(
            self.mig, "SELECT l.account, e.currency, SUM(l.amount_minor) FROM ledger_line l JOIN ledger_entry e ON e.entry_id=l.entry_id GROUP BY 1,2")}
        self.assertEqual(balances, sql)

    # -- settlement ------------------------------------------------------
    def test_settle_is_idempotent_and_amounts_reconcile(self):
        db = self.fresh()
        acq = 2
        adj_dates = sorted({self.oracle.business_date(acq, t["created_at"]) for t in self.oracle.txns
                            if t["acquirer_id"] == acq and t["type"] != "payment"})
        self.assertTrue(adj_dates, "seed must exercise refunds/chargebacks in settlement")
        bdate = adj_dates[len(adj_dates) // 2]
        expected = self.oracle.expected_settlement(acq, bdate)
        self.assertTrue(expected)
        code, out, so, se = run_cli(db, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["created"])
        self.assertEqual(out["batch_id"], "B-%d-%s-daily" % (acq, bdate))
        self.assertEqual(out["payout_date"], self.oracle.next_business_day(acq, bdate))
        got = {(r["merchant_id"], r["currency"]): (r["gross_minor"], r["fee_minor"], r["net_minor"]) for r in out["lines"]}
        self.assertEqual(got, expected)
        n_entries = self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
        code2, out2, so2, se2 = run_cli(db, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
        self.assertEqual(code2, 0, se2)
        self.assertFalse(out2["created"])
        self.assertEqual(out2["batch_id"], out["batch_id"])
        self.assertEqual(sorted(out2["lines"], key=lambda r: (r["merchant_id"], r["currency"])),
                         sorted(out["lines"], key=lambda r: (r["merchant_id"], r["currency"])))
        self.assertEqual(self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0], n_entries)
        self.assertEqual(self.q(db, "SELECT COUNT(*) FROM settlement_batch")[0][0], 1)
        # settlement journal clears merchant payable into settlement payable per currency
        by_ccy = {}
        for (mid, ccy), (g, f, net) in expected.items():
            by_ccy[ccy] = by_ccy.get(ccy, 0) + net
        journal = {r[0]: r[1] for r in self.q(
            db, "SELECT e.currency, -SUM(l.amount_minor) FROM ledger_line l JOIN ledger_entry e ON e.entry_id=l.entry_id "
                "WHERE e.kind='settlement' AND l.account='settlement_payable' GROUP BY e.currency")}
        self.assertEqual(journal, {k: v for k, v in by_ccy.items() if v != 0})
        code3, rec, so3, se3 = run_cli(db, "report", "reconciliation", "--acquirer", str(acq), "--business-date", bdate)
        self.assertEqual(code3, 0, se3)
        self.assertTrue(rec["matched"])
        self.assertEqual(rec["row_count"], len(expected))
        for row in rec["rows"]:
            self.assertTrue(row["matched"], row)
            key = (row["merchant_id"], row["currency"])
            self.assertEqual((row["ledger_gross_minor"], row["ledger_fee_minor"], row["ledger_net_minor"]), expected[key])
        code4, tb, so4, se4 = run_cli(db, "report", "trial-balance")
        self.assertTrue(tb["balanced"])

    def test_payout_dates_skip_holidays_and_weekends(self):
        cases = [(2, "2025-12-24", "2025-12-29"), (1, "2025-11-26", "2025-12-01"), (3, "2025-12-30", "2026-01-05")]
        for acq, bdate, payout in cases:
            self.assertIn(bdate, self.oracle.dates_for(acq), "seed window does not cover " + bdate)
            db = self.fresh()
            code, out, so, se = run_cli(db, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
            self.assertEqual(code, 0, se)
            self.assertEqual(out["payout_date"], payout, (acq, bdate))

    # -- revaluation -----------------------------------------------------
    def test_revaluation_uses_ledger_exposure_and_is_idempotent(self):
        db = self.fresh()
        for ccy, rate_date, bump in (("EUR", "2025-11-10", Decimal("1.03")), ("JPY", "2025-11-10", Decimal("0.97"))):
            prev = self.q(db, "SELECT rate_usd FROM fx_rate WHERE currency=? AND rate_date=?", (ccy, rate_date))[0][0]
            new_rate = float((Decimal(str(prev)) * bump).quantize(Decimal("0.000001")))
            exposure = self.oracle.exposure(ccy, rate_date)
            exp = self.oracle.exp[ccy]
            pnl = usd_value(exposure, exp, new_rate) - usd_value(exposure, exp, prev)
            self.assertNotEqual(pnl, 0, "rate bump should move the revaluation")
            code, out, so, se = run_cli(db, "revalue", "--date", rate_date, "--currency", ccy, "--rate", str(new_rate))
            self.assertEqual(code, 0, se)
            self.assertTrue(out["ok"])
            self.assertEqual(out["exposure_minor"], exposure, ccy)
            self.assertEqual(out["pnl_usd_minor"], pnl, ccy)
            self.assertEqual(out["prev_rate"], _canon(prev))
            self.assertEqual(out["new_rate"], _canon(new_rate))
            self.assertEqual(out["entry_id"], "fxrev:%s:%s:%s" % (ccy, rate_date, _canon(new_rate)))
            lines = {r[0]: r[1] for r in self.q(db, "SELECT account, amount_minor FROM ledger_line WHERE entry_id=?", (out["entry_id"],))}
            self.assertEqual(lines, {"fx_revaluation_reserve": pnl, "fx_revaluation_pnl": -pnl})
            n_entries = self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
            code2, out2, so2, se2 = run_cli(db, "revalue", "--date", rate_date, "--currency", ccy, "--rate", str(new_rate))
            self.assertEqual(code2, 0, se2)
            self.assertFalse(out2["created"])
            self.assertEqual(out2["pnl_usd_minor"], 0)
            self.assertEqual(self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0], n_entries)
        code3, tb, so3, se3 = run_cli(db, "report", "trial-balance")
        self.assertTrue(tb["balanced"])
        self.assertEqual(self.q(db, "SELECT COUNT(*) FROM fx_revaluation")[0][0], 2)

    # -- ingest ----------------------------------------------------------
    def test_ingest_appends_once_and_posts_correct_entries(self):
        db = self.fresh()
        pay = next(t for t in self.oracle.txns if t["type"] == "payment" and t["currency"] == "USD")
        acq = pay["acquirer_id"]
        events = os.path.join(self.tmp, "events.jsonl")
        with open(events, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"event_id": "EVT-PAY-1", "type": "payment", "merchant_id": pay["merchant_id"],
                                 "created_at": "2025-12-20T23:40:00Z", "amount": "123.45"}) + "\n")
            fh.write(json.dumps({"event_id": "EVT-REF-1", "type": "refund", "original_txn_id": pay["txn_id"],
                                 "created_at": "2025-12-20T23:41:00Z", "amount": "1.00"}) + "\n")
        n_entries = self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
        code, out, so, se = run_cli(db, "ingest", "--events", events)
        self.assertEqual(code, 0, se)
        self.assertEqual((out["ingested"], out["skipped"]), (2, 0))
        code2, out2, so2, se2 = run_cli(db, "ingest", "--events", events)
        self.assertEqual(code2, 0, se2)
        self.assertEqual((out2["ingested"], out2["skipped"]), (0, 2))
        self.assertEqual(self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0], n_entries + 2)
        bdate = self.oracle.business_date(acq, "2025-12-20T23:40:00Z")
        amt = 12345
        fee = self.oracle.fee(acq, bdate, amt)
        meta = self.q(db, "SELECT kind, business_date, acquirer_id, merchant_id, currency, entry_date FROM ledger_entry WHERE entry_id='evt:EVT-PAY-1'")[0]
        self.assertEqual(tuple(meta), ("payment", bdate, acq, pay["merchant_id"], "USD", "2025-12-20"))
        lines = {r[0]: r[1] for r in self.q(db, "SELECT account, amount_minor FROM ledger_line WHERE entry_id='evt:EVT-PAY-1'")}
        self.assertEqual(lines, {"cash_in_transit": amt, "merchant_payable": -(amt - fee), "fee_revenue": -fee})
        rmeta = self.q(db, "SELECT kind, original_txn_id, merchant_id FROM ledger_entry WHERE entry_id='evt:EVT-REF-1'")[0]
        self.assertEqual(tuple(rmeta), ("refund", pay["txn_id"], pay["merchant_id"]))
        rlines = {r[0]: r[1] for r in self.q(db, "SELECT account, amount_minor FROM ledger_line WHERE entry_id='evt:EVT-REF-1'")}
        self.assertEqual(rlines, {"merchant_payable": 100, "cash_in_transit": -100})
        code3, tb, so3, se3 = run_cli(db, "report", "trial-balance")
        self.assertTrue(tb["balanced"])
        # an oversized refund is rejected atomically: no new entries survive
        bad = os.path.join(self.tmp, "bad.jsonl")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"event_id": "EVT-BAD", "type": "refund", "original_txn_id": pay["txn_id"],
                                 "created_at": "2025-12-21T00:00:00Z", "amount": "999999999.99"}) + "\n")
        before = self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0]
        code4, out4, so4, se4 = run_cli(db, "ingest", "--events", bad)
        self.assertEqual(code4, 2, se4)
        self.assertFalse(out4["ok"])
        self.assertEqual(self.q(db, "SELECT COUNT(*) FROM ledger_entry")[0][0], before)
        self.assertEqual(self.q(db, "SELECT COUNT(*) FROM ledger_entry WHERE entry_id='evt:EVT-BAD'")[0][0], 0)

    def test_bad_commands_return_json_error_and_exit_two(self):
        code, out, so, se = run_cli(self.mig, "settle", "--acquirer", "999", "--business-date", "2025-11-10", "--cycle", "daily")
        self.assertEqual(code, 2)
        self.assertEqual(set(out), {"ok", "error"})
        self.assertFalse(out["ok"])
        code, out, so, se = run_cli(self.mig, "revalue", "--date", "2025-11-10", "--currency", "USD", "--rate", "1.0")
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])


if __name__ == "__main__":
    unittest.main()
