"""
جمع‌آورنده: در ساعات بازار هر POLL_SECONDS ثانیه دیده‌بان کل بازار را می‌گیرد و
در ClickHouse ذخیره می‌کند (فقط ردیف‌هایی که تغییر کرده‌اند).

در یک thread جدا، برای «نمادهای مهم» (لیست نظارت + هر نمادی که صف یا در آستانه صف است):
  • حقیقی/حقوقی هر CLIENT_TYPE_SECONDS ثانیه
  • سابقه روزانه قیمت روزی یک بار (بار اول کل سابقه)
  • نام صنعت سهامی که هنوز ندارند
"""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import pandas as pd

from . import config, db, tsetmc
from .metrics import RIAL_TO_BN_TOMAN, detect_state, in_hours

log = logging.getLogger("collector")

PRICE_COLS = ["last_trade_time", "open", "high", "low", "close", "last", "yesterday",
              "upper_limit", "lower_limit", "trade_count", "volume", "value"]
BOOK_COLS = ["buy_count", "buy_volume", "buy_price", "sell_price", "sell_volume", "sell_count"]
CT_COLS = ["buy_I_Volume", "buy_N_Volume", "buy_CountI", "buy_CountN",
           "sell_I_Volume", "sell_N_Volume", "sell_CountI", "sell_CountN"]
SIDE_BATCH = 40     # حداکثر درخواست سابقه/صنعت در هر دور thread جانبی


def _int(v) -> int:
    try:
        return max(0, int(round(float(v))))
    except (TypeError, ValueError):
        return 0


class Collector:
    def __init__(self):
        self.client = db.connect()
        db.init_schema(self.client)
        dim = db.instruments(self.client)
        self.sectors = {int(r.ins_code): (int(r.sector_code), r.sector_name)
                        for r in dim.itertuples() if r.sector_name}
        self.lock = threading.Lock()
        self.day: date | None = None
        self.watch: set[int] = set()
        self.interesting: set[int] = set()
        self.mw_rows: dict[int, dict] = {}
        self.pending_sector: set[int] = set()
        self.history_done: set[int] = set()
        self._reset_day_caches()

    def _reset_day_caches(self):
        self.last_price: dict[int, tuple] = {}
        self.last_book: dict[int, tuple] = {}
        self.last_state: dict[int, int] = {}

    # ------------------------------------------------------------ روز جدید
    def _new_day(self, mw: pd.DataFrame, today: date, now: datetime) -> None:
        log.info("روز جدید: %s", today)
        self.day = today
        self._reset_day_caches()
        # اگر وسط روز دوباره راه‌اندازی شده، آخرین وضعیت‌های امروز را از پایگاه داده بخوان
        self.last_state = db.current_states(self.client, today)
        with self.lock:
            self.history_done = set()

        # ۱. نمادها
        rows = []
        for r in mw.itertuples(index=False):
            code = int(r.ins_code)
            sec_code, sec_name = self.sectors.get(code, (_int(r.sector_code), ""))
            rows.append([code, r.isin or "", r.symbol, r.name, _int(r.flow),
                         tsetmc.FLOW_TITLES.get(_int(r.flow), ""), _int(r.instrument_type),
                         sec_code, sec_name, _int(r.shares), _int(r.base_volume),
                         float(r.eps or 0), now.replace(microsecond=0)])
        db.insert(self.client, "instruments", rows,
                  ["ins_code", "isin", "symbol", "name", "flow", "flow_title",
                   "instrument_type", "sector_code", "sector_name", "shares",
                   "base_volume", "eps", "updated_at"])

        # ۲. لیست نظارت: TOP_N سهم بزرگ بورس و فرابورس بر اساس ارزش بازار
        s = mw[mw["flow"].isin(config.WATCH_FLOWS)
               & mw["instrument_type"].isin(config.WATCH_TYPES)
               & ~mw["symbol"].str.contains(r"\d$", na=False)].copy()
        s["price"] = s["close"].where(s["close"] > 0, s["yesterday"])
        s["mcap_bn"] = s["shares"] * s["price"] / RIAL_TO_BN_TOMAN
        top = s.sort_values("mcap_bn", ascending=False).head(config.TOP_N)
        db.insert(self.client, "watchlist",
                  [[today, int(r.ins_code), i + 1, float(r.mcap_bn), _int(r.price),
                    now.replace(microsecond=0)]
                   for i, r in enumerate(top.itertuples(index=False))],
                  ["trade_date", "ins_code", "rank", "market_cap_bn", "price", "created_at"])
        self.watch = set(top["ins_code"].astype("int64"))
        log.info("لیست نظارت: %d شرکت", len(self.watch))

        # ۳. سهامی که نام صنعت ندارند
        stocks = mw[mw["instrument_type"].isin(config.STOCK_TYPES)]["ins_code"].astype("int64")
        with self.lock:
            self.pending_sector = {int(c) for c in stocks if int(c) not in self.sectors}
        if self.pending_sector:
            log.info("%d سهم نام صنعت ندارند؛ در پس‌زمینه گرفته می‌شود", len(self.pending_sector))

    # ------------------------------------------------------------ هر نوبت
    def poll(self) -> None:
        started = time.time()
        now = datetime.now(config.TZ)
        today = now.date()
        mw, ob = tsetmc.fetch_market_watch()
        if self.day != today:
            self._new_day(mw, today, now)

        price_rows, book_rows, state_rows = [], [], []

        for r in mw.itertuples(index=False):
            code = int(r.ins_code)
            self.mw_rows[code] = r._asdict()
            vals = tuple(_int(getattr(r, c)) for c in PRICE_COLS)
            if self.last_price.get(code) != vals:
                self.last_price[code] = vals
                price_rows.append([now, today, code, *vals])

        books = {code: g.sort_values("row") for code, g in ob.groupby("ins_code")}
        for code, g in books.items():
            code = int(code)
            vals = tuple(tuple(_int(v) for v in row) for row in g[["row"] + BOOK_COLS].values)
            if self.last_book.get(code) != vals:
                self.last_book[code] = vals
                for row in vals:
                    book_rows.append([now, today, code, *row])

        interesting = set(self.watch)
        for code, g in books.items():
            code = int(code)
            p = self.mw_rows.get(code)
            if p is None:
                continue
            b = g.iloc[0]
            state = detect_state(p["upper_limit"], p["lower_limit"], b["buy_price"],
                                 b["buy_volume"], b["sell_price"], b["sell_volume"])
            if state != 0:
                interesting.add(code)
            prev = self.last_state.get(code)
            if prev != state:              # اولین وضعیت روز هم ثبت می‌شود
                self.last_state[code] = state
                buy_q = _int(b["buy_volume"]) if state == 2 else 0
                state_rows.append([now, today, code, state, prev if prev is not None else 0,
                                   buy_q, buy_q * float(b["buy_price"]) / RIAL_TO_BN_TOMAN,
                                   _int(b["sell_volume"]) if state == -1 else 0])

        db.insert(self.client, "price_ticks", price_rows,
                  ["ts", "trade_date", "ins_code", *PRICE_COLS])
        db.insert(self.client, "orderbook", book_rows,
                  ["ts", "trade_date", "ins_code", "row", *BOOK_COLS])
        db.insert(self.client, "queue_states", state_rows,
                  ["ts", "trade_date", "ins_code", "state", "prev_state",
                   "buy_queue_volume", "buy_queue_value_bn", "sell_queue_volume"])
        db.insert(self.client, "collector_polls",
                  [[now, today, len(mw), len(price_rows), len(book_rows), len(state_rows),
                    int((time.time() - started) * 1000)]],
                  ["ts", "trade_date", "instruments", "price_rows", "book_rows",
                   "state_rows", "duration_ms"])
        with self.lock:
            self.interesting = interesting

        counts = pd.Series(list(self.last_state.values())).value_counts()
        log.info("نوبت %s: %d قیمت، %d دفتر سفارش، %d تغییر وضعیت | صف خرید %d، در آستانه %d، صف فروش %d",
                 now.strftime("%H:%M:%S"), len(price_rows), len(book_rows) // 5 if book_rows else 0,
                 len(state_rows), counts.get(2, 0), counts.get(1, 0), counts.get(-1, 0))

    # ------------------------------------------------------------ thread جانبی
    def _side_loop(self) -> None:
        client = db.connect()
        stored_history = db.history_codes(client)
        while True:
            started = time.time()
            try:
                if self.day and in_hours(datetime.now(config.TZ), config.COLLECT_START,
                                         config.COLLECT_END, config.TRADING_DAYS):
                    with self.lock:
                        codes = sorted(self.interesting)
                    self._collect_client_types(client, codes)
                    self._collect_history(client, codes, stored_history)
                    self._collect_sectors(client)
            except Exception as e:
                log.exception("خطا در thread جانبی: %s", e)
            time.sleep(max(5, config.CLIENT_TYPE_SECONDS - (time.time() - started)))

    def _fetch_many(self, fn, codes):
        def one(code):
            try:
                result = fn(code)
                time.sleep(config.REQUEST_DELAY)
                return code, result
            except Exception as e:
                log.warning("%s برای %s: %s", fn.__name__, code, e)
                return code, None
        with ThreadPoolExecutor(max_workers=config.WORKERS) as pool:
            return [(c, r) for c, r in pool.map(one, codes) if r is not None]

    def _collect_client_types(self, client, codes: list[int]) -> None:
        now = datetime.now(config.TZ)
        rows = [[now, now.date(), code, *[_int(ct.get(c)) for c in CT_COLS]]
                for code, ct in self._fetch_many(tsetmc.client_type, codes) if ct]
        db.insert(client, "client_type", rows, ["ts", "trade_date", "ins_code", *CT_COLS])
        log.info("حقیقی/حقوقی: %d نماد", len(rows))

    def _collect_history(self, client, codes: list[int], stored: set[int]) -> None:
        with self.lock:
            todo = [c for c in codes if c not in self.history_done][:SIDE_BATCH]
        if not todo:
            return

        def fetch(code):
            days = config.HISTORY_DAYS_DAILY if code in stored else config.HISTORY_DAYS_FIRST
            return tsetmc.daily_history(code, days)

        now = datetime.now(config.TZ).replace(microsecond=0)
        rows = []
        for code, h in self._fetch_many(fetch, todo):
            for r in h.to_dict("records"):
                d = str(int(r["dEven"]))
                rows.append([date(int(d[:4]), int(d[4:6]), int(d[6:])), code,
                             float(r.get("priceFirst") or 0), float(r.get("priceMax") or 0),
                             float(r.get("priceMin") or 0), float(r.get("pClosing") or 0),
                             float(r.get("pDrCotVal") or 0), float(r.get("priceYesterday") or 0),
                             _int(r.get("qTotTran5J")), float(r.get("qTotCap") or 0),
                             _int(r.get("zTotTran")), now])
            stored.add(code)
        db.insert(client, "daily_prices", rows,
                  ["trade_date", "ins_code", "open", "high", "low", "close", "last",
                   "yesterday", "volume", "value", "trade_count", "ingested_at"])
        with self.lock:
            self.history_done.update(todo)
        log.info("سابقه روزانه: %d نماد، %d روز", len(todo), len(rows))

    def _collect_sectors(self, client) -> None:
        with self.lock:
            todo = list(self.pending_sector)[:SIDE_BATCH]
        if not todo:
            return
        now = datetime.now(config.TZ).replace(microsecond=0)
        rows = []
        for code, info in self._fetch_many(tsetmc.instrument_info, todo):
            sector = info.get("sector") or {}
            name = tsetmc.normalize(sector.get("lSecVal"))
            sec_code = _int(str(sector.get("cSecVal", "0")).strip() or 0)
            r = self.mw_rows.get(code)
            if not name or r is None:
                continue
            self.sectors[code] = (sec_code, name)
            rows.append([code, r["isin"] or "", r["symbol"], r["name"], _int(r["flow"]),
                         tsetmc.FLOW_TITLES.get(_int(r["flow"]), ""), _int(r["instrument_type"]),
                         sec_code, name, _int(r["shares"]), _int(r["base_volume"]),
                         float(r["eps"] or 0), now])
        db.insert(client, "instruments", rows,
                  ["ins_code", "isin", "symbol", "name", "flow", "flow_title",
                   "instrument_type", "sector_code", "sector_name", "shares",
                   "base_volume", "eps", "updated_at"])
        with self.lock:
            self.pending_sector.difference_update(todo)
        log.info("نام صنعت: %d سهم (%d مانده)", len(rows), len(self.pending_sector))

    # ------------------------------------------------------------ اجرا
    def run(self, force: bool = False) -> None:
        threading.Thread(target=self._side_loop, daemon=True).start()
        waiting = False
        while True:
            started = time.time()
            if force or in_hours(datetime.now(config.TZ), config.COLLECT_START,
                                 config.COLLECT_END, config.TRADING_DAYS):
                waiting = False
                try:
                    self.poll()
                except Exception as e:
                    log.exception("خطا در جمع‌آوری: %s", e)
            elif not waiting:
                log.info("بازار بسته است؛ جمع‌آوری از %s روز کاری بعد", config.COLLECT_START)
                waiting = True
            time.sleep(max(1, config.POLL_SECONDS - (time.time() - started)))
