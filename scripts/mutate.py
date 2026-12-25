#!/usr/bin/env python3
"""Mutation testing for the VelaPay reference solution (stdlib only).

Applies one semantic change at a time to a fresh copy of the reference-solved
tree and grades it with the same hidden-seed suites.  A mutant is "killed" when
the grader returns reward 0.  Writes reports/ac3/mutation-summary.json.
"""
import argparse
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "verifier"))
from grade import GROUPS, HIDDEN, grade_tree, materialize_reference  # noqa: E402

MUTANTS = [
    {
        "id": "M01", "name": "fee_rounding_truncates", "file": "velapay/v4.py",
        "why": "Fee is truncated instead of rounded half-up to the minor unit.",
        "old": "return (amount_minor * chosen[0] + 5000) // 10000 + chosen[1]",
        "new": "return (amount_minor * chosen[0]) // 10000 + chosen[1]",
    },
    {
        "id": "M02", "name": "payment_missing_fee_revenue_line", "file": "velapay/v4.py",
        "why": "Payment entry drops its fee_revenue credit line (unbalanced, revenue lost).",
        "old": "                      [(\"cash_in_transit\", amt), (\"merchant_payable\", -(amt - fee_v4)), (\"fee_revenue\", -fee_v4)],\n                      None, created_at)",
        "new": "                      [(\"cash_in_transit\", amt), (\"merchant_payable\", -(amt - fee_v4))],\n                      None, created_at)",
    },
    {
        "id": "M03", "name": "adjustment_credit_debit_flipped", "file": "velapay/v4.py",
        "why": "Refund/chargeback counter-entry is reversed: adds to payable instead of reducing it.",
        "old": "[(\"merchant_payable\", -amt), (\"cash_in_transit\", amt)], orig, created_at)",
        "new": "[(\"merchant_payable\", amt), (\"cash_in_transit\", -amt)], orig, created_at)",
    },
    {
        "id": "M04", "name": "opening_balances_not_migrated", "file": "velapay/v4.py",
        "why": "Migration ignores legacy_opening: opening positions are missing from the ledger.",
        "old": "for mid, ccy, amount in conn.execute(\"SELECT merchant_id, currency, amount FROM legacy_opening ORDER BY merchant_id, currency\"):",
        "new": "for mid, ccy, amount in []:",
    },
    {
        "id": "M05", "name": "business_date_uses_utc_date", "file": "velapay/v4.py",
        "why": "Day cut uses the UTC date instead of the acquirer's local date.",
        "old": "local = (utc_ts + timedelta(minutes=off)).date()",
        "new": "local = utc_ts.date()",
    },
    {
        "id": "M06", "name": "business_date_ignores_holidays", "file": "velapay/v4.py",
        "why": "Business-day rollback skips weekends but ignores acquirer holidays.",
        "old": "        while not self.is_business_day(acquirer_id, day):\n            day -= timedelta(days=1)",
        "new": "        while day.weekday() >= 5:\n            day -= timedelta(days=1)",
    },
    {
        "id": "M07", "name": "payout_date_next_calendar_day", "file": "velapay/v4.py",
        "why": "T+1 payout date is the next calendar day, ignoring weekends and holidays.",
        "old": "        day += timedelta(days=1)\n        while not self.is_business_day(acquirer_id, day):\n            day += timedelta(days=1)\n        return day",
        "new": "        day += timedelta(days=1)\n        return day",
    },
    {
        "id": "M08", "name": "fee_plan_uses_latest_not_effective", "file": "velapay/v4.py",
        "why": "Fee lookup always takes the newest plan instead of the one effective on the business date.",
        "old": "        for eff, bps, fixed in self.plans.get(acquirer_id, ()):\n            if eff <= business_date:\n                chosen = (bps, fixed)",
        "new": "        for eff, bps, fixed in self.plans.get(acquirer_id, ()):\n            chosen = (bps, fixed)",
    },
    {
        "id": "M09", "name": "conversion_diff_uses_legacy_only", "file": "velapay/v4.py",
        "why": "Conversion bridge reports the legacy balance as ledger balance and a non-zero diff.",
        "old": "[(mid, ccy, vals[0], vals[1], vals[0] + vals[1], 0) for (mid, ccy), vals in sorted(conv.items())]",
        "new": "[(mid, ccy, vals[0], vals[1], vals[0], vals[1] + 1) for (mid, ccy), vals in sorted(conv.items())]",
    },
    {
        "id": "M10", "name": "settlement_journal_reversed", "file": "velapay/v4.py",
        "why": "Settlement entry debits settlement_payable and credits merchant_payable (reversed).",
        "old": "[(\"merchant_payable\", net), (\"settlement_payable\", -net)],",
        "new": "[(\"merchant_payable\", -net), (\"settlement_payable\", net)],",
    },
    {
        "id": "M11", "name": "settlement_excludes_adjustments", "file": "velapay/v4.py",
        "why": "Settlement aggregation includes payments only, dropping refunds and chargebacks.",
        "old": "AND e.kind IN ('payment','refund','chargeback')",
        "new": "AND e.kind IN ('payment')",
    },
    {
        "id": "M12", "name": "append_only_triggers_missing_for_entry", "file": "velapay/v4.py",
        "why": "Two of the four append-only triggers (for ledger_entry) are never created.",
        "old": "    for ddl in V4_DDL:\n        conn.execute(ddl)",
        "new": "    for ddl in V4_DDL[:-2]:\n        conn.execute(ddl)",
    },
    {
        "id": "M13", "name": "revaluation_exposure_sign_flipped", "file": "velapay/v4.py",
        "why": "Revaluation exposure uses the negative of merchant payable (sign flipped).",
        "old": "\"SELECT -COALESCE(SUM(l.amount_minor),0) FROM ledger_entry e JOIN ledger_line l ON l.entry_id=e.entry_id \"",
        "new": "\"SELECT COALESCE(SUM(l.amount_minor),0) FROM ledger_entry e JOIN ledger_line l ON l.entry_id=e.entry_id \"",
    },
    {
        "id": "M14", "name": "settle_not_idempotent", "file": "velapay/v4.py",
        "why": "Second settle for the same triple no longer returns the stored batch; it re-inserts and hits the unique constraint.",
        "old": "    if row is not None:\n        lines = conn.execute(\"SELECT merchant_id, currency, gross_minor, fee_minor, net_minor FROM settlement_line WHERE batch_id=? ORDER BY merchant_id, currency\",",
        "new": "    if False:\n        lines = conn.execute(\"SELECT merchant_id, currency, gross_minor, fee_minor, net_minor FROM settlement_line WHERE batch_id=? ORDER BY merchant_id, currency\",",
    },
]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(ROOT / "reports" / "ac3"))
    ap.add_argument("--only", action="append", default=None, help="run just these ids")
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="velapay-mutation-"))
    base = work / "reference"
    materialize_reference(base)
    results = []
    killed = 0
    started = time.time()
    try:
        for m in MUTANTS:
            if args.only and m["id"] not in args.only:
                continue
            tree = work / m["id"]
            shutil.copytree(base, tree)
            path = tree / m["file"]
            src = path.read_text(encoding="utf-8")
            count = src.count(m["old"])
            if count != 1:
                raise SystemExit("mutant %s: expected one match, found %d" % (m["id"], count))
            path.write_text(src.replace(m["old"], m["new"]), encoding="utf-8", newline="")
            summary, _outputs = grade_tree(ROOT, tree, args.timeout)
            failed = [name for name, g in summary["groups"].items() if not g["passed"]]
            is_killed = summary["reward"] == 0
            if is_killed:
                killed += 1
            results.append({
                "id": m["id"], "name": m["name"], "file": m["file"], "why": m["why"],
                "killed": is_killed, "failed_groups": failed, "tests_run": summary["tests"],
                "groups_passed": summary["groups_passed"], "seconds": round(sum(g["seconds"] for g in summary["groups"].values()), 2),
                "mutant_diff": {"old": m["old"], "new": m["new"]},
            })
            print("%s %-46s %s failed=%s" % (m["id"], m["name"], "KILLED" if is_killed else "SURVIVED", ",".join(failed) or "-"), flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    total = len(results)
    payload = {
        "schema": "velapay.mutation.v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "grader": "verifier/grade.py (grade_tree, hidden seed)",
        "hidden": HIDDEN,
        "groups": [g[0] for g in GROUPS],
        "total": total, "killed": killed, "survived": total - killed,
        "seconds": round(time.time() - started, 2),
        "mutants": results,
    }
    (out_dir / "mutation-summary.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if total == 0:
        print("MUTATION NOTHING TO DO")
        return 1
    if killed == total:
        print("MUTATION PASS killed=%d/%d survived=%d" % (killed, total, total - killed))
        return 0
    print("MUTATION FAIL killed=%d/%d survived=%d" % (killed, total, total - killed))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
