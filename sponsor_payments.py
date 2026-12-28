from __future__ import annotations

import logging
import uuid
from typing import Any, Callable

import config
import database
import sponsorship

logger = logging.getLogger(__name__)

_send_message: Callable | None = None
_send_photo: Callable | None = None
_answer_callback: Callable | None = None
_api_request: Callable | None = None
_is_admin: Callable | None = None
_bot_id = 0


def configure(
    send_message: Callable,
    send_photo: Callable,
    answer_callback: Callable,
    api_request: Callable,
    is_admin: Callable,
    bot_id: int = 0,
) -> None:
    global _send_message, _send_photo, _answer_callback
    global _api_request, _is_admin, _bot_id
    _send_message = send_message
    _send_photo = send_photo
    _answer_callback = answer_callback
    _api_request = api_request
    _is_admin = is_admin
    _bot_id = int(bot_id or 0)


def _admins() -> tuple[int, ...]:
    raw = getattr(config, "ADMIN_IDS", ())
    if isinstance(raw, (str, int)):
        raw = (raw,)
    result = []
    try:
        for value in raw or ():
            try:
                result.append(int(str(value).strip()))
            except (TypeError, ValueError):
                continue
    except TypeError:
        pass
    return tuple(result)


def _is_admin_user(user_id: int) -> bool:
    return bool(_is_admin and _is_admin(int(user_id)))


def _send(chat_id: int, text: str, keyboard: dict | None = None) -> None:
    if _send_message:
        _send_message(int(chat_id), text, keyboard)


def _answer(callback: dict, text: str = "") -> None:
    if _answer_callback:
        _answer_callback(str(callback.get("id", "")), text)


def _provider_token() -> str:
    token = str(getattr(config, "BALE_PAYMENT_PROVIDER_TOKEN", "") or "").strip()
    if not token or token.startswith(("TEST-", "WALLET-TEST-")):
        return ""
    return token


def _amount_for(member_count: int) -> int:
    price = int(getattr(config, "SPONSOR_PRICE_PER_MEMBER", 0) or 0)
    if price <= 0:
        raise ValueError("قیمت هر ممبر در config.py باید بیشتر از صفر باشد.")
    return int(member_count) * price


def _notify_admins(order_id: int) -> None:
    order = database.get_sponsor_order(order_id)
    if not order:
        return
    username = f"@{order['username']}" if order.get("username") else "ندارد"
    is_manual = bool(order.get("receipt_file_id"))
    caption = (
        ("🆕 درخواست پرداخت کارت‌به‌کارت سفارش اسپانسری\n\n" if is_manual
         else "🆕 پرداخت موفق سفارش اسپانسری\n\n")
        + f"یوزرنیم کاربر: {username}\n"
        + f"آیدی عددی کاربر: {order['user_id']}\n"
        + f"کانال: {order['channel_username']}\n"
        + f"تعداد سفارش ممبر: {order['member_count']:,}\n"
        + f"مبلغ سفارش: {order['amount']:,} تومان\n"
        + f"شماره سفارش: {order_id}\n"
        + ( "روش پرداخت: کارت‌به‌کارت؛ رسید پیوست شده است.\n" if is_manual
            else f"شناسه یکتای پرداخت: {order.get('payment_charge_id') or 'ثبت نشده'}\n"
                 f"شماره پیگیری درگاه: {order.get('provider_reference') or 'ثبت نشده'}\n")
        + "\n"
        + ("رسید واریز را بررسی کنید. تأیید یا رد سفارش مثل روال قبلی انجام می‌شود."
           if is_manual else
           "پرداخت توسط بله تأیید شده است. رد سفارش به‌تنهایی وجه را بازپرداخت نمی‌کند. آیا کانال و سفارش را از نظر شرایط تبلیغاتی تأیید می‌کنید؟")
    )
    keyboard = {
        "inline_keyboard": [
            [
                {"text": "✅ تأیید سفارش", "callback_data": f"sponsoradmin:approve:{order_id}"},
                {"text": "❌ رد سفارش", "callback_data": f"sponsoradmin:reject:{order_id}"},
            ],
            [{"text": "💬 پیام به کاربر", "callback_data": f"sponsoradmin:message:{order_id}"}],
        ]
    }
    for admin_id in _admins():
        try:
            if is_manual and _send_photo:
                _send_photo(admin_id, str(order["receipt_file_id"]), caption, keyboard)
            else:
                _send(admin_id, caption, keyboard)
        except Exception:
            logger.exception("ارسال سفارش اسپانسر %s به ادمین %s ناموفق بود.", order_id, admin_id)


def _review_order(order_id: int, admin_id: int, chat_id: int, approve: bool) -> None:
    order = database.get_sponsor_order(order_id)
    if not order or order.get("status") != "pending":
        _send(chat_id, "این درخواست قبلاً بررسی شده یا وجود ندارد.")
        return

    if approve:
        try:
            if not _api_request or not _bot_id:
                raise RuntimeError("اطلاعات اتصال ربات آماده نیست.")
            if not sponsorship._bot_is_admin(
                _api_request, int(order["channel_id"]), int(_bot_id)
            ):
                _send(chat_id, "ربات دیگر در کانال ادمین نیست؛ درخواست تأیید نشد.")
                return
        except Exception:
            logger.exception("بررسی دسترسی ربات برای سفارش %s ناموفق بود.", order_id)
            _send(chat_id, "بررسی دسترسی ربات در کانال ناموفق بود؛ سفارش فعلاً تأیید نشد.")
            return

    result = database.review_sponsor_order(order_id, admin_id, approve)
    if not result.get("ok"):
        _send(chat_id, "این درخواست قبلاً بررسی شده یا وجود ندارد.")
        return

    user_id = int(result["user_id"])
    if approve:
        _send(
            user_id,
            "✅ پرداخت شما تأیید و سفارش اسپانسری توسط مدیریت پذیرفته شد. کانال به جوین اجباری درآمد یار اضافه شد.",
        )
        _send(chat_id, f"✅ سفارش اسپانسر شماره {order_id} تأیید و کانال به جوین اجباری اضافه شد.")
    else:
        _send(
            user_id,
            "❌ سفارش اسپانسری شما توسط مدیریت رد شد. برای پیگیری با پشتیبانی تماس بگیرید.",
        )
        _send(chat_id, f"❌ سفارش اسپانسر شماره {order_id} رد شد؛ بازپرداخت خودکار انجام نشده است.")


def _create_invoice(user_id: int, chat_id: int, data_order: dict) -> None:
    provider_token = _provider_token()
    if not provider_token:
        _send(
            chat_id,
            "توکن پرداخت کیف‌پول بله تنظیم نشده است. مدیر ربات باید مقدار "
            "BALE_PAYMENT_PROVIDER_TOKEN را در config.py قرار دهد.",
        )
        return

    amount_toman = int(data_order.get("amount", 0))
    member_count = int(data_order.get("member_count", 0))
    if amount_toman <= 0 or not 1 <= member_count <= 1000:
        _send(chat_id, "مبلغ یا تعداد ممبر سفارش معتبر نیست.")
        return

    # قیمت‌های sendInvoice در واحد ریال هستند؛ قیمت داخلی درآمدیار تومان است.
    amount_irr = amount_toman * 10
    invoice_payload = f"sponsor:{user_id}:{uuid.uuid4().hex}"
    state_data = dict(data_order)
    state_data.update({
        "invoice_payload": invoice_payload,
        "amount_irr": amount_irr,
    })
    database.set_user_state(user_id, "sponsor_wait_payment", state_data)

    try:
        _api_request(
            "sendInvoice",
            payload={
                "chat_id": int(chat_id),
                "title": "سفارش اسپانسری",
                "description": f"سفارش {member_count} ممبر؛ مبلغ {amount_toman:,} تومان",
                "payload": invoice_payload,
                "provider_token": provider_token,
                "prices": [{"label": f"{member_count} ممبر اسپانسری", "amount": amount_irr}],
            },
        )
    except Exception:
        logger.exception("ساخت فاکتور بله برای کاربر %s ناموفق بود.", user_id)
        database.set_user_state(user_id, "sponsor_confirm", data_order)
        _send(chat_id, "ساخت فاکتور پرداخت بله ناموفق بود. کمی بعد دوباره تلاش کنید.")
        return

    _send(
        chat_id,
        "🧾 فاکتور پرداخت بله ارسال شد.\n"
        f"تعداد ممبر: {member_count:,}\n"
        f"مبلغ: {amount_toman:,} تومان\n\n"
        "پرداخت را از داخل کیف‌پول بله تکمیل کنید. پس از تأیید پرداخت توسط بله، سفارش به‌صورت خودکار برای مدیریت ارسال می‌شود.",
    )


def handle_callback(callback: dict[str, Any]) -> bool:
    data = str(callback.get("data") or "")
    user = callback.get("from") or {}
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    user_id, chat_id = user.get("id"), chat.get("id")
    if user_id is None or chat_id is None:
        return False
    user_id, chat_id = int(user_id), int(chat_id)

    if data == "sponsor:confirm":
        state = database.get_user_state(user_id)
        if not state or state.get("state") != "sponsor_confirm":
            _answer(callback, "سفارش فعالی پیدا نشد.")
            return True
        details = dict(state.get("data") or {})
        method = str(details.get("payment_method") or database.get_app_setting("sponsor_payment_method", "bale"))
        if method == "card":
            card_number = database.get_app_setting("sponsor_payment_card", "").strip()
            if not card_number:
                _answer(callback, "شماره کارت هنوز توسط مدیریت ثبت نشده است.")
                _send(chat_id, "روش کارت‌به‌کارت فعال است اما شماره کارت ثبت نشده؛ لطفاً با پشتیبانی تماس بگیرید.")
                return True
            database.set_user_state(user_id, "sponsor_card_wait_action", details)
            _answer(callback)
            _send(
                chat_id,
                "💳 اطلاعات پرداخت سفارش اسپانسری\n\n"
                f"تعداد ممبر: {int(details['member_count']):,}\n"
                f"مبلغ قابل پرداخت: {int(details['amount']):,} تومان\n"
                f"شماره کارت: {card_number}\n\n"
                "مبلغ را به شماره کارت بالا واریز کنید، سپس از رسید واریز تصویر واضح بگیرید و دکمه «پرداخت کردم» را بزنید. ارسال تصویر رسید الزامی است.",
                {"inline_keyboard": [
                    [{"text": "✅ پرداخت کردم", "callback_data": "sponsor:card_paid"}],
                    [{"text": "❌ لغو خرید", "callback_data": "sponsor:cancel"}],
                ]},
            )
            return True
        _answer(callback, "در حال ساخت فاکتور پرداخت...")
        _create_invoice(user_id, chat_id, details)
        return True

    if data == "sponsor:card_paid":
        state = database.get_user_state(user_id)
        if not state or state.get("state") != "sponsor_card_wait_action":
            _answer(callback, "سفارش فعالی پیدا نشد.")
            return True
        database.set_user_state(user_id, "sponsor_card_wait_receipt", dict(state.get("data") or {}))
        _answer(callback, "لطفاً تصویر رسید را ارسال کنید.")
        _send(chat_id, "📸 حالا تصویر رسید واریز را به‌صورت عکس ارسال کنید. بدون تصویر رسید، سفارش برای مدیریت ارسال نمی‌شود.\nبرای لغو، دکمه زیر را بزنید.", {
            "inline_keyboard": [[{"text": "❌ لغو خرید", "callback_data": "sponsor:cancel"}]]
        })
        return True

    if data.startswith("sponsoradmin:"):
        if not _is_admin_user(user_id):
            _answer(callback, "دسترسی غیرمجاز.")
            return True
        parts = data.split(":")
        if len(parts) != 3:
            _answer(callback, "درخواست نامعتبر است.")
            return True
        action = parts[1]
        try:
            order_id = int(parts[2])
        except ValueError:
            _answer(callback, "شماره سفارش نامعتبر است.")
            return True

        if action in ("approve", "reject"):
            _answer(callback, "در حال بررسی درخواست...")
            _review_order(order_id, user_id, chat_id, action == "approve")
            return True

        if action == "message":
            order = database.get_sponsor_order(order_id)
            if not order or order.get("status") != "pending":
                _answer(callback, "این سفارش دیگر در انتظار بررسی نیست.")
                return True
            database.set_user_state(
                user_id,
                "sponsor_admin_message",
                {"order_id": order_id, "customer_id": int(order["user_id"])},
            )
            _answer(callback)
            _send(chat_id, f"پیام خود برای کاربر سفارش {order_id} را ارسال کنید:")
            return True

        _answer(callback, "عملیات نامعتبر است.")
        return True

    return False


def handle_pre_checkout_query(query: dict[str, Any]) -> None:
    query_id = str(query.get("id") or "")
    user = query.get("from") or {}
    user_id = user.get("id")
    payload = str(query.get("invoice_payload") or "")
    currency = str(query.get("currency") or "")
    try:
        total_amount = int(query.get("total_amount", -1))
    except (TypeError, ValueError):
        total_amount = -1

    state = database.get_user_state(int(user_id)) if user_id is not None else None
    data = dict((state or {}).get("data") or {})
    valid = bool(
        query_id
        and state
        and state.get("state") == "sponsor_wait_payment"
        and payload
        and payload == str(data.get("invoice_payload") or "")
        and currency == "IRR"
        and total_amount == int(data.get("amount_irr", -2))
        and int(data.get("amount", 0)) > 0
    )
    answer: dict[str, Any] = {
        "pre_checkout_query_id": query_id,
        "ok": valid,
    }
    if not valid:
        answer["error_message"] = "اطلاعات سفارش معتبر نیست یا منقضی شده است. دوباره سفارش ثبت کنید."
    try:
        _api_request("answerPreCheckoutQuery", payload=answer)
    except Exception:
        logger.exception("پاسخ به پیش‌پرداخت بله ناموفق بود؛ user=%s", user_id)


def handle_successful_payment(message: dict[str, Any]) -> bool:
    payment = message.get("successful_payment") or {}
    user = message.get("from") or {}
    chat = message.get("chat") or {}
    if not payment:
        return False
    if user.get("id") is None or chat.get("id") is None:
        return True

    user_id = int(user["id"])
    chat_id = int(chat["id"])
    payload = str(payment.get("invoice_payload") or "")
    charge_id = str(payment.get("telegram_payment_charge_id") or "")
    provider_reference = str(payment.get("provider_payment_charge_id") or "")
    currency = str(payment.get("currency") or "")
    try:
        total_amount = int(payment.get("total_amount", -1))
    except (TypeError, ValueError):
        total_amount = -1

    # رویداد تکراری پس از ثبت موفق، نباید سفارش یا کانال تکراری بسازد.
    existing = database.get_sponsor_order_by_payment_charge_id(charge_id) if charge_id else None
    if existing:
        if int(existing["user_id"]) == user_id:
            _send(chat_id, f"✅ این پرداخت قبلاً ثبت شده است. شماره سفارش: {existing['id']}")
        return True

    state = database.get_user_state(user_id)
    data = dict((state or {}).get("data") or {})
    if (
        not charge_id
        or not state
        or state.get("state") != "sponsor_wait_payment"
        or payload != str(data.get("invoice_payload") or "")
        or currency != "IRR"
        or total_amount != int(data.get("amount_irr", -2))
    ):
        logger.error("پرداخت موفق با اطلاعات نامعتبر دریافت شد؛ user=%s", user_id)
        _send(chat_id, "پرداخت دریافت شد، اما تطبیق سفارش خودکار انجام نشد. لطفاً با پشتیبانی تماس بگیرید و شناسه تراکنش را نگه دارید.")
        return True

    try:
        result = database.create_paid_sponsor_order(
            user_id=user_id,
            username=str(user.get("username") or "") or None,
            channel_username=str(data["channel_username"]),
            channel_id=int(data["channel_id"]),
            channel_title=str(data.get("channel_title") or data["channel_username"]),
            member_count=int(data["member_count"]),
            amount=int(data["amount"]),
            payment_charge_id=charge_id,
            provider_reference=provider_reference,
        )
    except Exception:
        logger.exception("ثبت سفارش پرداخت‌شده ناموفق بود؛ user=%s", user_id)
        _send(chat_id, "پرداخت شما از بله دریافت شد، اما ثبت سفارش با خطا روبه‌رو شد. شناسه تراکنش را نگه دارید و با پشتیبانی تماس بگیرید.")
        return True

    database.clear_user_state(user_id)
    order_id = int(result["order_id"])
    if result["created"]:
        _notify_admins(order_id)
        _send(
            chat_id,
            "✅ پرداخت شما با موفقیت توسط بله تأیید شد و سفارش برای بررسی مدیریت ارسال شد.\n"
            f"شماره سفارش: {order_id}\n"
            f"مبلغ: {int(data['amount']):,} تومان",
        )
    else:
        _send(chat_id, f"✅ این پرداخت قبلاً ثبت شده است. شماره سفارش: {order_id}")
    return True


def handle_message(message: dict[str, Any]) -> bool:
    user = message.get("from") or {}
    chat = message.get("chat") or {}
    user_id, chat_id = user.get("id"), chat.get("id")
    if user_id is None or chat_id is None:
        return False
    user_id, chat_id = int(user_id), int(chat_id)
    text = str(message.get("text") or "").strip()
    state = database.get_user_state(user_id)

    if state and state.get("state") == "sponsor_admin_message":
        if not _is_admin_user(user_id):
            database.clear_user_state(user_id)
            _send(chat_id, "⛔️ دسترسی غیرمجاز.")
            return True
        details = state.get("data") or {}
        order = database.get_sponsor_order(int(details.get("order_id", 0)))
        database.clear_user_state(user_id)
        if not order or order.get("status") != "pending":
            _send(chat_id, "این سفارش دیگر در انتظار بررسی نیست.")
            return True
        if not text:
            _send(chat_id, "لطفاً پیام را به‌صورت متن ارسال کنید.")
            return True
        _send(
            int(order["user_id"]),
            "💬 پیام مدیریت درآمد یار درباره درخواست اسپانسری شما:\n\n" + text,
        )
        _send(chat_id, "✅ پیام شما برای کاربر ارسال شد.")
        return True

    if not state:
        return False

    current = str(state.get("state") or "")
    details = dict(state.get("data") or {})

    if current == "sponsor_count":
        normalized = text.translate(str.maketrans(
            "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"
        )).replace(",", "").replace("٬", "").replace(" ", "")
        try:
            count = int(normalized)
        except ValueError:
            _send(chat_id, "لطفاً تعداد ممبر را فقط به‌صورت عدد وارد کنید؛ از ۱ تا ۱۰۰۰.")
            return True
        if not 1 <= count <= 1000:
            _send(chat_id, "تعداد ممبر باید بین ۱ تا ۱۰۰۰ باشد.")
            return True
        try:
            amount = _amount_for(count)
        except (ValueError, TypeError) as exc:
            _send(chat_id, str(exc))
            return True
        details["member_count"] = count
        details["amount"] = amount

        if str(details.get("payment_method") or "bale") == "card":
            card_number = database.get_app_setting("sponsor_payment_card", "").strip()
            if not card_number:
                _send(chat_id, "روش کارت‌به‌کارت فعال است اما شماره کارت ثبت نشده؛ لطفاً با پشتیبانی تماس بگیرید.")
                return True
            database.set_user_state(user_id, "sponsor_card_wait_action", details)
            _send(
                chat_id,
                "📋 خلاصه سفارش اسپانسری\n\n"
                f"مبلغ: {amount:,} تومان\n"
                f"تعداد ممبر: {count:,}\n\n"
                f"مبلغ {amount:,} تومان را به شماره کارت زیر پرداخت نمایید و از واریز خود اسکرین‌شات بگیرید:\n"
                f"💳 شماره کارت: {card_number}",
                {
                    "inline_keyboard": [
                        [{"text": "✅ پرداخت کردم", "callback_data": "sponsor:card_paid"}],
                        [{"text": "❌ لغو", "callback_data": "sponsor:cancel"}],
                    ]
                },
            )
            return True

        database.set_user_state(user_id, "sponsor_confirm", details)
        _send(
            chat_id,
            "📋 پیش‌نمایش سفارش اسپانسری\n\n"
            f"تعداد ممبر: {count:,}\n"
            f"مبلغ قابل پرداخت: {amount:,} تومان\n\n"
            "آیا با اسپانسر شدن با این مبلغ موافق هستید؟",
            {
                "inline_keyboard": [[
                    {"text": "❌ خیر", "callback_data": "sponsor:cancel"},
                    {"text": "✅ پرداخت با کیف‌پول بله", "callback_data": "sponsor:confirm"},
                ]]
            },
        )
        return True

    if current in ("sponsor_confirm", "sponsor_wait_payment", "sponsor_card_wait_action"):
        _send(chat_id, "برای ادامه، دکمه پرداخت نمایش‌داده‌شده را بزنید.")
        return True

    if current == "sponsor_card_wait_receipt":
        photos = message.get("photo") or []
        if not photos:
            _send(chat_id, "لطفاً تصویر رسید واریز را به‌صورت عکس ارسال کنید؛ متن یا فایل دیگر پذیرفته نیست.")
            return True
        photo = photos[-1] if isinstance(photos, list) else {}
        receipt_file_id = str((photo or {}).get("file_id") or "")
        if not receipt_file_id:
            _send(chat_id, "دریافت تصویر رسید ناموفق بود. لطفاً دوباره عکس را ارسال کنید.")
            return True
        try:
            order_id = database.create_sponsor_order(
                user_id=user_id,
                username=str(user.get("username") or "") or None,
                channel_username=str(details["channel_username"]),
                channel_id=int(details["channel_id"]),
                channel_title=str(details.get("channel_title") or details["channel_username"]),
                member_count=int(details["member_count"]),
                amount=int(details["amount"]),
                receipt_file_id=receipt_file_id,
            )
        except Exception:
            logger.exception("ثبت سفارش کارت‌به‌کارت برای کاربر %s ناموفق بود.", user_id)
            _send(chat_id, "ثبت سفارش با خطا روبه‌رو شد. لطفاً دوباره تلاش کنید یا با پشتیبانی تماس بگیرید.")
            return True
        database.clear_user_state(user_id)
        _notify_admins(order_id)
        _send(chat_id, f"✅ تصویر رسید دریافت شد و سفارش برای بررسی مدیریت ارسال شد.\nشماره سفارش: {order_id}\nپس از بررسی مدیر، نتیجه برای شما ارسال می‌شود.")
        return True

    return False
