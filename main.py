from __future__ import annotations

import logging
import time
from typing import Any

import requests

import config
import database


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("daramadyar")

BASE_URL = f"{config.BALE_API_BASE}{config.BOT_TOKEN}"
session = requests.Session()
BOT_USERNAME = ""

GLOBAL_SEND_INTERVAL = float(getattr(config, "GLOBAL_SEND_INTERVAL", 0.12))
CHAT_SEND_INTERVAL = float(getattr(config, "CHAT_SEND_INTERVAL", 1.1))
_last_global_send = 0.0
_last_chat_send: dict[int, float] = {}

MAIN_KEYBOARD = {
    "keyboard": [
        [{"text": "💰 کیف پول"}, {"text": "💵 کسب درآمد"}],
        [{"text": "📖 راهنما"}],
    ],
    "resize_keyboard": True,
}

ADMIN_KEYBOARD = {
    "keyboard": [
        [{"text": "📊 آمار ربات"}],
        [{"text": "🔙 بازگشت به منوی اصلی"}],
    ],
    "resize_keyboard": True,
}


def is_admin(user_id: int) -> bool:
    try:
        return int(user_id) in {int(item) for item in config.ADMIN_IDS}
    except (TypeError, ValueError):
        return False


def api_request(
    method: str,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"{BASE_URL}/{method}"
    for attempt in range(4):
        if payload is not None:
            response = session.post(url, json=payload, timeout=config.REQUEST_TIMEOUT)
        else:
            response = session.get(url, params=params, timeout=config.REQUEST_TIMEOUT)

        try:
            data = response.json()
        except ValueError:
            data = {}

        error_code = int(data.get("error_code", response.status_code) or 0)
        if response.status_code == 429 or error_code == 429:
            if attempt == 3:
                raise RuntimeError("محدودیت ارسال بله (429). بعداً دوباره تلاش می‌شود.")
            retry = response.headers.get("Retry-After")
            if retry is None:
                retry = (data.get("parameters") or {}).get("retry_after", 2)
            try:
                delay = max(1.0, min(float(retry), 60.0))
            except (TypeError, ValueError):
                delay = 2.0
            logger.warning("محدودیت موقت بله؛ تلاش مجدد پس از %.1f ثانیه.", delay)
            time.sleep(delay)
            continue

        if response.status_code >= 500:
            if attempt == 3:
                raise RuntimeError(f"خطای موقت سرور بله: HTTP {response.status_code}")
            time.sleep(min(2 ** attempt, 8))
            continue

        if response.status_code >= 400 or not data.get("ok"):
            description = data.get("description", "درخواست توسط بله پذیرفته نشد.")
            raise RuntimeError(f"خطای API بله: HTTP {response.status_code} - {description}")

        return data

    raise RuntimeError("ارتباط با API بله ناموفق بود.")


def _wait_before_send(chat_id: int) -> None:
    global _last_global_send
    now = time.monotonic()
    wait = max(
        GLOBAL_SEND_INTERVAL - (now - _last_global_send),
        CHAT_SEND_INTERVAL - (now - _last_chat_send.get(int(chat_id), 0.0)),
        0.0,
    )
    if wait:
        time.sleep(wait)
    sent_at = time.monotonic()
    _last_global_send = sent_at
    _last_chat_send[int(chat_id)] = sent_at


def send_message(chat_id: int, text: str, keyboard: dict | None = None) -> None:
    _wait_before_send(chat_id)
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if keyboard is not None:
        payload["reply_markup"] = keyboard
    api_request("sendMessage", payload=payload)


def show_main_menu(chat_id: int, first_name: str = "") -> None:
    name = first_name.strip() or "کاربر"
    send_message(
        chat_id,
        f"سلام {name} 👋\n\nبه ربات «درآمد یار» خوش آمدی.\nاز منوی زیر استفاده کن:",
        MAIN_KEYBOARD,
    )


def parse_referrer(start_text: str) -> int | None:
    parts = start_text.split(maxsplit=1)
    if len(parts) != 2:
        return None
    payload = parts[1].strip()
    if not payload.startswith("ref_"):
        return None
    try:
        return int(payload[4:])
    except ValueError:
        return None


def referral_link(user_id: int) -> str:
    if not BOT_USERNAME:
        return "لینک دعوت فعلاً در دسترس نیست؛ کمی بعد دوباره امتحان کن."
    return f"https://ble.ir/{BOT_USERNAME}?start=ref_{int(user_id)}"


def handle_user_message(message: dict[str, Any]) -> None:
    chat = message.get("chat") or {}
    user = message.get("from") or {}
    chat_id = chat.get("id")
    user_id = user.get("id")
    text = (message.get("text") or "").strip()

    if chat_id is None or user_id is None:
        return

    user_id = int(user_id)

    if text.startswith("/start") or text in ("استارت", "شروع"):
        referrer_id = parse_referrer(text) if text.startswith("/start") else None
        result = database.register_user(
            user_id=user_id,
            first_name=user.get("first_name", ""),
            username=user.get("username"),
            referrer_id=referrer_id,
            invite_reward=int(getattr(config, "INVITE_REWARD", 500)),
        )
        if result["reward_paid"]:
            try:
                send_message(
                    int(result["referrer_id"]),
                    f"🎉 یک دعوت موفق داشتی! مبلغ {int(getattr(config, 'INVITE_REWARD', 500)):,} تومان به کیف پولت اضافه شد.",
                    MAIN_KEYBOARD,
                )
            except Exception as exc:
                logger.warning("ارسال اعلان پاداش دعوت انجام نشد: %s", exc)
        show_main_menu(chat_id, user.get("first_name", ""))
        return

    # ثبت کاربران قدیمی بدون نسبت دادن دعوت؛ لینک دعوت فقط برای ثبت‌نام جدید معتبر است.
    database.register_user(
        user_id=user_id,
        first_name=user.get("first_name", ""),
        username=user.get("username"),
    )

    if text == "💰 کیف پول":
        balance = database.get_wallet_balance(user_id)
        stats = database.get_referral_stats(user_id)
        send_message(
            chat_id,
            f"💰 کیف پول شما\n\nموجودی: {balance:,} تومان\nدعوت‌های موفق: {stats['rewarded']:,}",
            MAIN_KEYBOARD,
        )
        return

    if text == "💵 کسب درآمد":
        stats = database.get_referral_stats(user_id)
        link = referral_link(user_id)
        reward = int(getattr(config, "INVITE_REWARD", 500))
        send_message(
            chat_id,
            f"💵 کسب درآمد از دعوت دوستان\n\n"
            f"🔗 لینک اختصاصی تو:\n{link}\n\n"
            f"💰 پاداش هر دعوت موفق: {reward:,} تومان\n"
            f"👥 تعداد دعوت‌های موفق: {stats['rewarded']:,}\n\n"
            "فقط کاربری که برای اولین بار با لینک تو وارد ربات شود، دعوت موفق محسوب می‌شود.",
            MAIN_KEYBOARD,
        )
        return

    if text == "📖 راهنما":
        send_message(
            chat_id,
            "📖 راهنمای درآمد یار\n\n"
            "۱. از بخش «کسب درآمد» لینک اختصاصی خودت را بگیر.\n"
            "۲. دوستت باید برای اولین بار از همان لینک وارد ربات شود.\n"
            "۳. پاداش طبق مبلغ تنظیم‌شده در config.py به کیف پولت اضافه می‌شود.\n"
            "۴. موجودی را از بخش «کیف پول» ببین.",
            MAIN_KEYBOARD,
        )
        return

    if text in ("🛠 پنل مدیریت", "/admin"):
        if is_admin(user_id):
            send_message(chat_id, "🛠 پنل مدیریت درآمد یار", ADMIN_KEYBOARD)
        else:
            send_message(chat_id, "⛔️ دسترسی به پنل مدیریت نداری.", MAIN_KEYBOARD)
        return

    if text == "📊 آمار ربات":
        if is_admin(user_id):
            send_message(
                chat_id,
                f"📊 تعداد کاربران ثبت‌شده: {database.get_user_count():,}",
                ADMIN_KEYBOARD,
            )
        else:
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.", MAIN_KEYBOARD)
        return

    if text == "🔙 بازگشت به منوی اصلی":
        show_main_menu(chat_id, user.get("first_name", ""))
        return


def run() -> None:
    global BOT_USERNAME

    token = str(getattr(config, "BOT_TOKEN", "")).strip()
    if not token or token == "PASTE_YOUR_BALE_BOT_TOKEN_HERE":
        raise SystemExit("ابتدا BOT_TOKEN را در config.py تنظیم کن.")

    database.init_db()
    me = api_request("getMe").get("result", {})
    BOT_USERNAME = str(me.get("username") or "").lstrip("@")
    if not BOT_USERNAME:
        raise SystemExit("نام کاربری ربات از بله دریافت نشد؛ لینک دعوت ساخته نمی‌شود.")

    logger.info("ربات درآمد یار با نام @%s متصل شد.", BOT_USERNAME)

    offset = 0
    while True:
        try:
            result = api_request(
                "getUpdates",
                params={"offset": offset, "timeout": config.POLLING_TIMEOUT},
            )
            for update in result.get("result", []):
                offset = max(offset, int(update.get("update_id", 0)) + 1)
                message = update.get("message")
                if message:
                    try:
                        handle_user_message(message)
                    except Exception as exc:
                        logger.error("پردازش پیام ناموفق بود: %s", exc)
        except KeyboardInterrupt:
            logger.info("ربات متوقف شد.")
            break
        except Exception as exc:
            logger.error("خطا در ارتباط با بله: %s؛ تلاش مجدد پس از 5 ثانیه", exc)
            time.sleep(5)


if __name__ == "__main__":
    run()
