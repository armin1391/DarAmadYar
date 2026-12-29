from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime
from typing import Any

import requests

import config
import database
import sponsorship
import sponsor_payments


logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("daramadyar")

BASE_URL = f"{config.BALE_API_BASE}{config.BOT_TOKEN}"
session = requests.Session()
BOT_USERNAME = ""
BOT_ID = 0

GLOBAL_SEND_INTERVAL = float(getattr(config, "GLOBAL_SEND_INTERVAL", 0.12))
CHAT_SEND_INTERVAL = float(getattr(config, "CHAT_SEND_INTERVAL", 1.1))
_last_global_send = 0.0
_last_chat_send: dict[str, float] = {}
_referral_notification_queue: queue.Queue = queue.Queue()
_broadcast_lock = threading.Lock()
REFERRAL_MONITOR_BATCH_SIZE = 20
REFERRAL_MONITOR_INTERVAL = 5.0

MAIN_KEYBOARD = {
    "keyboard": [
        [{"text": "📖 راهنما"}, {"text": "کسب درآمد", "style": "success"}],
        [{"text": "اسپانسر شدن", "style": "success"}],
        [{"text": "💰 کیف پول"}, {"text": "💸 برداشت از کیف پول"}],
        [{"text": "🏆 برترین دعوت‌کنندگان"}],
    ],
    "resize_keyboard": True,
}


CANCEL_TEXTS = {"لغو", "انصراف", "❌ لغو", "❌ انصراف", "/cancel"}
NAVIGATION_TEXTS = {
    "📖 راهنما", "کسب درآمد", "🟢 کسب درآمد", "💵 کسب درآمد",
    "اسپانسر شدن", "🔵 اسپانسر شدن", "📢 اسپانسر شدن",
    "💰 کیف پول", "💸 برداشت از کیف پول", "🛠 پنل مدیریت", "/admin",
    "🏦 خزانه درآمدیار", "📢 مدیریت جوین اجباری", "📋 درخواست‌های اسپانسر",
    "💳 تنظیمات پرداخت اسپانسر", "🏠 بازگشت به صفحه اصلی", "📊 آمار ربات",
    "📋 درخواست‌های برداشت", "📣 ارسال همگانی", "🏆 برترین دعوت‌کنندگان",
}


def configured_admin_ids() -> tuple[int, ...]:
    raw = getattr(config, "ADMIN_IDS", ())
    if raw is None:
        return ()
    if isinstance(raw, (str, int)):
        raw = (raw,)
    result = []
    try:
        for item in raw:
            try:
                result.append(int(str(item).strip()))
            except (TypeError, ValueError):
                continue
    except TypeError:
        return ()
    return tuple(result)


def is_admin(user_id: int) -> bool:
    try:
        return int(user_id) in set(configured_admin_ids())
    except (TypeError, ValueError):
        return False


def main_keyboard_for(user_id: int) -> dict:
    keyboard = [row[:] for row in MAIN_KEYBOARD["keyboard"]]
    if is_admin(user_id):
        keyboard.append([{"text": "🛠 پنل مدیریت"}])
    return {"keyboard": keyboard, "resize_keyboard": True}


def api_request(
    method: str,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    request_session: requests.Session | None = None,
) -> dict[str, Any]:
    url = f"{BASE_URL}/{method}"
    client = request_session or session
    for attempt in range(4):
        if payload is not None:
            response = client.post(url, json=payload, timeout=config.REQUEST_TIMEOUT)
        else:
            response = client.get(url, params=params, timeout=config.REQUEST_TIMEOUT)

        try:
            data = response.json()
        except ValueError:
            data = {}

        error_code = int(data.get("error_code", response.status_code) or 0)
        if response.status_code == 429 or error_code == 429:
            if attempt == 3:
                raise RuntimeError("محدودیت ارسال بله (429).")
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


def _wait_before_send(chat_id: int | str) -> None:
    global _last_global_send
    chat_key = str(chat_id)
    now = time.monotonic()
    wait = max(
        GLOBAL_SEND_INTERVAL - (now - _last_global_send),
        CHAT_SEND_INTERVAL - (now - _last_chat_send.get(chat_key, 0.0)),
        0.0,
    )
    if wait:
        time.sleep(wait)
    sent_at = time.monotonic()
    _last_global_send = sent_at
    _last_chat_send[chat_key] = sent_at


def send_message(chat_id: int | str, text: str, keyboard: dict | None = None) -> None:
    _wait_before_send(chat_id)
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if keyboard is MAIN_KEYBOARD:
        keyboard = main_keyboard_for(int(chat_id))
    if keyboard is not None:
        payload["reply_markup"] = keyboard
    api_request("sendMessage", payload=payload)


def send_photo(
    chat_id: int,
    photo: str,
    caption: str = "",
    keyboard: dict | None = None,
) -> None:
    _wait_before_send(chat_id)
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "photo": photo,
    }
    if caption:
        payload["caption"] = caption
    if keyboard is not None:
        payload["reply_markup"] = keyboard
    api_request("sendPhoto", payload=payload)


def _message_is_forwarded(message: dict[str, Any]) -> bool:
    # فیلدهای بولیِ False به‌تنهایی نباید یک پیام معمولی را فوروارد تشخیص دهند.
    return any(
        bool(message.get(key))
        for key in (
            "forward_origin", "forward_from", "forward_from_chat",
            "forward_sender_name", "forward_date", "is_automatic_forward",
        )
    )


def _broadcast_worker(
    admin_id: int,
    admin_chat_id: int,
    message_id: int,
    text_content: str,
    entities: list | None,
    recipients: list[int],
    forwarded: bool,
) -> None:
    sent = 0
    failed = 0
    worker_session = requests.Session()
    try:
        for index, recipient_id in enumerate(recipients, start=1):
            try:
                if forwarded:
                    api_request(
                        "forwardMessage",
                        payload={
                            "chat_id": int(recipient_id),
                            "from_chat_id": int(admin_chat_id),
                            "message_id": int(message_id),
                        },
                        request_session=worker_session,
                    )
                else:
                    payload: dict[str, Any] = {
                        "chat_id": int(recipient_id),
                        "text": text_content,
                    }
                    if entities:
                        payload["entities"] = entities
                    api_request("sendMessage", payload=payload, request_session=worker_session)
                sent += 1
            except Exception as exc:
                failed += 1
                if failed <= 5:
                    logger.warning("ارسال همگانی به کاربر %s ناموفق بود: %s", recipient_id, exc)
            if index < len(recipients):
                time.sleep(max(0.05, GLOBAL_SEND_INTERVAL))
            if index % 250 == 0:
                logger.info("پیشرفت ارسال همگانی: %s از %s", index, len(recipients))
        try:
            send_message(
                admin_id,
                "✅ ارسال همگانی به پایان رسید.\n"
                f"موفق: {sent:,}\n"
                f"ناموفق: {failed:,}\n"
                f"کل کاربران هدف: {len(recipients):,}",
                MAIN_KEYBOARD,
            )
        except Exception:
            logger.exception("گزارش پایان ارسال همگانی به ادمین ارسال نشد.")
    finally:
        worker_session.close()
        _broadcast_lock.release()


def start_admin_broadcast(admin_id: int, chat_id: int, message: dict[str, Any]) -> None:
    forwarded = _message_is_forwarded(message)
    message_id = int(message.get("message_id") or 0)
    text_content = str(message.get("text") or "")
    if not message_id:
        send_message(chat_id, "⚠️ شناسه پیام دریافت نشد؛ لطفاً دوباره پیام را بفرست.")
        return
    if not forwarded and not text_content.strip():
        send_message(chat_id, "✍️ لطفاً یک متن بنویس یا پیام موردنظرت را فوروارد کن. عکس و رسانه فقط در حالت فوروارد پشتیبانی می‌شود.")
        return
    recipients = database.get_all_user_ids()
    if not recipients:
        send_message(chat_id, "👥 هنوز کاربری برای ارسال همگانی ثبت نشده است.")
        return
    if not _broadcast_lock.acquire(blocking=False):
        send_message(chat_id, "⏳ یک ارسال همگانی دیگر در حال اجراست؛ لطفاً صبر کن.")
        return
    database.clear_user_state(admin_id)
    try:
        worker = threading.Thread(
            target=_broadcast_worker,
            args=(
                admin_id, chat_id, message_id, text_content,
                message.get("entities"), recipients, forwarded,
            ),
            name="admin-broadcast",
            daemon=True,
        )
        worker.start()
    except Exception:
        _broadcast_lock.release()
        raise
    send_message(
        chat_id,
        "🚀 ارسال همگانی شروع شد.\n"
        f"تعداد کاربران هدف: {len(recipients):,}\n"
        "نتیجه نهایی پس از پایان ارسال برایت فرستاده می‌شود.",
    )


def answer_callback(callback_id: str, text: str = "") -> None:
    payload: dict[str, Any] = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text
    api_request("answerCallbackQuery", payload=payload)


def show_main_menu(chat_id: int, first_name: str = "", user_id: int | None = None) -> None:
    channel_username = str(getattr(config, "MAIN_CHANNEL_USERNAME", "@ProPool_money")).strip()
    if channel_username and not channel_username.startswith("@"):
        channel_username = "@" + channel_username
    welcome = (
        "سلام👋 به ربات درآمد یار | کسب درامد خوش اومدی \n"
        "🌀اعتماد؟! خودت ببین چند نفر برداشت کردند  👇\n"
        f" {channel_username}\n"
        "اگه مشکلی با ربات داشتی کافیه /start کنی ربات رو دوباره"
    )
    menu_user_id = int(user_id if user_id is not None else chat_id)
    send_message(chat_id, welcome, main_keyboard_for(menu_user_id))


sponsorship.configure(
    send_message=send_message,
    send_photo=send_photo,
    answer_callback=answer_callback,
    api_request=api_request,
    is_admin=is_admin,
    main_keyboard=MAIN_KEYBOARD,
    main_keyboard_for=main_keyboard_for,
)

sponsor_payments.configure(
    send_message=send_message,
    send_photo=send_photo,
    answer_callback=answer_callback,
    api_request=api_request,
    is_admin=is_admin,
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


def earning_intro_text(reward: int) -> str:
    return (
        f"🤔 {reward:,} تومان برای معرفی یک دوست؟!\n\n"
        "قبل از هر چیز، شرایط را دقیق بخوان.\n\n"
        "👥 دوستت باید برای اولین بار با لینک اختصاصی تو وارد ربات شود.\n"
        f"💰 پاداش ثبت هر دعوت معتبر طبق مبلغ تنظیم‌شده در ربات، {reward:,} تومان است.\n\n"
        "📌 تعداد دعوت و مبلغ پاداش در کیف پول ثبت می‌شود.\n"
        "برای دیدن جزئیات و لینک اختصاصی، پیام بعدی را بررسی کن."
    )


def earning_details_text(user_id: int) -> str:
    reward = max(0, int(getattr(config, "INVITE_REWARD", 500)))
    stats = database.get_referral_stats(user_id)
    link = referral_link(user_id)
    return (
        "🎁 لینک دعوت اختصاصی شما آماده است\n"
        "لینک مخصوص حساب شما ساخته شده است. دعوت فقط زمانی معتبر است که فرد جدید برای اولین بار با همین لینک وارد ربات شود.\n"
        f"🔗 لینک شما:\n {link}\n\n"
        "📋 مراحل ثبت دعوت\n"
        "۱. لینک بالا را برای دوستانت بفرست.\n"
        "۲. با ورود اولین‌باره دوستت، به تو اطلاع داده می‌شود.\n"
        "۳. پس از عضویت او در تمام کانال‌های جوین اجباری، پاداش به کیف پولت اضافه می‌شود.\n"
        "۴. عضویت او تا ۷ روز بررسی می‌شود؛ خروج از هر کانال در این مدت، پاداش را برمی‌گرداند.\n"
        "۵. پس از پایان ۷ روز، دیگر محدودیت جوین اجباری برای او وجود ندارد.\n\n"
        "💰 پاداش هر زیرمجموعه‌گیری چقدره؟!\n"
        f"هر دعوت موفق : {reward:,} تومان\n\n"
        f"👥 دعوت‌های ثبت‌شده: {stats['invited']:,}\n"
        f"✅ دعوت‌های دارای پاداش: {stats['rewarded']:,}"
    )


def earning_keyboard(user_id: int) -> dict:
    link = referral_link(user_id)
    return {
        "inline_keyboard": [
            [{"text": "📋 کپی لینک دعوت", "copy_text": {"text": link}}],
            [{"text": "🛡 شرایط گرفتن پاداش", "callback_data": "earning:rules"}],
            [{"text": "🏠 بازگشت به صفحه اصلی", "callback_data": "earning:home"}],
        ]
    }


def rules_keyboard() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🏠 بازگشت به صفحه اصلی", "callback_data": "earning:home"}],
            [{"text": "🔗 مشاهده لینک دعوت", "callback_data": "earning:details"}],
        ]
    }


def show_earning(chat_id: int, user_id: int) -> None:
    reward = max(0, int(getattr(config, "INVITE_REWARD", 500)))
    send_message(chat_id, earning_intro_text(reward))
    send_message(chat_id, earning_details_text(user_id), earning_keyboard(user_id))


def show_reward_rules(chat_id: int) -> None:
    rules = (
        "🛡 شرایط ثبت و اعتبار پاداش زیرمجموعه‌گیری\n"
        "• کاربر باید برای اولین بار با لینک اختصاصی شما وارد ربات شود.\n"
        "• بلافاصله پس از ورود، پیام ورود زیرمجموعه برای معرف ارسال می‌شود؛ اما هنوز پاداشی واریز نمی‌شود.\n"
        "• کاربر باید عضو تمام کانال‌های جوین اجباری شود تا پاداش به کیف پول معرف اضافه شود.\n"
        "• پس از فعال‌شدن پاداش، عضویت کاربر به مدت ۷ روز بررسی می‌شود. خروج از حتی یکی از کانال‌های اجباری در این مدت باعث برگشت پاداش می‌شود.\n"
        "• پس از پایان ۷ روز، خروج از کانال‌ها دیگر روی پاداش اثر ندارد و کاربر از جوین اجباری معاف می‌شود.\n"
        "• دعوت از خود یا ثبت دوباره یک کاربر به‌عنوان دعوت جدید پذیرفته نمی‌شود."
    )
    send_message(chat_id, rules, rules_keyboard())


def persian_digits(value: str) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def withdrawal_choice_keyboard() -> dict:
    return {"inline_keyboard": [[
        {"text": "🎁 پاکت هدیه", "callback_data": "withdraw:method:gift"},
        {"text": "💳 کارت", "callback_data": "withdraw:method:card"},
    ]]}


def withdrawal_confirm_keyboard() -> dict:
    return {"inline_keyboard": [[
        {"text": "✅ تأیید", "callback_data": "withdraw:confirm"},
        {"text": "❌ خیر", "callback_data": "withdraw:cancel"},
    ]]}


def admin_withdrawal_keyboard(request_id: int) -> dict:
    return {"inline_keyboard": [
        [{"text": "💬 پیام به کاربر", "callback_data": f"adminwd:message:{request_id}"}],
        [
            {"text": "✅ تأیید", "callback_data": f"adminwd:approve:{request_id}"},
            {"text": "❌ رد", "callback_data": f"adminwd:reject:{request_id}"},
        ],
    ]}


def begin_withdrawal(chat_id: int, user_id: int) -> None:
    treasury = database.get_treasury_summary()
    if treasury["available"] <= 0:
        send_message(chat_id, "فعلا نمیتونی از کیف پولت برداشت کنی\nاین به معنی این نیست که نمیتونی کاربر دعوت کنی و ماداش بگیری!", MAIN_KEYBOARD)
        return
    balance = database.get_wallet_balance(user_id)
    if balance <= 0:
        send_message(chat_id, "💰 موجودی کیف پول شما برای برداشت کافی نیست.", MAIN_KEYBOARD)
        return
    send_message(chat_id, "💳 روش برداشت خود را انتخاب کنید:", withdrawal_choice_keyboard())


def ask_withdrawal_confirmation(chat_id: int, user_id: int, data: dict) -> None:
    amount = int(data["amount"])
    database.set_user_state(user_id, "withdraw_confirm", data)
    send_message(
        chat_id,
        f"آیا مطمئنی می‌خواهی مبلغ {amount:,} تومان از کیف پول خود برداشت کنی؟",
        withdrawal_confirm_keyboard(),
    )


def notify_admins_withdrawal(request_id: int) -> None:
    request = database.get_withdrawal_request(request_id)
    if not request:
        return
    username = f"@{request['username']}" if request.get("username") else "ندارد"
    now = datetime.now().astimezone()
    date_text = persian_digits(now.strftime("%Y/%m/%d"))
    time_text = persian_digits(now.strftime("%H:%M"))
    method_text = "🎁 پاکت هدیه" if request["method"] == "gift" else "💳 کارت بانکی"
    message = (
        "🆕 درخواست جدید پرداخت\n"
        f"آیدی درخواست‌دهنده: {username}\n"
        f"آیدی عددی درخواست‌دهنده: {request['user_id']}\n"
        f"مبلغ برداشت: {int(request['amount']):,} تومان\n"
        f"روش برداشت: {method_text}\n"
        f"تاریخ برداشت: {date_text}\n"
        f"ساعت برداشت: {time_text}"
    )
    if request["method"] == "card":
        message += (
            f"\nشماره کارت: {request['card_number']}"
            f"\nنام صاحب کارت: {request['cardholder']}"
        )
    message += "\n\nاین درخواست را تأیید می‌کنی؟"
    for admin_id in configured_admin_ids():
        try:
            send_message(int(admin_id), message, admin_withdrawal_keyboard(request_id))
        except Exception as exc:
            logger.warning("ارسال درخواست برداشت به ادمین %s ناموفق بود: %s", admin_id, exc)


def notify_withdrawal_channel(request: dict[str, Any]) -> None:
    """اعلام برداشت تأییدشده در کانال اصلی؛ خطای ارسال نباید وضعیت مالی را برگرداند."""
    channel = str(getattr(config, "MAIN_CHANNEL_USERNAME", "") or "").strip()
    if not channel:
        logger.warning("کانال اعلام برداشت در config.py تنظیم نشده است.")
        return
    if not channel.startswith("@") and not channel.lstrip("-").isdigit():
        channel = "@" + channel

    user_id = int(request["user_id"])
    display_name = (
        "@" + str(request["username"]).lstrip("@")
        if request.get("username")
        else str(request.get("first_name") or f"کاربر {user_id}")
    )
    bot_username = BOT_USERNAME or "Daramad_yarbot"
    message = (
        f"🎉 [{display_name}](uid:{user_id}) پاداش اعتمادش رو دریافت کرد! 🎊\n\n"
        f"💸 میزان برداشت از ربات: {int(request['amount']):,} تومان\n"
        "🚀 تو هم می‌تونی به جمع ما بپیوندی و درآمد داشته باشی!\n"
        "فقط کافیه همین الان وارد ربات ما بشی و شروع کنی:\n\n"
        "📢 دیگه منتظر چی هستی؟\n"
        f"👉 آیدی بات @{bot_username}"
    )
    keyboard = {
        "inline_keyboard": [[
            {
                "text": "🚀 ورود به ربات و کسب درآمد",
                "url": f"https://ble.ir/{bot_username}?start=earn",
            }
        ]]
    }
    try:
        send_message(channel, message, keyboard)
    except Exception as exc:
        logger.warning("اعلام برداشت شماره %s در کانال %s ناموفق بود: %s", request.get("id"), channel, exc)


def process_withdrawal_admin_callback(callback_id: str, data: str, admin_id: int, chat_id: int) -> None:
    parts = data.split(":")
    if len(parts) != 3:
        answer_callback(callback_id, "درخواست نامعتبر است.")
        return
    action, request_id = parts[1], int(parts[2])
    if not is_admin(admin_id):
        answer_callback(callback_id, "شما دسترسی مدیریت ندارید.")
        return
    request = database.get_withdrawal_request(request_id)
    if not request:
        answer_callback(callback_id, "درخواست پیدا نشد.")
        return
    if action == "message":
        database.set_user_state(admin_id, "withdraw_admin_message", {"request_id": request_id})
        answer_callback(callback_id)
        send_message(chat_id, f"💬 پیام خود برای کاربر {request['user_id']} را ارسال کنید:")
        return
    if action not in ("approve", "reject"):
        answer_callback(callback_id, "عملیات نامعتبر است.")
        return
    result = database.review_withdrawal_request(request_id, admin_id, action == "approve")
    if not result.get("ok"):
        answer_callback(callback_id, "این درخواست قبلاً بررسی شده یا وجود ندارد.")
        return
    if action == "approve":
        notify_withdrawal_channel(request)
    answer_callback(callback_id, "درخواست ثبت شد.")
    if action == "approve":
        send_message(result["user_id"], f"✅ درخواست برداشت شما به مبلغ {result['amount']:,} تومان توسط تیم مدیریتی تأیید شد.")
        send_message(chat_id, f"✅ درخواست شماره {request_id} تأیید شد.")
    else:
        send_message(result["user_id"], f"❌ درخواست برداشت شما رد شد و مبلغ {result['amount']:,} تومان به کیف پول شما برگشت.")
        send_message(chat_id, f"❌ درخواست شماره {request_id} رد شد و مبلغ به کیف پول کاربر برگشت.")


def show_treasury_admin(chat_id: int, user_id: int) -> None:
    if not is_admin(user_id):
        send_message(chat_id, "⛔️ دسترسی غیرمجاز.")
        return
    summary = database.get_treasury_summary()
    send_message(
        chat_id,
        "🏦 خزانه درآمدیار\n\n"
        f"موجودی کل خزانه: {summary['balance']:,} تومان\n"
        f"مبلغ رزروشده برای برداشت‌ها: {summary['reserved']:,} تومان\n"
        f"موجودی قابل‌برداشت: {summary['available']:,} تومان",
        {"inline_keyboard": [
            [{"text": "➕ واریز دستی به خزانه", "callback_data": "treasury:deposit"}],
            [{"text": "🔄 به‌روزرسانی", "callback_data": "treasury:refresh"}],
            [{"text": "🔙 بازگشت به پنل مدیریت", "callback_data": "treasury:back"}],
        ]},
    )


def show_admin_stats(chat_id: int, user_id: int) -> None:
    if not is_admin(user_id):
        send_message(chat_id, "⛔️ دسترسی غیرمجاز.", MAIN_KEYBOARD)
        return
    stats = database.get_admin_stats()
    send_message(
        chat_id,
        "📊 آمار ربات درآمدیار\n\n"
        f"👥 کل کاربران ثبت‌شده: {stats['total_users']:,}\n"
        f"🆕 عضویت‌های امروز: {stats['today_users']:,}\n"
        f"🗓 عضویت‌های این ماه: {stats['month_users']:,}\n\n"
        f"🔗 کل کاربران دعوت‌شده: {stats['total_invited']:,}\n"
        f"🌱 دعوت‌شده‌های امروز: {stats['today_invited']:,}",
        MAIN_KEYBOARD,
    )


def show_referral_leaderboard(chat_id: int) -> None:
    leaders = database.get_top_referrers(10)
    if not leaders:
        send_message(chat_id, "🏆 هنوز دعوتی ثبت نشده است.", MAIN_KEYBOARD)
        return
    medals = ("🥇", "🥈", "🥉") + ("🎖️",) * 7
    lines = ["🌟 *برترین کاربران*", ""]
    for index, leader in enumerate(leaders):
        display_name = str(leader.get("first_name") or "").strip()
        if not display_name:
            display_name = f"کاربر {int(leader['user_id'])}"
        display_name = display_name.replace("[", "").replace("]", "").replace("\\n", " ")
        lines.append(
            f"{medals[index]} - [{display_name}](uid:{int(leader['user_id'])})"
            f" | {int(leader['invite_count']):,} زیرمجموعه"
        )
    send_message(chat_id, "\n".join(lines), MAIN_KEYBOARD)


def show_pending_withdrawals(chat_id: int, user_id: int) -> None:
    if not is_admin(user_id):
        send_message(chat_id, "⛔️ دسترسی غیرمجاز.", MAIN_KEYBOARD)
        return
    requests_list = database.get_pending_withdrawal_requests(50)
    if not requests_list:
        send_message(chat_id, "📋 در حال حاضر درخواست برداشتِ در انتظار بررسی وجود ندارد.")
        sponsorship.show_admin_panel(chat_id, user_id)
        return
    for request in requests_list:
        method_text = "🎁 پاکت هدیه" if request["method"] == "gift" else "💳 کارت بانکی"
        display_name = str(request.get("first_name") or "بدون نام")
        caption = (
            f"📋 درخواست برداشت شماره {int(request['id'])}\n"
            f"نام کاربر: {display_name}\n"
            f"شناسه عددی: {int(request['user_id'])}\n"
            f"مبلغ: {int(request['amount']):,} تومان\n"
            f"روش برداشت: {method_text}\n"
            f"تاریخ ثبت: {request.get('created_at') or 'نامشخص'}\n"
            "وضعیت: در انتظار بررسی"
        )
        if request["method"] == "card":
            caption += (
                f"\nشماره کارت: {request.get('card_number') or 'ثبت نشده'}"
                f"\nنام صاحب کارت: {request.get('cardholder') or 'ثبت نشده'}"
            )
        send_message(chat_id, caption, admin_withdrawal_keyboard(int(request["id"])))
    send_message(chat_id, "🏁 پایان فهرست درخواست‌های برداشت.")
    sponsorship.show_admin_panel(chat_id, user_id)


def notify_referral_reversal(result: dict[str, Any]) -> None:
    try:
        amount = int(result["amount"])
        debited = int(result.get("debited", amount))
        debt_added = int(result.get("debt_added", 0))
        detail = f"{debited:,} تومان از موجودی کیف پول کسر شد."
        if debt_added:
            detail += f" به‌دلیل کافی نبودن موجودی، {debt_added:,} تومان بدهی ثبت شد و از پاداش‌های بعدی تسویه می‌شود."
        send_message(
            int(result["referrer_id"]),
            "⚠️ پاداش زیرمجموعه‌گیری برگشت داده شد.\n"
            f"کاربر دعوت‌شده از یکی از کانال‌های جوین اجباری خارج شد؛ مبلغ پاداش {amount:,} تومان لغو شد.\n"
            f"{detail}",
            MAIN_KEYBOARD,
        )
    except Exception as exc:
        logger.warning("اعلان برگشت پاداش به معرف ارسال نشد: %s", exc)


def referral_membership_monitor() -> None:
    """بررسی عضویت‌ها در نخ جداگانه؛ خطاهای API هرگز به‌عنوان خروج تلقی نمی‌شوند."""
    worker_session = requests.Session()
    cursor = 0
    while True:
        try:
            channels = database.get_required_channels()
            referrals = database.get_referrals_to_monitor(
                cursor, REFERRAL_MONITOR_BATCH_SIZE
            )
            if not referrals:
                cursor = 0
                time.sleep(REFERRAL_MONITOR_INTERVAL)
                continue

            for referral in referrals:
                invited_user_id = int(referral["invited_user_id"])
                cursor = invited_user_id
                for channel in channels:
                    try:
                        member = api_request(
                            "getChatMember",
                            params={
                                "chat_id": int(channel["chat_id"]),
                                "user_id": invited_user_id,
                            },
                            request_session=worker_session,
                        ).get("result") or {}
                    except Exception as exc:
                        # در API بله عضو خارج‌شده ممکن است به‌جای status=left با خطای «عضو پیدا نشد» برگردد.
                        error_text = str(exc).lower()
                        not_member_error = any(
                            marker in error_text
                            for marker in (
                                "user not found",
                                "member not found",
                                "participant not found",
                                "not a member",
                                "user_id_invalid",
                                "user id is invalid",
                            )
                        )
                        if not not_member_error:
                            logger.warning(
                                "بررسی عضویت زیرمجموعه %s در کانال %s ناموفق بود؛ خروج ثبت نشد: %s",
                                invited_user_id, channel.get("username"), exc,
                            )
                            continue
                        result = database.reverse_referral_reward(
                            invited_user_id, int(channel["chat_id"])
                        )
                        if result.get("ok"):
                            _referral_notification_queue.put(result)
                        break

                    status = str(member.get("status") or "").lower()
                    if not status:
                        continue
                    present = status in ("member", "administrator", "creator", "admin", "owner")
                    if status == "restricted":
                        present = member.get("is_member") is True
                    absent = status in ("left", "kicked", "banned") or (
                        status == "restricted" and member.get("is_member") is False
                    )
                    if absent:
                        result = database.reverse_referral_reward(
                            invited_user_id, int(channel["chat_id"])
                        )
                        if result.get("ok"):
                            _referral_notification_queue.put(result)
                        break
                    if not present:
                        # وضعیت ناشناخته را خروج فرض نمی‌کنیم تا خطای API باعث کسر اشتباه نشود.
                        continue
        except Exception as exc:
            logger.exception("خطا در پایش عضویت زیرمجموعه‌ها: %s", exc)
        time.sleep(REFERRAL_MONITOR_INTERVAL)


def drain_referral_notifications() -> None:
    while True:
        try:
            result = _referral_notification_queue.get_nowait()
        except queue.Empty:
            return
        notify_referral_reversal(result)



def handle_callback(callback: dict[str, Any]) -> None:
    callback_id = str(callback.get("id", ""))
    data = str(callback.get("data", ""))
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    user = callback.get("from") or {}
    chat_id = chat.get("id")
    user_id = user.get("id")

    if not callback_id:
        return

    try:
        if data == "membership:check":
            sponsorship.handle_callback(callback, BOT_ID)
            if user_id is not None and chat_id is not None:
                pending_action = database.get_user_state(int(user_id))
                if pending_action and pending_action.get("state") == "open_earning_after_membership":
                    if sponsorship.require_membership(int(user_id), int(chat_id), BOT_ID):
                        database.clear_user_state(int(user_id))
                        show_earning(int(chat_id), int(user_id))
            return

        if data.startswith(("earning:", "treasury:", "required:", "sponsorpay:", "adminwd:", "sponsoradmin:", "withdraw:method:")):
            if user_id is not None:
                database.clear_user_state(int(user_id))

        if data.startswith("treasury:") and chat_id is not None and user_id is not None:
            if not is_admin(int(user_id)):
                answer_callback(callback_id, "دسترسی غیرمجاز.")
                return
            action = data.split(":", 1)[1]
            if action == "deposit":
                database.set_user_state(int(user_id), "treasury_deposit_amount", {})
                answer_callback(callback_id)
                send_message(int(chat_id), "💰 مبلغی را که می‌خواهی به خزانه اضافه کنی، به تومان وارد کن:")
            elif action == "refresh":
                answer_callback(callback_id, "موجودی به‌روزرسانی شد.")
                show_treasury_admin(int(chat_id), int(user_id))
            elif action == "back":
                answer_callback(callback_id)
                sponsorship.show_admin_panel(int(chat_id), int(user_id))
            else:
                answer_callback(callback_id, "عملیات نامعتبر است.")
            return

        if user_id is not None and chat_id is not None:
            if not sponsorship.require_membership(int(user_id), int(chat_id), BOT_ID):
                answer_callback(callback_id, "ابتدا عضو کانال‌های اسپانسری شوید.")
                return

        if sponsor_payments.handle_callback(callback):
            return

        if sponsorship.handle_callback(callback, BOT_ID):
            return
        if data.startswith("adminwd:") and chat_id is not None and user_id is not None:
            process_withdrawal_admin_callback(callback_id, data, int(user_id), int(chat_id))
        elif data.startswith("withdraw:method:") and chat_id is not None and user_id is not None:
            method = data.rsplit(":", 1)[-1]
            if method not in ("gift", "card"):
                answer_callback(callback_id, "روش برداشت نامعتبر است.")
                return
            balance = database.get_wallet_balance(int(user_id))
            database.set_user_state(int(user_id), "withdraw_amount", {"method": method})
            answer_callback(callback_id)
            method_name = "پاکت هدیه" if method == "gift" else "کارت"
            send_message(
                int(chat_id),
                f"روش انتخابی: {method_name}\nمبلغ کیف پول شما: {balance:,} تومان\nچقدر از موجودی کیف پول خود را می‌خواهید برداشت کنید؟ مبلغ را به تومان وارد کنید.",
            )
        elif data == "withdraw:confirm" and chat_id is not None and user_id is not None:
            state = database.get_user_state(int(user_id))
            if not state or state["state"] != "withdraw_confirm":
                answer_callback(callback_id, "درخواست فعالی پیدا نشد.")
                return
            details = state["data"]
            try:
                request_id = database.create_withdrawal_request(
                    int(user_id), int(details["amount"]), str(details["method"]),
                    str(details.get("card_number", "")), str(details.get("cardholder", "")),
                )
            except (ValueError, KeyError) as exc:
                database.clear_user_state(int(user_id))
                answer_callback(callback_id, str(exc))
                send_message(int(chat_id), str(exc), MAIN_KEYBOARD)
                return
            database.clear_user_state(int(user_id))
            answer_callback(callback_id, "درخواست برداشت ثبت شد.")
            amount = int(details["amount"])
            notify_admins_withdrawal(request_id)
            send_message(
                int(chat_id),
                f"مبلغ {amount:,} تومان از کیف پول شما کم شد.\n- {amount:,} تومان\n\nلطفاً منتظر باشید تا تیم مدیریتی درخواست شما را بررسی و پرداخت را انجام دهد.",
                MAIN_KEYBOARD,
            )
        elif data == "withdraw:cancel" and user_id is not None:
            database.clear_user_state(int(user_id))
            answer_callback(callback_id, "درخواست لغو شد.")
        elif data == "earning:rules" and chat_id is not None:
            answer_callback(callback_id)
            show_reward_rules(int(chat_id))
        elif data == "earning:home" and chat_id is not None:
            answer_callback(callback_id)
            show_main_menu(int(chat_id), str(user.get("first_name") or ""), int(user_id) if user_id is not None else None)
        elif data == "earning:details" and chat_id is not None and user_id is not None:
            answer_callback(callback_id)
            send_message(int(chat_id), earning_details_text(int(user_id)), earning_keyboard(int(user_id)))
        else:
            answer_callback(callback_id, "این دکمه معتبر نیست.")
    except Exception as exc:
        logger.error("پردازش دکمه ناموفق بود: %s", exc)
        try:
            answer_callback(callback_id, "انجام عملیات ناموفق بود.")
        except Exception:
            pass


def handle_user_message(message: dict[str, Any]) -> None:
    chat = message.get("chat") or {}
    user = message.get("from") or {}
    chat_id = chat.get("id")
    user_id = user.get("id")
    text = (message.get("text") or "").strip()

    if chat_id is None or user_id is None:
        return

    user_id = int(user_id)

    if message.get("successful_payment"):
        sponsor_payments.handle_successful_payment(message)
        return

    if text.startswith("/start") or text in ("استارت", "شروع"):
        database.clear_user_state(user_id)
        start_payload = text.split(maxsplit=1)[1].strip() if text.startswith("/start") and len(text.split(maxsplit=1)) > 1 else ""
        referrer_id = parse_referrer(text) if text.startswith("/start") else None
        result = database.register_user(
            user_id=user_id,
            first_name=user.get("first_name", ""),
            username=user.get("username"),
            referrer_id=referrer_id,
            invite_reward=int(getattr(config, "INVITE_REWARD", 500)),
        )
        if result.get("referral_created") and result.get("referrer_id"):
            try:
                send_message(
                    int(result["referrer_id"]),
                    "🎉🎊 یک زیرمجموعه جدید با لینک شما وارد شد!\n"
                    "برای دریافت پاداش، کاربر باید عضو تمام کانال‌های جوین اجباری شود.\n"
                    "بعد از تکمیل عضویت، پاداش به کیف پول شما اضافه می‌شود و عضویت او تا ۷ روز بررسی خواهد شد.",
                    MAIN_KEYBOARD,
                )
            except Exception as exc:
                logger.warning("ارسال اعلان ورود زیرمجموعه ناموفق بود: %s", exc)
        if start_payload == "earn":
            database.set_user_state(user_id, "open_earning_after_membership", {})
        if sponsorship.require_membership(user_id, int(chat_id), BOT_ID):
            if start_payload == "earn":
                database.clear_user_state(user_id)
                show_earning(chat_id, user_id)
            else:
                show_main_menu(chat_id, user.get("first_name", ""), user_id)
        return

    database.register_user(
        user_id=user_id,
        first_name=user.get("first_name", ""),
        username=user.get("username"),
    )

    if text in CANCEL_TEXTS:
        database.clear_user_state(user_id)
        if sponsorship.require_membership(user_id, int(chat_id), BOT_ID):
            show_main_menu(chat_id, user.get("first_name", ""), user_id)
        return

    if not sponsorship.require_membership(user_id, int(chat_id), BOT_ID):
        return

    if text in NAVIGATION_TEXTS:
        database.clear_user_state(user_id)

    current_state = database.get_user_state(user_id)
    if current_state and current_state.get("state") == "admin_broadcast_wait":
        if not is_admin(user_id):
            database.clear_user_state(user_id)
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.", MAIN_KEYBOARD)
            return
        start_admin_broadcast(user_id, chat_id, message)
        return

    if text == "🏦 خزانه درآمدیار":
        if not is_admin(user_id):
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.")
        else:
            show_treasury_admin(chat_id, user_id)
        return

    if text == "📋 درخواست‌های برداشت":
        show_pending_withdrawals(chat_id, user_id)
        return

    if text == "📣 ارسال همگانی":
        if not is_admin(user_id):
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.", MAIN_KEYBOARD)
        else:
            database.set_user_state(user_id, "admin_broadcast_wait", {})
            send_message(
                chat_id,
                "📣 پیام موردنظرت را بفرست.\n\n"
                "• اگر پیام را فوروارد کنی، همان پیام با حالت فوروارد برای همه ارسال می‌شود؛ "
                "فوروارد عکس، ویدئو و بنر دارای لینک هم حفظ می‌شود.\n"
                "• اگر متن را خودت بنویسی، متن معمولی ارسال می‌شود و فوروارد نخواهد شد.\n"
                "برای لغو، «لغو» را بفرست.",
            )
        return

    if text == "🏆 برترین دعوت‌کنندگان":
        show_referral_leaderboard(chat_id)
        return

    if sponsor_payments.handle_message(message):
        return

    if sponsorship.handle_message(message):
        return

    current_state = database.get_user_state(user_id)
    if current_state and current_state["state"] == "treasury_deposit_amount":
        if not is_admin(user_id):
            database.clear_user_state(user_id)
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.")
            return
        normalized = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")).replace(",", "").replace("٬", "").replace(" ", "")
        try:
            amount = int(normalized)
            database.add_treasury_deposit(amount, user_id)
        except (ValueError, TypeError) as exc:
            send_message(chat_id, str(exc) or "لطفاً مبلغ معتبر و بزرگ‌تر از صفر وارد کن.")
            return
        database.clear_user_state(user_id)
        summary = database.get_treasury_summary()
        send_message(chat_id, f"✅ مبلغ {amount:,} تومان به خزانه اضافه شد.\nموجودی قابل‌برداشت فعلی: {summary['available']:,} تومان")
        show_treasury_admin(chat_id, user_id)
        return

    if current_state and current_state["state"] == "withdraw_admin_message":
        if not is_admin(user_id):
            database.clear_user_state(user_id)
            send_message(chat_id, "⛔️ دسترسی غیرمجاز.")
            return
        request = database.get_withdrawal_request(int(current_state["data"].get("request_id", 0)))
        database.clear_user_state(user_id)
        if not request:
            send_message(chat_id, "🔎 درخواست برداشت پیدا نشد.")
            return
        send_message(
            int(request["user_id"]),
            "💬 پیام از تیم مدیریتی:\\n" + text,
            MAIN_KEYBOARD,
        )
        send_message(chat_id, "✅ پیام شما برای کاربر ارسال شد.")
        return

    if current_state and current_state["state"] == "withdraw_amount":
        normalized = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")).replace(",", "").replace("٬", "").strip()
        try:
            amount = int(normalized)
        except ValueError:
            send_message(chat_id, "🔢 لطفاً مبلغ را فقط به‌صورت عدد وارد کن.")
            return
        if amount <= 0:
            send_message(chat_id, "⚠️ مبلغ باید بیشتر از صفر باشد.")
            return
        balance = database.get_wallet_balance(user_id)
        if amount > balance:
            send_message(chat_id, f"💰 موجودی شما کافی نیست. موجودی فعلی: {balance:,} تومان")
            return
        treasury = database.get_treasury_summary()
        if amount > treasury["available"]:
            database.clear_user_state(user_id)
            send_message(chat_id, "فعلا نمیتونی از کیف پولت برداشت کنی\nاین به معنی این نیست که نمیتونی کاربر دعوت کنی و ماداش بگیری!", MAIN_KEYBOARD)
            return
        details = {"method": current_state["data"].get("method", "gift"), "amount": amount}
        if details["method"] == "card":
            database.set_user_state(user_id, "withdraw_card", details)
            send_message(
                chat_id,
                "لطفاً شماره کارت بانکی خود را همراه با نام صاحب کارت ارسال کنید 🙏🏻\n\n"
                "نمونه:\n0000-0000-0000-0000\nنام و نام خانوادگی",
            )
        else:
            ask_withdrawal_confirmation(chat_id, user_id, details)
        return

    if current_state and current_state["state"] == "withdraw_card":
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) >= 2:
            raw_card_number, cardholder = lines[0], " ".join(lines[1:])
        else:
            pieces = text.split()
            if len(pieces) < 2:
                send_message(chat_id, "لطفاً شماره کارت ۱۶ رقمی را همراه با نام و نام خانوادگی صاحب کارت بفرستید. 🙏🏻\nمثال:\n6037 9912 3456 7890\nنام و نام خانوادگی")
                return
            raw_card_number, cardholder = pieces[0], " ".join(pieces[1:])
        normalized_card = raw_card_number.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        card_number = "".join(ch for ch in normalized_card if ch.isdigit())
        if len(card_number) != 16:
            send_message(chat_id, "شماره کارت معتبر نیست. لطفاً شماره کارت ۱۶ رقمی را دوباره ارسال کنید. 🙏🏻")
            return
        if not cardholder.strip() or not any(ch.isalpha() for ch in cardholder):
            send_message(chat_id, "لطفاً نام و نام خانوادگی صاحب کارت را هم همراه شماره کارت ارسال کنید. 🙏🏻")
            return
        details = dict(current_state["data"])
        details["card_number"] = card_number
        details["cardholder"] = cardholder
        ask_withdrawal_confirmation(chat_id, user_id, details)
        return

    if text == "💸 برداشت از کیف پول":
        begin_withdrawal(chat_id, user_id)
        return

    if text == "💰 کیف پول":
        balance = database.get_wallet_balance(user_id)
        stats = database.get_referral_stats(user_id)
        send_message(
            chat_id,
            f"💰 کیف پول شما\n\nموجودی: {balance:,} تومان\nدعوت‌های ثبت‌شده: {stats['invited']:,}\nدعوت‌های دارای پاداش: {stats['rewarded']:,}",
            MAIN_KEYBOARD,
        )
        return

    if text in ("💵 کسب درآمد", "کسب درآمد", "🟢 کسب درآمد"):
        show_earning(chat_id, user_id)
        return

    if text == "📖 راهنما":
        send_message(
            chat_id,
            "📖 راهنمای درآمد یار\n\n"
            "۱. از بخش «کسب درآمد» لینک اختصاصی خودت را دریافت کن.\n"
            "۲. کاربر جدید باید برای اولین بار از همان لینک وارد ربات شود.\n"
            "۳. او باید عضو تمام کانال‌های جوین اجباری شود تا پاداش به کیف پولت اضافه شود.\n"
            "۴. عضویت او تا ۷ روز بررسی می‌شود؛ خروج در این مدت باعث برگشت پاداش می‌شود.\n"
            "۵. بعد از ۷ روز، محدودیت جوین اجباری برای او تمام می‌شود.",
            MAIN_KEYBOARD,
        )
        return

    if text in ("🛠 پنل مدیریت", "/admin"):
        if is_admin(user_id):
            sponsorship.show_admin_panel(chat_id, user_id)
        else:
            send_message(chat_id, "⛔️ دسترسی به پنل مدیریت نداری.", MAIN_KEYBOARD)
        return

    if text == "📊 آمار ربات":
        show_admin_stats(chat_id, user_id)
        return


def run() -> None:
    global BOT_USERNAME, BOT_ID

    token = str(getattr(config, "BOT_TOKEN", "")).strip()
    if not token or token == "PASTE_YOUR_BALE_BOT_TOKEN_HERE":
        raise SystemExit("ابتدا BOT_TOKEN را در config.py تنظیم کن.")

    database.init_db()
    me = api_request("getMe").get("result", {})
    BOT_USERNAME = str(me.get("username") or "").lstrip("@")
    BOT_ID = int(me.get("id") or 0)
    sponsor_payments.configure(
        send_message=send_message,
        send_photo=send_photo,
        answer_callback=answer_callback,
        api_request=api_request,
        is_admin=is_admin,
        bot_id=BOT_ID,
    )
    if not BOT_USERNAME:
        raise SystemExit("نام کاربری ربات از بله دریافت نشد؛ لینک دعوت ساخته نمی‌شود.")

    logger.info("ربات درآمد یار با نام @%s متصل شد.", BOT_USERNAME)

    monitor_thread = threading.Thread(
        target=referral_membership_monitor,
        name="referral-membership-monitor",
        daemon=True,
    )
    monitor_thread.start()

    offset = 0
    last_referral_finalize = 0.0
    while True:
        try:
            now = time.monotonic()
            if now - last_referral_finalize >= 60:
                database.finalize_expired_referrals()
                last_referral_finalize = now
            drain_referral_notifications()

            result = api_request(
                "getUpdates",
                params={"offset": offset, "timeout": config.POLLING_TIMEOUT},
            )
            for update in result.get("result", []):
                offset = max(offset, int(update.get("update_id", 0)) + 1)
                try:
                    if update.get("message"):
                        handle_user_message(update["message"])
                    elif update.get("callback_query"):
                        handle_callback(update["callback_query"])
                    elif update.get("pre_checkout_query"):
                        sponsor_payments.handle_pre_checkout_query(update["pre_checkout_query"])
                except Exception as exc:
                    logger.error("پردازش رویداد ناموفق بود: %s", exc)
        except KeyboardInterrupt:
            logger.info("ربات متوقف شد.")
            break
        except Exception as exc:
            logger.error("خطا در ارتباط با بله: %s؛ تلاش مجدد پس از 5 ثانیه", exc)
            time.sleep(5)


if __name__ == "__main__":
    run()