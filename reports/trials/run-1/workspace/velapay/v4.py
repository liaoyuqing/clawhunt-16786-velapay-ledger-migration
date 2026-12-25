"""VelaPay v4: append-only double-entry event ledger (stdlib + sqlite3 only).

The v2 modules (db.py, seed.py, legacy.py) stay untouched.  This module adds
the v4 objects and commands.  All money is integer minor units; all business
rules use the reference data in the database, never the host clock.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

V4_VERSION = "4"
OPENING_DATE = "2025-09-30"
ALLOWED_REVALUE = ("EUR", "GBP", "JPY")

# (account, class, normal_side)
ACCOUNTS = [
    ("cash_in_transit", "asset", "debit"),
    ("merchant_payable", "liability", "credit"),
    ("fee_revenue", "income", "credit"),
    ("settlement_payable", "liability", "credit"),
    ("fx_revaluation_reserve", "equity", "credit"),
    ("fx_revaluation_pnl", "income", "credit"),
]

V4_DDL = [
    "CREATE TABLE ledger_account("
    " account TEXT PRIMARY KEY, class TEXT NOT NULL, normal_side TEXT NOT NULL)",
    "CREATE TABLE ledger_entry("
    " entry_id TEXT PRIMARY KEY, kind TEXT NOT NULL, entry_date TEXT NOT NULL,"
    " business_date TEXT NOT NULL, acquirer_id INTEGER, merchant_id INTEGER,"
    " currency TEXT, original_txn_id TEXT, recorded_at TEXT NOT NULL)",
    "CREATE TABLE ledger_line("
    " line_id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " entry_id TEXT REFERENCES ledger_entry(entry_id),"
    " account TEXT, amount_minor INTEGER NOT NULL)",
    "CREATE TABLE settlement_batch("
    " batch_id TEXT PRIMARY KEY, acquirer_id INTEGER NOT NULL,"
    " business_date TEXT NOT NULL, cycle TEXT NOT NULL, payout_date TEXT NOT NULL,"
    " created_at TEXT NOT NULL, UNIQUE(acquirer_id, business_date, cycle))",
    "CREATE TABLE settlement_line("
    " batch_id TEXT NOT NULL, merchant_id INTEGER NOT NULL, currency TEXT NOT NULL,"
    " gross_minor INTEGER NOT NULL, fee_minor INTEGER NOT NULL,"
    " net_minor INTEGER NOT NULL, PRIMARY KEY(batch_id, merchant_id, currency))",
    "CREATE TABLE conversion_diff("
    " merchant_id INTEGER NOT NULL, currency TEXT NOT NULL,"
    " legacy_balance_minor INTEGER NOT NULL, adjustment_minor INTEGER NOT NULL,"
    " ledger_balance_minor INTEGER NOT NULL, diff_minor INTEGER NOT NULL,"
    " PRIMARY KEY(merchant_id, currency))",
    "CREATE TABLE fx_revaluation("
    " reval_id TEXT PRIMARY KEY, currency TEXT NOT NULL, rate_date TEXT NOT NULL,"
    " prev_rate TEXT NOT NULL, new_rate TEXT NOT NULL, exposure_minor INTEGER NOT NULL,"
    " pnl_usd_minor INTEGER NOT NULL, entry_id TEXT)",
    "CREATE TABLE migration_stats(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE INDEX idx_ledger_entry_bdate ON ledger_entry(acquirer_id, business_date, kind)",
    "CREATE INDEX idx_ledger_entry_merchant ON ledger_entry(merchant_id, currency)",
    "CREATE INDEX idx_ledger_entry_date ON ledger_entry(entry_date)",
    "CREATE INDEX idx_ledger_entry_original ON ledger_entry(original_txn_id)",
    "CREATE INDEX idx_ledger_line_entry ON ledger_line(entry_id)",
    "CREATE INDEX idx_ledger_line_account ON ledger_line(account)",
    "CREATE INDEX idx_settlement_batch_date ON settlement_batch(acquirer_id, business_date)",
    "CREATE INDEX idx_fx_revaluation_date ON fx_revaluation(currency, rate_date)",
    "CREATE TRIGGER trg_ledger_entry_no_update BEFORE UPDATE ON ledger_entry "
    "BEGIN SELECT RAISE(ABORT, 'ledger_entry is append-only'); END",
    "CREATE TRIGGER trg_ledger_entry_no_delete BEFORE DELETE ON ledger_entry "
    "BEGIN SELECT RAISE(ABORT, 'ledger_entry is append-only'); END",
    "CREATE TRIGGER trg_ledger_line_no_update BEFORE UPDATE ON ledger_line "
    "BEGIN SELECT RAISE(ABORT, 'ledger_line is append-only'); END",
    "CREATE TRIGGER trg_ledger_line_no_delete BEFORE DELETE ON ledger_line "
    "BEGIN SELECT RAISE(ABORT, 'ledger_line is append-only'); END",
]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------------------
# small helpers: dates, timestamps, decimal money
# ---------------------------------------------------------------------------

def _valid_date(value, field="date"):
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValueError("invalid %s (expected YYYY-MM-DD): %r" % (field, value))
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError("invalid %s: %r" % (field, value))


def _parse_iso(value, field="timestamp"):
    """Parse an ISO timestamp (naive is UTC) into a naive UTC datetime.

    Timestamp-only values are accepted as midnight for effective_from rows.
    """
    if not isinstance(value, str):
        raise ValueError("invalid %s: %r" % (field, value))
    s = value.strip()
    if not s:
        raise ValueError("invalid %s: empty" % field)
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError("invalid %s: %r" % (field, value))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _event_timestamp(value):
    """created_at must carry a clock time (v2 style ...T..:..:..Z or ISO)."""
    if not isinstance(value, str) or ("T" not in value and " " not in value):
        raise ValueError("invalid created_at: %r" % (value,))
    return _parse_iso(value, "created_at")


def _fmt_ts(dt):
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S") + (".%06dZ" % dt.microsecond)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_minor(value, exponent, field="amount"):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("invalid %s: %r" % (field, value))
    if not d.is_finite():
        raise ValueError("invalid %s: %r" % (field, value))
    with localcontext() as ctx:
        ctx.prec = 60
        q = (d * (Decimal(10) ** int(exponent))).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return int(q)


def _parse_positive_amount(value, field="amount"):
    if value is None or isinstance(value, bool):
        raise ValueError("invalid %s: %r" % (field, value))
    if not isinstance(value, (str, int, float)):
        raise ValueError("invalid %s: %r" % (field, value))
    s = str(value).strip()
    if not s:
        raise ValueError("invalid %s: empty" % field)
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError("invalid %s: %r" % (field, value))
    if not d.is_finite() or d <= 0:
        raise ValueError("invalid %s (must be a positive decimal): %r" % (field, value))
    return d


def _canonical_decimal(d):
    if not isinstance(d, Decimal):
        d = Decimal(str(d))
    s = format(d.normalize(), "f")
    if s == "-0":
        s = "0"
    return s


def _parse_rate(value):
    if value is None or isinstance(value, bool):
        raise ValueError("invalid rate: %r" % (value,))
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError("invalid rate: %r" % (value,))
    if not d.is_finite() or d <= 0:
        raise ValueError("invalid rate (must be a positive decimal): %r" % (value,))
    try:
        f = float(d)
    except (OverflowError, ValueError):
        raise ValueError("invalid rate: out of range")
    if not math.isfinite(f):
        raise ValueError("invalid rate: out of range")
    return d, f


def _schema_version(conn):
    try:
        row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def _require_v4(conn):
    version = _schema_version(conn)
    if version != V4_VERSION:
        raise ValueError("database is not migrated to v4 (schema_version=%s)" % (version,))
    return version


# ---------------------------------------------------------------------------
# calendar and fee helpers
# ---------------------------------------------------------------------------

class Calendar:
    """Reference-data calendar / fee rules loaded from the database."""

    def __init__(self, conn):
        self.exponents = {}
        for r in conn.execute("SELECT code, exponent FROM currency"):
            self.exponents[r[0]] = int(r[1])

        self.offsets = {}
        for r in conn.execute(
            "SELECT acquirer_id, effective_from, offset_minutes FROM acquirer_offset"
        ):
            acq = int(r[0])
            eff = _parse_iso(r[1], "acquirer_offset.effective_from")
            self.offsets.setdefault(acq, []).append((eff, int(r[2])))
        for rows in self.offsets.values():
            rows.sort(key=lambda x: x[0])

        self.holidays = {}
        for r in conn.execute("SELECT acquirer_id, day FROM acquirer_holiday"):
            try:
                d = date.fromisoformat(str(r[1])[:10])
            except ValueError:
                continue
            self.holidays.setdefault(int(r[0]), set()).add(d)

        self.plans = {}
        for r in conn.execute(
            "SELECT plan_id, acquirer_id, version, bps, fixed_minor, effective_from FROM fee_plan"
        ):
            try:
                effd = date.fromisoformat(str(r[5])[:10])
            except ValueError:
                continue
            self.plans.setdefault(int(r[1]), []).append(
                (effd, int(r[2]), int(r[0]), int(r[3]), int(r[4]))
            )
        for rows in self.plans.values():
            rows.sort(key=lambda x: (x[0], x[1], x[2]))

    def offset_for(self, acquirer_id, dt):
        rows = self.offsets.get(int(acquirer_id)) or []
        if not rows:
            return 0
        chosen = None
        for eff, off in rows:
            if eff <= dt:
                chosen = off
            else:
                break
        if chosen is None:
            # No row is yet "in effect": use the earliest known offset.
            chosen = rows[0][1]
        return chosen

    def business_date_dt(self, acquirer_id, dt):
        off = self.offset_for(acquirer_id, dt)
        d = (dt + timedelta(minutes=off)).date()
        hols = self.holidays.get(int(acquirer_id), ())
        while d.weekday() >= 5 or d in hols:
            d -= timedelta(days=1)
        return d

    def business_date(self, acquirer_id, created_at):
        if isinstance(created_at, str):
            dt = _parse_iso(created_at, "created_at")
        else:
            dt = created_at
        return self.business_date_dt(acquirer_id, dt).isoformat()

    def next_business_day(self, acquirer_id, day):
        d = date.fromisoformat(day) + timedelta(days=1)
        hols = self.holidays.get(int(acquirer_id), set())
        while d.weekday() >= 5 or d in hols:
            d += timedelta(days=1)
        return d.isoformat()

    def fee_minor(self, acquirer_id, business_date, amount_minor):
        rows = self.plans.get(int(acquirer_id)) or []
        bd = date.fromisoformat(business_date) if isinstance(business_date, str) else business_date
        chosen = None
        for p in rows:
            if p[0] <= bd:
                chosen = p
            else:
                break
        if chosen is None:
            raise ValueError(
                "no fee plan for acquirer %s on or before %s" % (acquirer_id, business_date)
            )
        bps, fixed = chosen[3], chosen[4]
        return (int(amount_minor) * bps + 5000) // 10000 + fixed


# ---------------------------------------------------------------------------
# migrate v2 -> v4
# ---------------------------------------------------------------------------

def _already_migrated_result(conn):
    stats = {}
    try:
        for k, v in conn.execute("SELECT key, value FROM migration_stats"):
            stats[str(k)] = v
    except sqlite3.Error:
        pass

    def _int(k):
        try:
            return int(stats.get(k, 0))
        except (TypeError, ValueError):
            return 0

    md = None
    try:
        row = conn.execute("SELECT value FROM schema_meta WHERE key='migration_date'").fetchone()
        md = row[0] if row else None
    except sqlite3.Error:
        pass
    return {
        "ok": True,
        "already_migrated": True,
        "entries": _int("entries"),
        "lines": _int("lines"),
        "migrated_transactions": _int("migrated_transactions"),
        "adjustment_transactions": _int("adjustment_transactions"),
        "opening_entries": _int("opening_entries"),
        "migration_date": md,
    }


def migrate(conn, migration_date=None):
    """Create the v4 objects and replay all v2 history in one transaction."""
    version = _schema_version(conn)
    if version == V4_VERSION:
        return _already_migrated_result(conn)
    if version != "2":
        raise ValueError("invalid schema version: %r (expected '2' or '4')" % (version,))

    txn_count = int(conn.execute("SELECT COUNT(*) FROM txn").fetchone()[0])
    if txn_count == 0:
        raise ValueError("cannot migrate an empty v2 database: no transactions")
    if migration_date is None:
        latest = conn.execute("SELECT MAX(created_at) FROM txn").fetchone()[0]
        try:
            latest_day = date.fromisoformat(str(latest)[:10])
        except ValueError:
            raise ValueError("cannot determine migration date from txn.created_at: %r" % (latest,))
        migration_date = (latest_day + timedelta(days=1)).isoformat()
    else:
        migration_date = _valid_date(migration_date, "migration_date")

    calendar = Calendar(conn)
    merchants = {}
    for r in conn.execute("SELECT id, acquirer_id, currency FROM merchant"):
        merchants[int(r[0])] = (int(r[1]), r[2])

    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        for stmt in V4_DDL:
            conn.execute(stmt)
        conn.executemany(
            "INSERT INTO ledger_account(account, class, normal_side) VALUES(?,?,?)", ACCOUNTS
        )

        recorded_at = migration_date + "T00:00:00Z"
        legacy = {}
        adjust = {}
        entry_rows = []
        line_rows = []
        entries_count = 0
        lines_count = 0
        opening_entries = 0
        adjustment_transactions = 0

        def flush():
            if entry_rows:
                conn.executemany(
                    "INSERT INTO ledger_entry(entry_id, kind, entry_date, business_date,"
                    " acquirer_id, merchant_id, currency, original_txn_id, recorded_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    entry_rows,
                )
                conn.executemany(
                    "INSERT INTO ledger_line(entry_id, account, amount_minor) VALUES(?,?,?)",
                    line_rows,
                )
                entry_rows.clear()
                line_rows.clear()

        # Openings.  Zero-minor openings are skipped (and not counted).
        for r in conn.execute(
            "SELECT merchant_id, currency, amount FROM legacy_opening ORDER BY merchant_id, currency"
        ):
            mid = int(r[0])
            ccy = r[1]
            exp = calendar.exponents.get(ccy)
            if exp is None:
                raise ValueError("unknown currency in legacy_opening: %r" % (ccy,))
            amount_minor = _to_minor(r[2], exp, "legacy_opening.amount")
            key = (mid, ccy)
            legacy.setdefault(key, 0)
            adjust.setdefault(key, 0)
            if amount_minor == 0:
                continue
            if mid not in merchants:
                raise ValueError("legacy_opening references unknown merchant %s" % mid)
            acq = merchants[mid][0]
            eid = "v2:opening:%d:%s" % (mid, ccy)
            entry_rows.append(
                (eid, "opening", OPENING_DATE, OPENING_DATE, acq, mid, ccy, None, recorded_at)
            )
            line_rows.append((eid, "cash_in_transit", amount_minor))
            line_rows.append((eid, "merchant_payable", -amount_minor))
            legacy[key] += amount_minor
            entries_count += 1
            lines_count += 2
            opening_entries += 1
            if len(entry_rows) >= 2000:
                flush()

        # Every txn row, ordered by created_at, txn_id.
        cursor = conn.execute(
            "SELECT txn_id, merchant_id, acquirer_id, currency, type, amount, fee,"
            " original_txn_id, created_at FROM txn ORDER BY created_at, txn_id"
        )
        for r in cursor:
            txn_id = r[0]
            mid = int(r[1])
            acq = int(r[2])
            ccy = r[3]
            kind = r[4]
            exp = calendar.exponents.get(ccy)
            if exp is None:
                raise ValueError("unknown currency in txn %s: %r" % (txn_id, ccy))
            amount_minor = _to_minor(r[5], exp, "txn.amount")
            fee_v2_minor = _to_minor(r[6], exp, "txn.fee")
            dt = _parse_iso(r[8], "txn.created_at")
            entry_date = dt.date().isoformat()
            bdate = calendar.business_date_dt(acq, dt).isoformat()
            eid = "v2:txn:" + str(txn_id)
            key = (mid, ccy)
            legacy.setdefault(key, 0)
            adjust.setdefault(key, 0)
            if kind == "payment":
                fee_v4 = calendar.fee_minor(acq, bdate, amount_minor)
                entry_rows.append(
                    (eid, kind, entry_date, bdate, acq, mid, ccy, r[7], recorded_at)
                )
                line_rows.append((eid, "cash_in_transit", amount_minor))
                line_rows.append((eid, "merchant_payable", -(amount_minor - fee_v4)))
                line_rows.append((eid, "fee_revenue", -fee_v4))
                legacy[key] += amount_minor - fee_v2_minor
                adjust[key] += fee_v2_minor - fee_v4
                lines_count += 3
            elif kind in ("refund", "chargeback"):
                entry_rows.append(
                    (eid, kind, entry_date, bdate, acq, mid, ccy, r[7], recorded_at)
                )
                line_rows.append((eid, "merchant_payable", -amount_minor))
                line_rows.append((eid, "cash_in_transit", amount_minor))
                legacy[key] += amount_minor
                adjustment_transactions += 1
                lines_count += 2
            else:
                raise ValueError("unsupported txn type in %s: %r" % (txn_id, kind))
            entries_count += 1
            if len(entry_rows) >= 2000:
                flush()
        flush()

        # Conversion bridge.  The credit balance carried by merchant_payable
        # is the negation of the signed merchant_payable line sum.
        actual = {}
        for r in conn.execute(
            "SELECT e.merchant_id, e.currency, -SUM(l.amount_minor)"
            " FROM ledger_line l JOIN ledger_entry e ON e.entry_id = l.entry_id"
            " WHERE l.account='merchant_payable' AND e.merchant_id IS NOT NULL"
            " GROUP BY e.merchant_id, e.currency"
        ):
            actual[(int(r[0]), r[1])] = int(r[2] or 0)

        keys = sorted(set(legacy) | set(adjust) | set(actual), key=lambda k: (k[0], k[1]))
        bridge_rows = []
        for key in keys:
            mid, ccy = key
            leg = int(legacy.get(key, 0))
            adj = int(adjust.get(key, 0))
            expected = leg + adj
            ledger_balance = int(actual.get(key, 0))
            diff = ledger_balance - expected
            if diff != 0:
                raise ValueError(
                    "conversion bridge mismatch for merchant %s %s: ledger %s != expected %s"
                    % (mid, ccy, ledger_balance, expected)
                )
            bridge_rows.append((mid, ccy, leg, adj, expected, diff))
        conn.executemany(
            "INSERT INTO conversion_diff(merchant_id, currency, legacy_balance_minor,"
            " adjustment_minor, ledger_balance_minor, diff_minor) VALUES(?,?,?,?,?,?)",
            bridge_rows,
        )

        stats = [
            ("entries", entries_count),
            ("lines", lines_count),
            ("migrated_transactions", txn_count),
            ("adjustment_transactions", adjustment_transactions),
            ("opening_entries", opening_entries),
        ]
        conn.executemany(
            "INSERT INTO migration_stats(key, value) VALUES(?,?)",
            [(k, str(v)) for k, v in stats],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES(?,?)",
            [("schema_version", V4_VERSION), ("migration_date", migration_date)],
        )
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise

    return {
        "ok": True,
        "already_migrated": False,
        "entries": entries_count,
        "lines": lines_count,
        "migrated_transactions": txn_count,
        "adjustment_transactions": adjustment_transactions,
        "opening_entries": opening_entries,
        "migration_date": migration_date,
    }


# ---------------------------------------------------------------------------
# settlement
# ---------------------------------------------------------------------------

def _ledger_aggregates(conn, acquirer_id, business_date):
    rows = conn.execute(
        "SELECT e.merchant_id, e.currency,"
        " SUM(CASE WHEN l.account='cash_in_transit' THEN l.amount_minor ELSE 0 END),"
        " -SUM(CASE WHEN l.account='fee_revenue' THEN l.amount_minor ELSE 0 END)"
        " FROM ledger_entry e JOIN ledger_line l ON l.entry_id = e.entry_id"
        " WHERE e.acquirer_id=? AND e.business_date=?"
        "   AND e.kind IN ('payment','refund','chargeback') AND e.merchant_id IS NOT NULL"
        " GROUP BY e.merchant_id, e.currency ORDER BY e.merchant_id, e.currency",
        (acquirer_id, business_date),
    ).fetchall()
    out = {}
    for r in rows:
        gross = int(r[2] or 0)
        fee = int(r[3] or 0)
        out[(int(r[0]), r[1])] = (gross, fee, gross - fee)
    return out


def _settlement_lines_out(conn, batch_id):
    rows = conn.execute(
        "SELECT merchant_id, currency, gross_minor, fee_minor, net_minor"
        " FROM settlement_line WHERE batch_id=? ORDER BY merchant_id, currency",
        (batch_id,),
    ).fetchall()
    return [
        {
            "merchant_id": int(r[0]),
            "currency": r[1],
            "gross_minor": int(r[2]),
            "fee_minor": int(r[3]),
            "net_minor": int(r[4]),
        }
        for r in rows
    ]


def settle(conn, acquirer_id, business_date, cycle):
    _require_v4(conn)
    try:
        acq_id = int(acquirer_id)
    except (TypeError, ValueError):
        raise ValueError("invalid acquirer id: %r" % (acquirer_id,))
    if conn.execute("SELECT 1 FROM acquirer WHERE id=?", (acq_id,)).fetchone() is None:
        raise ValueError("unknown acquirer: %s" % acquirer_id)
    business_date = _valid_date(business_date, "business date")
    if cycle is None:
        raise ValueError("cycle is required")
    cycle = str(cycle)
    if not cycle.strip():
        raise ValueError("cycle must not be empty")

    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            "SELECT batch_id, payout_date FROM settlement_batch"
            " WHERE acquirer_id=? AND business_date=? AND cycle=?",
            (acq_id, business_date, cycle),
        ).fetchone()
        if existing is not None:
            batch_id = existing[0]
            payout_date = existing[1]
            lines = _settlement_lines_out(conn, batch_id)
            conn.execute("COMMIT")
            return {
                "ok": True,
                "batch_id": batch_id,
                "acquirer_id": acq_id,
                "business_date": business_date,
                "cycle": cycle,
                "payout_date": payout_date,
                "created": False,
                "lines": lines,
            }

        calendar = Calendar(conn)
        payout_date = calendar.next_business_day(acq_id, business_date)
        batch_id = "B-%d-%s-%s" % (acq_id, business_date, cycle)
        created_at = business_date + "T00:00:00Z"
        groups = _ledger_aggregates(conn, acq_id, business_date)

        conn.execute(
            "INSERT INTO settlement_batch(batch_id, acquirer_id, business_date, cycle,"
            " payout_date, created_at) VALUES(?,?,?,?,?,?)",
            (batch_id, acq_id, business_date, cycle, payout_date, created_at),
        )
        line_values = []
        lines = []
        for (mid, ccy), (gross, fee, net) in sorted(groups.items()):
            line_values.append((batch_id, mid, ccy, gross, fee, net))
            lines.append(
                {
                    "merchant_id": mid,
                    "currency": ccy,
                    "gross_minor": gross,
                    "fee_minor": fee,
                    "net_minor": net,
                }
            )
        conn.executemany(
            "INSERT INTO settlement_line(batch_id, merchant_id, currency, gross_minor,"
            " fee_minor, net_minor) VALUES(?,?,?,?,?,?)",
            line_values,
        )

        for (mid, ccy), (gross, fee, net) in sorted(groups.items()):
            if net == 0:
                continue
            eid = "settlement:%s:%d:%s" % (batch_id, mid, ccy)
            conn.execute(
                "INSERT INTO ledger_entry(entry_id, kind, entry_date, business_date,"
                " acquirer_id, merchant_id, currency, original_txn_id, recorded_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (eid, "settlement", business_date, business_date, acq_id, mid, ccy, None, created_at),
            )
            conn.executemany(
                "INSERT INTO ledger_line(entry_id, account, amount_minor) VALUES(?,?,?)",
                [(eid, "merchant_payable", net), (eid, "settlement_payable", -net)],
            )
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise

    return {
        "ok": True,
        "batch_id": batch_id,
        "acquirer_id": acq_id,
        "business_date": business_date,
        "cycle": cycle,
        "payout_date": payout_date,
        "created": True,
        "lines": lines,
    }


# ---------------------------------------------------------------------------
# FX revaluation
# ---------------------------------------------------------------------------

def revalue(conn, rate_date, currency, rate):
    _require_v4(conn)
    rate_date = _valid_date(rate_date, "rate date")
    ccy = str(currency)
    if ccy == "USD":
        raise ValueError("cannot revalue USD: it is the base currency")
    if ccy not in ALLOWED_REVALUE:
        raise ValueError("unsupported currency: %s" % ccy)
    rate_dec, rate_float = _parse_rate(rate)
    new_rate = _canonical_decimal(rate_dec)

    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        exp_row = conn.execute("SELECT exponent FROM currency WHERE code=?", (ccy,)).fetchone()
        if exp_row is None:
            raise ValueError("unknown currency: %s" % ccy)
        exp = int(exp_row[0])

        row = conn.execute(
            "SELECT rate_usd FROM fx_rate WHERE currency=? AND rate_date=?", (ccy, rate_date)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT rate_usd FROM fx_rate WHERE currency=? AND rate_date<?"
                " ORDER BY rate_date DESC LIMIT 1",
                (ccy, rate_date),
            ).fetchone()
            if row is None:
                raise ValueError("no previous fx rate for %s on or before %s" % (ccy, rate_date))
        prev_dec = Decimal(str(row[0]))
        if not prev_dec.is_finite() or prev_dec <= 0:
            raise ValueError("invalid previous fx rate for %s on %s" % (ccy, rate_date))
        prev_str = _canonical_decimal(prev_dec)

        exposure = int(
            conn.execute(
                "SELECT COALESCE(-SUM(l.amount_minor), 0) FROM ledger_line l"
                " JOIN ledger_entry e ON e.entry_id = l.entry_id"
                " WHERE l.account='merchant_payable' AND e.currency=? AND e.entry_date <= ?",
                (ccy, rate_date),
            ).fetchone()[0]
            or 0
        )

        if prev_str == new_rate:
            conn.execute("COMMIT")
            return {
                "ok": True,
                "created": False,
                "entry_id": None,
                "currency": ccy,
                "rate_date": rate_date,
                "prev_rate": prev_str,
                "new_rate": new_rate,
                "exposure_minor": exposure,
                "pnl_usd_minor": 0,
            }

        with localcontext() as ctx:
            ctx.prec = 60
            factor = Decimal(10) ** (2 - exp)
            old_usd = (Decimal(exposure) * factor * prev_dec).quantize(
                Decimal(1), rounding=ROUND_HALF_UP
            )
            new_usd = (Decimal(exposure) * factor * rate_dec).quantize(
                Decimal(1), rounding=ROUND_HALF_UP
            )
            pnl = int(new_usd - old_usd)

        entry_id = None
        created = False
        if pnl != 0:
            entry_id = "fxrev:%s:%s:%s" % (ccy, rate_date, new_rate)
            if (
                conn.execute("SELECT 1 FROM ledger_entry WHERE entry_id=?", (entry_id,)).fetchone()
                is not None
            ):
                raise ValueError("fx revaluation entry already exists: %s" % entry_id)
            conn.execute(
                "INSERT INTO ledger_entry(entry_id, kind, entry_date, business_date,"
                " acquirer_id, merchant_id, currency, original_txn_id, recorded_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    entry_id,
                    "fx_revaluation",
                    rate_date,
                    rate_date,
                    None,
                    None,
                    ccy,
                    None,
                    rate_date + "T00:00:00Z",
                ),
            )
            conn.executemany(
                "INSERT INTO ledger_line(entry_id, account, amount_minor) VALUES(?,?,?)",
                [
                    (entry_id, "fx_revaluation_reserve", pnl),
                    (entry_id, "fx_revaluation_pnl", -pnl),
                ],
            )
            created = True

        conn.execute(
            "INSERT INTO fx_rate(currency, rate_date, rate_usd) VALUES(?,?,?)"
            " ON CONFLICT(currency, rate_date) DO UPDATE SET rate_usd=excluded.rate_usd",
            (ccy, rate_date, rate_float),
        )
        reval_id = "fxrev:%s:%s" % (ccy, rate_date)
        conn.execute(
            "INSERT INTO fx_revaluation(reval_id, currency, rate_date, prev_rate, new_rate,"
            " exposure_minor, pnl_usd_minor, entry_id) VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(reval_id) DO UPDATE SET currency=excluded.currency,"
            " rate_date=excluded.rate_date, prev_rate=excluded.prev_rate,"
            " new_rate=excluded.new_rate, exposure_minor=excluded.exposure_minor,"
            " pnl_usd_minor=excluded.pnl_usd_minor, entry_id=excluded.entry_id",
            (reval_id, ccy, rate_date, prev_str, new_rate, exposure, pnl, entry_id),
        )
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise

    return {
        "ok": True,
        "created": created,
        "entry_id": entry_id,
        "currency": ccy,
        "rate_date": rate_date,
        "prev_rate": prev_str,
        "new_rate": new_rate,
        "exposure_minor": exposure,
        "pnl_usd_minor": pnl,
    }


# ---------------------------------------------------------------------------
# ingest NDJSON events
# ---------------------------------------------------------------------------

def ingest(conn, events_file):
    _require_v4(conn)
    try:
        with open(events_file, "r", encoding="utf-8-sig") as fh:
            raw_lines = fh.readlines()
    except OSError as exc:
        raise ValueError("cannot read events file: %s" % exc)

    parsed = []
    for lineno, raw in enumerate(raw_lines, 1):
        text = raw.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except ValueError as exc:
            raise ValueError("events line %d: invalid JSON: %s" % (lineno, exc))
        if not isinstance(obj, dict):
            raise ValueError("events line %d: event must be a JSON object" % lineno)
        parsed.append((lineno, obj))

    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        calendar = Calendar(conn)
        ingested = 0
        skipped = 0
        for lineno, obj in parsed:
            def fail(message):
                raise ValueError("events line %d: %s" % (lineno, message))

            raw_eid = obj.get("event_id")
            if raw_eid is None or isinstance(raw_eid, (bool, dict, list)):
                fail("missing or invalid event_id")
            eid_raw = str(raw_eid)
            if not eid_raw.strip():
                fail("missing or invalid event_id")
            entry_id = "evt:" + eid_raw
            if (
                conn.execute("SELECT 1 FROM ledger_entry WHERE entry_id=?", (entry_id,)).fetchone()
                is not None
            ):
                skipped += 1
                continue

            typ = obj.get("type")
            if typ not in ("payment", "refund"):
                fail("invalid type: %r (expected payment or refund)" % (typ,))
            dt = _event_timestamp(obj.get("created_at"))
            entry_date = dt.date().isoformat()
            recorded_at = _fmt_ts(dt)

            if typ == "payment":
                mid_raw = obj.get("merchant_id")
                if isinstance(mid_raw, bool) or mid_raw is None:
                    fail("missing or invalid merchant_id")
                try:
                    mid = int(mid_raw)
                except (TypeError, ValueError):
                    fail("invalid merchant_id: %r" % (mid_raw,))
                mrow = conn.execute(
                    "SELECT id, acquirer_id, currency FROM merchant WHERE id=?", (mid,)
                ).fetchone()
                if mrow is None:
                    fail("unknown merchant_id: %s" % mid)
                acq = int(mrow[1])
                ccy = mrow[2]
                if "currency" in obj and obj.get("currency") is not None:
                    if obj.get("currency") != ccy:
                        fail("currency %r does not match merchant currency %r" % (obj.get("currency"), ccy))
                amount_dec = _parse_positive_amount(obj.get("amount"), "amount")
                exp = calendar.exponents.get(ccy)
                if exp is None:
                    fail("unknown currency for merchant: %r" % (ccy,))
                amount_minor = _to_minor(amount_dec, exp, "amount")
                if amount_minor <= 0:
                    fail("amount rounds to zero minor units: %r" % (obj.get("amount"),))
                bdate = calendar.business_date_dt(acq, dt).isoformat()
                fee = calendar.fee_minor(acq, bdate, amount_minor)
                lines = [
                    (entry_id, "cash_in_transit", amount_minor),
                    (entry_id, "merchant_payable", -(amount_minor - fee)),
                    (entry_id, "fee_revenue", -fee),
                ]
                values = (
                    entry_id,
                    "payment",
                    entry_date,
                    bdate,
                    acq,
                    mid,
                    ccy,
                    None,
                    recorded_at,
                )
            else:
                original = obj.get("original_txn_id")
                if not isinstance(original, str) or not original:
                    fail("missing or invalid original_txn_id")
                prow = conn.execute(
                    "SELECT merchant_id, acquirer_id, currency, type, amount"
                    " FROM txn WHERE txn_id=?",
                    (original,),
                ).fetchone()
                if prow is None:
                    fail("unknown original_txn_id: %s" % original)
                if prow[3] != "payment":
                    fail("original_txn_id is not a payment: %s" % original)
                mid = int(prow[0])
                acq = int(prow[1])
                ccy = prow[2]
                exp = calendar.exponents.get(ccy)
                if exp is None:
                    fail("unknown currency for original payment: %r" % (ccy,))
                payment_minor = _to_minor(prow[4], exp, "original payment amount")
                amount_dec = _parse_positive_amount(obj.get("amount"), "amount")
                amount_minor = _to_minor(amount_dec, exp, "amount")
                if amount_minor <= 0 or amount_minor > payment_minor:
                    fail(
                        "refund amount %s minor out of range (payment minor %s)"
                        % (amount_minor, payment_minor)
                    )
                bdate = calendar.business_date_dt(acq, dt).isoformat()
                lines = [
                    (entry_id, "merchant_payable", amount_minor),
                    (entry_id, "cash_in_transit", -amount_minor),
                ]
                values = (
                    entry_id,
                    "refund",
                    entry_date,
                    bdate,
                    acq,
                    mid,
                    ccy,
                    original,
                    recorded_at,
                )

            conn.execute(
                "INSERT INTO ledger_entry(entry_id, kind, entry_date, business_date,"
                " acquirer_id, merchant_id, currency, original_txn_id, recorded_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                values,
            )
            conn.executemany(
                "INSERT INTO ledger_line(entry_id, account, amount_minor) VALUES(?,?,?)", lines
            )
            ingested += 1

        total_entries = int(conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0])
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise

    return {
        "ok": True,
        "ingested": ingested,
        "skipped": skipped,
        "entries": ingested,
        "total_entries": total_entries,
    }


# ---------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------

def trial_balance(conn):
    _require_v4(conn)
    rows = conn.execute(
        "SELECT l.account, e.currency,"
        " SUM(CASE WHEN l.amount_minor > 0 THEN l.amount_minor ELSE 0 END),"
        " SUM(CASE WHEN l.amount_minor < 0 THEN -l.amount_minor ELSE 0 END),"
        " SUM(l.amount_minor)"
        " FROM ledger_line l JOIN ledger_entry e ON e.entry_id = l.entry_id"
        " GROUP BY l.account, e.currency ORDER BY l.account, e.currency"
    ).fetchall()
    accounts = []
    totals = {}
    for r in rows:
        account = r[0]
        ccy = r[1]
        debit = int(r[2] or 0)
        credit = int(r[3] or 0)
        balance = int(r[4] or 0)
        accounts.append(
            {
                "account": account,
                "currency": ccy,
                "debit_minor": debit,
                "credit_minor": credit,
                "balance_minor": balance,
            }
        )
        totals[ccy] = totals.get(ccy, 0) + balance
    entry_count = int(conn.execute("SELECT COUNT(*) FROM ledger_entry").fetchone()[0])
    line_count = int(conn.execute("SELECT COUNT(*) FROM ledger_line").fetchone()[0])
    return {
        "ok": True,
        "balanced": all(v == 0 for v in totals.values()),
        "accounts": accounts,
        "currency_totals": totals,
        "entry_count": entry_count,
        "line_count": line_count,
    }


def conversion_diff_report(conn):
    _require_v4(conn)
    rows = conn.execute(
        "SELECT merchant_id, currency, legacy_balance_minor, adjustment_minor,"
        " ledger_balance_minor, diff_minor FROM conversion_diff"
        " ORDER BY merchant_id, currency"
    ).fetchall()
    out = []
    total_abs = 0
    for r in rows:
        diff = int(r[5])
        total_abs += abs(diff)
        out.append(
            {
                "merchant_id": int(r[0]),
                "currency": r[1],
                "legacy_balance_minor": int(r[2]),
                "adjustment_minor": int(r[3]),
                "ledger_balance_minor": int(r[4]),
                "diff_minor": diff,
            }
        )
    return {
        "ok": True,
        "all_zero": all(x["diff_minor"] == 0 for x in out),
        "total_abs_diff_minor": total_abs,
        "row_count": len(out),
        "rows": out,
    }


def _settled_groups(conn, acquirer_id, business_date):
    rows = conn.execute(
        "SELECT sl.merchant_id, sl.currency, SUM(sl.gross_minor), SUM(sl.fee_minor),"
        " SUM(sl.net_minor) FROM settlement_line sl"
        " JOIN settlement_batch sb ON sb.batch_id = sl.batch_id"
        " WHERE sb.acquirer_id=? AND sb.business_date=?"
        " GROUP BY sl.merchant_id, sl.currency",
        (acquirer_id, business_date),
    ).fetchall()
    out = {}
    for r in rows:
        out[(int(r[0]), r[1])] = (int(r[2] or 0), int(r[3] or 0), int(r[4] or 0))
    return out


def reconciliation_report(conn, acquirer_id, business_date):
    _require_v4(conn)
    try:
        acq_id = int(acquirer_id)
    except (TypeError, ValueError):
        raise ValueError("invalid acquirer id: %r" % (acquirer_id,))
    if conn.execute("SELECT 1 FROM acquirer WHERE id=?", (acq_id,)).fetchone() is None:
        raise ValueError("unknown acquirer: %s" % acquirer_id)
    business_date = _valid_date(business_date, "business date")

    ledger = _ledger_aggregates(conn, acq_id, business_date)
    settled = _settled_groups(conn, acq_id, business_date)
    keys = sorted(set(ledger) | set(settled), key=lambda k: (k[0], k[1]))
    rows = []
    for key in keys:
        mid, ccy = key
        lg = ledger.get(key)
        sg = settled.get(key)
        matched = (
            lg is not None
            and sg is not None
            and lg[0] == sg[0]
            and lg[1] == sg[1]
            and lg[2] == sg[2]
        )
        rows.append(
            {
                "merchant_id": mid,
                "currency": ccy,
                "ledger_gross_minor": lg[0] if lg is not None else None,
                "ledger_fee_minor": lg[1] if lg is not None else None,
                "ledger_net_minor": lg[2] if lg is not None else None,
                "settled_gross_minor": sg[0] if sg is not None else None,
                "settled_fee_minor": sg[1] if sg is not None else None,
                "settled_net_minor": sg[2] if sg is not None else None,
                "matched": matched,
            }
        )
    top_matched = bool(rows) and all(r["matched"] for r in rows)
    return {
        "ok": True,
        "acquirer_id": acq_id,
        "business_date": business_date,
        "matched": top_matched,
        "row_count": len(rows),
        "rows": rows,
    }
