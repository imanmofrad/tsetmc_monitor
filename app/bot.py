"""
ربات اعلان: داده را از ClickHouse می‌خواند (نه مستقیم از TSETMC) و برای لیست نظارت
اعلان صف خرید / در آستانه صف خرید می‌فرستد.

قانون اعلان — فقط وقتی وضعیت امروز «بهتر از همه وضعیت‌های قبلی امروز» شده باشد:
  ترتیب: صف فروش (-1) < عادی (0) < در آستانه صف (1) < صف خرید (2)

    عادی → در آستانه             اعلان «در آستانه»
    در آستانه → صف خرید          اعلان «صف خرید»
    صف خرید → در آستانه          بدون اعلان (قبلاً بهتر بوده)
    صف خرید → عادی → صف خرید     بدون اعلان (امروز قبلاً صف خرید بوده)

  با COMPARE_WITH_YESTERDAY=true وضعیت پایانی دیروز هم «وضعیت قبلی» حساب می‌شود.
  هر اعلان فقط یک بار در روز با موفقیت فرستاده می‌شود (جدول alerts).

اعلان «تکانه خرید» (مستقل از وضعیت صف، روزی یک بار برای هر نماد):
  (آخرین قیمت − قیمت پایانی) ÷ قیمت پایانی × 100 > MOMENTUM_PCT (پیش‌فرض ۳٪)
"""

import html
import logging
import time
from datetime import datetime

import pandas as pd

from . import bale, config, db, tsetmc
from .metrics import (MOMENTUM, STATE_NAMES, compute, hashtag, in_hours, momentum_gap,
                      to_jalali)

log = logging.getLogger("bot")

HEADERS = {
    2: "🟢🟢 #فیلتر_صف_خرید 🟢🟢",
    1: "🟡🟡 #در_آستانه_صف_خرید 🟡🟡",
    MOMENTUM: "🚀🚀 #تکانه_خرید 🚀🚀",
}


def find_candidates(states: pd.DataFrame, watch: set[int], yesterday: dict[int, int],
                    sent: set[tuple[int, int]]) -> list[tuple[int, int, int]]:
    """(کد نماد، وضعیت فعلی، بهترین وضعیت قبلی) برای نمادهایی که باید اعلان بگیرند."""
    out = []
    for code, g in states[states["ins_code"].isin(watch)].groupby("ins_code"):
        code = int(code)
        seq = g.sort_values("ts")["state"].astype(int).tolist()
        cur = seq[-1]
        prior = max(seq[:-1], default=0)
        if config.COMPARE_WITH_YESTERDAY:
            prior = max(prior, yesterday.get(code, 0))
        alertable = cur == 2 or (cur == 1 and config.ALERT_ON_FORMING)
        if alertable and cur > prior and (code, cur) not in sent:
            out.append((code, cur, prior))
    return out


def find_momentum(prices: pd.DataFrame, watch: set[int],
                  sent: set[tuple[int, int]]) -> list[tuple[int, int, int]]:
    """نمادهایی که آخرین قیمتشان بیش از MOMENTUM_PCT درصد بالای قیمت پایانی است."""
    out = []
    for r in prices[prices["ins_code"].isin(watch)].itertuples(index=False):
        code = int(r.ins_code)
        if momentum_gap(r.last, r.close) > config.MOMENTUM_PCT and (code, MOMENTUM) not in sent:
            out.append((code, MOMENTUM, 0))
    return out


def sector_stats(prices: pd.DataFrame, dim: pd.DataFrame, sector_code: int) -> tuple[int, int]:
    s = prices.merge(dim[["ins_code", "sector_code", "instrument_type"]], on="ins_code")
    s = s[(s["sector_code"] == sector_code) & s["instrument_type"].isin(config.STOCK_TYPES)
          & (s["last"] > 0)]
    return int((s["last"] > s["yesterday"]).sum()), int((s["last"] < s["yesterday"]).sum())


def gather(client, codes: list[int], today) -> dict:
    """همه داده‌های لازم برای محاسبه شاخص‌ها از پایگاه داده (و API اگر نبود)."""
    prices = db.latest_prices(client, today)
    best = db.best_rows(client, today).set_index("ins_code")
    ct = db.latest_client_type(client, today, codes).set_index("ins_code")
    hist = db.daily_closes(client, codes, today)
    out = {"prices": prices, "per_code": {}}
    pidx = prices.set_index("ins_code")
    for code in codes:
        if code not in pidx.index:
            continue
        c = ct.loc[code].to_dict() if code in ct.index else None
        if c is None:                       # هنوز در پایگاه داده نیست
            try:
                c = tsetmc.client_type(code)
            except Exception as e:
                log.warning("حقیقی/حقوقی %s: %s", code, e)
        out["per_code"][code] = {
            "price": pidx.loc[code].to_dict(),
            "best": best.loc[code].to_dict() if code in best.index else None,
            "ct": c,
            "hist": hist[hist["ins_code"] == code],
        }
    return out


def build_message(state: int, code: int, symbol: str, sector_name: str,
                  m: dict, pos: int, neg: int, now: datetime) -> str:
    e = html.escape
    ret = f"{m['return_1m']:.2f}%" if m["return_1m"] is not None else "-"
    rsi_txt = f"{m['rsi']:.0f}" if m["rsi"] is not None else "-"
    lines = [
        HEADERS[state],
        "",
        f"نماد: {e(hashtag(symbol))}",
        f"🤖 ضریب الگوریتم: {m['score']}",
        "",
        f"آخرین قیمت: {m['last']:,.0f} ({m['change_pct']:.2f}%)",
        f"ارزش معاملات(میلیارد تومان): {m['value_bn']:,.2f}",
    ]
    if state == 2:
        lines.append(f"💵 ارزش صف خرید(میلیارد تومان): {m['queue_value_bn']:,.2f}")
    if state == MOMENTUM:
        lines.append(f"قیمت پایانی: {m['close']:,.0f}")
        lines.append(f"🚀 فاصله آخرین قیمت از پایانی: {m['gap_pct']:.2f}%")
    lines += [
        "",
        f"💸 قدرت خریدار: {m['buyer_power']:.2f}",
        f"💰 ورود پول(میلیارد تومان): {m['inflow_bn']:,.2f}",
        f"📊 نسبت حجمی: {m['volume_ratio']:.2f}",
        f"📈 بازدهی یک ماهه: {ret}",
        f"📉 RSI({config.RSI_PERIOD}): {rsi_txt}",
        "",
        f"🏭 صنعت: {e(hashtag(sector_name)) if sector_name else '-'}",
        f"🟢 تعداد نماد مثبت: {pos}",
        f"🔴 تعداد نماد منفی: {neg}",
        "",
        f"📆 تاریخ: {to_jalali(now.date())}",
        f"⏱ ساعت: {now:%H:%M:%S}",
        "",
        e(config.SIGNATURE),
    ]
    return "\n".join(lines)


def check_once(client, dry_run: bool = False) -> None:
    now = datetime.now(config.TZ)
    today = now.date()

    age = db.last_tick_age(client, today)
    if age is None or age > config.STALE_SECONDS:
        log.warning("داده تازه‌ای از جمع‌آورنده نیست (%s)؛ اعلانی فرستاده نمی‌شود",
                    "امروز هیچ داده‌ای نیست" if age is None else f"آخرین داده {age} ثانیه پیش")
        return

    watch = set(db.watchlist(client, today)["ins_code"].astype("int64"))
    if not watch:
        log.warning("لیست نظارت امروز خالی است؛ جمع‌آورنده هنوز اجرا نشده؟")
        return

    states = db.states_today(client, today)
    yesterday = db.final_states(client, today) if config.COMPARE_WITH_YESTERDAY else {}
    sent = db.alerts_today(client, today)
    candidates = find_candidates(states, watch, yesterday, sent)
    momentum = find_momentum(db.latest_prices(client, today), watch, sent)
    candidates += momentum

    current = states.groupby("ins_code")["state"].last() if not states.empty else pd.Series()
    current = current[current.index.isin(watch)]
    log.info("بررسی %s: %d صف خرید، %d در آستانه صف (از %d شرکت) | %d اعلان جدید (%d تکانه)",
             now.strftime("%H:%M:%S"), int((current == 2).sum()), int((current == 1).sum()),
             len(watch), len(candidates), len(momentum))
    if not candidates:
        return

    dim = db.instruments(client).set_index("ins_code", drop=False)
    data = gather(client, sorted({c for c, _, _ in candidates}), today)

    for code, state, prior in candidates:
        d = data["per_code"].get(code)
        if d is None:
            continue
        info = dim.loc[code] if code in dim.index else None
        symbol = info["symbol"] if info is not None else str(code)
        sector_name = info["sector_name"] if info is not None else ""
        sector_code = int(info["sector_code"]) if info is not None else -1

        m = compute(d["price"], d["best"], d["ct"], d["hist"], today, config.RSI_PERIOD)
        pos, neg = sector_stats(data["prices"], dim.reset_index(drop=True), sector_code)
        msg = build_message(state, code, symbol, sector_name, m, pos, neg, now)
        log.info("اعلان %s: %s (قبلی: %s)", STATE_NAMES[state], symbol, STATE_NAMES.get(prior))

        if dry_run:
            print(msg, "\n" + "-" * 40)
            continue
        ok = bale.send_message(msg)
        db.insert(client, "alerts",
                  [[now, today, code, symbol, state, prior, m["score"], ok, msg]],
                  ["ts", "trade_date", "ins_code", "symbol", "signal", "prior_state",
                   "score", "sent", "message"])


def run(dry_run: bool = False, once: bool = False, force: bool = False) -> None:
    client = db.connect()
    db.init_schema(client)
    log.info("ربات شروع شد؛ ساعات کار: %s تا %s، شنبه تا چهارشنبه",
             config.MARKET_START, config.MARKET_END)
    waiting = False
    while True:
        now = datetime.now(config.TZ)
        if force or in_hours(now, config.MARKET_START, config.MARKET_END, config.TRADING_DAYS):
            waiting = False
            try:
                check_once(client, dry_run)
            except Exception as e:
                log.exception("خطا در بررسی: %s", e)
        else:
            if once:
                log.info("بازار بسته است (برای آزمایش --force بزنید)")
                return
            if not waiting:
                log.info("بازار بسته است؛ ربات تا ساعت %s روز کاری بعد منتظر می‌ماند",
                         config.MARKET_START)
                waiting = True
        if once:
            return
        time.sleep(config.BOT_POLL_SECONDS)
