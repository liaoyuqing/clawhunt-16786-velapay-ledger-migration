"""VelaPay v2 database helpers (initial state)."""
import os
import sqlite3

V2_SCHEMA = [
    "CREATE TABLE IF NOT EXISTS schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS currency(code TEXT PRIMARY KEY, exponent INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS acquirer(id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, country TEXT, timezone TEXT, base_currency TEXT)",
    "CREATE TABLE IF NOT EXISTS acquirer_offset(acquirer_id INTEGER NOT NULL, effective_from TEXT NOT NULL, offset_minutes INTEGER NOT NULL, PRIMARY KEY(acquirer_id, effective_from))",
    "CREATE TABLE IF NOT EXISTS acquirer_holiday(acquirer_id INTEGER NOT NULL, day TEXT NOT NULL, name TEXT, PRIMARY KEY(acquirer_id, day))",
    "CREATE TABLE IF NOT EXISTS merchant(id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, acquirer_id INTEGER NOT NULL, country TEXT, currency TEXT NOT NULL, plan_id INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS fee_plan(plan_id INTEGER PRIMARY KEY, acquirer_id INTEGER NOT NULL, version INTEGER NOT NULL, bps INTEGER NOT NULL, fixed_minor INTEGER NOT NULL, effective_from TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS txn(txn_id TEXT PRIMARY KEY, merchant_id INTEGER NOT NULL, acquirer_id INTEGER NOT NULL, currency TEXT NOT NULL, type TEXT NOT NULL CHECK(type IN ('payment','refund','chargeback')), amount REAL NOT NULL, fee REAL NOT NULL, status TEXT NOT NULL, original_txn_id TEXT, created_at TEXT NOT NULL, business_date TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS legacy_opening(merchant_id INTEGER NOT NULL, currency TEXT NOT NULL, amount REAL NOT NULL, PRIMARY KEY(merchant_id, currency))",
    "CREATE TABLE IF NOT EXISTS fx_rate(currency TEXT NOT NULL, rate_date TEXT NOT NULL, rate_usd REAL NOT NULL, PRIMARY KEY(currency, rate_date))",
    "CREATE TABLE IF NOT EXISTS settlement(settlement_id INTEGER PRIMARY KEY AUTOINCREMENT, acquirer_id INTEGER NOT NULL, business_date TEXT NOT NULL, cycle TEXT NOT NULL, currency TEXT NOT NULL, gross REAL NOT NULL, fees REAL NOT NULL, net REAL NOT NULL, import_batch TEXT)",
    "CREATE INDEX IF NOT EXISTS idx_txn_merchant ON txn(merchant_id, currency)",
    "CREATE INDEX IF NOT EXISTS idx_txn_bdate ON txn(business_date)",
    "CREATE INDEX IF NOT EXISTS idx_txn_created ON txn(created_at)",
]


def connect(db_path):
    """Open the database, creating parent directories when needed."""
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def create_schema(conn):
    for stmt in V2_SCHEMA:
        conn.execute(stmt)
    conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES('schema_version', '2')")
    conn.commit()


def schema_version(conn):
    try:
        row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None
