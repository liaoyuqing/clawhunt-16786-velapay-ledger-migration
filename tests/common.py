"""Shared helpers and an independent oracle for the VelaPay grading suite.

The oracle below re-derives every expected number from the v2 tables with plain
python (Decimal, datetime) and never imports the candidate ledger code.
"""
import json
import os
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = Path(os.environ.get("VELAPAY_WORKSPACE") or (ROOT / "environment")).resolve()

SEED = int(os.environ.get("VELAPAY_TEST_SEED", "20261111"))
DAYS = int(os.environ.get("VELAPAY_TEST_DAYS", "90"))
MERCHANTS = int(os.environ.get("VELAPAY_TEST_MERCHANTS", "48"))
PAYMENTS = int(os.environ.get("VELAPAY_TEST_PAYMENTS", "13000"))
ADJUSTMENTS = int(os.environ.get("VELAPAY_TEST_ADJUSTMENTS", "600"))


def child_env(extra=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(WORKSPACE) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONHASHSEED"] = "0"
    if extra:
        env.update(extra)
    return env


def run_module(*args, timeout=300):
    proc = subprocess.run([sys.executable, "-m"] + list(args), cwd=str(WORKSPACE), env=child_env(),
                          capture_output=True, text=True, timeout=timeout)
    return proc


def run_cli(db, *args, timeout=300):
    """Run python -m velapay.cli <args> --db db and parse its stdout JSON."""
    proc = run_module("velapay.cli", *args, "--db", str(db), timeout=timeout)
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        payload = None
    return proc.returncode, payload, proc.stdout, proc.stderr


def seed_db(db_path, seed=None, days=None, merchants=None, payments=None, adjustments=None):
    args = ["velapay.seed", "--db", str(db_path), "--seed", str(SEED if seed is None else seed),
            "--days", str(DAYS if days is None else days), "--merchants", str(MERCHANTS if merchants is None else merchants),
            "--payments", str(PAYMENTS if payments is None else payments),
            "--adjustments", str(ADJUSTMENTS if adjustments is None else adjustments), "--quiet"]
    proc = run_module(*args, timeout=600)
    if proc.returncode != 0:
        raise AssertionError("seed failed: " + proc.stdout + proc.stderr)
    return db_path


def connect(path):
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def minor(value, exponent):
    return int(Decimal(str(value)).scaleb(exponent).quantize(Decimal(1), rounding=ROUND_HALF_UP))


class Oracle:
    """Independent re-implementation of the v4 rules over the v2 tables."""

    def __init__(self, db_path):
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        self.exp = {r["code"]: r["exponent"] for r in conn.execute("SELECT code, exponent FROM currency")}
        self.offsets = defaultdict(list)
        for r in conn.execute("SELECT acquirer_id, effective_from, offset_minutes FROM acquirer_offset ORDER BY effective_from"):
            self.offsets[r["acquirer_id"]].append((r["effective_from"], r["offset_minutes"]))
        self.holidays = defaultdict(set)
        for r in conn.execute("SELECT acquirer_id, day FROM acquirer_holiday"):
            self.holidays[r["acquirer_id"]].add(r["day"])
        self.plans = defaultdict(list)
        for r in conn.execute("SELECT acquirer_id, effective_from, bps, fixed_minor FROM fee_plan ORDER BY effective_from"):
            self.plans[r["acquirer_id"]].append((r["effective_from"], r["bps"], r["fixed_minor"]))
        self.merchant = {r["id"]: {"acquirer_id": r["acquirer_id"], "currency": r["currency"]}
                         for r in conn.execute("SELECT id, acquirer_id, currency FROM merchant")}
        self.txns = [dict(r) for r in conn.execute(
            "SELECT txn_id, merchant_id, acquirer_id, currency, type, amount, fee, original_txn_id, created_at, business_date "
            "FROM txn ORDER BY created_at, txn_id")]
        self.openings = [dict(r) for r in conn.execute("SELECT merchant_id, currency, amount FROM legacy_opening")]
        self.max_created = conn.execute("SELECT MAX(created_at) FROM txn").fetchone()[0]
        self.migration_date = (date.fromisoformat(self.max_created[:10]) + timedelta(days=1)).isoformat()
        conn.close()
        self._bdate_memo = {}

    # -- calendar ---------------------------------------------------------
    def _is_bday(self, acq, day):
        return day.weekday() < 5 and day.isoformat() not in self.holidays[acq]

    def business_date(self, acq, created_at):
        key = (acq, created_at)
        if key in self._bdate_memo:
            return self._bdate_memo[key]
        off = 0
        for eff, minutes in self.offsets[acq]:
            if eff <= created_at:
                off = minutes
        utc = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ")
        local = (utc + timedelta(minutes=off)).date()
        d = local
        while not self._is_bday(acq, d):
            d -= timedelta(days=1)
        self._bdate_memo[key] = d.isoformat()
        return self._bdate_memo[key]

    def next_business_day(self, acq, day):
        d = date.fromisoformat(day) + timedelta(days=1)
        while not self._is_bday(acq, d):
            d += timedelta(days=1)
        return d.isoformat()

    def fee(self, acq, bdate, amount_minor):
        chosen = None
        for eff, bps, fixed in self.plans[acq]:
            if eff <= bdate:
                chosen = (bps, fixed)
        if chosen is None:
            raise AssertionError("no fee plan")
        return (amount_minor * chosen[0] + 5000) // 10000 + chosen[1]

    # -- expected numbers ------------------------------------------------
    def txn_minor(self, txn):
        return minor(txn["amount"], self.exp[txn["currency"]])

    def txn_fee_v4(self, txn):
        if txn["type"] != "payment":
            return 0
        amt = self.txn_minor(txn)
        return self.fee(txn["acquirer_id"], self.business_date(txn["acquirer_id"], txn["created_at"]), amt)

    def expected_migrated(self):
        payable = defaultdict(int)
        cash = defaultdict(int)
        fee_revenue = defaultdict(int)
        for op in self.openings:
            amt = minor(op["amount"], self.exp[op["currency"]])
            payable[(op["merchant_id"], op["currency"])] += amt
            cash[(op["merchant_id"], op["currency"])] += amt
        for t in self.txns:
            mid, ccy = t["merchant_id"], t["currency"]
            amt = self.txn_minor(t)
            if t["type"] == "payment":
                fee = self.txn_fee_v4(t)
                payable[(mid, ccy)] += amt - fee
                fee_revenue[ccy] += fee
            else:
                payable[(mid, ccy)] += amt
            cash[(mid, ccy)] += amt
        return {"payable": dict(payable), "cash": dict(cash), "fee_revenue": dict(fee_revenue)}

    def expected_settlement(self, acq, bdate):
        groups = defaultdict(lambda: {"gross": 0, "fee": 0})
        for t in self.txns:
            if t["acquirer_id"] != acq:
                continue
            if self.business_date(acq, t["created_at"]) != bdate:
                continue
            key = (t["merchant_id"], t["currency"])
            amt = self.txn_minor(t)
            groups[key]["gross"] += amt
            if t["type"] == "payment":
                groups[key]["fee"] += self.txn_fee_v4(t)
        out = {}
        for key, v in groups.items():
            out[key] = (v["gross"], v["fee"], v["gross"] - v["fee"])
        return out

    def dates_for(self, acq):
        return sorted({self.business_date(acq, t["created_at"]) for t in self.txns if t["acquirer_id"] == acq})

    def exposure(self, ccy, rate_date, fee_adjustments=True):
        """merchant_payable balance (minor) in ccy with entry_date <= rate_date."""
        total = 0
        if "2025-09-30" <= rate_date:
            for op in self.openings:
                if op["currency"] == ccy:
                    total += minor(op["amount"], self.exp[ccy])
        delta_by_pair = defaultdict(int)
        for t in self.txns:
            if t["currency"] != ccy:
                continue
            if t["created_at"][:10] > rate_date:
                continue
            amt = self.txn_minor(t)
            if t["type"] == "payment":
                fee = self.txn_fee_v4(t)
                total += amt - fee
                delta_by_pair[(t["merchant_id"], ccy)] += minor(t["fee"], self.exp[ccy]) - fee
            else:
                total += amt
        return total


def usd_value(exposure_minor, exponent, rate):
    scale = Decimal(10) ** (2 - exponent)
    return int((Decimal(exposure_minor) * scale * Decimal(str(rate))).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)
