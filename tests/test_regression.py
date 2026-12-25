"""Regression tests: the v2 command surface keeps its documented legacy behaviour."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from tests.common import Oracle, run_cli, run_module, seed_db


class LegacyRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="velapay-regression-")
        cls.v2 = os.path.join(cls.tmp, "v2.db")
        seed_db(cls.v2)
        cls.dates = ["2025-10-05", "2025-11-30"]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def fresh(self):
        path = os.path.join(self.tmp, "copy-%s.db" % self._testMethodName)
        shutil.copyfile(self.v2, path)
        return path

    def q(self, path, sql, params=()):
        conn = sqlite3.connect(path)
        try:
            return [tuple(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def test_daily_report_is_identical_before_and_after_migration(self):
        before = {}
        for day in self.dates:
            code, out, so, se = run_cli(self.v2, "report", "daily", "--date", day)
            self.assertEqual(code, 0, se)
            self.assertTrue(out["ok"])
            self.assertGreater(out["count"], 0)
            before[day] = out
        path = self.fresh()
        code, out, so, se = run_cli(path, "migrate")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["ok"])
        for day in self.dates:
            code, out, so, se = run_cli(path, "report", "daily", "--date", day)
            self.assertEqual(code, 0, se)
            self.assertEqual(out, before[day], "legacy UTC daily report changed for " + day)

    def test_legacy_refund_row_is_still_written_and_then_migrates(self):
        path = self.fresh()
        pay = self.q(path, "SELECT txn_id, merchant_id, currency, business_date FROM txn WHERE type='payment' ORDER BY txn_id LIMIT 1")[0]
        day = pay[3]
        code, before, so, se = run_cli(path, "report", "daily", "--date", day)
        self.assertEqual(code, 0, se)
        code, out, so, se = run_cli(path, "refund", "--payment", pay[0], "--refund-id", "RF-LEGACY-1", "--amount", "12.34")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["ok"])
        row = self.q(path, "SELECT type, amount, original_txn_id FROM txn WHERE txn_id='RF-LEGACY-1'")[0]
        self.assertEqual(row[0], "refund")
        self.assertAlmostEqual(row[1], -12.34, places=6)
        self.assertEqual(row[2], pay[0])
        self.assertEqual(self.q(path, "SELECT status FROM txn WHERE txn_id=?", (pay[0],))[0][0], "refunded")
        code, after, so, se = run_cli(path, "report", "daily", "--date", day)
        self.assertEqual(code, 0, se)
        self.assertEqual(after["count"], before["count"] + 1)
        # migration must also be able to replay the extra legacy refund row
        code, out, so, se = run_cli(path, "migrate")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["ok"])
        meta = self.q(path, "SELECT kind, original_txn_id FROM ledger_entry WHERE entry_id='v2:txn:RF-LEGACY-1'")[0]
        self.assertEqual(tuple(meta), ("refund", pay[0]))
        code, tb, so, se = run_cli(path, "report", "trial-balance")
        self.assertTrue(tb["balanced"])

    def test_legacy_import_settlement_still_appends_rows(self):
        path = self.fresh()
        payload = os.path.join(self.tmp, "settlement.json")
        with open(payload, "w", encoding="utf-8") as fh:
            json.dump({"rows": [{"acquirer_id": 1, "business_date": "2025-10-01", "cycle": "daily", "currency": "USD",
                                 "gross": 1.0, "fees": 0.0, "net": 1.0, "import_batch": "v2-test"}]}, fh)
        for _ in range(2):
            code, out, so, se = run_cli(path, "import-settlement", "--file", payload)
            self.assertEqual(code, 0, se)
            self.assertEqual(out["inserted"], 1)
        self.assertEqual(self.q(path, "SELECT COUNT(*) FROM settlement WHERE import_batch='v2-test'")[0][0], 2)

    def test_cli_help_lists_v2_and_v4_commands(self):
        proc = run_module("velapay.cli", "--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for word in ("init", "report", "refund", "import-settlement", "reconcile", "migrate", "settle", "revalue", "ingest"):
            self.assertIn(word, proc.stdout)
        proc = run_module("velapay.cli", "report", "--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for word in ("daily", "trial-balance", "conversion-diff", "reconciliation"):
            self.assertIn(word, proc.stdout)

    def test_init_creates_v2_and_migrate_refuses_empty_ledger(self):
        path = os.path.join(self.tmp, "empty.db")
        code, out, so, se = run_cli(path, "init")
        self.assertEqual(code, 0, se)
        self.assertTrue(out["ok"])
        self.assertEqual(self.q(path, "SELECT value FROM schema_meta WHERE key='schema_version'")[0][0], "2")
        code, out, so, se = run_cli(path, "migrate")
        self.assertEqual(code, 2)
        self.assertFalse(out["ok"])


if __name__ == "__main__":
    unittest.main()
