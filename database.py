"""The bot's single SQLite database. Money is stored as TEXT so Decimals stay exact."""
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS balances (
    asset TEXT PRIMARY KEY,
    amount TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    client_order_id TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    notional TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('filled', 'rejected')),
    quantity TEXT,
    price TEXT,
    fee TEXT,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS recurring_orders (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    notional TEXT NOT NULL,
    interval_seconds INTEGER NOT NULL CHECK (interval_seconds > 0),
    next_run_at INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    created_at INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    candle_at INTEGER NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('buy', 'sell', 'hold')),
    confidence TEXT NOT NULL,
    rationale TEXT NOT NULL,
    UNIQUE (strategy, symbol, timeframe, candle_at)
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY,
    created_at INTEGER NOT NULL,
    requested_model TEXT NOT NULL,
    served_model TEXT,
    outcome TEXT NOT NULL,
    cost_usd TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS flags (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect(path: str) -> sqlite3.Connection:
    # Autocommit mode: every multi-statement change goes through transaction().
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    """Hold the write lock for the block, so checks and writes can't interleave."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def halt_reason(conn: sqlite3.Connection) -> str | None:
    """Why trading is halted, or None if the kill switch is off."""
    row = conn.execute("SELECT value FROM flags WHERE name = 'halted'").fetchone()
    return row["value"] if row else None


def halt(conn: sqlite3.Connection, reason: str) -> None:
    conn.execute("INSERT OR REPLACE INTO flags (name, value) VALUES ('halted', ?)", (reason,))


def resume(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM flags WHERE name = 'halted'")
