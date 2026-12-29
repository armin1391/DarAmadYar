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

            CREATE INDEX IF NOT EXISTS idx_users_invited_by
            ON users(invited_by);

            CREATE TABLE IF NOT EXISTS referral_rewards (
                invited_user_id INTEGER PRIMARY KEY,
                referrer_id INTEGER NOT NULL,
                reward_amount INTEGER NOT NULL CHECK(reward_amount > 0),
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                qualified_at TEXT,
                monitor_until TEXT,
                reversed_at TEXT,
                FOREIGN KEY(invited_user_id) REFERENCES users(user_id),
                FOREIGN KEY(referrer_id) REFERENCES users(user_id)
            );

            CREATE INDEX IF NOT EXISTS idx_referral_rewards_monitor
            ON referral_rewards(status, monitor_until);

            CREATE TABLE IF NOT EXISTS referral_debts (
                referrer_id INTEGER PRIMARY KEY,
                amount INTEGER NOT NULL CHECK(amount > 0),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(referrer_id) REFERENCES users(user_id)
            );

            CREATE TABLE IF NOT EXISTS withdrawal_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0),
                method TEXT NOT NULL,
                card_number TEXT NOT NULL DEFAULT '',
                cardholder TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_by INTEGER,
                reviewed_at TEXT,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            );

            CREATE INDEX IF NOT EXISTS idx_withdrawal_requests_user
            ON withdrawal_requests(user_id, id DESC);

            CREATE TABLE IF NOT EXISTS user_states (
                user_id INTEGER PRIMARY KEY,
                state TEXT NOT NULL,
                data_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );


            CREATE TABLE IF NOT EXISTS sponsor_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                channel_username TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                channel_title TEXT NOT NULL DEFAULT '',
                member_count INTEGER NOT NULL CHECK(member_count BETWEEN 1 AND 1000),
                amount INTEGER NOT NULL CHECK(amount >= 0),
                receipt_file_id TEXT NOT NULL DEFAULT '',
                payment_charge_id TEXT,
                provider_reference TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_by INTEGER,
                reviewed_at TEXT,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            );

            CREATE INDEX IF NOT EXISTS idx_sponsor_orders_user
            ON sponsor_orders(user_id, id DESC);

            CREATE TABLE IF NOT EXISTS required_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                chat_id INTEGER NOT NULL UNIQUE,
                title TEXT NOT NULL DEFAULT '',
                source_order_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS treasury_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                amount INTEGER NOT NULL,
                transaction_type TEXT NOT NULL,
                reference_id TEXT,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_treasury_transaction_reference
            ON treasury_transactions(transaction_type, reference_id)
            WHERE reference_id IS NOT NULL AND reference_id != '';

            CREATE TABLE IF NOT EXISTS treasury_reservations (
                withdrawal_id INTEGER PRIMARY KEY,
                amount INTEGER NOT NULL CHECK(amount > 0),
                status TEXT NOT NULL DEFAULT 'reserved',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(withdrawal_id) REFERENCES withdrawal_requests(id)
            );

            -- درخواست‌های برداشت قدیمی که هنوز در انتظار بررسی‌اند نیز باید رزرو شوند.
            INSERT OR IGNORE INTO treasury_reservations (withdrawal_id, amount, status)
            SELECT id, amount, 'reserved'
            FROM withdrawal_requests
            WHERE status = 'pending';

            """
        )
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(sponsor_orders)").fetchall()}
        if "payment_charge_id" not in columns:
            conn.execute("ALTER TABLE sponsor_orders ADD COLUMN payment_charge_id TEXT")
        if "provider_reference" not in columns:
            conn.execute("ALTER TABLE sponsor_orders ADD COLUMN provider_reference TEXT")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sponsor_orders_payment_charge "
            "ON sponsor_orders(payment_charge_id) WHERE payment_charge_id IS NOT NULL AND payment_charge_id != ''"
        )


def register_user(
    user_id: int,
    first_name: str = "",
    username: Optional[str] = None,
    referrer_id: Optional[int] = None,
    invite_reward: int = 0,
) -> dict:
    """ثبت اتمیک کاربر؛ پاداش دعوت تا تکمیل عضویت کانال‌ها معلق می‌ماند."""
    user_id = int(user_id)
    valid_referrer = None
    referral_created = False

    with connect() as conn:
        existing = conn.execute(
            "SELECT user_id FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()

        if existing:
            conn.execute(
                "UPDATE users SET first_name = ?, username = ? WHERE user_id = ?",
                (first_name or "", username, user_id),
            )
            return {
                "is_new": False, "reward_paid": False,
                "referral_created": False, "referrer_id": None,
            }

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

        reward = max(0, int(invite_reward))
        if valid_referrer is not None and reward > 0:
            conn.execute(
                """
                INSERT INTO referral_rewards
                    (invited_user_id, referrer_id, reward_amount, status)
                VALUES (?, ?, ?, 'pending')
                """,
                (user_id, valid_referrer, reward),
            )
            referral_created = True

    return {
        "is_new": True,
        "reward_paid": False,
        "referral_created": referral_created,
        "referrer_id": valid_referrer,
    }


def qualify_referral_reward(invited_user_id: int) -> dict:
    """پس از عضویت در همه کانال‌ها، پاداش را دقیقاً یک‌بار و با شروع مهلت ۷روزه ثبت می‌کند."""
    invited_user_id = int(invited_user_id)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM referral_rewards WHERE invited_user_id = ?",
            (invited_user_id,),
        ).fetchone()
        if not row or row["status"] != "pending":
            return {"credited": False}

        referrer_id = int(row["referrer_id"])
        reward = int(row["reward_amount"])
        debt_row = conn.execute(
            "SELECT amount FROM referral_debts WHERE referrer_id = ?",
            (referrer_id,),
        ).fetchone()
        old_debt = int(debt_row["amount"]) if debt_row else 0
        debt_paid = min(old_debt, reward)
        wallet_credit = reward - debt_paid

        if debt_paid:
            remaining_debt = old_debt - debt_paid
            if remaining_debt:
                conn.execute(
                    "UPDATE referral_debts SET amount = ?, updated_at = CURRENT_TIMESTAMP WHERE referrer_id = ?",
                    (remaining_debt, referrer_id),
                )
            else:
                conn.execute("DELETE FROM referral_debts WHERE referrer_id = ?", (referrer_id,))

        if wallet_credit:
            conn.execute(
                "UPDATE users SET wallet_balance = wallet_balance + ? WHERE user_id = ?",
                (wallet_credit, referrer_id),
            )
            conn.execute(
                """
                INSERT INTO wallet_transactions
                    (user_id, amount, transaction_type, description)
                VALUES (?, ?, 'invite_reward', ?)
                """,
                (referrer_id, wallet_credit, f"پاداش دعوت کاربر {invited_user_id}"),
            )
        if debt_paid:
            conn.execute(
                """
                INSERT INTO wallet_transactions
                    (user_id, amount, transaction_type, description)
                VALUES (?, ?, 'invite_reward_debt_setoff', ?)
                """,
                (referrer_id, debt_paid, f"تسویه بدهی پاداش دعوت کاربر {invited_user_id}"),
            )

        conn.execute(
            """
            UPDATE referral_rewards
            SET status = 'credited',
                qualified_at = CURRENT_TIMESTAMP,
                monitor_until = datetime('now', '+7 days')
            WHERE invited_user_id = ? AND status = 'pending'
            """,
            (invited_user_id,),
        )
        return {
            "credited": True,
            "referrer_id": referrer_id,
            "invited_user_id": invited_user_id,
            "amount": reward,
            "wallet_credit": wallet_credit,
            "debt_paid": debt_paid,
        }


def reverse_referral_reward(invited_user_id: int, channel_id: int | None = None) -> dict:
    """در صورت خروج در بازه هفت‌روزه، پاداش را برمی‌گرداند؛ کسری به‌صورت بدهی نگه داشته می‌شود."""
    invited_user_id = int(invited_user_id)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM referral_rewards WHERE invited_user_id = ?",
            (invited_user_id,),
        ).fetchone()
        if not row or row["status"] != "credited":
            return {"ok": False}
        still_in_window = conn.execute(
            "SELECT datetime(?) > datetime('now') AS active",
            (row["monitor_until"],),
        ).fetchone()["active"]
        if not still_in_window:
            conn.execute(
                "UPDATE referral_rewards SET status = 'finalized' WHERE invited_user_id = ?",
                (invited_user_id,),
            )
            return {"ok": False, "expired": True}

        referrer_id = int(row["referrer_id"])
        reward = int(row["reward_amount"])
        user = conn.execute(
            "SELECT wallet_balance FROM users WHERE user_id = ?",
            (referrer_id,),
        ).fetchone()
        balance = int(user["wallet_balance"]) if user else 0
        debit = min(balance, reward)
        debt_added = reward - debit

        if debit:
            conn.execute(
                "UPDATE users SET wallet_balance = wallet_balance - ? WHERE user_id = ?",
                (debit, referrer_id),
            )
        if debt_added:
            conn.execute(
                """
                INSERT INTO referral_debts (referrer_id, amount)
                VALUES (?, ?)
                ON CONFLICT(referrer_id) DO UPDATE SET
                    amount = referral_debts.amount + excluded.amount,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (referrer_id, debt_added),
            )
        conn.execute(
            """
            INSERT INTO wallet_transactions
                (user_id, amount, transaction_type, description)
            VALUES (?, ?, 'invite_reward_reversal', ?)
            """,
            (referrer_id, -reward, f"لغو پاداش دعوت کاربر {invited_user_id} به‌دلیل خروج از کانال اجباری"),
        )
        conn.execute(
            """
            UPDATE referral_rewards
            SET status = 'reversed', reversed_at = CURRENT_TIMESTAMP
            WHERE invited_user_id = ? AND status = 'credited'
            """,
            (invited_user_id,),
        )
        return {
            "ok": True,
            "referrer_id": referrer_id,
            "invited_user_id": invited_user_id,
            "amount": reward,
            "debited": debit,
            "debt_added": debt_added,
            "channel_id": channel_id,
        }


def is_referral_membership_finished(user_id: int) -> bool:
    """پس از پایان مهلت هفت‌روزه، زیرمجموعه از گیت جوین اجباری معاف می‌شود."""
    with connect() as conn:
        row = conn.execute(
            """
            SELECT status, monitor_until
            FROM referral_rewards
            WHERE invited_user_id = ?
            """,
            (int(user_id),),
        ).fetchone()
        if not row:
            return False
        if row["status"] == "finalized":
            return True
        if row["status"] in ("credited", "reversed") and row["monitor_until"]:
            expired = conn.execute(
                "SELECT datetime(?) <= datetime('now') AS expired",
                (row["monitor_until"],),
            ).fetchone()["expired"]
            if expired:
                conn.execute(
                    "UPDATE referral_rewards SET status = 'finalized' WHERE invited_user_id = ? AND status IN ('credited', 'reversed')",
                    (int(user_id),),
                )
                return True
        return False


def finalize_expired_referrals() -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            UPDATE referral_rewards
            SET status = 'finalized'
            WHERE status IN ('credited', 'reversed')
              AND monitor_until IS NOT NULL
              AND datetime(monitor_until) <= datetime('now')
            """
        )
        return int(cur.rowcount)

def get_referrals_to_monitor(after_user_id: int = 0, limit: int = 20) -> list[dict]:
    """برگرداندن دسته‌ای از پاداش‌های فعال برای بررسی پس‌زمینه‌ای عضویت."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT invited_user_id, referrer_id, reward_amount, monitor_until
            FROM referral_rewards
            WHERE status = 'credited'
              AND monitor_until IS NOT NULL
              AND datetime(monitor_until) > datetime('now')
              AND invited_user_id > ?
            ORDER BY invited_user_id ASC
            LIMIT ?
            """,
            (int(after_user_id), max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(row) for row in rows]

def get_wallet_balance(user_id: int) -> int:
    with connect() as conn:
        row = conn.execute(
            "SELECT wallet_balance FROM users WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        return int(row["wallet_balance"]) if row else 0


def get_referral_stats(user_id: int) -> dict:
    with connect() as conn:
        invited = conn.execute(
            "SELECT COUNT(*) AS total FROM users WHERE invited_by = ?",
            (int(user_id),),
        ).fetchone()
        rewarded = conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM referral_rewards
            WHERE referrer_id = ? AND status IN ('credited', 'finalized')
            """,
            (int(user_id),),
        ).fetchone()
        return {
            "invited": int(invited["total"]),
            "rewarded": int(rewarded["total"]),
        }


def get_user_count() -> int:
    with connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS total FROM users").fetchone()
        return int(row["total"])


def get_admin_stats() -> dict:
    """آمار کاربران بر اساس زمان ثبت‌نام و لینک دعوت."""
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_users,
                SUM(CASE WHEN date(created_at, 'localtime') = date('now', 'localtime') THEN 1 ELSE 0 END) AS today_users,
                SUM(CASE WHEN strftime('%Y-%m', created_at, 'localtime') = strftime('%Y-%m', 'now', 'localtime') THEN 1 ELSE 0 END) AS month_users,
                SUM(CASE WHEN invited_by IS NOT NULL THEN 1 ELSE 0 END) AS total_invited,
                SUM(CASE WHEN invited_by IS NOT NULL AND date(created_at, 'localtime') = date('now', 'localtime') THEN 1 ELSE 0 END) AS today_invited
            FROM users
            """
        ).fetchone()
        return {key: int(row[key] or 0) for key in (
            "total_users", "today_users", "month_users", "total_invited", "today_invited"
        )}


def get_top_referrers(limit: int = 10) -> list[dict]:
    """ده معرف برتر بر اساس تعداد کل حساب‌هایی که با لینک آن‌ها ثبت شده‌اند."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT u.user_id, u.first_name, COUNT(inv.user_id) AS invite_count
            FROM users AS u
            JOIN users AS inv ON inv.invited_by = u.user_id
            GROUP BY u.user_id, u.first_name
            ORDER BY invite_count DESC, u.user_id ASC
            LIMIT ?
            """,
            (max(1, min(int(limit), 50)),),
        ).fetchall()
        return [dict(row) for row in rows]


def get_all_user_ids() -> list[int]:
    """شناسه تمام کاربران ثبت‌شده برای ارسال همگانی."""
    with connect() as conn:
        rows = conn.execute("SELECT user_id FROM users ORDER BY user_id ASC").fetchall()
        return [int(row["user_id"]) for row in rows]


def set_user_state(user_id: int, state: str, data: dict | None = None) -> None:
    import json
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO user_states (user_id, state, data_json, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                state = excluded.state,
                data_json = excluded.data_json,
                updated_at = CURRENT_TIMESTAMP
            """,
            (int(user_id), str(state), json.dumps(data or {}, ensure_ascii=False)),
        )


def get_user_state(user_id: int) -> dict | None:
    import json
    with connect() as conn:
        row = conn.execute(
            "SELECT state, data_json FROM user_states WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["data_json"] or "{}")
        except (TypeError, ValueError):
            data = {}
        return {"state": row["state"], "data": data}


def clear_user_state(user_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM user_states WHERE user_id = ?", (int(user_id),))


def create_withdrawal_request(
    user_id: int,
    amount: int,
    method: str,
    card_number: str = "",
    cardholder: str = "",
) -> int:
    user_id, amount = int(user_id), int(amount)
    if amount <= 0:
        raise ValueError("مبلغ برداشت باید بیشتر از صفر باشد.")
    if method not in ("gift", "card"):
        raise ValueError("روش برداشت نامعتبر است.")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user = conn.execute(
            "SELECT wallet_balance FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if not user or int(user["wallet_balance"]) < amount:
            raise ValueError("موجودی کیف پول برای این برداشت کافی نیست.")
        treasury = int(conn.execute("SELECT COALESCE(SUM(amount), 0) AS balance FROM treasury_transactions").fetchone()["balance"])
        reserved = int(conn.execute("SELECT COALESCE(SUM(amount), 0) AS total FROM treasury_reservations WHERE status = 'reserved'").fetchone()["total"])
        if treasury - reserved < amount:
            raise ValueError("فعلا نمیتونی از کیف پولت برداشت کنی\nاین به معنی این نیست که نمیتونی کاربر دعوت کنی و ماداش بگیری!")
        conn.execute(
            "UPDATE users SET wallet_balance = wallet_balance - ? WHERE user_id = ?",
            (amount, user_id),
        )
        cur = conn.execute(
            """
            INSERT INTO withdrawal_requests
                (user_id, amount, method, card_number, cardholder)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, amount, method, card_number if method == "card" else "",
             cardholder if method == "card" else ""),
        )
        conn.execute(
            """
            INSERT INTO wallet_transactions
                (user_id, amount, transaction_type, description)
            VALUES (?, ?, 'withdrawal_request', ?)
            """,
            (user_id, -amount, f"درخواست برداشت شماره {cur.lastrowid}"),
        )
        conn.execute(
            "INSERT INTO treasury_reservations (withdrawal_id, amount, status) VALUES (?, ?, 'reserved')",
            (int(cur.lastrowid), amount),
        )
        return int(cur.lastrowid)


def get_withdrawal_request(request_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT wr.*, u.first_name, u.username
            FROM withdrawal_requests wr
            JOIN users u ON u.user_id = wr.user_id
            WHERE wr.id = ?
            """,
            (int(request_id),),
        ).fetchone()
        return dict(row) if row else None


def review_withdrawal_request(request_id: int, admin_id: int, approve: bool) -> dict:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM withdrawal_requests WHERE id = ?",
            (int(request_id),),
        ).fetchone()
        if not row:
            return {"ok": False, "reason": "not_found"}
        if row["status"] != "pending":
            return {"ok": False, "reason": "already_reviewed", "status": row["status"]}
        user_id, amount = int(row["user_id"]), int(row["amount"])
        new_status = "approved" if approve else "rejected"
        conn.execute(
            """
            UPDATE withdrawal_requests
            SET status = ?, reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'pending'
            """,
            (new_status, int(admin_id), int(request_id)),
        )
        reservation = conn.execute(
            "SELECT amount, status FROM treasury_reservations WHERE withdrawal_id = ?",
            (int(request_id),),
        ).fetchone()
        if reservation and reservation["status"] == "reserved":
            if approve:
                conn.execute(
                    "INSERT INTO treasury_transactions (amount, transaction_type, reference_id, description) VALUES (?, 'withdrawal_paid', ?, ?)",
                    (-amount, str(request_id), f"پرداخت درخواست برداشت شماره {request_id}"),
                )
                conn.execute("UPDATE treasury_reservations SET status = 'paid' WHERE withdrawal_id = ?", (int(request_id),))
            else:
                conn.execute("UPDATE treasury_reservations SET status = 'released' WHERE withdrawal_id = ?", (int(request_id),))
        if not approve:
            conn.execute(
                "UPDATE users SET wallet_balance = wallet_balance + ? WHERE user_id = ?",
                (amount, user_id),
            )
            conn.execute(
                """
                INSERT INTO wallet_transactions
                    (user_id, amount, transaction_type, description)
                VALUES (?, ?, 'withdrawal_refund', ?)
                """,
                (user_id, amount, f"بازگشت مبلغ درخواست برداشت شماره {request_id}"),
            )
        return {"ok": True, "status": new_status, "user_id": user_id, "amount": amount}


# ============================================================
# مدیریت سفارش‌های اسپانسر و جوین اجباری
# ============================================================

def create_sponsor_order(
    user_id: int,
    username: str | None,
    channel_username: str,
    channel_id: int,
    channel_title: str,
    member_count: int,
    amount: int,
    receipt_file_id: str,
) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO sponsor_orders
                (user_id, username, channel_username, channel_id,
                 channel_title, member_count, amount, receipt_file_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(user_id), username, str(channel_username), int(channel_id),
                str(channel_title), int(member_count), int(amount), str(receipt_file_id),
            ),
        )
        return int(cur.lastrowid)


def get_sponsor_order(order_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT so.*, u.first_name
            FROM sponsor_orders so
            JOIN users u ON u.user_id = so.user_id
            WHERE so.id = ?
            """,
            (int(order_id),),
        ).fetchone()
        return dict(row) if row else None


def review_sponsor_order(order_id: int, admin_id: int, approve: bool) -> dict:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM sponsor_orders WHERE id = ?",
            (int(order_id),),
        ).fetchone()
        if not row:
            return {"ok": False, "reason": "not_found"}
        if row["status"] != "pending":
            return {"ok": False, "reason": "already_reviewed"}

        new_status = "approved" if approve else "rejected"
        cur = conn.execute(
            """
            UPDATE sponsor_orders
            SET status = ?, reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'pending'
            """,
            (new_status, int(admin_id), int(order_id)),
        )
        if cur.rowcount != 1:
            return {"ok": False, "reason": "already_reviewed"}

        if approve:
            _add_sponsor_share(conn, int(order_id), int(row["amount"]))
            conn.execute(
                """
                INSERT OR IGNORE INTO required_channels
                    (username, chat_id, title, source_order_id)
                VALUES (?, ?, ?, ?)
                """,
                (
                    row["channel_username"], int(row["channel_id"]),
                    row["channel_title"], int(order_id),
                ),
            )

        return {
            "ok": True,
            "status": new_status,
            "user_id": int(row["user_id"]),
            "channel_username": row["channel_username"],
        }


def add_required_channel(username: str, chat_id: int, title: str = "") -> int:
    with connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO required_channels (username, chat_id, title)
            VALUES (?, ?, ?)
            """,
            (str(username), int(chat_id), str(title)),
        )
        row = conn.execute(
            "SELECT id FROM required_channels WHERE username = ?",
            (str(username),),
        ).fetchone()
        return int(row["id"])


def get_required_channels() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM required_channels ORDER BY id ASC"
        ).fetchall()
        return [dict(row) for row in rows]


def remove_required_channel(channel_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM required_channels WHERE id = ?",
            (int(channel_id),),
        )
        return cur.rowcount > 0


def get_pending_withdrawal_requests(limit: int = 30) -> list[dict]:
    """درخواست‌های برداشتِ در انتظار بررسی، همراه با اطلاعات نمایشی کاربر."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT wr.*, u.first_name, u.username
            FROM withdrawal_requests AS wr
            JOIN users AS u ON u.user_id = wr.user_id
            WHERE wr.status = 'pending'
            ORDER BY wr.id ASC
            LIMIT ?
            """,
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        return [dict(row) for row in rows]


def get_pending_sponsor_orders(limit: int = 20) -> list[dict]:
    """درخواست‌های اسپانسر که هنوز توسط ادمین بررسی نشده‌اند."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT so.*, u.first_name
            FROM sponsor_orders so
            JOIN users u ON u.user_id = so.user_id
            WHERE so.status = 'pending'
            ORDER BY so.id ASC
            LIMIT ?
            """,
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        return [dict(row) for row in rows]


def get_sponsor_order_by_payment_charge_id(payment_charge_id: str) -> dict | None:
    if not payment_charge_id:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM sponsor_orders WHERE payment_charge_id = ?",
            (str(payment_charge_id),),
        ).fetchone()
        return dict(row) if row else None


def create_paid_sponsor_order(
    user_id: int,
    username: str | None,
    channel_username: str,
    channel_id: int,
    channel_title: str,
    member_count: int,
    amount: int,
    payment_charge_id: str,
    provider_reference: str = "",
) -> dict:
    if not payment_charge_id:
        raise ValueError("شناسه تراکنش بله خالی است.")
    with connect() as conn:
        existing = conn.execute(
            "SELECT id FROM sponsor_orders WHERE payment_charge_id = ?",
            (str(payment_charge_id),),
        ).fetchone()
        if existing:
            return {"order_id": int(existing["id"]), "created": False}
        cur = conn.execute(
            """
            INSERT INTO sponsor_orders
                (user_id, username, channel_username, channel_id, channel_title,
                 member_count, amount, receipt_file_id, payment_charge_id, provider_reference)
            VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?)
            """,
            (
                int(user_id), username, str(channel_username), int(channel_id),
                str(channel_title), int(member_count), int(amount), str(payment_charge_id),
                str(provider_reference or ""),
            ),
        )
        return {"order_id": int(cur.lastrowid), "created": True}



def get_app_setting(key: str, default: str = "") -> str:
    """Read a persistent bot setting; defaults keep existing installations compatible."""
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (str(key),)
        ).fetchone()
        return str(row["value"]) if row else str(default)


def set_app_setting(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(key), str(value)),
        )


# ============================================================
# خزانه داخلی درآمدیار
# ============================================================

def get_treasury_summary() -> dict:
    with connect() as conn:
        balance = int(conn.execute("SELECT COALESCE(SUM(amount), 0) AS total FROM treasury_transactions").fetchone()["total"])
        reserved = int(conn.execute("SELECT COALESCE(SUM(amount), 0) AS total FROM treasury_reservations WHERE status = 'reserved'").fetchone()["total"])
        return {"balance": balance, "reserved": reserved, "available": balance - reserved}


def add_treasury_deposit(amount: int, admin_id: int) -> None:
    amount = int(amount)
    if amount <= 0:
        raise ValueError("مبلغ واریز باید بیشتر از صفر باشد.")
    with connect() as conn:
        conn.execute(
            "INSERT INTO treasury_transactions (amount, transaction_type, description) VALUES (?, 'admin_deposit', ?)",
            (amount, f"واریز دستی توسط ادمین {int(admin_id)}"),
        )


def _add_sponsor_share(conn: sqlite3.Connection, order_id: int, amount: int) -> None:
    share = int(amount) // 2
    if share <= 0:
        return
    conn.execute(
        "INSERT OR IGNORE INTO treasury_transactions (amount, transaction_type, reference_id, description) VALUES (?, 'sponsor_share', ?, ?)",
        (share, str(int(order_id)), f"سهم ۵۰ درصدی سفارش اسپانسر شماره {int(order_id)}"),
    )
