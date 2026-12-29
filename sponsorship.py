from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Callable

import config
import database

logger = logging.getLogger(__name__)


def _configured_admin_ids() -> tuple[int, ...]:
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


def _username(value: str) -> str | None:
    value = str(value or "").strip()
    if not value.startswith("@"):
        return None
    if not re.fullmatch(r"@[A-Za-z0-9_]{5,32}", value):
        return None
    return value


def _chat_info(api_request: Callable, username: str) -> dict:
    result = api_request("getChat", params={"chat_id": username}).get("result") or {}
    if result.get("type") != "channel":
        raise ValueError("این آیدی مربوط به یک کانال معتبر نیست.")
    return result


def _bot_is_admin(api_request: Callable, chat_id: int, bot_id: int) -> bool:
    member = api_request(
        "getChatMember",
        params={"chat_id": int(chat_id), "user_id": int(bot_id)},
    ).get("result") or {}
    status = str(member.get("status") or "").strip().lower()
    if status not in ("administrator", "creator", "admin", "owner"):
        return False
    # Bale may require the bot to have member-management permission for getChatMember.
    if "can_restrict_members" in member and member.get("can_restrict_members") is False:
        return False
    return True


def _member_of_all(api_request: Callable, user_id: int) -> bool:
    """Check every required channel, rejecting invalid user IDs before API calls."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        logger.warning("بررسی جوین اجباری با شناسه کاربر نامعتبر انجام نشد: %r", user_id)
        return False

    if user_id <= 0:
        logger.warning("بررسی جوین اجباری با شناسه کاربر نامعتبر انجام نشد: %s", user_id)
        return False

    channels = database.get_required_channels()
    for channel in channels:
        channel_name = str(channel.get("username") or channel.get("chat_id") or "کانال")
        numeric_id = channel.get("chat_id")
        username = str(channel.get("username") or "").strip()
        chat_refs = []
        for candidate in (numeric_id, username):
            if candidate not in (None, "") and candidate not in chat_refs:
                chat_refs.append(candidate)

        member = None
        last_error = None
        for chat_ref in chat_refs:
            try:
                response = api_request(
                    "getChatMember",
                    params={"chat_id": chat_ref, "user_id": user_id},
                )
                member = (response or {}).get("result") or {}
                break
            except Exception as exc:
                last_error = exc

        if member is None:
            logger.error(
                "بررسی عضویت کاربر %s در کانال %s با آیدی عددی و یوزرنیم ناموفق بود: %s",
                user_id, channel_name, last_error,
            )
            return False

        status = str(member.get("status") or "").strip().lower()
        is_member = member.get("is_member") is True

        if status in ("member", "administrator", "creator", "admin", "owner"):
            continue
        if status == "restricted" and is_member:
            continue
        logger.info(
            "جوین اجباری: کاربر %s عضو کانال %s نیست؛ status=%s",
            user_id, channel_name, status or "نامشخص",
        )
        return False
    return True


def membership_keyboard() -> dict:
    rows = []
    for channel in database.get_required_channels():
        username = str(channel["username"]).lstrip("@")
        rows.append([{
            "text": "عضویت در کانال اسپانسری",
            "url": f"https://ble.ir/{username}",
        }])
    rows.append([{
        "text": "🔄 بررسی عضویت",
        "callback_data": "membership:check",
    }])
    return {"inline_keyboard": rows}


def show_membership_gate(chat_id: int) -> None:
    channels = database.get_required_channels()
    if not channels:
        return
    send = (
        "🔒 برای استفاده از امکانات درآمد یار، ابتدا عضو تمام کانال‌های اسپانسری ما شو.\n\n"
        "بعد از عضویت در همه کانال‌ها، دکمه «بررسی عضویت» را بزن."
    )
    _send_message(chat_id, send, membership_keyboard())


# These callbacks are injected by main.py to keep the existing API/session layer.
_send_message: Callable | None = None
_send_photo: Callable | None = None
_answer_callback: Callable | None = None
_api_request: Callable | None = None
_is_admin: Callable | None = None
_main_keyboard: dict | None = None
_main_keyboard_for: Callable | None = None


def configure(
    send_message: Callable,
    send_photo: Callable,
    answer_callback: Callable,
    api_request: Callable,
    is_admin: Callable,
    main_keyboard: dict,
    main_keyboard_for: Callable | None = None,
) -> None:
    global _send_message, _send_photo, _answer_callback
    global _api_request, _is_admin, _main_keyboard, _main_keyboard_for
    _send_message = send_message
    _send_photo = send_photo
    _answer_callback = answer_callback
    _api_request = api_request
    _is_admin = is_admin
    _main_keyboard = main_keyboard
    _main_keyboard_for = main_keyboard_for


def _keyboard_for_user(user_id: int) -> dict:
    if _main_keyboard_for:
        return _main_keyboard_for(int(user_id))
    return _main_keyboard


def require_membership(user_id: int, chat_id: int, bot_id: int) -> bool:
    try:
        user_id = int(user_id)
        chat_id = int(chat_id)
    except (TypeError, ValueError):
        logger.warning("درخواست بررسی جوین اجباری دارای شناسه نامعتبر بود.")
        return False

    if user_id <= 0 or chat_id <= 0:
        logger.warning(
            "درخواست بررسی جوین اجباری با شناسه نامعتبر رد شد: user_id=%s chat_id=%s",
            user_id, chat_id,
        )
        return False

    if _is_admin and _is_admin(user_id):
        return True

    # زیرمجموعه‌ای که دوره هفت‌روزه‌اش تمام شده، دیگر مشمول جوین اجباری نیست.
    if database.is_referral_membership_finished(user_id):
        return True

    if _member_of_all(_api_request, user_id):
        # پاداش فقط پس از عضویت در تمام کانال‌های فعلی و فقط یک‌بار آزاد می‌شود.
        reward = database.qualify_referral_reward(user_id)
        if reward.get("credited"):
            try:
                amount = int(reward["amount"])
                wallet_credit = int(reward.get("wallet_credit", amount))
                debt_paid = int(reward.get("debt_paid", 0))
                detail = f"مبلغ {wallet_credit:,} تومان به کیف پولت اضافه شد."
                if debt_paid:
                    detail += f" مبلغ {debt_paid:,} تومان هم بابت بدهی قبلی تسویه شد."
                _send_message(
                    int(reward["referrer_id"]),
                    "🎉 پاداش زیرمجموعه‌گیری تأیید شد!\n"
                    f"زیرمجموعه شما عضو تمام کانال‌های اجباری شد و پاداش {amount:,} تومانی فعال شد.\n"
                    f"{detail}\n"
                    "از این لحظه عضویت او تا ۷ روز بررسی می‌شود.",
                    _keyboard_for_user(int(reward["referrer_id"])),
                )
            except Exception as exc:
                logger.warning("اعلان تأیید پاداش دعوت ارسال نشد: %s", exc)
        return True

    show_membership_gate(chat_id)
    return False


def start_sponsor(chat_id: int, user_id: int) -> None:
    text = (
        "📢 شرایط اسپانسر شدن\n\n"
        "🎯 برای اسپانسر شدن، تعداد ممبر موردنظرت را سفارش می‌دهی و پس از بررسی و تأیید، "
        "کانال شما در بخش جوین اجباری ربات قرار می‌گیرد.\n\n"
        "⚠️ توجه داشته باشید ربات باید در کانال شما ادمین باشد تا امکان بررسی وضعیت سفارش وجود داشته باشد.\n\n"
        "📝 با تأیید شرایط، آیدی کانال خود را به‌صورت یوزرنیم ارسال می‌کنی. "
        "سپس باید ربات را در کانالت ادمین کنی، تعداد ممبر را انتخاب کنی و رسید پرداخت را بفرستی.\n\n"
    )
    _send_message(chat_id, text, {
        "inline_keyboard": [[
            {"text": "✅ تأیید شرایط", "callback_data": "sponsor:accept"},
            {"text": "🏠 بازگشت", "callback_data": "sponsor:cancel"},
        ]]
    })


def _cancel(chat_id: int, user_id: int, message: str = "فرایند اسپانسر شدن لغو شد.") -> None:
    database.clear_user_state(user_id)
    _send_message(chat_id, message, _keyboard_for_user(user_id))


def _admin_panel_keyboard() -> dict:
    return {
        "keyboard": [
            [{"text": "📢 مدیریت جوین اجباری"}],
            [{"text": "📋 درخواست‌های اسپانسر"}],
            [{"text": "💳 تنظیمات پرداخت اسپانسر"}],
            [{"text": "🏦 خزانه درآمدیار"}],
            [{"text": "📋 درخواست‌های برداشت"}],
            [{"text": "📣 ارسال همگانی"}],
            [{"text": "📊 آمار ربات"}],
            [{"text": "🏠 بازگشت به صفحه اصلی"}],
        ],
        "resize_keyboard": True,
    }


def show_pending_sponsor_orders(chat_id: int, user_id: int) -> None:
    if not _is_admin(user_id):
        _send_message(chat_id, "⛔️ دسترسی غیرمجاز.", _main_keyboard)
        return

    orders = database.get_pending_sponsor_orders(30)
    if not orders:
        _send_message(chat_id, "📋 در حال حاضر درخواست اسپانسرِ در انتظار بررسی وجود ندارد.", _admin_panel_keyboard())
        return

    for order in orders:
        username = f"@{order['username']}" if order.get("username") else "ندارد"
        caption = (
            f"📋 درخواست اسپانسر شماره {order['id']}\n"
            f"کاربر: {username} | شناسه: {order['user_id']}\n"
            f"کانال: {order['channel_username']}\n"
            f"تعداد درخواستی: {order['member_count']:,}\n"
            f"مبلغ نمایشی: {order['amount']:,} تومان\n"
            f"وضعیت: در انتظار بررسی"
        )
        keyboard = {
            "inline_keyboard": [[
                {"text": "✅ تأیید و افزودن به جوین اجباری", "callback_data": f"sponsoradmin:approve:{order['id']}"},
                {"text": "❌ رد درخواست", "callback_data": f"sponsoradmin:reject:{order['id']}"},
            ]]
        }
        receipt = str(order.get("receipt_file_id") or "")
        if receipt and _send_photo:
            try:
                _send_photo(chat_id, receipt, caption, keyboard)
                continue
            except Exception:
                pass
        _send_message(chat_id, caption, keyboard)

    _send_message(chat_id, "🏁 پایان فهرست درخواست‌های در انتظار بررسی.", _admin_panel_keyboard())


def show_payment_settings(chat_id: int, user_id: int) -> None:
    if not _is_admin(user_id):
        _send_message(chat_id, "⛔️ دسترسی غیرمجاز.", _main_keyboard)
        return
    method = database.get_app_setting("sponsor_payment_method", "bale")
    card = database.get_app_setting("sponsor_payment_card", "")
    method_text = "پرداخت داخل بله" if method == "bale" else "کارت‌به‌کارت با رسید"
    _send_message(
        chat_id,
        "💳 تنظیمات پرداخت اسپانسر\n\n"
        f"روش فعال فعلی: {method_text}\n"
        f"شماره کارت: {card if card else 'ثبت نشده'}\n\n"
        "برای تغییر شماره کارت یا جابه‌جایی روش پرداخت، یکی از گزینه‌ها را انتخاب کنید:",
        {"inline_keyboard": [
            [{"text": "✏️ تغییر شماره کارت", "callback_data": "sponsorpay:card"}],
            [{"text": ("🔁 تغییر به کارت‌به‌کارت" if method == "bale" else "🔁 تغییر به پرداخت داخل بله"), "callback_data": "sponsorpay:toggle"}],
            [{"text": "🔙 بازگشت به پنل مدیریت", "callback_data": "sponsorpay:back"}],
        ]},
    )


def show_admin_panel(chat_id: int, user_id: int) -> None:
    if not _is_admin(user_id):
        _send_message(chat_id, "⛔️ دسترسی غیرمجاز.", _main_keyboard)
        return
    _send_message(chat_id, "🛠 پنل مدیریت درآمد یار", _admin_panel_keyboard())


def show_required_channels(chat_id: int, user_id: int) -> None:
    if not _is_admin(user_id):
        _send_message(chat_id, "⛔️ دسترسی غیرمجاز.", _main_keyboard)
        return
    channels = database.get_required_channels()
    rows = []
    if channels:
        for channel in channels:
            rows.append([{
                "text": f"❌ حذف {channel['username']}",
                "callback_data": f"required:delete:{channel['id']}",
            }])
        lines = ["📢 کانال‌های عضو جوین اجباری فعلی:"]
        lines.extend(f"• {item['username']}" for item in channels)
        text = "\n".join(lines)
    else:
        text = "📢 هنوز هیچ کانالی در جوین اجباری ثبت نشده است."
    rows.append([{"text": "➕ افزودن جوین اجباری جدید", "callback_data": "required:add"}])
    rows.append([{"text": "🏠 بازگشت به پنل مدیریت", "callback_data": "required:back"}])
    _send_message(chat_id, text, {"inline_keyboard": rows})


def _send_sponsor_order_to_admins(order_id: int, photo_id: str) -> None:
    order = database.get_sponsor_order(order_id)
    if not order:
        return
    username = f"@{order['username']}" if order.get("username") else "ندارد"
    now = datetime.now().astimezone()
    caption = (
        "🆕 درخواست جدید اسپانسر شدن\n"
        f"آیدی کاربر: {username}\n"
        f"آیدی عددی کاربر: {order['user_id']}\n"
        f"کانال: {order['channel_username']}\n"
        f"تعداد ممبر درخواستی: {order['member_count']:,}\n"
        f"مبلغ سفارش: {order['amount']:,} تومان\n"
        f"تاریخ: {now.strftime('%Y/%m/%d %H:%M')}\n\n"
        "رسید پرداخت برای بررسی ارسال شده است."
    )
    keyboard = {
        "inline_keyboard": [[
            {"text": "✅ تأیید و افزودن به جوین اجباری", "callback_data": f"sponsoradmin:approve:{order_id}"},
            {"text": "❌ رد درخواست", "callback_data": f"sponsoradmin:reject:{order_id}"},
        ]]
    }
    for admin_id in _configured_admin_ids():
        try:
            _send_photo(int(admin_id), photo_id, caption, keyboard)
        except Exception:
            try:
                _send_message(int(admin_id), caption, keyboard)
            except Exception:
                pass


def _handle_sponsor_admin_callback(data: str, admin_id: int, chat_id: int, bot_id: int) -> bool:
    if not data.startswith("sponsoradmin:"):
        return False
    if not _is_admin(admin_id):
        _send_message(chat_id, "⛔️ دسترسی مدیریت ندارید.")
        return True
    parts = data.split(":")
    if len(parts) != 3 or parts[1] not in ("approve", "reject"):
        _send_message(chat_id, "⚠️ درخواست نامعتبر است.")
        return True
    order_id = int(parts[2])
    approve = parts[1] == "approve"
    if approve:
        order = database.get_sponsor_order(order_id)
        if not order:
            _send_message(chat_id, "🔎 سفارش پیدا نشد.")
            return True
        try:
            if not _bot_is_admin(_api_request, int(order["channel_id"]), bot_id):
                _send_message(chat_id, "❌ ربات دیگر در کانال ادمین نیست؛ سفارش تأیید نشد تا جوین اجباری دچار مشکل نشود.")
                return True
        except Exception:
            _send_message(chat_id, "⚠️ بررسی دسترسی ربات در کانال ناموفق بود؛ فعلاً سفارش تأیید نشد.")
            return True
    result = database.review_sponsor_order(order_id, admin_id, approve)
    if not result.get("ok"):
        _send_message(chat_id, "⚠️ این درخواست قبلاً بررسی شده یا وجود ندارد.")
        return True
    if approve:
        _send_message(
            int(result["user_id"]),
            "✅ درخواست اسپانسر شدن شما تأیید شد و کانالتان به جوین اجباری اضافه شد.",
            _main_keyboard,
        )
        _send_message(chat_id, f"✅ سفارش اسپانسر شماره {order_id} تأیید شد و کانال به جوین اجباری اضافه شد.")
    else:
        _send_message(
            int(result["user_id"]),
            "❌ درخواست اسپانسر شدن شما توسط مدیریت رد شد. برای پیگیری با پشتیبانی تماس بگیرید.",
            _main_keyboard,
        )
        _send_message(chat_id, f"❌ سفارش اسپانسر شماره {order_id} رد شد.")
    return True


def handle_callback(callback: dict[str, Any], bot_id: int) -> bool:
    data = str(callback.get("data", ""))
    user = callback.get("from") or {}
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    user_id = user.get("id")
    chat_id = chat.get("id")
    if user_id is None or chat_id is None:
        return False
    user_id, chat_id = int(user_id), int(chat_id)

    if data == "membership:check":
        _answer_callback(str(callback.get("id", "")), "در حال بررسی عضویت...")
        if require_membership(user_id, chat_id, bot_id):
            pending_action = database.get_user_state(user_id)
            if not pending_action or pending_action.get("state") != "open_earning_after_membership":
                _send_message(chat_id, "✅ عضویت شما تأیید شد.", _keyboard_for_user(user_id))
                _send_message(chat_id, "🏠 به منوی اصلی خوش آمدی.", _keyboard_for_user(user_id))
        return True

    if data.startswith("sponsorpay:"):
        if not _is_admin(user_id):
            _answer_callback(str(callback.get("id", "")), "دسترسی غیرمجاز.")
            return True
        action = data.split(":", 1)[1]
        if action == "settings":
            method = database.get_app_setting("sponsor_payment_method", "bale")
            card = database.get_app_setting("sponsor_payment_card", "")
            method_text = "پرداخت داخل بله" if method == "bale" else "کارت‌به‌کارت با رسید"
            _answer_callback(str(callback.get("id", "")))
            _send_message(
                chat_id,
                "💳 تنظیمات پرداخت اسپانسر\n\n"
                f"روش فعال فعلی: {method_text}\n"
                f"شماره کارت: {card if card else 'ثبت نشده'}\n\n"
                "از گزینه‌های زیر برای تغییر تنظیمات استفاده کنید:",
                {"inline_keyboard": [
                    [{"text": "✏️ تغییر شماره کارت", "callback_data": "sponsorpay:card"}],
                    [{"text": ("🔁 تغییر به کارت‌به‌کارت" if method == "bale" else "🔁 تغییر به پرداخت داخل بله"), "callback_data": "sponsorpay:toggle"}],
                    [{"text": "🔙 بازگشت به پنل مدیریت", "callback_data": "sponsorpay:back"}],
                ]},
            )
            return True
        if action == "card":
            database.set_user_state(user_id, "sponsor_payment_card_input", {})
            _answer_callback(str(callback.get("id", "")))
            _send_message(chat_id, "💳 شماره کارت ۱۶ رقمی را بدون فاصله یا با فاصله ارسال کنید. این اطلاعات فقط در دیتابیس ربات ذخیره می‌شود.")
            return True
        if action == "toggle":
            current = database.get_app_setting("sponsor_payment_method", "bale")
            if current == "bale":
                if not database.get_app_setting("sponsor_payment_card", "").strip():
                    _answer_callback(str(callback.get("id", "")), "ابتدا شماره کارت را ثبت کنید.")
                    _send_message(chat_id, "💳 برای فعال‌کردن کارت‌به‌کارت، ابتدا گزینه «تغییر شماره کارت» را انتخاب و شماره کارت را ثبت کنید.")
                    return True
                new_method = "card"
            else:
                new_method = "bale"
            database.set_app_setting("sponsor_payment_method", new_method)
            _answer_callback(str(callback.get("id", "")), "روش پرداخت تغییر کرد.")
            show_payment_settings(chat_id, user_id)
            return True
        if action == "back":
            _answer_callback(str(callback.get("id", "")))
            show_admin_panel(chat_id, user_id)
            return True
        _answer_callback(str(callback.get("id", "")), "عملیات نامعتبر است.")
        return True

    if data.startswith("required:"):
        if not _is_admin(user_id):
            _answer_callback(str(callback.get("id", "")), "دسترسی غیرمجاز.")
            return True
        parts = data.split(":")
        if len(parts) == 2 and parts[1] == "add":
            database.set_user_state(user_id, "required_add_channel", {})
            _answer_callback(str(callback.get("id", "")))
            _send_message(chat_id, "📢 آیدی کانال را به‌صورت یوزرنیم و با @ بفرستید:")
            return True
        if len(parts) == 2 and parts[1] == "back":
            _answer_callback(str(callback.get("id", "")))
            show_admin_panel(chat_id, user_id)
            return True
        if len(parts) == 3 and parts[1] == "delete":
            removed = database.remove_required_channel(int(parts[2]))
            _answer_callback(str(callback.get("id", "")), "کانال حذف شد." if removed else "کانال پیدا نشد.")
            show_required_channels(chat_id, user_id)
            return True

    if _handle_sponsor_admin_callback(data, user_id, chat_id, bot_id):
        _answer_callback(str(callback.get("id", "")), "عملیات انجام شد.")
        return True

    if data.startswith("sponsor:"):
        action = data.split(":", 1)[1]
        _answer_callback(str(callback.get("id", "")))
        if action == "cancel":
            _cancel(chat_id, user_id)
        elif action == "accept":
            database.set_user_state(user_id, "sponsor_channel", {})
            _send_message(chat_id, "📢 آیدی کانال خود را به‌صورت یوزرنیم ارسال کنید.\nمثال: @channelname\n\nبرای لغو، دکمه لغو را بزنید.", {
                "inline_keyboard": [[{"text": "❌ لغو", "callback_data": "sponsor:cancel"}]]
            })
        elif action == "admin_failed":
            _send_message(chat_id, "⚠️ اشکالی ندارد. ابتدا از بخش مدیریت کانال، ربات را به‌عنوان ادمین اضافه کنید و سپس دکمه «ربات را ادمین کردم» را بزنید.", {
                "inline_keyboard": [
                    [{"text": "✅ ربات را ادمین کردم", "callback_data": "sponsor:admin_done"}],
                    [{"text": "❌ لغو", "callback_data": "sponsor:cancel"}],
                ]
            })
        elif action == "admin_done":
            state = database.get_user_state(user_id)
            if not state or state["state"] != "sponsor_wait_admin":
                _send_message(chat_id, "🔎 درخواست فعالی پیدا نشد.")
                return True
            channel_id = int(state["data"]["channel_id"])
            try:
                if not _bot_is_admin(_api_request, channel_id, bot_id):
                    _send_message(chat_id, "❌ ربات هنوز ادمین کانال نیست یا دسترسی لازم را ندارد. لطفاً ربات را ادمین کنید و سپس دوباره دکمه «ربات را ادمین کردم» را بزنید.")
                    return True
            except Exception:
                _send_message(chat_id, "⚠️ بررسی وضعیت ادمین ربات با خطا روبه‌رو شد. ربات را در کانال ادمین کنید و چند لحظه بعد دوباره امتحان کنید.")
                return True
            database.set_user_state(user_id, "sponsor_count", state["data"])
            _send_message(chat_id, "👥 تعداد ممبر موردنظرت را انتخاب کن؛ یک عدد از ۱ تا ۱۰۰۰ بفرست.")
        elif action == "confirm":
            state = database.get_user_state(user_id)
            if not state or state["state"] != "sponsor_confirm":
                _send_message(chat_id, "🔎 سفارش فعالی پیدا نشد.")
                return True
            card = str(getattr(config, "SPONSOR_PAYMENT_CARD", "")).strip()
            if not card.startswith("TEST-"):
                _send_message(chat_id, "🧪 این نسخه فقط حالت آزمایشی دارد. در config.py یک شناسه ساختگی با TEST- تنظیم کنید؛ اطلاعات کارت بانکی واقعی وارد نکنید.")
                return True
            amount = int(state["data"]["amount"])
            database.set_user_state(user_id, "sponsor_wait_payment", state["data"])
            _send_message(
                chat_id,
                "🧪 اطلاعات سفارش آزمایشی\n\n"
                f"مبلغ سفارش: {amount:,} تومان\n"
                f"شماره کارت نمایشی ثبت‌شده: {card}\n\n"
                "این مرحله فقط برای آزمایش است و پرداخت واقعی انجام نمی‌شود. برای ادامه، دکمه زیر را بزنید و تصویر رسید ساختگی را ارسال کنید.",
                {
                    "inline_keyboard": [
                        [{"text": "✅ ادامه آزمایش", "callback_data": "sponsor:paid"}],
                        [{"text": "❌ لغو", "callback_data": "sponsor:cancel"}],
                    ]
                },
            )
        elif action == "paid":
            state = database.get_user_state(user_id)
            if not state or state["state"] != "sponsor_wait_payment":
                _send_message(chat_id, "🔎 سفارش فعالی پیدا نشد.")
                return True
            database.set_user_state(user_id, "sponsor_receipt", state["data"])
            _send_message(chat_id, "🧾 لطفاً تصویر رسید ساختگیِ آزمایشی را همین‌جا ارسال کنید.", {
                "inline_keyboard": [[{"text": "❌ لغو", "callback_data": "sponsor:cancel"}]]
            })
        return True

    return False


def handle_message(message: dict[str, Any]) -> bool:
    chat = message.get("chat") or {}
    user = message.get("from") or {}
    chat_id = chat.get("id")
    user_id = user.get("id")
    if chat_id is None or user_id is None:
        return False
    chat_id, user_id = int(chat_id), int(user_id)
    text = str(message.get("text") or "").strip()
    state = database.get_user_state(user_id)

    if text in ("📢 اسپانسر شدن", "🔵 اسپانسر شدن", "اسپانسر شدن"):
        start_sponsor(chat_id, user_id)
        return True

    if text == "📢 مدیریت جوین اجباری":
        show_required_channels(chat_id, user_id)
        return True

    if text == "📋 درخواست‌های اسپانسر":
        show_pending_sponsor_orders(chat_id, user_id)
        return True

    if text == "💳 تنظیمات پرداخت اسپانسر":
        show_payment_settings(chat_id, user_id)
        return True

    if text == "🏠 بازگشت به صفحه اصلی":
        _send_message(chat_id, "🏠 صفحه اصلی", _keyboard_for_user(user_id))
        return True

    if state and state["state"] == "required_add_channel":
        username = _username(text)
        if not username:
            _send_message(chat_id, "⚠️ یوزرنیم معتبر بفرستید؛ مانند @channelname")
            return True
        try:
            info = _chat_info(_api_request, username)
            channel_id = int(info["id"])
            bot_id = int(_api_request("getMe").get("result", {}).get("id", 0))
            if not _bot_is_admin(_api_request, channel_id, bot_id):
                _send_message(
                    chat_id,
                    "⛔️ ربات در این کانال ادمین نیست یا مجوز مدیریت اعضا ندارد. "
                    "ربات را ادمین کنید و دسترسی مدیریت/محدودکردن اعضا را فعال کنید؛ سپس دوباره تلاش کنید.",
                )
                return True
            # Verify that getChatMember is actually usable before saving this channel.
            try:
                _api_request(
                    "getChatMember",
                    params={"chat_id": channel_id, "user_id": int(user_id)},
                )
            except Exception:
                logger.exception("دسترسی بررسی اعضا برای کانال %s فعال نیست.", username)
                _send_message(
                    chat_id,
                    "⛔️ ربات ادمین است، اما بله اجازه بررسی عضویت اعضا را نمی‌دهد. "
                    "در دسترسی‌های ادمین کانال، مجوز مدیریت/محدودکردن اعضا را فعال کنید و دوباره تلاش کنید.",
                )
                return True
            database.add_required_channel(username, channel_id, str(info.get("title") or username))
            database.clear_user_state(user_id)
            _send_message(chat_id, f"✅ کانال {username} به جوین اجباری اضافه شد.")
            show_required_channels(chat_id, user_id)
        except Exception as exc:
            _send_message(chat_id, f"⚠️ کانال بررسی نشد: {exc}")
        return True

    if state and state.get("state") == "sponsor_payment_card_input":
        if not _is_admin(user_id):
            database.clear_user_state(user_id)
            _send_message(chat_id, "⛔️ دسترسی غیرمجاز.")
            return True
        normalized = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        card_number = "".join(ch for ch in normalized if ch.isdigit())
        if len(card_number) != 16:
            _send_message(chat_id, "⚠️ شماره کارت معتبر نیست. لطفاً دقیقاً ۱۶ رقم ارسال کنید.")
            return True
        database.set_app_setting("sponsor_payment_card", card_number)
        database.clear_user_state(user_id)
        _send_message(chat_id, "✅ شماره کارت با موفقیت در دیتابیس ذخیره شد.")
        show_payment_settings(chat_id, user_id)
        return True

    if not state:
        return False

    if state["state"] == "sponsor_channel":
        username = _username(text)
        if not username:
            _send_message(chat_id, "⚠️ آیدی کانال باید به شکل @channelname باشد. دوباره بفرست یا لغو کن.")
            return True
        try:
            info = _chat_info(_api_request, username)
            data = {
                "channel_username": username,
                "channel_id": int(info["id"]),
                "channel_title": str(info.get("title") or username),
            }
            database.set_user_state(user_id, "sponsor_wait_admin", data)
            _send_message(chat_id, "✅ کانال شما با موفقیت شناسایی شد!\n🔐 حالا ربات را در کانال خود ادمین کنید.", {
                "inline_keyboard": [
                    [{"text": "نتونستم ربات رو ادمین کنم!", "callback_data": "sponsor:admin_failed"}],
                    [{"text": "ربات رو ادمین کردم", "callback_data": "sponsor:admin_done"}],
                    [{"text": "❌ لغو", "callback_data": "sponsor:cancel"}],
                ]
            })
        except Exception:
            _send_message(chat_id, "❌ کانالی با این یوزرنیم پیدا نشد یا دسترسی بررسی آن وجود ندارد. آیدی را بررسی و دوباره ارسال کن.")
        return True

    return False
