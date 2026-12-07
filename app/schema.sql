-- ============================================================================
-- طرح پایگاه داده ClickHouse برای داده‌های TSETMC
--
-- قیمت‌ها به ریال، حجم به تعداد سهم، زمان‌ها به وقت تهران.
-- جدول‌های لحظه‌ای (price_ticks, orderbook, queue_states) فقط وقتی ردیف جدید
-- می‌گیرند که چیزی عوض شده باشد؛ نبودن ردیف یعنی «بدون تغییر از ردیف قبلی».
-- ============================================================================


-- ---------------------------------------------------------------------------
-- ۱. نمادها (dimension) — یک ردیف برای هر نماد، آخرین نسخه می‌ماند
--    برای خواندن: SELECT ... FROM instruments FINAL
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS instruments
(
    ins_code        UInt64,                    -- کد نماد
    isin            String,                    -- ISIN
    symbol          String,                    -- نماد
    name            String,                    -- نام شرکت
    flow            UInt8,                     -- کد بازار
    flow_title      LowCardinality(String),    -- نام بازار
    instrument_type UInt16,                    -- نوع نماد (yVal)
    sector_code     UInt16,                    -- کد صنعت
    sector_name     LowCardinality(String),    -- نام صنعت
    shares          UInt64,                    -- تعداد سهام (zTitad)
    base_volume     UInt64,                    -- حجم مبنا
    eps             Float64,                   -- سود هر سهم
    updated_at      DateTime('Asia/Tehran')
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY ins_code;


-- ---------------------------------------------------------------------------
-- ۲. لیست نظارت روزانه — TOP_N شرکت بزرگ هر روز
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS watchlist
(
    trade_date      Date,
    ins_code        UInt64,
    rank            UInt16,                    -- رتبه ارزش بازار
    market_cap_bn   Float64,                   -- ارزش بازار (میلیارد تومان)
    price           UInt32,                    -- قیمت مبنای محاسبه
    created_at      DateTime('Asia/Tehran')
)
ENGINE = ReplacingMergeTree(created_at)
ORDER BY (trade_date, ins_code);


-- ---------------------------------------------------------------------------
-- ۳. قیمت و معاملات لحظه‌ای (از دیده‌بان) — فقط هنگام تغییر
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS price_ticks
(
    ts              DateTime64(3, 'Asia/Tehran'),
    trade_date      Date,
    ins_code        UInt64,
    last_trade_time UInt32,                    -- ساعت آخرین معامله HHMMSS
    open            UInt32,                    -- اولین قیمت
    high            UInt32,                    -- بیشترین قیمت
    low             UInt32,                    -- کمترین قیمت
    close           UInt32,                    -- قیمت پایانی
    last            UInt32,                    -- آخرین قیمت
    yesterday       UInt32,                    -- قیمت دیروز
    upper_limit     UInt32,                    -- سقف مجاز
    lower_limit     UInt32,                    -- کف مجاز
    trade_count     UInt32,                    -- تعداد معاملات
    volume          UInt64,                    -- حجم معاملات
    value           UInt64                     -- ارزش معاملات (ریال)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(trade_date)
ORDER BY (ins_code, ts);


-- ---------------------------------------------------------------------------
-- ۴. پنج سطر عرضه/تقاضا — هر بار که یکی از سطرهای یک نماد عوض شود،
--    هر ۵ سطر آن نماد با همان ts ثبت می‌شود
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orderbook
(
    ts              DateTime64(3, 'Asia/Tehran'),
    trade_date      Date,
    ins_code        UInt64,
    row             UInt8,                     -- ۱ (بهترین) تا ۵
    buy_count       UInt32,                    -- تعداد سفارش خرید
    buy_volume      UInt64,                    -- حجم سفارش خرید
    buy_price       UInt32,                    -- قیمت سفارش خرید
    sell_price      UInt32,                    -- قیمت سفارش فروش
    sell_volume     UInt64,                    -- حجم سفارش فروش
    sell_count      UInt32                     -- تعداد سفارش فروش
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(trade_date)
ORDER BY (ins_code, ts, row);


-- ---------------------------------------------------------------------------
-- ۵. حقیقی/حقوقی — نمونه هر CLIENT_TYPE_SECONDS برای نمادهای مهم
--    (لیست نظارت + هر نمادی که در صف خرید/فروش یا در آستانه صف است)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS client_type
(
    ts              DateTime64(3, 'Asia/Tehran'),
    trade_date      Date,
    ins_code        UInt64,
    buy_I_Volume    UInt64,                    -- حجم خرید حقیقی
    buy_N_Volume    UInt64,                    -- حجم خرید حقوقی
    buy_CountI      UInt32,                    -- تعداد خریدار حقیقی
    buy_CountN      UInt32,                    -- تعداد خریدار حقوقی
    sell_I_Volume   UInt64,                    -- حجم فروش حقیقی
    sell_N_Volume   UInt64,                    -- حجم فروش حقوقی
    sell_CountI     UInt32,                    -- تعداد فروشنده حقیقی
    sell_CountN     UInt32                     -- تعداد فروشنده حقوقی
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(trade_date)
ORDER BY (ins_code, ts);


-- ---------------------------------------------------------------------------
-- ۶. وضعیت صف — فقط تغییر وضعیت‌ها (و اولین وضعیت هر روز)
--    sell_queue = صف فروش ، none = عادی ، forming = در آستانه صف خرید ، queue = صف خرید
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS queue_states
(
    ts              DateTime64(3, 'Asia/Tehran'),
    trade_date      Date,
    ins_code        UInt64,
    state           Enum8('sell_queue' = -1, 'none' = 0, 'forming' = 1, 'queue' = 2),
    prev_state      Enum8('sell_queue' = -1, 'none' = 0, 'forming' = 1, 'queue' = 2),
    buy_queue_volume  UInt64,                  -- حجم صف خرید (سطر اول تقاضا در سقف)
    buy_queue_value_bn Float64,                -- ارزش صف خرید (میلیارد تومان)
    sell_queue_volume UInt64                   -- حجم صف فروش (سطر اول عرضه در کف)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(trade_date)
ORDER BY (trade_date, ins_code, ts);


-- ---------------------------------------------------------------------------
-- ۷. سابقه روزانه قیمت — برای RSI، نسبت حجمی، بازدهی و الگوریتم‌ها
--    برای خواندن: SELECT ... FROM daily_prices FINAL
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS daily_prices
(
    trade_date      Date,
    ins_code        UInt64,
    open            Float64,                   -- priceFirst
    high            Float64,                   -- priceMax
    low             Float64,                   -- priceMin
    close           Float64,                   -- pClosing  قیمت پایانی
    last            Float64,                   -- pDrCotVal آخرین قیمت
    yesterday       Float64,                   -- priceYesterday
    volume          UInt64,                    -- qTotTran5J
    value           Float64,                   -- qTotCap (ریال)
    trade_count     UInt32,                    -- zTotTran
    ingested_at     DateTime('Asia/Tehran')
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYear(trade_date)
ORDER BY (ins_code, trade_date);


-- ---------------------------------------------------------------------------
-- ۸. اعلان‌ها — هر اعلانی که ربات تصمیم به ارسالش گرفت
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS alerts
(
    ts              DateTime64(3, 'Asia/Tehran'),
    trade_date      Date,
    ins_code        UInt64,
    symbol          String,
    signal          Enum8('sell_queue' = -1, 'none' = 0, 'forming' = 1, 'queue' = 2, 'momentum' = 3),
    prior_state     Enum8('sell_queue' = -1, 'none' = 0, 'forming' = 1, 'queue' = 2),
    score           UInt8,
    sent            Bool,                      -- آیا بله پیام را پذیرفت
    message         String
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(trade_date)
ORDER BY (trade_date, ins_code, ts);


-- برای پایگاه داده‌هایی که قبل از اضافه شدن «تکانه خرید» ساخته شده‌اند
ALTER TABLE alerts MODIFY COLUMN
    signal Enum8('sell_queue' = -1, 'none' = 0, 'forming' = 1, 'queue' = 2, 'momentum' = 3);


-- ---------------------------------------------------------------------------
-- ۱۰. نوبت‌های جمع‌آوری — یک ردیف برای هر نوبت (برای اینکه ربات و گزارش بدانند
--     جمع‌آورنده زنده است، حتی وقتی قیمتی عوض نمی‌شود، مثل پیش‌گشایش و بعد از بسته شدن بازار)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS collector_polls
(
    ts              DateTime64(3, 'Asia/Tehran'),
    trade_date      Date,
    instruments     UInt32,                    -- تعداد نمادهای دیده‌بان
    price_rows      UInt32,                    -- ردیف‌های قیمت ثبت‌شده (تغییرها)
    book_rows       UInt32,                    -- ردیف‌های دفتر سفارش ثبت‌شده
    state_rows      UInt32,                    -- تغییر وضعیت‌های ثبت‌شده
    duration_ms     UInt32                     -- زمان این نوبت
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(trade_date)
ORDER BY ts;


-- ---------------------------------------------------------------------------
-- ۹. گزارش‌های صف — هر بار که گزارش ساخته می‌شود، لیست آن ذخیره می‌شود
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS queue_reports
(
    ts              DateTime64(3, 'Asia/Tehran'),
    trade_date      Date,
    rank            UInt16,
    ins_code        UInt64,
    symbol          String,
    queue_value_bn  Float64,
    buyer_power     Float64,
    rsi             Nullable(Float64),
    inflow_bn       Float64,
    score           UInt8
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(trade_date)
ORDER BY (trade_date, ts, rank);
