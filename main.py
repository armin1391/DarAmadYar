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

MAIN_KEYBOARD = {
    "keyboard": [
        [{"text": "💰 کیف پول"}, {"text": "💵 کسب درآمد"}],
        [{"text": "🎧 پشتیبانی"}, {"text": "📢 اسپانسر شدن"}],
        [{"text": "📖 راهنما"}],
    ],
    "resize_keyboard": True,
}

ADMIN_KEYBOARD = {
    "keyboard": [
        [{"text": "📊 آمار ربات"}, {"text": "⚙️ تنظیمات"}],
        [{"text": "💳 مدیریت برداشت‌ها"}],
        [{"text": "🔙 بازگشت به منوی اصلی"}],
    ],
    "resize_keyboard": True,
}


def is_admin(user_id: int) -> bool:
    """کنترل دسترسی در سمت سرور؛ مخفی بودن دکمه به‌تنهایی ملاک نیست."""
    try:
        admin_ids = {int(item) for item in config.ADMIN_IDS}
    except (TypeError, ValueError):
        admin_ids = set()
    return int(user_id) in admin_ids


def api_request(method: str, payload: dict[str, Any] | None = None,
                params: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{BASE_URL}/{method}"
    response = session.post(url, json=payload, timeout=config.REQUEST_TIMEOUT) if payload else session.get(
        url, params=params, timeout=config.REQUEST_TIMEOUT
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", f"Bale API error: {method}"))
    return data


def send_message(chat_id: int, text: str, keyboard: dict | None = None) -> None:
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if keyboard is not None:
        payload["reply_markup"] = keyboard
    api_request("sendMessage", payload=payload)


def show_main_menu(chat_id: int, first_name: str = "") -> None:
    name = first_name.strip() or "کاربر"
    send_message(
        chat_id,
        f"سلام {name} 👋\n\nبه ربات «درآمد یار» خوش آمدی.\nاز منوی زیر بخش موردنظرت رو انتخاب کن:",
        MAIN_KEYBOARD,
    )


def show_admin_menu(chat_id: int) -> None:
    send_message(chat_id, "🛠 پنل مدیریت درآمد یار\nیکی از بخش‌های مدیریتی رو انتخاب کن:", ADMIN_KEYBOARD)


def handle_user_message(message: dict[str, Any]) -> None:
    chat = message.get("chat") or {}
    user = message.get("from") or {}
    chat_id = chat.get("id")
    user_id = user.get("id")
    text = (message.get("text") or "").strip()

    if chat_id is None or user_id is None:
        return

    database.register_user(
        user_id=int(user_id),
        first_name=user.get("first_name", ""),
        username=user.get("username"),
    )

    if text.startswith("/start"):
        show_main_menu(chat_id, user.get("first_name", ""))
        return

    if text == "💰 کیف پول":
        balance = database.get_wallet_balance(user_id)
        send_message(
            chat_id,
            f"💰 کیف پول شما\n\nموجودی فعلی: {balance:,} تومان\n\nسوابق و درخواست برداشت در مراحل بعدی فعال می‌شوند.",
            MAIN_KEYBOARD,
        )
        return

    if text == "💵 کسب درآمد":
        send_message(
            chat_id,
            "💵 کسب درآمد\n\nبخش لینک دعوت اختصاصی در حال آماده‌سازی است.\nدر این بخش پس از تکمیل، لینک دعوت، تعداد دعوت‌های معتبر و مجموع پاداش‌ها نمایش داده می‌شود.",
            MAIN_KEYBOARD,
        )
        return

    if text == "🎧 پشتیبانی":
        send_message(
            chat_id,
            "🎧 پشتیبانی\n\nبرای ارتباط با پشتیبانی، لطفاً پیام خودت رو همین‌جا ارسال کن. این بخش در مرحله بعد به سیستم تیکت متصل می‌شود.",
            MAIN_KEYBOARD,
        )
        return

    if text == "📢 اسپانسر شدن":
        send_message(
            chat_id,
            "📢 اسپانسر شدن\n\nثبت سفارش تبلیغ کانال در حال آماده‌سازی است. در نسخه تکمیل‌شده می‌تونی سفارش زمان‌دار یا سفارش بر اساس تعداد عضو ثبت کنی.",
            MAIN_KEYBOARD,
        )
        return

    if text == "📖 راهنما":
        send_message(
            chat_id,
            "📖 راهنمای درآمد یار\n\n• از بخش کسب درآمد، لینک دعوت اختصاصی خودت رو دریافت می‌کنی.\n• پاداش دعوت‌های معتبر به کیف پولت اضافه می‌شه.\n• از بخش اسپانسر شدن می‌تونی برای تبلیغ کانالت درخواست ثبت کنی.\n• موجودی کیف پول با موجودی بانک مرکزی یکسان نیست؛ برداشت طبق قوانین و موجودی قابل پرداخت بررسی می‌شه.",
            MAIN_KEYBOARD,
        )
        return

    # پنل مدیریت فقط برای شناسه‌هایی که در config.ADMIN_IDS هستند.
    if text in ("🛠 پنل مدیریت", "/admin"):
        if is_admin(user_id):
            show_admin_menu(chat_id)
        else:
            send_message(chat_id, "⛔️ شما دسترسی به پنل مدیریت ندارید.", MAIN_KEYBOARD)
        return

    if text == "📊 آمار ربات":
        if is_admin(user_id):
            send_message(chat_id, f"📊 تعداد کاربران ثبت‌شده: {database.get_user_count():,}", ADMIN_KEYBOARD)
        else:
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.", MAIN_KEYBOARD)
        return

    if text in ("⚙️ تنظیمات", "💳 مدیریت برداشت‌ها"):
        if is_admin(user_id):
            send_message(chat_id, "این بخش در مرحله بعد تکمیل می‌شود.", ADMIN_KEYBOARD)
        else:
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.", MAIN_KEYBOARD)
        return

    if text == "🔙 بازگشت به منوی اصلی":
        show_main_menu(chat_id, user.get("first_name", ""))
        return

    send_message(chat_id, "از دکمه‌های منو استفاده کن.", MAIN_KEYBOARD)


def run() -> None:
    token = str(getattr(config, "BOT_TOKEN", "")).strip()
    if not token or token == "PASTE_YOUR_BALE_BOT_TOKEN_HERE":
        raise SystemExit("ابتدا BOT_TOKEN را در config.py تنظیم کن.")

    database.init_db()
    logger.info("درآمد یار در حال اتصال به بله است.")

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
                    except Exception:
                        logger.exception("خطا در پردازش پیام")
        except KeyboardInterrupt:
            logger.info("ربات متوقف شد.")
            break
        except Exception:
            logger.exception("خطا در ارتباط با بله؛ تلاش مجدد پس از 5 ثانیه")
            time.sleep(5)


if __name__ == "__main__":
    run()
