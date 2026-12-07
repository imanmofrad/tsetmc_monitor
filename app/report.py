"""
گزارش صف‌های خرید — شنبه تا چهارشنبه در ساعت‌های REPORT_TIMES (پیش‌فرض ۸:۵۰ و ۱۲:۴۵):
از ClickHouse همه سهام بورس و فرابورس را که الان صف خرید هستند می‌خواند،
REPORT_TOP صف بزرگ‌تر را بر اساس ارزش صف خرید مرتب می‌کند (0 = همه)،
تصویر جدول را در OUTPUT_DIR ذخیره و لیست را به صورت پیام متنی در بله می‌فرستد.
"""

import html
import logging
import time
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
import requests
from matplotlib import font_manager
from matplotlib.transforms import Bbox

from . import bale, config, db
from .bot import gather
from .metrics import compute, hashtag, to_jalali

log = logging.getLogger("report")

FONT_URL = ("https://raw.githubusercontent.com/rastikerdar/vazirmatn/v33.003/"
            "fonts/ttf/Vazirmatn-Regular.ttf")
MAX_MESSAGE_CHARS = 3500

import pandas as pd

def query_df_safe(client, sql: str, columns: list[str], parameters=None) -> pd.DataFrame:
    df = client.query_df(sql, parameters=parameters)
    if df.empty:
        return pd.DataFrame(columns=columns)
    return df
# ---------------------------------------------------------------- فونت فارسی
def setup_font() -> str:
    path = Path(config.FONT_PATH)
    if not path.exists():
        path = Path(config.OUTPUT_DIR) / "Vazirmatn-Regular.ttf"
        if not path.exists():
            try:
                r = requests.get(FONT_URL, timeout=30)
                r.raise_for_status()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(r.content)
            except Exception as e:
                log.warning("فونت وزیرمتن پیدا نشد (%s)؛ از DejaVu Sans استفاده می‌شود", e)
                return "DejaVu Sans"
    font_manager.fontManager.addfont(str(path))
    return font_manager.FontProperties(fname=str(path)).get_name()


def _fa():
    """matplotlib 3.11+ فارسی را خودش می‌چیند؛ نسخه‌های قدیمی‌تر arabic-reshaper لازم دارند."""
    major, minor = (int(x) for x in matplotlib.__version__.split(".")[:2])
    if (major, minor) >= (3, 11):
        return str
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return lambda t: get_display(arabic_reshaper.reshape(str(t)))
    except ImportError:
        log.warning("matplotlib قدیمی است و arabic-reshaper نصب نیست؛ فارسی ممکن است برعکس دیده شود")
        return str


fa = _fa()


# ---------------------------------------------------------------- داده
def current_queues(client, today) -> pd.DataFrame:
    """سهام بورس و فرابورس که آخرین وضعیتشان امروز صف خرید است، با ارزش صف."""
    states = db.states_today(client, today)
    if states.empty:
        return pd.DataFrame()
    cur = states.groupby("ins_code").last().reset_index()
    cur = cur[cur["state"] == 2]
    dim = db.instruments(client)
    dim = dim[dim["flow"].isin(config.WATCH_FLOWS) & dim["instrument_type"].isin(config.WATCH_TYPES)
              & ~dim["symbol"].str.contains(r"\d$", na=False)]
    cur = cur.merge(dim[["ins_code", "symbol"]], on="ins_code")
    best = db.best_rows(client, today)
    cur = cur.merge(best, on="ins_code", how="left")
    cur["queue_value_bn"] = cur["buy_volume"].fillna(0) * cur["buy_price"].fillna(0) / 1e10
    return cur.sort_values("queue_value_bn", ascending=False).reset_index(drop=True)


# ---------------------------------------------------------------- تصویر
COLUMNS = [  # (کلید، عنوان، قالب) — از راست به چپ
    ("rank", "ردیف", "{:.0f}"),
    ("symbol", "نماد", "{}"),
    ("queue_value_bn", "ارزش صف\n(میلیارد تومان)", "{:,.1f}"),
    ("change_pct", "درصد\nتغییر", "{:.2f}%"),
    ("buyer_power", "قدرت\nخریدار", "{:.2f}"),
    ("rsi", "RSI", "{:.0f}"),
    ("inflow_bn", "ورود پول\n(میلیارد تومان)", "{:,.2f}"),
    ("score", "ضریب\nالگوریتم", "{:.0f}"),
]


def render(df: pd.DataFrame, title: str, path: Path, font: str) -> None:
    cols = list(reversed(COLUMNS))
    cells = []
    for _, r in df.iterrows():
        line = []
        for key, _, f in cols:
            v = r[key]
            if v is None or (isinstance(v, float) and pd.isna(v)):
                line.append("-")
            else:
                line.append(fa(f.format(v)) if key == "symbol" else f.format(v))
        cells.append(line)
    headers = ["\n".join(fa(p) for p in h.split("\n")) for _, h, _ in cols]

    plt.rcParams["font.family"] = font
    fig, ax = plt.subplots(figsize=(11, 1.0 + 0.42 * (len(df) + 1)), dpi=150)
    ax.axis("off")
    table = ax.table(cellText=cells, colLabels=headers, loc="upper center", cellLoc="center")
    table.auto_set_font_size(False)
    table.set_fontsize(11)
    table.scale(1, 1.6)
    for (r, c), cell in table.get_celld().items():
        cell.set_edgecolor("#c9d6cc")
        if r == 0:
            cell.set_facecolor("#1b7f3b")
            cell.set_text_props(color="white")
            cell.set_height(cell.get_height() * 1.5)
        else:
            cell.set_facecolor("#eef7f0" if r % 2 else "#ffffff")
            key, text = cols[c][0], cell.get_text().get_text()
            if key in ("inflow_bn", "change_pct") and text.startswith("-"):
                cell.get_text().set_color("#c62828")
            elif key == "inflow_bn" and text not in ("-", "0.00"):
                cell.get_text().set_color("#1b7f3b")

    ax.set_title(fa(title), fontsize=15, pad=14)
    fig.tight_layout()
    fig.canvas.draw()
    box = table.get_window_extent().transformed(fig.transFigure.inverted())
    sig = fig.text(0.5, box.y0 - 0.01, config.SIGNATURE, ha="center", va="top",
                   fontsize=10, color="#555555")
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    crop = Bbox.union([a.get_window_extent(rend) for a in (ax.title, table, sig)])
    fig.savefig(path, bbox_inches=crop.transformed(fig.dpi_scale_trans.inverted()).padded(0.2),
                facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- پیام
def session_label(now: datetime) -> str:
    t = now.strftime("%H:%M")
    if t < config.MARKET_START:
        return "پیش‌گشایش"
    if t > config.MARKET_END:
        return "پایان بازار"
    return ""


def build_messages(df: pd.DataFrame, total: int, now: datetime) -> list[str]:
    e = html.escape
    fmt = lambda v, f: "-" if v is None or pd.isna(v) else f.format(v)
    label = session_label(now)
    header = (f"🟢🟢 #صف_خرید{('_' + label.replace(' ', '_')) if label else ''} 🟢🟢\n"
              f"{len(df)} صف بزرگ از {total} صف خرید (مرتب بر اساس ارزش صف)\n"
              f"📆 {to_jalali(now.date())}  ⏱ {now:%H:%M:%S}\n"
              f"ارزش صف و ورود پول: میلیارد تومان")
    lines = [
        f"{r['rank']}. {e(hashtag(r['symbol']))}\n"
        f"   صف: {fmt(r['queue_value_bn'], '{:,.1f}')} | "
        f"قدرت: {fmt(r['buyer_power'], '{:.2f}')} | "
        f"RSI: {fmt(r['rsi'], '{:.0f}')} | "
        f"پول: {fmt(r['inflow_bn'], '{:,.2f}')} | "
        f"ضریب: {fmt(r['score'], '{:.0f}')}"
        for _, r in df.iterrows()]
    footer = e(config.SIGNATURE)
    messages, current = [], header
    for line in lines:
        if len(current) + len(line) + len(footer) + 4 > MAX_MESSAGE_CHARS:
            messages.append(current + "\n\n" + footer)
            current = header + " (ادامه)"
        current += "\n\n" + line
    messages.append(current + "\n\n" + footer)
    return messages


# ---------------------------------------------------------------- اجرا
def run_once(client, font: str, dry_run: bool = False) -> None:
    now = datetime.now(config.TZ)
    today = now.date()
    age = db.last_tick_age(client, today)
    if age is None or age > config.STALE_SECONDS:
        log.warning("داده تازه‌ای از جمع‌آورنده نیست؛ گزارشی ساخته نمی‌شود")
        return

    queues = current_queues(client, today)
    total = len(queues)
    log.info("%d نماد در صف خرید", total)
    if queues.empty:
        return
    top = queues.head(config.REPORT_TOP) if config.REPORT_TOP > 0 else queues
    codes = top["ins_code"].astype("int64").tolist()
    data = gather(client, codes, today)

    rows = []
    for i, r in enumerate(top.itertuples(index=False), 1):
        d = data["per_code"].get(int(r.ins_code))
        if d is None:
            continue
        m = compute(d["price"], d["best"], d["ct"], d["hist"], today, config.RSI_PERIOD)
        rows.append({"rank": i, "ins_code": int(r.ins_code), "symbol": r.symbol,
                     "queue_value_bn": r.queue_value_bn, "change_pct": m["change_pct"],
                     "buyer_power": m["buyer_power"], "rsi": m["rsi"],
                     "inflow_bn": m["inflow_bn"], "score": m["score"]})
    df = pd.DataFrame(rows)

    out = Path(config.OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"queues_{now:%Y%m%d_%H%M}.png"
    label = session_label(now)
    title = f"{len(df)} صف خرید{(' — ' + label) if label else ''} — {to_jalali(today)} — ساعت {now:%H:%M}"
    render(df, title, path, font)
    log.info("تصویر ذخیره شد: %s", path.resolve())

    if not dry_run:
        db.insert(client, "queue_reports",
                  [[now, today, r["rank"], r["ins_code"], r["symbol"], r["queue_value_bn"],
                    r["buyer_power"], r["rsi"], r["inflow_bn"], r["score"]]
                   for r in rows],
                  ["ts", "trade_date", "rank", "ins_code", "symbol", "queue_value_bn",
                   "buyer_power", "rsi", "inflow_bn", "score"])

    for msg in build_messages(df, total, now):
        if dry_run:
            print(msg, "\n" + "-" * 40)
        elif not bale.send_message(msg):
            log.error("ارسال متوقف شد؛ برای پیدا کردن علت: python -m app check-bale")
            break


def slot_end(slot: str) -> str:
    h, m = map(int, slot.split(":"))
    end = h * 60 + m + config.REPORT_WINDOW_MINUTES
    return f"{end // 60:02d}:{end % 60:02d}"


def due_report(now: datetime, done: set[str]) -> str | None:
    """ساعت گزارشی که الان باید فرستاده شود (در بازه REPORT_WINDOW_MINUTES بعد از آن)."""
    if now.weekday() not in config.TRADING_DAYS:
        return None
    t = now.strftime("%H:%M")
    for slot in config.REPORT_TIMES:
        if slot <= t < slot_end(slot) and slot not in done:
            return slot
    return None


def run(dry_run: bool = False, once: bool = False, force: bool = False) -> None:
    client = db.connect()
    db.init_schema(client)
    font = setup_font()
    if once:
        if force or due_report(datetime.now(config.TZ), set()):
            run_once(client, font, dry_run)
        else:
            log.info("الان وقت گزارش نیست (ساعت‌ها: %s)؛ برای آزمایش --force بزنید",
                     "، ".join(config.REPORT_TIMES))
        return

    log.info("گزارش صف‌ها شنبه تا چهارشنبه ساعت %s", "، ".join(config.REPORT_TIMES))
    done: set[str] = set()
    day = None
    while True:
        now = datetime.now(config.TZ)
        if now.date() != day:
            day, done = now.date(), set()
        slot = due_report(now, done)
        if slot:
            try:
                if not dry_run and db.report_sent(client, now.date(), slot, slot_end(slot)):
                    log.info("گزارش ساعت %s امروز قبلاً فرستاده شده", slot)
                else:
                    log.info("گزارش ساعت %s", slot)
                    run_once(client, font, dry_run)
                done.add(slot)
            except Exception as e:
                log.exception("خطا در گزارش ساعت %s: %s", slot, e)
                time.sleep(60)          # تا پایان بازه دوباره تلاش می‌شود
        time.sleep(20)
