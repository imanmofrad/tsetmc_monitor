"""
ارسال پیام در بله و بررسی تنظیمات ربات.
"""

import logging

import requests

from . import config

log = logging.getLogger("bale")


def _base() -> str:
    return f"https://tapi.bale.ai/bot{config.BALE_TOKEN}"


def send_message(text: str) -> bool:
    if not config.BALE_TOKEN:
        log.error("BALE_TOKEN تنظیم نشده است (فایل .env)")
        return False
    payload = {"chat_id": config.CHANNEL_ID, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    try:
        r = requests.post(f"{_base()}/sendMessage", json=payload, timeout=10)
        if r.status_code == 200:
            log.info("پیام ارسال شد")
            return True
        log.error("ارسال ناموفق: %s - %s", r.status_code, r.text)
    except requests.exceptions.Timeout:
        log.error("ارسال پیام بعد از ۱۰ ثانیه timeout شد")
    except requests.exceptions.RequestException as e:
        log.error("خطا در ارسال پیام: %s", e)
    return False


def check() -> bool:
    """توکن، دسترسی به کانال و ارسال را بررسی می‌کند و علت مشکل را چاپ می‌کند."""
    print(f"کانال: {config.CHANNEL_ID}")
    if not config.BALE_TOKEN:
        print("✗ BALE_TOKEN در فایل .env خالی است")
        return False

    me = requests.get(f"{_base()}/getMe", timeout=10).json()
    if not me.get("ok"):
        print("✗ توکن نامعتبر است:", me.get("description"))
        print("  → توکن را از BotFather بله دوباره بگیرید و در .env بگذارید")
        return False
    bot_name = me["result"].get("username")
    print(f"✓ توکن درست است؛ ربات: @{bot_name}")

    chat = requests.post(f"{_base()}/getChat", json={"chat_id": config.CHANNEL_ID},
                         timeout=10).json()
    if not chat.get("ok"):
        print("✗ ربات کانال را نمی‌بیند:", chat.get("description"))
        print(f"  → ربات @{bot_name} را ادمین کانال {config.CHANNEL_ID} کنید")
        print("  → اگر کانال خصوصی است، به جای @نام از شناسه عددی کانال استفاده کنید")
        return False
    print(f"✓ کانال پیدا شد: {chat['result'].get('title')} "
          f"(شناسه عددی: {chat['result'].get('id')})")

    sent = requests.post(f"{_base()}/sendMessage", timeout=10,
                         json={"chat_id": config.CHANNEL_ID, "text": "✅ پیام آزمایشی ربات"}).json()
    if not sent.get("ok"):
        print("✗ ارسال ناموفق:", sent.get("description"))
        print("  → در تنظیمات ادمین، اجازه «ارسال پیام» را به ربات بدهید")
        return False
    print("✓ پیام آزمایشی در کانال ارسال شد")
    return True
