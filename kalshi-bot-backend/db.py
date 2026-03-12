"""
db.py — SQLite persistence for completed and failed arbitrage trades.
"""

import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

DB_PATH = "trades.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create the trades table if it does not already exist."""
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trades (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker       TEXT    NOT NULL,
                outcome      TEXT    NOT NULL DEFAULT 'complete',
                leg1_price   INTEGER,
                leg2_price   INTEGER,
                contracts    INTEGER,
                cost         REAL,
                profit       REAL,
                roi_pct      REAL,
                notes        TEXT,
                completed_at TEXT    NOT NULL
            )
            """
        )
        # Add new columns to existing DBs that predate this schema
        for col, definition in [
            ("outcome", "TEXT NOT NULL DEFAULT 'complete'"),
            ("notes",   "TEXT"),
        ]:
            try:
                conn.execute(f"ALTER TABLE trades ADD COLUMN {col} {definition}")
            except sqlite3.OperationalError:
                pass  # column already exists

        conn.commit()


def log_trade(
    ticker: str,
    leg1_price: int,
    leg2_price: int,
    contracts: int,
    cost: float,
    profit: float,
    roi_pct: float,
) -> None:
    """Insert a completed (both legs filled) trade record."""
    completed_at = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO trades
                (ticker, outcome, leg1_price, leg2_price, contracts, cost, profit, roi_pct, completed_at)
            VALUES
                (?, 'complete', ?, ?, ?, ?, ?, ?, ?)
            """,
            (ticker, leg1_price, leg2_price, contracts, cost, profit, roi_pct, completed_at),
        )
        conn.commit()


def log_outcome(
    ticker: str,
    outcome: str,
    leg1_price: Optional[int] = None,
    contracts: Optional[int] = None,
    notes: Optional[str] = None,
) -> None:
    """
    Log a non-complete trade outcome so Claude can learn from failures.

    outcome values:
      'leg1_cancelled'   — Leg 1 placed but cancelled/timed out (no fill)
      'no_swing'         — Leg 1 filled but game ended before momentum swing (Leg 2 never placed)
      'leg2_cancelled'   — Leg 2 placed but cancelled/timed out
    """
    completed_at = datetime.now(timezone.utc).isoformat()
    cost = contracts * leg1_price / 100.0 if contracts and leg1_price else None
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO trades
                (ticker, outcome, leg1_price, contracts, cost, profit, roi_pct, notes, completed_at)
            VALUES
                (?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (ticker, outcome, leg1_price, contracts, cost, notes, completed_at),
        )
        conn.commit()


def get_history(limit: int = 50) -> List[Dict[str, Any]]:
    """Return the most recent trades as a list of dicts, newest first."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(row) for row in rows]


def remove_duplicates() -> int:
    """Remove duplicate trades (same ticker, leg1_price, leg2_price, contracts). Keeps oldest."""
    with _connect() as conn:
        # Find duplicates and delete newer copies, keeping the one with lowest id
        result = conn.execute(
            """
            DELETE FROM trades WHERE id NOT IN (
                SELECT MIN(id) FROM trades
                WHERE outcome = 'complete'
                GROUP BY ticker, leg1_price, leg2_price, contracts
            ) AND outcome = 'complete'
            """
        )
        conn.commit()
        return result.rowcount


