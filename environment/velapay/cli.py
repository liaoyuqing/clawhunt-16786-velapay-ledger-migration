"""VelaPay command line (v2 initial state)."""
import argparse
import json
import sqlite3

from . import db, legacy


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


def build_parser():
    ap = argparse.ArgumentParser(prog="velapay", description="VelaPay synthetic clearing ledger")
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
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        out = args.handler(args)
    except (ValueError, KeyError, sqlite3.Error, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
