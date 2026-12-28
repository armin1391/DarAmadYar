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
    referrer_id: Optional[int] = None,
    invite_reward: int = 0,
) -> dict:
    """ثبت اتمیک کاربر؛ پاداش فقط برای ثبت‌نام واقعاً جدید پرداخت می‌شود."""
    user_id = int(user_id)
    reward_paid = False
    valid_referrer = None

    with connect() as conn:
        existing = conn.execute(
            "SELECT user_id FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()

        if existing:
            conn.execute(
                "UPDATE users SET first_name = ?, username = ? WHERE user_id = ?",
                (first_name or "", username, user_id),
            )
            return {"is_new": False, "reward_paid": False, "referrer_id": None}

        if referrer_id is not None:
            referrer_id = int(referrer_id)
            if referrer_id != user_id:
                referrer = conn.execute(
                    "SELECT user_id FROM users WHERE user_id = ?", (referrer_id,)
                ).fetchone()
                if referrer:
                    valid_referrer = referrer_id

        conn.execute(
            """
            INSERT INTO users (user_id, first_name, username, invited_by)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, first_name or "", username, valid_referrer),
        )

        if valid_referrer is not None and int(invite_reward) > 0:
            reward = int(invite_reward)
            conn.execute(
                "UPDATE users SET wallet_balance = wallet_balance + ? WHERE user_id = ?",
                (reward, valid_referrer),
            )
            conn.execute(
                """
                INSERT INTO wallet_transactions
                (user_id, amount, transaction_type, description)
                VALUES (?, ?, 'invite_reward', ?)
                """,
                (valid_referrer, reward, f"پاداش دعوت کاربر {user_id}"),
            )
            reward_paid = True

    return {
        "is_new": True,
        "reward_paid": reward_paid,
        "referrer_id": valid_referrer,
    }


def get_wallet_balance(user_id: int) -> int:
    with connect() as conn:
        row = conn.execute(
            "SELECT wallet_balance FROM users WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        return int(row["wallet_balance"]) if row else 0


def get_referral_stats(user_id: int) -> dict:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(
                       CASE WHEN EXISTS (
                           SELECT 1 FROM wallet_transactions wt
                           WHERE wt.user_id = ? AND wt.transaction_type = 'invite_reward'
                             AND wt.description = 'پاداش دعوت کاربر ' || users.user_id
                       ) THEN 1 ELSE 0 END
                   ), 0) AS rewarded
            FROM users WHERE invited_by = ?
            """,
            (int(user_id), int(user_id)),
        ).fetchone()
        return {"invited": int(row["total"]), "rewarded": int(row["rewarded"])}


def get_user_count() -> int:
    with connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS total FROM users").fetchone()
        return int(row["total"])
