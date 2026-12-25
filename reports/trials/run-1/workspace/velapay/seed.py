"""Deterministic synthetic VelaPay v2 dataset generator (stdlib only).

The generator expands a seed into 90 days of card-acquiring activity for three
fictional acquirers, 220 synthetic merchants, four currencies and 418,000
transaction rows (407,000 payments plus 11,000 refunds / chargebacks).  No real
merchant, account, person or production data is involved.
"""
import argparse
import hashlib
import json
import os
import random
import sqlite3
from datetime import date, datetime, timedelta

from . import db

DEFAULT_SEED = 20251001
WINDOW_START = date(2025, 10, 1)
WINDOW_DAYS = 90
DEFAULT_DAYS = 90
DEFAULT_MERCHANTS = 220
DEFAULT_PAYMENTS = 407000
DEFAULT_ADJUSTMENTS = 11000

CURRENCIES = [("USD", 2), ("EUR", 2), ("GBP", 2), ("JPY", 0)]

ACQUIRERS = [
    {
        "id": 1, "code": "NORTHPAY", "name": "NorthPay Clearing (synthetic)",
        "country": "US", "timezone": "America/Los_Angeles", "base_currency": "USD",
        "offsets": [("2025-09-01T00:00:00Z", -420), ("2025-11-02T09:00:00Z", -480)],
        "holidays": [("2025-11-27", "Thanksgiving"), ("2025-11-28", "Day after Thanksgiving"),
                     ("2025-12-25", "Christmas Day"), ("2026-01-01", "New Year")],
    },
    {
        "id": 2, "code": "EUROCLEAR", "name": "EuroClear (synthetic)",
        "country": "DE", "timezone": "Europe/Berlin", "base_currency": "EUR",
        "offsets": [("2025-09-01T00:00:00Z", 120), ("2025-10-26T01:00:00Z", 60)],
        "holidays": [("2025-10-03", "Unity Day"), ("2025-12-25", "Christmas Day"),
                     ("2025-12-26", "Boxing Day"), ("2026-01-01", "New Year")],
    },
    {
        "id": 3, "code": "KASHA", "name": "Kasha Clearing (synthetic)",
        "country": "JP", "timezone": "Asia/Tokyo", "base_currency": "JPY",
        "offsets": [("2025-09-01T00:00:00Z", 540)],
        "holidays": [("2025-11-03", "Culture Day"), ("2025-11-24", "Labour Thanksgiving"),
                     ("2025-12-31", "Year-end holiday"), ("2026-01-01", "New Year"),
                     ("2026-01-02", "New Year holiday"), ("2026-01-03", "New Year holiday")],
    },
]

# (plan_id, acquirer_id, version, bps, fixed_minor, effective_from)
FEE_PLANS = [
    (101, 1, 1, 260, 30, "2025-09-01"),
    (102, 1, 2, 235, 26, "2025-11-15"),
    (103, 2, 1, 180, 25, "2025-09-01"),
    (104, 2, 2, 160, 22, "2025-11-20"),
    (105, 3, 1, 300, 30, "2025-09-01"),
    (106, 3, 2, 280, 28, "2025-12-01"),
]
CURRENT_PLAN = {1: 102, 2: 104, 3: 106}
BASE_RATES = {"EUR": 1.08, "GBP": 1.27, "JPY": 0.0065}


def _allocate(total, days):
    weights = []
    for i in range(days):
        wd = (WINDOW_START + timedelta(days=i)).weekday()
        weights.append(1.12 if wd < 5 else 0.85)
    s = sum(weights)
    raw = [total * w / s for w in weights]
    counts = [int(x) for x in raw]
    rem = total - sum(counts)
    order = sorted(range(days), key=lambda i: (-(raw[i] - counts[i]), i))
    for i in order[:rem]:
        counts[i] += 1
    return counts


def _minor_amount(rng, currency):
    if currency == "JPY":
        return max(100, min(300000, int(round(rng.lognormvariate(6.2, 0.9)))))
    return max(100, min(500000, int(round(rng.lognormvariate(3.2, 1.05) * 100))))


def _fee_minor(amount_minor, bps, fixed_minor):
    return (amount_minor * bps + 5000) // 10000 + fixed_minor


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def generate(db_path, seed=DEFAULT_SEED, days=DEFAULT_DAYS, merchants=DEFAULT_MERCHANTS,
             payments=DEFAULT_PAYMENTS, adjustments=DEFAULT_ADJUSTMENTS):
    if not (1 <= days <= WINDOW_DAYS):
        raise ValueError("days must be between 1 and 90")
    if merchants < 3 or payments < 1 or adjustments < 0:
        raise ValueError("invalid seed parameters")
    rng = random.Random(seed)
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = db.connect(db_path)
    conn.execute("PRAGMA synchronous=OFF")
    db.create_schema(conn)

    conn.executemany("INSERT INTO currency(code, exponent) VALUES(?,?)", CURRENCIES)
    for a in ACQUIRERS:
        conn.execute("INSERT INTO acquirer(id, code, name, country, timezone, base_currency) VALUES(?,?,?,?,?,?)",
                     (a["id"], a["code"], a["name"], a["country"], a["timezone"], a["base_currency"]))
        conn.executemany("INSERT INTO acquirer_offset(acquirer_id, effective_from, offset_minutes) VALUES(?,?,?)",
                         [(a["id"], ts, off) for ts, off in a["offsets"]])
        conn.executemany("INSERT INTO acquirer_holiday(acquirer_id, day, name) VALUES(?,?,?)",
                         [(a["id"], d, name) for d, name in a["holidays"]])
    conn.executemany("INSERT INTO fee_plan(plan_id, acquirer_id, version, bps, fixed_minor, effective_from) VALUES(?,?,?,?,?,?)",
                     FEE_PLANS)
    plans = {p[0]: p for p in FEE_PLANS}
    exp_of = {c: e for c, e in CURRENCIES}

    merchant_rows = []
    merchant_meta = {}
    for i in range(1, merchants + 1):
        acq = (i - 1) % 3 + 1
        r = rng.random()
        if acq == 1:
            ccy = "USD" if r < 0.82 else "EUR"
            country = "US" if ccy == "USD" else "IE"
        elif acq == 2:
            ccy = "EUR" if r < 0.68 else "GBP"
            country = "DE" if ccy == "EUR" else "GB"
        else:
            ccy = "JPY"
            country = "JP"
        plan_id = CURRENT_PLAN[acq]
        merchant_rows.append((i, "M%04d" % i, "Synthetic Merchant %04d" % i, acq, country, ccy, plan_id))
        merchant_meta[i] = (acq, ccy, plan_id, exp_of[ccy])
    conn.executemany("INSERT INTO merchant(id, code, name, acquirer_id, country, currency, plan_id) VALUES(?,?,?,?,?,?,?)",
                     merchant_rows)

    # FX rates: one observation per day including the day before the window.
    fx_rng = random.Random(seed + 17)
    cur = dict(BASE_RATES)
    rate_rows = []
    d = WINDOW_START - timedelta(days=1)
    end_date = WINDOW_START + timedelta(days=days - 1)
    while d <= end_date + timedelta(days=1):
        for ccy in ("EUR", "GBP", "JPY"):
            cur[ccy] = round(min(2.5, max(0.001, cur[ccy] * (1.0 + fx_rng.gauss(0.0, 0.0035)))), 6)
            rate_rows.append((ccy, d.isoformat(), cur[ccy]))
        rate_rows.append(("USD", d.isoformat(), 1.0))
        d += timedelta(days=1)
    conn.executemany("INSERT INTO fx_rate(currency, rate_date, rate_usd) VALUES(?,?,?)", rate_rows)

    # Legacy opening balances (before the 90 day window), in major units.
    opening_rows = []
    for i in range(1, merchants + 1):
        if rng.random() < 0.8:
            acq, ccy, plan_id, exp = merchant_meta[i]
            if ccy == "JPY":
                amt_minor = rng.randint(5000, 5000000)
            else:
                amt_minor = rng.randint(2000, 4000000)
            opening_rows.append((i, ccy, amt_minor / (10 ** exp)))
    conn.executemany("INSERT INTO legacy_opening(merchant_id, currency, amount) VALUES(?,?,?)", opening_rows)

    counts = _allocate(payments, days)
    pay_rows = []
    pay_meta = []
    day_offsets = []
    running = 0
    for i, c in enumerate(counts):
        day_offsets.append(running)
        running += c
    idx = 0
    for day_i in range(days):
        day = WINDOW_START + timedelta(days=day_i)
        for _ in range(counts[day_i]):
            mid = rng.randint(1, merchants)
            acq, ccy, plan_id, exp = merchant_meta[mid]
            amt = _minor_amount(rng, ccy)
            p = plans[plan_id]
            fee = _fee_minor(amt, p[3], p[4])
            ts = datetime(day.year, day.month, day.day) + timedelta(seconds=rng.randrange(86400))
            txn_id = "TXN%08d" % (idx + 1)
            created = _iso(ts)
            pay_rows.append((txn_id, mid, acq, ccy, "payment", amt / (10 ** exp), fee / (10 ** exp),
                             "captured", None, created, created[:10]))
            pay_meta.append((created, txn_id, mid, acq, ccy, exp, amt, fee, day_i))
            idx += 1

    # Choose payments from days that have at least one following day.
    eligible = [i for i, m in enumerate(pay_meta) if m[8] < days - 1]
    if adjustments > len(eligible):
        raise ValueError("adjustments exceed eligible payments")
    chosen = rng.sample(eligible, adjustments)
    adjust_rows = []
    updated_status = {}
    window_end = datetime(end_date.year, end_date.month, end_date.day, 23, 59, 59)
    for n, pi in enumerate(chosen):
        created, txn_id, mid, acq, ccy, exp, amt, fee, day_i = pay_meta[pi]
        base_dt = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
        room = max(3600, int((window_end - base_dt).total_seconds()))
        adj_dt = base_dt + timedelta(seconds=rng.randint(3600, room))
        if adj_dt > window_end:
            adj_dt = window_end
        is_refund = n < int(adjustments * 0.6)
        if is_refund:
            typ = "refund"
            adj_minor = max(1, amt * rng.randint(30, 100) // 100)
        else:
            typ = "chargeback"
            adj_minor = amt
        adj_id = "ADJ%07d" % (n + 1)
        adj_created = _iso(adj_dt)
        adjust_rows.append((adj_id, mid, acq, ccy, typ, -adj_minor / (10 ** exp), 0.0, "posted",
                            txn_id, adj_created, adj_created[:10]))
        updated_status[pi] = "refunded" if is_refund else "chargeback"

    final_pay_rows = []
    for i, (txn_id, mid, acq, ccy, typ, amount, fee, status, orig, created, bdate) in enumerate(pay_rows):
        final_pay_rows.append((txn_id, mid, acq, ccy, typ, amount, fee, updated_status.get(i, status),
                               orig, created, bdate))
    conn.executemany(
        "INSERT INTO txn(txn_id, merchant_id, acquirer_id, currency, type, amount, fee, status, original_txn_id, created_at, business_date) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)", final_pay_rows + adjust_rows)

    # v2 settlement imports: first days, inserted twice to exhibit the duplicate bug.
    srows = []
    for day_i in range(min(10, days)):
        day = (WINDOW_START + timedelta(days=day_i)).isoformat()
        for acq in (1, 2, 3):
            for ccy in ("USD", "EUR", "GBP", "JPY"):
                rows = conn.execute(
                    "SELECT amount, fee FROM txn WHERE acquirer_id=? AND currency=? AND business_date=?",
                    (acq, ccy, day)).fetchall()
                if rows:
                    gross = sum(r[0] for r in rows)
                    fees = sum(r[1] for r in rows)
                    for batch in ("v2-initial", "v2-reimport"):
                        srows.append((acq, day, "daily", ccy, gross, fees, gross - fees, batch))
    conn.executemany(
        "INSERT INTO settlement(acquirer_id, business_date, cycle, currency, gross, fees, net, import_batch) VALUES(?,?,?,?,?,?,?,?)",
        srows)
    conn.commit()
    stats = {
        "ok": True,
        "seed": seed,
        "days": days,
        "merchants": merchants,
        "acquirers": 3,
        "currencies": 4,
        "payments": len(final_pay_rows),
        "adjustments": len(adjust_rows),
        "transactions": len(final_pay_rows) + len(adjust_rows),
        "refunds": len([r for r in adjust_rows if r[4] == "refund"]),
        "chargebacks": len([r for r in adjust_rows if r[4] == "chargeback"]),
        "fee_plan_versions": len(FEE_PLANS),
        "opening_rows": len(opening_rows),
        "legacy_settlement_rows": len(srows),
        "db": os.path.abspath(db_path),
    }
    conn.close()
    h = hashlib.sha256()
    with open(db_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    stats["db_sha256"] = h.hexdigest()
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description="Generate the synthetic VelaPay v2 dataset")
    ap.add_argument("--db", required=True)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS)
    ap.add_argument("--merchants", type=int, default=DEFAULT_MERCHANTS)
    ap.add_argument("--payments", type=int, default=DEFAULT_PAYMENTS)
    ap.add_argument("--adjustments", type=int, default=DEFAULT_ADJUSTMENTS)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    stats = generate(args.db, args.seed, args.days, args.merchants, args.payments, args.adjustments)
    if not args.quiet:
        print(json.dumps(stats, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
