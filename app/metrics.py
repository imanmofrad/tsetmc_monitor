"""
فرمول‌ها و توابع کمکی مشترک بین جمع‌آورنده، ربات و گزارش.

وضعیت صف (state):
  -1 = صف فروش         بهترین قیمت فروش = کف مجاز
   0 = عادی
   1 = در آستانه صف خرید  بهترین قیمت فروش = سقف مجاز
   2 = صف خرید          بهترین قیمت خرید = سقف مجاز

فیلدهای حقیقی/حقوقی:
  buy_I_Volume = حجم خرید حقیقی      sell_I_Volume = حجم فروش حقیقی
  buy_CountI   = تعداد خریدار حقیقی   sell_CountI   = تعداد فروشنده حقیقی

فرمول‌ها:
  قدرت خریدار   = (buy_I_Volume / buy_CountI) / (sell_I_Volume / sell_CountI)
  ورود پول      = (buy_I_Volume − sell_I_Volume) × قیمت پایانی ÷ 10^10   (میلیارد تومان)
  ارزش صف خرید  = حجم سطر اول تقاضا × قیمت آن ÷ 10^10                  (میلیارد تومان)
  نسبت حجمی     = حجم امروز ÷ میانگین حجم ۲۰ روز قبل
  بازدهی یک ماهه = آخرین قیمت ÷ قیمت پایانی ۳۰ روز قبل − ۱
  RSI           = روش وایلدر روی قیمت‌های پایانی روزانه + آخرین قیمت امروز
  فاصله آخرین از پایانی = (آخرین قیمت − قیمت پایانی) ÷ قیمت پایانی × 100
                         تکانه خرید وقتی این عدد از MOMENTUM_PCT بیشتر شود
"""

import re
from datetime import date, datetime, timedelta

import pandas as pd

from .tsetmc import normalize

STATE_NAMES = {-1: "sell_queue", 0: "none", 1: "forming", 2: "queue", 3: "momentum"}
MOMENTUM = 3    # کد سیگنال «تکانه خرید» در جدول alerts
RIAL_TO_BN_TOMAN = 1e10



def query_df_safe(client, sql: str, columns: list[str], parameters=None) -> pd.DataFrame:
    df = client.query_df(sql, parameters=parameters)
    if df.empty:
        return pd.DataFrame(columns=columns)
    return df

def ratio(a, b) -> float:
    try:
        return float(a) / float(b) if b else 0.0
    except (TypeError, ValueError):
        return 0.0


def momentum_gap(last, close) -> float:
    """درصد فاصله آخرین قیمت (pDrCotVal) از قیمت پایانی (pClosing)."""
    return ratio(float(last or 0) - float(close or 0), close) * 100 if last and close else 0.0


def detect_state(upper, lower, buy_price, buy_volume, sell_price, sell_volume) -> int:
    if upper > 0 and buy_price == upper and buy_volume > 0:
        return 2
    if lower > 0 and sell_price == lower and sell_volume > 0:
        return -1
    if upper > 0 and sell_price == upper and sell_volume > 0:
        return 1
    return 0


def rsi(closes: pd.Series, period: int = 14) -> float | None:
    """RSI به روش وایلدر."""
    closes = pd.Series(closes, dtype=float).dropna()
    if len(closes) <= period:
        return None
    delta = closes.diff().dropna()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean().iloc[-1]
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean().iloc[-1]
    if loss == 0:
        return 100.0
    return 100 - 100 / (1 + gain / loss)


def compute(price: dict, best: dict | None, ct: dict | None,
            hist: pd.DataFrame | None, today: date, rsi_period: int = 14) -> dict:
    """
    price: last, close, yesterday, volume, value (آخرین وضعیت امروز)
    best:  buy_price, buy_volume (سطر اول تقاضا)
    ct:    buy_I_Volume, buy_CountI, sell_I_Volume, sell_CountI
    hist:  trade_date, close, volume (روزهای قبل از امروز، مرتب)
    """
    last = float(price.get("last") or 0)
    yesterday = float(price.get("yesterday") or 0)
    close = float(price.get("close") or 0) or last
    m = {
        "last": last,
        "close": close,
        "gap_pct": momentum_gap(last, close),
        "change_pct": ratio(last - yesterday, yesterday) * 100,
        "value_bn": float(price.get("value") or 0) / RIAL_TO_BN_TOMAN,
        "buyer_power": 0.0, "inflow_bn": 0.0, "volume_ratio": 0.0,
        "return_1m": None, "rsi": None, "queue_value_bn": 0.0,
    }

    if ct:
        bv, bc = ct.get("buy_I_Volume") or 0, ct.get("buy_CountI") or 0
        sv, sc = ct.get("sell_I_Volume") or 0, ct.get("sell_CountI") or 0
        m["buyer_power"] = ratio(ratio(bv, bc), ratio(sv, sc))
        m["inflow_bn"] = (float(bv) - float(sv)) * close / RIAL_TO_BN_TOMAN

    if hist is not None and not hist.empty:
        avg_vol = hist["volume"].tail(20).mean()
        m["volume_ratio"] = ratio(price.get("volume") or 0, avg_vol)
        month_ago = today - timedelta(days=30)
        base = hist[pd.to_datetime(hist["trade_date"]).dt.date <= month_ago]
        if not base.empty:
            m["return_1m"] = (ratio(last, base["close"].iloc[-1]) - 1) * 100
        m["rsi"] = rsi(pd.concat([hist["close"].astype(float), pd.Series([last])],
                                 ignore_index=True), rsi_period)

    if best:
        m["queue_value_bn"] = (float(best.get("buy_volume") or 0)
                               * float(best.get("buy_price") or 0) / RIAL_TO_BN_TOMAN)
    m["queue_ratio"] = ratio(m["queue_value_bn"], m["value_bn"]) if m["value_bn"] else 1.0
    m["score"] = algo_score(m)
    return m


def algo_score(m: dict) -> int:
    """ضریب الگوریتم (۰ تا ۱۰۰) — فرمول نمونه؛ هر طور خواستید عوضش کنید.
    قدرت خریدار ۳۵٪، ورود پول نسبت به ارزش معاملات ۲۵٪، نسبت حجمی ۲۰٪، قدرت صف ۲۰٪."""
    clip = lambda x: max(0.0, min(1.0, x))
    inflow_share = ratio(m["inflow_bn"], m["value_bn"])
    return round(35 * clip(m["buyer_power"] / 3)
                 + 25 * clip(inflow_share / 0.5)
                 + 20 * clip(m["volume_ratio"] / 2)
                 + 20 * clip(m["queue_ratio"]))


# ---------------------------------------------------------------- قالب‌بندی
def to_jalali(d: date) -> str:
    gy, gm, gd = d.year, d.month, d.day
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100
            + (gy2 + 399) // 400 + gd + g_d_m[gm - 1])
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return f"{jy}/{jm}/{jd}"


def hashtag(text: str) -> str:
    text = re.sub(r"[،,\-–()]+", " ", normalize(text))
    return "#" + "_".join(text.split())


def in_hours(now: datetime, start: str, end: str, days: set[int]) -> bool:
    return now.weekday() in days and start <= now.strftime("%H:%M") <= end
