# 漲停候選當沖可行性 R1 — 資料契約（DATA_CONTRACT）

版本：R1（2026-12-19）。探針：`limitup_intraday_probe.py`。離線研究，不連網、不連正式 Supabase／Storage。

## 1. 必要資料（缺任何一項 → 真實執行 verdict 一律 BLOCKED、exit code 2）

| 檔名 | 欄位 |
|---|---|
| daily.csv | symbol,date,open,high,low,close,volume,turnover_value,upper_limit_price |
| universe.csv | symbol,list_date,delist_date,industry,disposition_flag,altered_trading_flag（建議另附 flag_date；沒有 → 旗標非 point-in-time，不得 PASS） |
| auction_snapshots.csv | symbol,timestamp,indicative_price,indicative_volume,bid_price_1..5,bid_qty_1..5,ask_price_1..5,ask_qty_1..5（涵蓋 8:30–9:00，約每 5 秒） |
| trades.csv | symbol,timestamp,price,quantity,trade_id（逐筆成交） |
| quotes.csv | symbol,timestamp,bid_price_1..5,bid_qty_1..5,ask_price_1..5,ask_qty_1..5（逐筆五檔報價） |
| opening_status.csv | symbol,date,actual_open_time,delayed_open_flag,delay_reason,opening_price,opening_volume |

選用：`order_events.csv`（order-level 新增／刪單／改單；有才算 cancellation_ratio、spoofing_warning，沒有就是 None，不推測）。
資料來源標記：資料夾內 `DATA_SOURCE.txt` 首字須為 `REAL` 才可能 PASS；`SYNTHETIC` 或未標示一律不得 PASS。

## 2. 禁止的替代
- 不得用日 K 取代逐筆／五檔；不得用收盤後資料回推 8:55 或 9:04 的狀態；
- 不得用 9:04 以前任一筆資料回填 9:00 的開盤成交；延後開盤股票不得給 9:00 假價；
- 5 分 K（如現有 `intraday_hist`）不是逐筆／集合競價／五檔資料，不得替代。

## 3. 時間語意（台北時間，naive）
T-1 收盤建候選池 → T 8:55:00 讀 ≤8:55:00 最新未過期的試算快照（只縮小名單，不是成交）→ T 9:00 用實際開盤成交價（`opening_status`）→ 9:00:00–9:04:59 計算實際成交／主動方向／五檔不平衡／撤單特徵 → 9:05:00 起才可產生研究進場訊號。
進場：M1＝9:05:00 後第一筆可成交；M2＝9:05:00–9:05:59 VWAP（進場時點 9:06:00）。兩種分開報告，不挑較好者。
tz-aware 時間戳轉台北；naive 時間戳若 >50% 落在 08:00–14:00 之外 → 判定時區錯誤、整批拒收（DataInvalid）。

## 4. 清理與隔離（fail-closed）
NaN／±Inf／負值、價格 ≤0、OHLC 不一致、成交量或成交值缺漏／負 → 該列隔離並計數（`quarantine`），不默默吃進；
重複鍵：完全相同者去重，內容衝突者整鍵隔離；輸入資料表不被修改；
成交量為 0／NaN／±Inf 的視窗 → 該日特徵 fail-closed（feat_ok=False）；日線需連續交易日；
開盤價缺失／非有限／晚於 9:00:59 但未標記延後 → 視為延後開盤。

## 5. 成本（須標註資料期間，不寫死）
`COST_SCHEDULE`：證券商手續費法定 0.1425%／邊（折扣未知，不折，保守）；當沖證交稅 2014-01-06～2017-04-27 為 0.3%，2017-04-28～2027-12-31 為 0.15%（2024-12-31 立法院延長至 2027-12-31；2014-01-06 起點待官方核對）。日期落在表外 → `COST_UNDEFINED`、UNFILLED，不套用外推稅率。固定滑價 0.2%、單筆名目 20 萬、容量上限＝進場後 60 秒（M2 為 9:05 分鐘）成交量的 5%。
