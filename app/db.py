"""
لایه پایگاه داده: اتصال به ClickHouse، ساخت جدول‌ها، درج و پرس‌وجوهای مشترک.
هر thread باید اتصال (connect) خودش را داشته باشد.
"""

import logging
import time
from datetime import date
from pathlib import Path

import clickhouse_connect
import pandas as pd

from . import config

log = logging.getLogger("db")
SCHEMA_FILE = Path(__file__).with_name("schema.sql")

import pandas as pd

def query_df_safe(client, sql: str, columns: list[str], parameters=None) -> pd.DataFrame:
    df = client.query_df(sql, parameters=parameters)
    if df.empty:
        return pd.DataFrame(columns=columns)
    return df

def connect(retries: int = 30):
    """اتصال به ClickHouse؛ تا آماده شدن سرور صبر می‌کند."""
    for attempt in range(1, retries + 1):
        try:
            client = clickhouse_connect.get_client(
                host=config.CH_HOST, port=config.CH_PORT,
                username=config.CH_USER, password=config.CH_PASSWORD)
            client.command(f"CREATE DATABASE IF NOT EXISTS {config.CH_DATABASE}")
            client.database = config.CH_DATABASE
            return client
        except Exception as e:
            if attempt == retries:
                raise
            log.warning("ClickHouse آماده نیست (%s)؛ تلاش دوباره...", e)
            time.sleep(2)


def init_schema(client) -> None:
    """ساخت جدول‌ها (اگر نباشند)."""
    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    # حذف توضیحات و تقسیم به دستورها
    lines = [l for l in sql.splitlines() if not l.strip().startswith("--")]
    statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
    for stmt in statements:
        # توضیح انتهای خط (-- ...) را هم حذف کن
        clean = "\n".join(l.split("--")[0].rstrip() for l in stmt.splitlines())
        client.command(clean)
    log.info("جدول‌های پایگاه داده آماده‌اند (%d دستور)", len(statements))


def insert(client, table: str, rows: list[list], columns: list[str]) -> None:
    if rows:
        client.insert(table, rows, column_names=columns)


def query_df(client, sql: str, **params) -> pd.DataFrame:
    return client.query_df(sql, parameters=params or None)


# ---------------------------------------------------------------- پرس‌وجوهای مشترک
def instruments(client) -> pd.DataFrame:
    return query_df(client, """
        SELECT ins_code, isin, symbol, name, flow, flow_title, instrument_type,
               sector_code, sector_name, shares, base_volume, eps
        FROM instruments FINAL""")


def watchlist(client, d: date) -> pd.DataFrame:
    return query_df(client, """
        SELECT ins_code, rank, market_cap_bn FROM watchlist FINAL
        WHERE trade_date = {d:Date} ORDER BY rank""", d=d)


def states_today(client, d: date) -> pd.DataFrame:
    """همه تغییر وضعیت‌های امروز، به ترتیب زمان."""
    return query_df(client, """
        SELECT ts, ins_code, toInt8(state) AS state,
               buy_queue_volume, buy_queue_value_bn
        FROM queue_states WHERE trade_date = {d:Date}
        ORDER BY ins_code, ts""", d=d)


def current_states(client, d: date) -> dict[int, int]:
    """آخرین وضعیت هر نماد امروز (برای ادامه کار بعد از راه‌اندازی دوباره)."""
    df = query_df(client, """
        SELECT ins_code, argMax(toInt8(state), ts) AS state
        FROM queue_states WHERE trade_date = {d:Date}
        GROUP BY ins_code""", d=d)
    if df.empty:
        return {}
    return {int(k): int(v) for k, v in zip(df["ins_code"], df["state"])}


def final_states(client, d: date) -> dict[int, int]:
    """وضعیت پایانی هر نماد در آخرین روز معاملاتی قبل از d."""
    df = query_df(client, """
        SELECT ins_code, argMax(toInt8(state), ts) AS state
        FROM queue_states
        WHERE trade_date = (SELECT max(trade_date) FROM queue_states WHERE trade_date < {d:Date})
        GROUP BY ins_code""", d=d)
    return dict(zip(df["ins_code"], df["state"]))


def latest_prices(client, d: date) -> pd.DataFrame:
    """آخرین وضعیت قیمت هر نماد امروز."""
    return query_df(client, """
        SELECT ins_code, max(ts) AS last_ts,
               argMax(last, ts) AS last, argMax(close, ts) AS close,
               argMax(yesterday, ts) AS yesterday, argMax(upper_limit, ts) AS upper_limit,
               argMax(volume, ts) AS volume, argMax(value, ts) AS value
        FROM price_ticks WHERE trade_date = {d:Date}
        GROUP BY ins_code""", d=d)


def best_rows(client, d: date) -> pd.DataFrame:
    """آخرین سطر اول عرضه/تقاضای هر نماد امروز."""
    return query_df(client, """
        SELECT ins_code,
               argMax(buy_price, ts) AS buy_price, argMax(buy_volume, ts) AS buy_volume,
               argMax(sell_price, ts) AS sell_price, argMax(sell_volume, ts) AS sell_volume
        FROM orderbook WHERE trade_date = {d:Date} AND row = 1
        GROUP BY ins_code""", d=d)


def latest_client_type(client, d: date, codes: list[int]) -> pd.DataFrame:
    return query_df(client, """
        SELECT ins_code, max(ts) AS last_ts,
               argMax(buy_I_Volume, ts) AS buy_I_Volume, argMax(buy_CountI, ts) AS buy_CountI,
               argMax(sell_I_Volume, ts) AS sell_I_Volume, argMax(sell_CountI, ts) AS sell_CountI
        FROM client_type
        WHERE trade_date = {d:Date} AND ins_code IN {codes:Array(UInt64)}
        GROUP BY ins_code""", d=d, codes=[int(c) for c in codes])


def daily_closes(client, codes: list[int], before: date, days: int = 80) -> pd.DataFrame:
    """قیمت پایانی و حجم روزهای قبل از before (حداکثر days روز اخیر برای هر نماد)."""
    return query_df(client, """
        SELECT ins_code, trade_date, close, volume
        FROM daily_prices FINAL
        WHERE ins_code IN {codes:Array(UInt64)} AND trade_date < {d:Date}
          AND trade_date >= {d:Date} - {span:UInt32}
        ORDER BY ins_code, trade_date""",
        codes=[int(c) for c in codes], d=before, span=int(days * 1.6))


def history_codes(client) -> set[int]:
    """نمادهایی که سابقه روزانه‌شان قبلاً ذخیره شده."""
    df = query_df(client, "SELECT DISTINCT ins_code FROM daily_prices")
    if df.empty:
        return set()
    return set(df["ins_code"].astype("int64"))


def last_tick_age(client, d: date) -> int | None:
    """چند ثانیه از آخرین نوبت جمع‌آورنده امروز گذشته (None = هنوز نوبتی نبوده)."""
    df = query_df(client, """
        SELECT count() AS n, dateDiff('second', max(ts), now64(3, 'Asia/Tehran')) AS age
        FROM collector_polls WHERE trade_date = {d:Date}""", d=d)
    return None if df.empty or int(df["n"].iloc[0]) == 0 else int(df["age"].iloc[0])


def report_sent(client, d: date, start: str, end: str) -> bool:
    """آیا گزارش بازه start تا end امروز قبلاً ساخته شده؟ (بعد از راه‌اندازی دوباره تکرار نشود)"""
    df = query_df(client, """
        SELECT count() AS n FROM queue_reports
        WHERE trade_date = {d:Date}
          AND formatDateTime(ts, '%H:%i') >= {s:String}
          AND formatDateTime(ts, '%H:%i') < {e:String}""", d=d, s=start, e=end)
    return int(df["n"].iloc[0]) > 0


def alerts_today(client, d: date) -> set[tuple[int, int]]:
    """(کد نماد، وضعیت) اعلان‌هایی که امروز با موفقیت ارسال شده‌اند."""
    df = query_df(client, """
        SELECT DISTINCT ins_code, toInt8(signal) AS signal FROM alerts
        WHERE trade_date = {d:Date} AND sent""", d=d)
    if df.empty or "ins_code" not in df.columns:
        return set()
    return set(zip(df["ins_code"].astype("int64"), df["signal"].astype("int64")))