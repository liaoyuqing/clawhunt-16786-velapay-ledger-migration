"""VelaPay v2 reporting and day-to-day operations (the legacy behaviour).

The v2 code is intentionally simple and contains the defects the migration must
not carry into v4: float amounts, UTC business dates, status overwrites and a
non-idempotent settlement import.
"""
import json

from . import db


def daily_report(conn, day):
    rows = conn.execute(
        "SELECT currency, COUNT(*) AS n, SUM(amount) AS total, SUM(fee) AS fees "
        "FROM txn WHERE business_date=? GROUP BY currency ORDER BY currency",
        (day,),
    ).fetchall()
    out = []
    for r in rows:
        out.append({"currency": r["currency"], "count": r["n"], "amount": round(r["total"] or 0.0, 4), "fee": round(r["fees"] or 0.0, 4)})
    total_count = sum(x["count"] for x in out)
    return {"ok": True, "date": day, "count": total_count, "currencies": out}


def apply_refund(conn, payment_txn_id, refund_txn_id, amount):
    """v2 refund: insert a negative row and overwrite the original status."""
    row = conn.execute("SELECT * FROM txn WHERE txn_id=?", (payment_txn_id,)).fetchone()
    if row is None:
        raise ValueError("unknown payment: " + payment_txn_id)
    if row["type"] != "payment":
        raise ValueError("only payments can be refunded")
    conn.execute(
        "INSERT INTO txn(txn_id, merchant_id, acquirer_id, currency, type, amount, fee, status, original_txn_id, created_at, business_date) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (refund_txn_id, row["merchant_id"], row["acquirer_id"], row["currency"], "refund", -abs(float(amount)), 0.0,
         "posted", payment_txn_id, row["created_at"], row["business_date"]),
    )
    conn.execute("UPDATE txn SET status='refunded' WHERE txn_id=?", (payment_txn_id,))
    conn.commit()
    return {"ok": True, "refund": refund_txn_id, "original": payment_txn_id}


def import_settlement(conn, rows):
    """v2 bulk import: inserts every row again, even when it already exists."""
    inserted = 0
    for r in rows:
        conn.execute(
            "INSERT INTO settlement(acquirer_id, business_date, cycle, currency, gross, fees, net, import_batch) VALUES(?,?,?,?,?,?,?,?)",
            (r["acquirer_id"], r["business_date"], r["cycle"], r["currency"], r["gross"], r["fees"], r["net"], r.get("import_batch", "v2")),
        )
        inserted += 1
    conn.commit()
    return {"ok": True, "inserted": inserted}


def reconcile(conn, acquirer_id, day):
    """v2 reconciliation: compares row counts only, never amounts."""
    a = conn.execute("SELECT COUNT(*) FROM txn WHERE acquirer_id=? AND business_date=?", (acquirer_id, day)).fetchone()[0]
    b = conn.execute("SELECT COUNT(*) FROM settlement WHERE acquirer_id=? AND business_date=?", (acquirer_id, day)).fetchone()[0]
    return {"ok": True, "acquirer_id": acquirer_id, "date": day, "ledger_rows": a, "settlement_rows": b, "matched": a == b}
