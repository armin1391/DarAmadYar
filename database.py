from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

DB_PATH = Path(__file__).resolve().parent / "data" / "daramadyar.db"


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT NOT NULL DEFAULT '',
                username TEXT,
                wallet_balance INTEGER NOT NULL DEFAULT 0 CHECK(wallet_balance >= 0),
                invited_by INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(invited_by) REFERENCES users(user_id)
            );

            CREATE TABLE IF NOT EXISTS wallet_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                transaction_type TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            );

            CREATE INDEX IF NOT EXISTS idx_wallet_transactions_user
            ON wallet_transactions(user_id, id DESC);
            """
        )


def register_user(
    user_id: int,
    first_name: str = "",
    username: Optional[str] = None,
) -> bool:
    """ثبت کاربر؛ اگر قبلاً وجود داشته باشد اطلاعات پایه‌اش به‌روزرسانی می‌شود."""
    with connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO users (user_id, first_name, username)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                first_name = excluded.first_name,
                username = excluded.username
            """,
            (int(user_id), first_name or "", username),
        )
        return cursor.rowcount > 0


def get_wallet_balance(user_id: int) -> int:
    with connect() as conn:
        row = conn.execute(
            "SELECT wallet_balance FROM users WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        return int(row["wallet_balance"]) if row else 0


def get_user_count() -> int:
    with connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS total FROM users").fetchone()
        return int(row["total"])
