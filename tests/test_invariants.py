"""Invariant tests: append-only ledger, oracle equality after a full pipeline.

SetUpClass runs migrate -> settle x2 -> revalue -> ingest on one database, then
the tests inspect it and use copies for destructive negative controls.
"""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from decimal import Decimal

from tests.common import Oracle, connect, minor, run_cli, seed_db


class PipelineInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="velapay-invariants-")
        cls.v2 = os.path.join(cls.tmp, "v2.db")
        seed_db(cls.v2)
        cls.oracle = Oracle(cls.v2)
        cls.db = os.path.join(cls.tmp, "pipeline.db")
        shutil.copyfile(cls.v2, cls.db)
        code, out, so, se = run_cli(cls.db, "migrate")
        assert code == 0 and out["ok"], (so, se)

        cls.settled = []
        for acq, index in ((1, 2), (3, 5)):
            adj_dates = sorted({cls.oracle.business_date(acq, t["created_at"]) for t in cls.oracle.txns
                                if t["acquirer_id"] == acq and t["type"] != "payment"})
            bdate = adj_dates[index % len(adj_dates)] if adj_dates else cls.oracle.dates_for(acq)[index]
            code, out, so, se = run_cli(cls.db, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
            assert code == 0 and out["created"], (so, se)
            cls.settled.append((acq, bdate))

        prev = cls._scalar(cls.db, "SELECT rate_usd FROM fx_rate WHERE currency='EUR' AND rate_date='2025-11-10'")
        cls.new_rate = float((Decimal(str(prev)) * Decimal("1.03")).quantize(Decimal("0.000001")))
        code, cls.reval, so, se = run_cli(cls.db, "revalue", "--date", "2025-11-10", "--currency", "EUR", "--rate", str(cls.new_rate))
        assert code == 0 and cls.reval["created"], (so, se)

        cls.pay = next(t for t in cls.oracle.txns if t["type"] == "payment" and t["currency"] == "USD")
        cls.events = os.path.join(cls.tmp, "events.jsonl")
        with open(cls.events, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"event_id": "EVT-INV-PAY-1", "type": "payment", "merchant_id": cls.pay["merchant_id"],
                                 "created_at": "2025-12-18T23:40:00Z", "amount": "77.70"}) + "\n")
            fh.write(json.dumps({"event_id": "EVT-INV-REF-1", "type": "refund", "original_txn_id": cls.pay["txn_id"],
                                 "created_at": "2025-12-18T23:41:00Z", "amount": "5.00"}) + "\n")
        code, cls.ingest, so, se = run_cli(cls.db, "ingest", "--events", cls.events)
        assert code == 0 and cls.ingest["ingested"] == 2, (so, se)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def _scalar(path, sql, params=()):
        conn = sqlite3.connect(path)
        try:
            row = conn.execute(sql, params).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def q(self, sql, params=(), path=None):
        conn = sqlite3.connect(path or self.db)
        try:
            return [tuple(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def fresh(self):
        path = os.path.join(self.tmp, "copy-%s.db" % self._testMethodName)
        shutil.copyfile(self.db, path)
        return path

    # -- expected state --------------------------------------------------
    def expected_payable(self):
        exp = dict(self.oracle.expected_migrated()["payable"])
        for acq, bdate in self.settled:
            for key, (gross, fee, net) in self.oracle.expected_settlement(acq, bdate).items():
                exp[key] = exp.get(key, 0) - net
        pay_acq = self.pay["acquirer_id"]
        pay_bdate = self.oracle.business_date(pay_acq, "2025-12-18T23:40:00Z")
        pay_amt = minor("77.70", 2)
        pay_fee = self.oracle.fee(pay_acq, pay_bdate, pay_amt)
        exp[(self.pay["merchant_id"], "USD")] = exp.get((self.pay["merchant_id"], "USD"), 0) + pay_amt - pay_fee
        exp[(self.pay["merchant_id"], "USD")] -= minor("5.00", 2)
        return exp

    def expected_cash(self):
        exp = dict(self.oracle.expected_migrated()["cash"])
        key = (self.pay["merchant_id"], "USD")
        exp[key] = exp.get(key, 0) + minor("77.70", 2) - minor("5.00", 2)
        return exp

    # -- tests -----------------------------------------------------------
    def test_trial_balance_and_integrity_after_pipeline(self):
        code, out, so, se = run_cli(self.db, "report", "trial-balance")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["balanced"])
        self.assertEqual(set(out["currency_totals"].values()), {0})
        self.assertEqual(self.q("SELECT COUNT(*) FROM (SELECT entry_id FROM ledger_line GROUP BY entry_id HAVING SUM(amount_minor)<>0)")[0][0], 0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_entry e LEFT JOIN ledger_line l ON l.entry_id=e.entry_id WHERE l.line_id IS NULL")[0][0], 0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_line l LEFT JOIN ledger_entry e ON e.entry_id=l.entry_id WHERE e.entry_id IS NULL")[0][0], 0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_line WHERE typeof(amount_minor)<>'integer'")[0][0], 0)
        kinds = {r[0] for r in self.q("SELECT DISTINCT kind FROM ledger_entry")}
        self.assertTrue(kinds <= {"opening", "payment", "refund", "chargeback", "fee_adjustment", "settlement", "fx_revaluation", "adjustment"})
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_entry")[0][0], self.q("SELECT COUNT(DISTINCT entry_id) FROM ledger_entry")[0][0])
        self.assertEqual(out["entry_count"], self.q("SELECT COUNT(*) FROM ledger_entry")[0][0])

    def test_append_only_triggers_reject_edit_and_delete(self):
        path = self.fresh()
        statements = [
            "UPDATE ledger_line SET amount_minor = amount_minor + 1 WHERE line_id = (SELECT MIN(line_id) FROM ledger_line)",
            "DELETE FROM ledger_line WHERE line_id = (SELECT MIN(line_id) FROM ledger_line)",
            "UPDATE ledger_entry SET kind = 'payment' WHERE entry_id = (SELECT MIN(entry_id) FROM ledger_entry)",
            "DELETE FROM ledger_entry WHERE entry_id = (SELECT MIN(entry_id) FROM ledger_entry)",
        ]
        n_entries = self.q("SELECT COUNT(*) FROM ledger_entry", path=path)[0][0]
        n_lines = self.q("SELECT COUNT(*) FROM ledger_line", path=path)[0][0]
        for sql in statements:
            conn = sqlite3.connect(path)
            try:
                with self.assertRaises(sqlite3.DatabaseError) as ctx:
                    conn.execute(sql)
                self.assertIn("append-only", str(ctx.exception).lower(), sql)
                conn.rollback()
            finally:
                conn.close()
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_entry", path=path)[0][0], n_entries)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_line", path=path)[0][0], n_lines)
        triggers = self.q("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND sql LIKE '%append-only%'")[0][0]
        self.assertGreaterEqual(triggers, 4)

    def test_ledger_payable_matches_independent_oracle(self):
        expected = self.expected_payable()
        actual = {(r[0], r[1]): r[2] for r in self.q(
            "SELECT e.merchant_id, e.currency, SUM(l.amount_minor) FROM ledger_entry e JOIN ledger_line l ON l.entry_id=e.entry_id "
            "WHERE l.account='merchant_payable' AND e.merchant_id IS NOT NULL GROUP BY 1,2")}
        # payable is a credit balance: actual line sum is the negative of the oracle's credit-positive amount
        actual_credit = {k: -v for k, v in actual.items()}
        self.assertEqual(actual_credit, expected)
        self.assertGreater(len(expected), 10)

    def test_ledger_cash_matches_independent_oracle(self):
        expected = self.expected_cash()
        actual = {(r[0], r[1]): r[2] for r in self.q(
            "SELECT e.merchant_id, e.currency, SUM(l.amount_minor) FROM ledger_entry e JOIN ledger_line l ON l.entry_id=e.entry_id "
            "WHERE l.account='cash_in_transit' AND e.merchant_id IS NOT NULL GROUP BY 1,2")}
        self.assertEqual(actual, expected)
        # settlement moves payable to settlement_payable and never touches cash in transit
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_line WHERE account='cash_in_transit' AND entry_id IN (SELECT entry_id FROM ledger_entry WHERE kind='settlement')")[0][0], 0)

    def test_settlement_lines_and_journals_match_oracle(self):
        for acq, bdate in self.settled:
            expected = self.oracle.expected_settlement(acq, bdate)
            rows = self.q("SELECT sl.merchant_id, sl.currency, sl.gross_minor, sl.fee_minor, sl.net_minor FROM settlement_line sl "
                          "JOIN settlement_batch sb ON sb.batch_id=sl.batch_id WHERE sb.acquirer_id=? AND sb.business_date=?", (acq, bdate))
            got = {(r[0], r[1]): (r[2], r[3], r[4]) for r in rows}
            self.assertEqual(got, expected)
            self.assertEqual(len(rows), len(expected))
            # merchant_payable is debited with each line's net; settlement_payable is credited with the currency total
            batch = self.q("SELECT batch_id, payout_date FROM settlement_batch WHERE acquirer_id=? AND business_date=?", (acq, bdate))[0]
            self.assertEqual(batch[1], self.oracle.next_business_day(acq, bdate))
            totals = {}
            for (mid, ccy), (g, f, net) in expected.items():
                totals[ccy] = totals.get(ccy, 0) + net
            journal = {r[0]: (-r[1], r[2]) for r in self.q(
                "SELECT e.currency, SUM(CASE WHEN l.account='settlement_payable' THEN l.amount_minor ELSE 0 END), "
                "SUM(CASE WHEN l.account='merchant_payable' THEN l.amount_minor ELSE 0 END) FROM ledger_entry e JOIN ledger_line l ON l.entry_id=e.entry_id "
                "WHERE e.kind='settlement' AND e.entry_id LIKE ? GROUP BY e.currency", ("settlement:%" + batch[0] + "%",))}
            want = {c: (v, v) for c, v in totals.items() if v != 0}
            self.assertEqual(journal, want)
            code, rec, so, se = run_cli(self.db, "report", "reconciliation", "--acquirer", str(acq), "--business-date", bdate)
            self.assertEqual(code, 0, se)
            self.assertTrue(rec["matched"])
            self.assertEqual(rec["row_count"], len(expected))

    def test_reconciliation_flags_a_tampered_settlement_amount(self):
        acq, bdate = self.settled[0]
        path = self.fresh()
        code, rec, so, se = run_cli(path, "report", "reconciliation", "--acquirer", str(acq), "--business-date", bdate)
        self.assertTrue(rec["matched"])
        conn = sqlite3.connect(path)
        try:
            row = conn.execute("SELECT rowid FROM settlement_line WHERE batch_id=(SELECT batch_id FROM settlement_batch WHERE acquirer_id=? AND business_date=?) ORDER BY rowid LIMIT 1", (acq, bdate)).fetchone()
            conn.execute("UPDATE settlement_line SET net_minor = net_minor + 1 WHERE rowid=?", (row[0],))
            conn.commit()
        finally:
            conn.close()
        code, rec2, so, se = run_cli(path, "report", "reconciliation", "--acquirer", str(acq), "--business-date", bdate)
        self.assertEqual(code, 0, se)
        self.assertFalse(rec2["matched"], "amount-level reconciliation must notice a one-cent settlement change")
        self.assertTrue(any(not r["matched"] for r in rec2["rows"]))
        # an unsettled acquirer day cannot report a match either
        open_day = next(d for d in self.oracle.dates_for(acq) if (acq, d) not in self.settled)
        code, rec3, so, se = run_cli(path, "report", "reconciliation", "--acquirer", str(acq), "--business-date", open_day)
        self.assertFalse(rec3["matched"])

    def test_rerunning_settle_and_ingest_is_a_noop(self):
        path = self.fresh()
        n_entries = self.q("SELECT COUNT(*) FROM ledger_entry", path=path)[0][0]
        acq, bdate = self.settled[0]
        code, out, so, se = run_cli(path, "settle", "--acquirer", str(acq), "--business-date", bdate, "--cycle", "daily")
        self.assertEqual(code, 0, se)
        self.assertFalse(out["created"])
        code, out, so, se = run_cli(path, "ingest", "--events", self.events)
        self.assertEqual(code, 0, se)
        self.assertEqual((out["ingested"], out["skipped"]), (0, 2))
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_entry", path=path)[0][0], n_entries)
        code, tb, so, se = run_cli(path, "report", "trial-balance")
        self.assertTrue(tb["balanced"])

    def test_revaluation_row_and_entry_are_balanced(self):
        rows = self.q("SELECT currency, rate_date, exposure_minor, pnl_usd_minor, entry_id FROM fx_revaluation")
        self.assertEqual(len(rows), 1)
        ccy, rate_date, exposure, pnl, entry_id = rows[0]
        self.assertEqual((ccy, rate_date), ("EUR", "2025-11-10"))
        self.assertEqual(exposure, self.reval["exposure_minor"])
        self.assertEqual(pnl, self.reval["pnl_usd_minor"])
        self.assertNotEqual(pnl, 0)
        lines = {r[0]: r[1] for r in self.q("SELECT account, amount_minor FROM ledger_line WHERE entry_id=?", (entry_id,))}
        self.assertEqual(lines, {"fx_revaluation_reserve": pnl, "fx_revaluation_pnl": -pnl})
        self.assertEqual(self.q("SELECT COUNT(*) FROM ledger_entry WHERE entry_id=?", (entry_id,))[0][0], 1)
        self.assertEqual(self.q("SELECT business_date FROM ledger_entry WHERE entry_id=?", (entry_id,))[0][0], "2025-11-10")


if __name__ == "__main__":
    unittest.main()
