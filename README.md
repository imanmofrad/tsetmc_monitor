# safkharid — TSETMC data in ClickHouse + Bale buy-queue alerts

Collects the whole Tehran market every 30 seconds into ClickHouse, sends buy-queue alerts to Bale only when a stock's state **improves**, sends a تکانه خرید alert when the last price runs ahead of the closing price, and posts a report of the largest buy queues at 08:50 and 12:45.

---

## 1. Architecture

```
                 TSETMC
                   │  MarketWatchInit (whole market, every 30 s)
                   │  ClientType / daily history / instrument info (per symbol)
                   ▼
            ┌─────────────┐
            │  collector  │  writes only what changed
            └──────┬──────┘
                   ▼
            ┌─────────────┐
            │ ClickHouse  │  instruments, price_ticks, orderbook, client_type,
            │             │  queue_states, daily_prices, watchlist, alerts,
            │             │  queue_reports, collector_polls
            └──┬───────┬──┘
               ▼       ▼
          ┌──────┐ ┌────────┐
          │ bot  │ │ report │ ──► image in ./output
          └──┬───┘ └───┬────┘
             └────┬────┘
                  ▼
             Bale channel
```

| Service | Command | Does |
|---|---|---|
| `clickhouse` | — | Database. Data lives in the `clickhouse_data` Docker volume. |
| `collector` | `python -m app collector` | Polls TSETMC 08:30–12:50, Sat–Wed. Only the collector talks to TSETMC for market data. |
| `bot` | `python -m app bot` | Reads the database every 30 s, 09:00–12:30, and sends queue and تکانه خرید alerts for the top `TOP_N` companies. |
| `report` | `python -m app report` | At 08:50 (pre-opening) and 12:45 (after the close), Sat–Wed: buy queues sorted by queue value → image in `./output` + text message in Bale. |

---

## 2. Alert rule (no alert when the previous state was better)

Each stock has a state, recorded every time it changes:

| state | Meaning | Condition (row 1 of the order book) |
|---|---|---|
| `sell_queue` (−1) | صف فروش | best sell price = lower limit |
| `none` (0) | عادی | — |
| `forming` (1) | در آستانه صف خرید | best sell price = upper limit |
| `queue` (2) | صف خرید | best buy price = upper limit |

An alert is sent only when the current state is **higher than every earlier state of the same day**:

| Today's sequence | Alert |
|---|---|
| none → forming | 🟡 در آستانه صف خرید |
| forming → queue | 🟢 صف خرید |
| queue → forming | none (it was better before) |
| queue → none → queue | none (it was already a queue today) |

- With `COMPARE_WITH_YESTERDAY=true`, yesterday's final state also counts as "earlier". A stock that closed yesterday in a buy queue gets no alert today unless it does better.
- Each alert is sent at most once per day. Sent alerts are stored in the `alerts` table. If Bale rejects a message, it is retried on the next check.
- If the collector's last poll is older than `STALE_SECONDS` (180 s), the bot and report send nothing, so they never act on stale data. Each poll is logged in `collector_polls`, so quiet periods (pre-opening, after the close) still count as fresh.

### تکانه خرید (buy momentum)

A separate alert, independent of the queue state:

```
(last − close) ÷ close × 100 > MOMENTUM_PCT     (default 3%)
```

- `last` is the last traded price (pDrCotVal) and `close` is the closing price (pClosing), both from the market watch.
- It's sent at most once per symbol per day, for the `TOP_N` companies.
- A stock in a buy queue is usually trading at the upper limit, so it can get both a صف خرید alert and a تکانه خرید alert.

Alert messages don't include a link to the symbol page.

### Queue report schedule

- Sent at each time in `REPORT_TIMES` (default `08:50,12:45`), Saturday to Wednesday. If it can't run exactly on time, it still runs within the next 10 minutes.
- The 08:50 report is labelled پیش‌گشایش and the 12:45 report پایان بازار.
- It lists the `REPORT_TOP` largest buy queues (default 50; `0` = all queues). Long lists are split into several messages because of Bale's message length limit.
- Each report is stored in `queue_reports`, so restarting the report service doesn't send the same report twice.

---

## 3. Database design

All prices are in rial, volumes in shares, times in Tehran time. Billion toman = rial ÷ 10¹⁰.

**The intraday tables store only changes.** A missing row means "same as the previous row". This keeps the data small: one row per change instead of one per poll.

| Table | Type | Grain | Content |
|---|---|---|---|
| `instruments` | dimension, ReplacingMergeTree | 1 row per symbol | Code, ISIN, symbol, name, market (`flow`, `flow_title`), type, sector code and name, shares, base volume, EPS |
| `watchlist` | ReplacingMergeTree | 1 row per symbol per day | The day's `TOP_N` companies by market cap, with rank |
| `price_ticks` | fact, MergeTree | 1 row per symbol per change | Open, high, low, close, last, yesterday, upper/lower limit, trade count, volume, value |
| `orderbook` | fact, MergeTree | 5 rows per symbol per change | The five buy/sell rows: count, volume, price |
| `client_type` | fact, MergeTree | 1 row per symbol per sample | حقیقی/حقوقی buy/sell volumes and counts, every 60 s for important symbols |
| `queue_states` | fact, MergeTree | 1 row per state change | State, previous state, buy-queue volume and value, sell-queue volume |
| `daily_prices` | ReplacingMergeTree | 1 row per symbol per day | Daily OHLC, close, volume, value, trade count (full history the first time) |
| `alerts` | log, MergeTree | 1 row per alert | Signal (`forming`, `queue`, `momentum`), prior state, score, whether Bale accepted it, full message |
| `queue_reports` | log, MergeTree | 1 row per symbol per report | Every report's ranked list |
| `collector_polls` | log, MergeTree | 1 row per poll | Poll time, instruments seen, rows written, duration; used as the collector's heartbeat |

"Important symbols" means the watchlist plus every stock currently in a buy queue, a sell queue, or forming a queue.

Read `instruments`, `watchlist` and `daily_prices` with `FINAL` to get one row per key:

```sql
SELECT * FROM instruments FINAL WHERE symbol = 'فملی';
```

### client_type columns

| Column | Meaning |
|---|---|
| `buy_I_Volume` / `sell_I_Volume` | حجم خرید / فروش حقیقی |
| `buy_CountI` / `sell_CountI` | تعداد خریدار / فروشنده حقیقی |
| `buy_N_Volume` / `sell_N_Volume` | حجم خرید / فروش حقوقی |
| `buy_CountN` / `sell_CountN` | تعداد خریدار / فروشنده حقوقی |

### Formulas

| Metric | Formula |
|---|---|
| قدرت خریدار | `(buy_I_Volume / buy_CountI) / (sell_I_Volume / sell_CountI)` |
| ورود پول | `(buy_I_Volume − sell_I_Volume) × close / 10¹⁰` |
| ارزش صف خرید | `row-1 buy volume × row-1 buy price / 10¹⁰` |
| نسبت حجمی | today's volume ÷ average volume of the previous 20 days |
| بازدهی یک ماهه | last price ÷ close 30 days ago − 1 |
| RSI | Wilder, `RSI_PERIOD` days, on daily closes + today's last price |
| فاصله آخرین از پایانی | `(last − close) / close × 100`; تکانه خرید when above `MOMENTUM_PCT` |
| ضریب الگوریتم | placeholder score in `app/metrics.py → algo_score()` |

---

## 4. Setup

Requirements: Docker with Compose.

Images are pulled through the Docker Hub mirror `docker.mofid.dev` (`REGISTRY` in `.env`). To pull straight from Docker Hub instead, set `REGISTRY=docker.io`.

```bash
cp .env.example .env
nano .env                       # set BALE_TOKEN and CH_PASSWORD
mkdir -p output
docker compose up -d --build
```

Check that Bale works (token, channel, admin rights) before market hours:

```bash
docker compose run --rm bot check-bale
```

The bot (`@...` printed by the check) must be an admin of the channel with permission to post.

### Useful commands

```bash
docker compose logs -f collector                 # what is being collected
docker compose logs -f bot                       # checks and alerts
docker compose run --rm bot stats                # rows and size per table
docker compose run --rm bot bot --once --force --dry-run      # test alerts, print only
docker compose run --rm report report --once --force --dry-run   # build a report now, print only
docker compose restart bot                       # after editing .env
docker compose down                              # stop (data is kept)
```

After changing Python code: `docker compose up -d --build`.

### Connecting to the database

ClickHouse's HTTP port is open only on the server itself, at `127.0.0.1:8123`:

```bash
docker compose exec clickhouse clickhouse-client --user safkharid --password 'your_password' -d tsetmc
```

DBeaver or any ClickHouse client can connect to `localhost:8123` from the same machine, or through an SSH tunnel.

---

## 5. Example analysis queries

Queue volume over time for one stock today (is the queue growing or being eaten?):

```sql
SELECT ts, buy_volume, buy_price
FROM orderbook
WHERE trade_date = today() AND row = 1
  AND ins_code = (SELECT ins_code FROM instruments FINAL WHERE symbol = 'فملی')
ORDER BY ts;
```

State timeline of one stock today:

```sql
SELECT ts, prev_state, state, buy_queue_value_bn
FROM queue_states
WHERE trade_date = today()
  AND ins_code = (SELECT ins_code FROM instruments FINAL WHERE symbol = 'فملی')
ORDER BY ts;
```

Minutes each stock spent in a buy queue today:

```sql
SELECT i.symbol, round(sum(if(s.state = 'queue', s.dur, 0)) / 60, 1) AS queue_minutes
FROM
(
    SELECT ins_code, state,
           dateDiff('second', ts, leadInFrame(ts, 1, now64(3, 'Asia/Tehran'))
               OVER (PARTITION BY ins_code ORDER BY ts
                     ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING)) AS dur
    FROM queue_states WHERE trade_date = today()
) AS s
INNER JOIN (SELECT ins_code, symbol FROM instruments FINAL) AS i USING (ins_code)
GROUP BY i.symbol HAVING queue_minutes > 0
ORDER BY queue_minutes DESC;
```

Buy queues that broke today:

```sql
SELECT i.symbol, s.ts, s.prev_state, s.state
FROM queue_states AS s
INNER JOIN (SELECT ins_code, symbol FROM instruments FINAL) AS i USING (ins_code)
WHERE s.trade_date = today() AND s.prev_state = 'queue' AND s.state != 'queue'
ORDER BY s.ts;
```

Money inflow trend of one stock today:

```sql
SELECT ts, (buy_I_Volume - sell_I_Volume) AS net_individual_volume
FROM client_type
WHERE trade_date = today()
  AND ins_code = (SELECT ins_code FROM instruments FINAL WHERE symbol = 'فملی')
ORDER BY ts;
```

---

## 6. Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `REGISTRY` | `docker.mofid.dev` | Docker registry mirror used for the `python` and `clickhouse` images |
| `BALE_TOKEN` | — | Bale bot token |
| `CHANNEL_ID` | `@safkharid` | Channel username or numeric ID |
| `SIGNATURE` | `@safkharid` | Last line of every message |
| `CH_USER`, `CH_PASSWORD`, `CH_DATABASE` | `safkharid`, —, `tsetmc` | ClickHouse login (also creates the user) |
| `POLL_SECONDS` | 30 | Market watch interval |
| `CLIENT_TYPE_SECONDS` | 60 | حقیقی/حقوقی interval for important symbols |
| `COLLECT_START`, `COLLECT_END` | 08:30, 12:50 | Collection hours (pre-opening through the 12:45 report) |
| `MARKET_START`, `MARKET_END` | 09:00, 12:30 | Alert and report hours |
| `TOP_N` | 100 | Companies the bot watches |
| `ALERT_ON_FORMING` | true | Also alert «در آستانه صف خرید» |
| `COMPARE_WITH_YESTERDAY` | false | Count yesterday's final state as "earlier" |
| `RSI_PERIOD` | 14 | RSI days |
| `MOMENTUM_PCT` | 3 | تکانه خرید threshold, % of last price above closing price |
| `REPORT_TIMES` | 08:50,12:45 | Report times, comma-separated |
| `REPORT_TOP` | 50 | Queues in each report (`0` = all) |
| `STALE_SECONDS` | 180 | Max time since the collector's last poll before the bot and report pause |

Trading days are Saturday to Wednesday (`app/config.py → TRADING_DAYS`).

---

## 7. Notes

- **Storage:** the market watch has about 3,300 instruments. Because only changes are stored, a trading day is roughly a few million small rows, typically tens of MB compressed. `python -m app stats` shows actual sizes.
- **First day:** the collector fetches the full daily history of each important symbol once (about 40 symbols per minute) and the sector name of every stock (about 600 requests in total). RSI and volume ratio fill in as this completes.
- **Restarts:** the collector reloads today's states from the database, so a restart doesn't create false state changes or repeat alerts.
- **`./output` permissions:** the container runs as UID 1000. If the report can't write images, run `sudo chown 1000:1000 output`.
- **Token:** keep it only in `.env`, which is excluded from the Docker image and should never be committed.
- **Testing status:** the database schema, alert logic, metrics, report and example queries were tested with an embedded ClickHouse engine and simulated market data. The live TSETMC endpoints, Bale, and the Docker build were not tested in that environment.
