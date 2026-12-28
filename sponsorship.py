from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Callable

import config
import database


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
    return member.get("status") in ("administrator", "creator")


def _member_of_all(api_request: Callable, user_id: int) -> bool:
    for channel in database.get_required_channels():
        try:
            member = api_request(
                "getChatMember",
                params={
                    "chat_id": int(channel["chat_id"]),
                    "user_id": int(user_id),
                },
            ).get("result") or {}
            status = member.get("status")
            if status not in ("member", "administrator", "creator") and not (
                status == "restricted" and member.get("is_member")
            ):
                return False
        except Exception:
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


def configure(
    send_message: Callable,
    send_photo: Callable,
    answer_callback: Callable,
    api_request: Callable,
    is_admin: Callable,
    main_keyboard: dict,
) -> None:
    global _send_message, _send_photo, _answer_callback
    global _api_request, _is_admin, _main_keyboard
    _send_message = send_message
    _send_photo = send_photo
    _answer_callback = answer_callback
    _api_request = api_request
    _is_admin = is_admin
    _main_keyboard = main_keyboard


def require_membership(user_id: int, chat_id: int, bot_id: int) -> bool:
    if _is_admin and _is_admin(user_id):
        return True
    if _member_of_all(_api_request, user_id):
        return True
    show_membership_gate(chat_id)
    return False


def start_sponsor(chat_id: int, user_id: int) -> None:
    text = (
        "📢 شرایط اسپانسر شدن\n\n"
        "برای اسپانسر شدن، تعداد ممبر موردنظرت را سفارش می‌دهی و پس از بررسی و تأیید، "
        "کانال شما در بخش جوین اجباری ربات قرار می‌گیرد.\n\n"
        "⚠️ توجه داشته باشید ربات باید تا ۷ روز پس از تکمیل سفارش در کانال شما ادمین باقی بماند "
        "تا امکان بررسی وضعیت سفارش وجود داشته باشد.\n\n"
        "با تأیید شرایط، آیدی کانال خود را به‌صورت یوزرنیم ارسال می‌کنی. "
        "سپس باید ربات را در کانالت ادمین کنی، تعداد ممبر را انتخاب کنی و رسید پرداخت را بفرستی.\n\n"
        "در این نسخه، کنترل خودکار ۷ روزه هنوز فعال نیست."
    )
    _send_message(chat_id, text, {
        "inline_keyboard": [[
            {"text": "✅ تأیید شرایط", "callback_data": "sponsor:accept"},
            {"text": "🏠 بازگشت", "callback_data": "sponsor:cancel"},
        ]]
    })


def _cancel(chat_id: int, user_id: int, message: str = "فرایند اسپانسر شدن لغو شد.") -> None:
    database.clear_user_state(user_id)
    _send_message(chat_id, message, _main_keyboard)


def _admin_panel_keyboard() -> dict:
    return {
        "keyboard": [
            [{"text": "📢 مدیریت جوین اجباری"}],
            [{"text": "📋 درخواست‌های اسپانسر"}],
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
            f"📋 درخواست اسپانسر شماره {order['id']}\\n"
            f"کاربر: {username} | شناسه: {order['user_id']}\\n"
            f"کانال: {order['channel_username']}\\n"
            f"تعداد درخواستی: {order['member_count']:,}\\n"
            f"مبلغ نمایشی: {order['amount']:,} تومان\\n"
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

    _send_message(chat_id, "پایان فهرست درخواست‌های در انتظار بررسی.", _admin_panel_keyboard())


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
        _send_message(chat_id, "درخواست نامعتبر است.")
        return True
    order_id = int(parts[2])
    approve = parts[1] == "approve"
    if approve:
        order = database.get_sponsor_order(order_id)
        if not order:
            _send_message(chat_id, "سفارش پیدا نشد.")
            return True
        try:
            if not _bot_is_admin(_api_request, int(order["channel_id"]), bot_id):
                _send_message(chat_id, "ربات دیگر در کانال ادمین نیست؛ سفارش تأیید نشد تا جوین اجباری خراب نشود.")
                return True
        except Exception:
            _send_message(chat_id, "بررسی دسترسی ربات در کانال ناموفق بود؛ فعلاً سفارش تأیید نشد.")
            return True
    result = database.review_sponsor_order(order_id, admin_id, approve)
    if not result.get("ok"):
        _send_message(chat_id, "این درخواست قبلاً بررسی شده یا وجود ندارد.")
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
            _send_message(chat_id, "✅ عضویت شما تأیید شد.", _main_keyboard)
            _send_message(chat_id, "به منوی اصلی خوش آمدی.", _main_keyboard)
        return True

    if data.startswith("required:"):
        if not _is_admin(user_id):
            _answer_callback(str(callback.get("id", "")), "دسترسی غیرمجاز.")
            return True
        parts = data.split(":")
        if len(parts) == 2 and parts[1] == "add":
            database.set_user_state(user_id, "required_add_channel", {})
            _answer_callback(str(callback.get("id", "")))
            _send_message(chat_id, "آیدی کانال را به‌صورت یوزرنیم و با @ بفرستید:")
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
            _send_message(chat_id, "آیدی کانال خود را به‌صورت یوزرنیم ارسال کنید.\nمثال: @channelname\n\nبرای لغو، دکمه لغو را بزنید.", {
                "inline_keyboard": [[{"text": "❌ لغو", "callback_data": "sponsor:cancel"}]]
            })
        elif action == "admin_failed":
            _send_message(chat_id, "اشکالی ندارد. ابتدا از بخش مدیریت کانال، ربات را به‌عنوان ادمین اضافه کنید و سپس دکمه «ربات را ادمین کردم» را بزنید.", {
                "inline_keyboard": [
                    [{"text": "✅ ربات را ادمین کردم", "callback_data": "sponsor:admin_done"}],
                    [{"text": "❌ لغو", "callback_data": "sponsor:cancel"}],
                ]
            })
        elif action == "admin_done":
            state = database.get_user_state(user_id)
            if not state or state["state"] != "sponsor_wait_admin":
                _send_message(chat_id, "درخواست فعالی پیدا نشد.")
                return True
            channel_id = int(state["data"]["channel_id"])
            try:
                if not _bot_is_admin(_api_request, channel_id, bot_id):
                    _send_message(chat_id, "هنوز دسترسی ادمین ربات در کانال تأیید نشد. ربات را ادمین کنید و دوباره امتحان کنید.")
                    return True
            except Exception:
                _send_message(chat_id, "بررسی ادمین بودن ربات ناموفق بود. مطمئن شوید ربات در کانال ادمین است و دوباره بزنید.")
                return True
            database.set_user_state(user_id, "sponsor_count", state["data"])
            _send_message(chat_id, "ممبر موردنظرت را انتخاب کن. یک عدد از ۱ تا ۱۰۰۰ بفرست.")
        elif action == "confirm":
            state = database.get_user_state(user_id)
            if not state or state["state"] != "sponsor_confirm":
                _send_message(chat_id, "سفارش فعالی پیدا نشد.")
                return True
            card = str(getattr(config, "SPONSOR_PAYMENT_CARD", "")).strip()
            if not card.startswith("TEST-"):
                _send_message(chat_id, "این نسخه فقط حالت آزمایشی دارد. در config.py یک شناسه ساختگی با TEST- تنظیم کنید؛ اطلاعات کارت بانکی واقعی وارد نکنید.")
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
                _send_message(chat_id, "سفارش فعالی پیدا نشد.")
                return True
            database.set_user_state(user_id, "sponsor_receipt", state["data"])
            _send_message(chat_id, "لطفاً تصویر رسید ساختگیِ آزمایشی را همین‌جا ارسال کنید.", {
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

    if text == "📢 اسپانسر شدن":
        start_sponsor(chat_id, user_id)
        return True

    if text == "📢 مدیریت جوین اجباری":
        show_required_channels(chat_id, user_id)
        return True

    if text == "📋 درخواست‌های اسپانسر":
        show_pending_sponsor_orders(chat_id, user_id)
        return True

    if text == "🏠 بازگشت به صفحه اصلی":
        _send_message(chat_id, "صفحه اصلی", _main_keyboard)
        return True

    if state and state["state"] == "required_add_channel":
        username = _username(text)
        if not username:
            _send_message(chat_id, "یوزرنیم معتبر بفرستید؛ مانند @channelname")
            return True
        try:
            info = _chat_info(_api_request, username)
            if not _bot_is_admin(_api_request, int(info["id"]), int(_api_request("getMe").get("result", {}).get("id", 0))):
                _send_message(chat_id, "ابتدا ربات را در این کانال ادمین کنید؛ سپس دوباره آیدی کانال را بفرستید.")
                return True
            database.add_required_channel(username, int(info["id"]), str(info.get("title") or username))
            database.clear_user_state(user_id)
            _send_message(chat_id, f"✅ کانال {username} به جوین اجباری اضافه شد.")
            show_required_channels(chat_id, user_id)
        except Exception as exc:
            _send_message(chat_id, f"کانال بررسی نشد: {exc}")
        return True

    if not state:
        return False

    if state["state"] == "sponsor_channel":
        username = _username(text)
        if not username:
            _send_message(chat_id, "آیدی کانال باید به شکل @channelname باشد. دوباره بفرست یا لغو کن.")
            return True
        try:
            info = _chat_info(_api_request, username)
            data = {
                "channel_username": username,
                "channel_id": int(info["id"]),
                "channel_title": str(info.get("title") or username),
            }
            database.set_user_state(user_id, "sponsor_wait_admin", data)
            _send_message(chat_id, "کانال شما بررسی شد!\nحالا ربات را در کانال خود ادمین کنید و تا ۷ روز بعد از تکمیل سفارش، ربات را از ادمینی حذف نکنید.", {
                "inline_keyboard": [
                    [{"text": "نتونستم ربات رو ادمین کنم!", "callback_data": "sponsor:admin_failed"}],
                    [{"text": "ربات رو ادمین کردم", "callback_data": "sponsor:admin_done"}],
                    [{"text": "❌ لغو", "callback_data": "sponsor:cancel"}],
                ]
            })
        except Exception:
            _send_message(chat_id, "کانالی با این یوزرنیم پیدا نشد یا دسترسی بررسی آن وجود ندارد. آیدی را بررسی و دوباره ارسال کن.")
        return True

    if state["state"] == "sponsor_count":
        normalized = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")).replace(",", "").replace("٬", "").strip()
        try:
            count = int(normalized)
        except ValueError:
            _send_message(chat_id, "تعداد را فقط به‌صورت عدد وارد کن؛ از ۱ تا ۱۰۰۰.")
            return True
        if not 1 <= count <= 1000:
            _send_message(chat_id, "تعداد ممبر باید بین ۱ تا ۱۰۰۰ باشد.")
            return True
        unit_price = max(0, int(getattr(config, "SPONSOR_PRICE_PER_MEMBER", 1000)))
        amount = count * unit_price
        data = dict(state["data"])
        data.update({"member_count": count, "amount": amount})
        database.set_user_state(user_id, "sponsor_confirm", data)
        _send_message(chat_id, f"📋 خلاصه سفارش اسپانسر\n\nکانال: {data['channel_username']}\nتعداد ممبر درخواستی: {count:,}\nقیمت هر ممبر: {unit_price:,} تومان\nمبلغ سفارش شما: {amount:,} تومان\n\nسفارش را تأیید می‌کنی؟", {
            "inline_keyboard": [[
                {"text": "✅ تأیید", "callback_data": "sponsor:confirm"},
                {"text": "❌ لغو", "callback_data": "sponsor:cancel"},
            ]]
        })
        return True

    if state["state"] == "sponsor_receipt":
        photos = message.get("photo") or []
        if not photos:
            _send_message(chat_id, "لطفاً رسید را به‌صورت عکس ارسال کن، نه متن یا فایل.")
            return True
        photo_id = str(photos[-1].get("file_id") or "")
        if not photo_id:
            _send_message(chat_id, "دریافت عکس ناموفق بود؛ دوباره ارسال کن.")
            return True
        if not _configured_admin_ids():
            _send_message(chat_id, "شناسه ادمین‌ها در config.py تنظیم نشده است؛ فعلاً امکان ارسال سفارش برای بررسی وجود ندارد.")
            return True
        data = state["data"]
        order_id = database.create_sponsor_order(
            user_id=user_id,
            username=user.get("username"),
            channel_username=data["channel_username"],
            channel_id=int(data["channel_id"]),
            channel_title=data.get("channel_title", ""),
            member_count=int(data["member_count"]),
            amount=int(data["amount"]),
            receipt_file_id=photo_id,
        )
        database.clear_user_state(user_id)
        _send_message(
            chat_id,
            "✅ رسید و اطلاعات سفارش برای بررسی به تیم مدیریت ارسال شد.\n"
            "صبور باشید تا درخواست بررسی شود. پس از تأیید، کانال شما در جوین اجباری قرار می‌گیرد.\n"
            "در صورت داشتن سؤال با تیم مدیریت در ارتباط باشید.",
            _main_keyboard,
        )
        _send_sponsor_order_to_admins(order_id, photo_id)
        return True

    return False
