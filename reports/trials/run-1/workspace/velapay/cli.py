"""VelaPay command line: v2 legacy commands plus the v4 event ledger."""
import argparse
import json
import os
import sqlite3

from . import db, legacy, v4


class _ArgumentParser(argparse.ArgumentParser):
    """Report argument/usage errors through main() as a single JSON object."""

    def error(self, message):
        raise ValueError(message)


def _open(args):
    conn = db.connect(args.db)
    return conn


def cmd_init(args):
    conn = _open(args)
    db.create_schema(conn)
    conn.close()
    return {"ok": True, "schema_version": "2"}


def cmd_report_daily(args):
    conn = _open(args)
    out = legacy.daily_report(conn, args.date)
    conn.close()
    return out


def cmd_refund(args):
    conn = _open(args)
    out = legacy.apply_refund(conn, args.payment, args.refund_id, args.amount)
    conn.close()
    return out


def cmd_import_settlement(args):
    conn = _open(args)
    with open(args.file, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    out = legacy.import_settlement(conn, payload["rows"])
    conn.close()
    return out


def cmd_reconcile(args):
    conn = _open(args)
    out = legacy.reconcile(conn, args.acquirer, args.date)
    conn.close()
    return out


def cmd_migrate(args):
    if not os.path.isfile(args.db):
        raise ValueError("database not found: " + args.db)
    conn = db.connect(args.db)
    try:
        return v4.migrate(conn, args.migration_date)
    finally:
        conn.close()


def cmd_settle(args):
    conn = _open(args)
    try:
        return v4.settle(conn, args.acquirer, args.business_date, args.cycle)
    finally:
        conn.close()


def cmd_revalue(args):
    conn = _open(args)
    try:
        return v4.revalue(conn, args.date, args.currency, args.rate)
    finally:
        conn.close()


def cmd_ingest(args):
    conn = _open(args)
    try:
        return v4.ingest(conn, args.events)
    finally:
        conn.close()


def cmd_report_trial_balance(args):
    conn = _open(args)
    try:
        return v4.trial_balance(conn)
    finally:
        conn.close()


def cmd_report_conversion_diff(args):
    conn = _open(args)
    try:
        return v4.conversion_diff_report(conn)
    finally:
        conn.close()


def cmd_report_reconciliation(args):
    conn = _open(args)
    try:
        return v4.reconciliation_report(conn, args.acquirer, args.business_date)
    finally:
        conn.close()


def build_parser():
    ap = _ArgumentParser(prog="velapay", description="VelaPay synthetic clearing ledger")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create the v2 schema")
    p.add_argument("--db", required=True)
    p.set_defaults(handler=cmd_init)

    p = sub.add_parser("report", help="reporting")
    rsub = p.add_subparsers(dest="kind", required=True)
    pd = rsub.add_parser("daily", help="legacy UTC daily report")
    pd.add_argument("--db", required=True)
    pd.add_argument("--date", required=True)
    pd.set_defaults(handler=cmd_report_daily)

    p = sub.add_parser("refund", help="legacy refund (overwrites the original status)")
    p.add_argument("--db", required=True)
    p.add_argument("--payment", required=True)
    p.add_argument("--refund-id", dest="refund_id", required=True)
    p.add_argument("--amount", required=True, type=float)
    p.set_defaults(handler=cmd_refund)

    p = sub.add_parser("import-settlement", help="legacy settlement import")
    p.add_argument("--db", required=True)
    p.add_argument("--file", required=True)
    p.set_defaults(handler=cmd_import_settlement)

    p = sub.add_parser("reconcile", help="legacy count-only reconciliation")
    p.add_argument("--db", required=True)
    p.add_argument("--acquirer", required=True, type=int)
    p.add_argument("--date", required=True)
    p.set_defaults(handler=cmd_reconcile)

    # ---- v4 commands -----------------------------------------------------
    p = sub.add_parser("migrate", help="migrate a v2 database to the v4 event ledger")
    p.add_argument("--db", required=True)
    p.add_argument("--migration-date", dest="migration_date", default=None)
    p.set_defaults(handler=cmd_migrate)

    p = sub.add_parser("settle", help="create or return a v4 settlement batch")
    p.add_argument("--db", required=True)
    p.add_argument("--acquirer", required=True, type=int)
    p.add_argument("--business-date", dest="business_date", required=True)
    p.add_argument("--cycle", required=True)
    p.set_defaults(handler=cmd_settle)

    p = sub.add_parser("revalue", help="revalue merchant payable exposure in USD")
    p.add_argument("--db", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--currency", required=True)
    p.add_argument("--rate", required=True)
    p.set_defaults(handler=cmd_revalue)

    p = sub.add_parser("ingest", help="append NDJSON payment/refund events exactly once")
    p.add_argument("--db", required=True)
    p.add_argument("--events", required=True)
    p.set_defaults(handler=cmd_ingest)

    pt = rsub.add_parser("trial-balance", help="v4 double-entry trial balance")
    pt.add_argument("--db", required=True)
    pt.set_defaults(handler=cmd_report_trial_balance)

    pc = rsub.add_parser("conversion-diff", help="v2 to v4 conversion bridge report")
    pc.add_argument("--db", required=True)
    pc.set_defaults(handler=cmd_report_conversion_diff)

    pr = rsub.add_parser("reconciliation", help="v4 ledger vs settlement reconciliation")
    pr.add_argument("--db", required=True)
    pr.add_argument("--acquirer", required=True, type=int)
    pr.add_argument("--business-date", dest="business_date", required=True)
    pr.set_defaults(handler=cmd_report_reconciliation)
    return ap


def main(argv=None):
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
        out = args.handler(args)
    except Exception as exc:  # validation failures: one JSON object, exit 2
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
