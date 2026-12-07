"""
ارتباط با TSETMC: دیده‌بان کل بازار و API های هر نماد.
"""

import logging
import random
import threading
import time

import pandas as pd
import requests

log = logging.getLogger("tsetmc")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.tsetmc.com/",
}
MARKET_WATCH_URL = "https://old.tsetmc.com/tsev2/data/MarketWatchInit.aspx?h=0&r=0"
CDN = "https://cdn.tsetmc.com/api"

# ستون‌های هر ردیف نماد در MarketWatchInit
INSTRUMENT_COLS = [
    "ins_code", "isin", "symbol", "name", "last_trade_time",
    "open", "close", "last", "trade_count", "volume", "value",
    "low", "high", "yesterday", "eps", "base_volume", "visit_count",
    "flow", "sector_code", "upper_limit", "lower_limit", "shares", "instrument_type",
]
# ستون‌های هر ردیف عرضه/تقاضا
ORDERBOOK_COLS = [
    "ins_code", "row", "sell_count", "buy_count",
    "buy_price", "sell_price", "buy_volume", "sell_volume",
]

FLOW_TITLES = {
    1: "بازار بورس", 2: "بازار فرابورس", 3: "بازار مشتقه",
    4: "بازار پایه فرابورس", 6: "بورس انرژی", 7: "بورس کالا",
}

_local = threading.local()


def _session() -> requests.Session:
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers.update(HEADERS)
    return _local.s


def get(url: str, retries: int = 4, timeout: int = 30) -> requests.Response:
    """GET با تلاش مجدد و تأخیر نمایی."""
    for attempt in range(1, retries + 1):
        try:
            r = _session().get(url, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
        except requests.RequestException as e:
            if attempt == retries:
                raise
            wait = 2 ** attempt + random.random()
            log.warning("خطا در %s (%s) — تلاش دوباره بعد از %.1f ثانیه", url, e, wait)
            time.sleep(wait)
    raise RuntimeError("unreachable")


def normalize(text) -> str:
    """یکسان‌سازی ی/ک عربی و فارسی."""
    return str(text or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").strip()


# ---------------------------------------------------------------- دیده‌بان
def _rows_to_df(section: str, cols: list[str]) -> pd.DataFrame:
    rows = [r.split(",") for r in section.split(";") if r.strip()]
    if not rows:
        return pd.DataFrame(columns=cols)
    width = max(len(r) for r in rows)
    names = (cols + [f"extra_{i}" for i in range(width)])[:width]
    df = pd.DataFrame([r + [""] * (width - len(r)) for r in rows], columns=names)
    for c in df.columns:
        if c not in ("isin", "symbol", "name"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df[[c for c in cols if c in df.columns]]


def fetch_market_watch() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(همه نمادها، پنج سطر عرضه/تقاضای همه نمادها) — با یک درخواست."""
    text = get(MARKET_WATCH_URL, timeout=60).text
    parts = text.split("@")
    if len(parts) < 4:
        raise ValueError("ساختار پاسخ MarketWatchInit عوض شده است")

    mw = _rows_to_df(parts[2], INSTRUMENT_COLS)
    mw = mw.dropna(subset=["ins_code"])
    mw["ins_code"] = mw["ins_code"].astype("int64")
    mw["symbol"] = mw["symbol"].map(normalize)
    mw["name"] = mw["name"].map(normalize)
    num = [c for c in mw.columns if c not in ("ins_code", "isin", "symbol", "name", "eps")]
    mw[num] = mw[num].fillna(0)
    mw["eps"] = mw["eps"].fillna(0.0)

    ob = _rows_to_df(parts[3], ORDERBOOK_COLS).dropna(subset=["ins_code"]).fillna(0)
    ob["ins_code"] = ob["ins_code"].astype("int64")
    return mw.reset_index(drop=True), ob.reset_index(drop=True)


# ---------------------------------------------------------------- هر نماد
def client_type(code: int) -> dict:
    """حقیقی/حقوقی امروز."""
    return get(f"{CDN}/ClientType/GetClientType/{code}/1/0").json().get("clientType") or {}


def daily_history(code: int, days: int = 0) -> pd.DataFrame:
    """سابقه قیمت روزانه (days=0 یعنی همه روزها)."""
    rows = get(f"{CDN}/ClosingPrice/GetClosingPriceDailyList/{code}/{days}").json()
    return pd.DataFrame(rows.get("closingPriceDaily") or [])


def instrument_info(code: int) -> dict:
    """اطلاعات ثابت نماد (صنعت، بازار، ...)."""
    return get(f"{CDN}/Instrument/GetInstrumentInfo/{code}").json().get("instrumentInfo") or {}
