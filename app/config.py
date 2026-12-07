"""
تنظیمات برنامه. همه از متغیرهای محیطی (فایل .env) خوانده می‌شوند و مقدار پیش‌فرض دارند.
"""

import os
from zoneinfo import ZoneInfo


def _str(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


TZ = ZoneInfo("Asia/Tehran")

# ---------------------------------------------------------------- ClickHouse
CH_HOST = _str("CH_HOST", "localhost")
CH_PORT = _int("CH_PORT", 8123)
CH_USER = _str("CH_USER", "default")
CH_PASSWORD = _str("CH_PASSWORD", "")
CH_DATABASE = _str("CH_DATABASE", "tsetmc")

# ---------------------------------------------------------------- بله
BALE_TOKEN = _str("BALE_TOKEN", "")
CHANNEL_ID = _str("CHANNEL_ID", "@safkharid")
SIGNATURE = _str("SIGNATURE", "@safkharid")

# ---------------------------------------------------------------- ساعات کار
TRADING_DAYS = {5, 6, 0, 1, 2}               # شنبه تا چهارشنبه (Python: دوشنبه=0)
COLLECT_START = _str("COLLECT_START", "08:30")  # جمع‌آوری داده (شامل پیش‌گشایش)
COLLECT_END = _str("COLLECT_END", "12:50")   # بعد از گزارش ساعت ۱۲:۴۵
MARKET_START = _str("MARKET_START", "09:00")    # ارسال اعلان و گزارش
MARKET_END = _str("MARKET_END", "12:30")

# ---------------------------------------------------------------- جمع‌آوری
POLL_SECONDS = _int("POLL_SECONDS", 30)             # دیده‌بان کل بازار
CLIENT_TYPE_SECONDS = _int("CLIENT_TYPE_SECONDS", 60)  # حقیقی/حقوقی نمادهای مهم
HISTORY_DAYS_FIRST = 0          # بار اول: کل سابقه (0 = همه روزها)
HISTORY_DAYS_DAILY = 10         # بعد از آن: هر روز فقط ۱۰ روز آخر
WORKERS = _int("WORKERS", 4)
REQUEST_DELAY = float(os.environ.get("REQUEST_DELAY", 0.2))

# ---------------------------------------------------------------- فیلتر شرکت‌ها
TOP_N = _int("TOP_N", 100)                     # تعداد شرکت‌های بزرگ برای اعلان
WATCH_FLOWS = {1, 2}                           # 1 = بورس ، 2 = فرابورس
WATCH_TYPES = {300, 303}                       # سهام عادی
STOCK_TYPES = {300, 303, 309}                  # برای صنعت و اطلاعات تکمیلی

# ---------------------------------------------------------------- ربات اعلان
BOT_POLL_SECONDS = _int("BOT_POLL_SECONDS", 30)
ALERT_ON_FORMING = _bool("ALERT_ON_FORMING", True)
# اگر True باشد، وضعیت پایانی روز قبل هم «وضعیت قبلی» حساب می‌شود
# (مثلاً دیروز صف خرید بوده و امروز فقط در آستانه صف است ← اعلان نمی‌شود)
COMPARE_WITH_YESTERDAY = _bool("COMPARE_WITH_YESTERDAY", False)
STALE_SECONDS = _int("STALE_SECONDS", 180)     # اگر داده تازه‌تر از این نبود، اعلانی نمی‌رود
RSI_PERIOD = _int("RSI_PERIOD", 14)

# اعلان «تکانه خرید»: آخرین قیمت بیش از این درصد بالاتر از قیمت پایانی باشد
MOMENTUM_PCT = float(os.environ.get("MOMENTUM_PCT", 3))

# ---------------------------------------------------------------- گزارش صف‌ها
# ساعت‌های ارسال گزارش (شنبه تا چهارشنبه)
REPORT_TIMES = [t.strip() for t in _str("REPORT_TIMES", "08:50,12:45").split(",") if t.strip()]
REPORT_WINDOW_MINUTES = 10      # اگر سر ساعت نشد، تا ۱۰ دقیقه بعد هنوز فرستاده می‌شود
REPORT_TOP = _int("REPORT_TOP", 50)            # 0 = همه صف‌ها
OUTPUT_DIR = _str("OUTPUT_DIR", "output")
FONT_PATH = _str("FONT_PATH", "/usr/share/fonts/truetype/vazirmatn/Vazirmatn-Regular.ttf")
