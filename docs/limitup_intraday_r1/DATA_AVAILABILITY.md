# 漲停候選當沖可行性 R1 — 資料可得性盤點（DATA_AVAILABILITY）

> **R39 更正（2026-12-19）：** 本檔「六項全部不可得」的分類過度，已由 `DATA_AVAILABILITY_R2.md` 取代（A 公開可補／B 僅能部分補／C 需授權付費）。真實研究仍為 BLOCKED。

盤點日：2026-12-19。結論：**六項必要真實資料全部不可得，真實執行 verdict ＝ BLOCKED。**

| # | 必要項目 | 狀態 | 缺口與已查證處 |
|---|---|---|---|
| 1 | daily.csv（含 upper_limit_price，point-in-time 日線） | 缺 | 專案 repo 內無任何價量資料檔；Drive「戰情室」與專案文件搜尋無對應資料集；正式日線在 production Supabase，本輪禁止連線。 |
| 2 | universe.csv（含上市／下市日、處置／變更交易旗標的逐日生效日） | 缺 | 無歷史 point-in-time 旗標與下市標的名單；沒有 flag_date 即不得 PASS，沒有下市標的即無法排除存活者偏差。 |
| 3 | auction_snapshots.csv（8:30–9:00 約 5 秒試算＋五檔） | 缺 | 全專案無此資料；無法由收盤後資料重建 8:55／9:04 狀態（規格禁止）。 |
| 4 | trades.csv（逐筆成交） | 缺 | 無逐筆資料。現有 `intraday_hist`／`intraday_timing_bt.py` 為約 168 檔的 5 分 K 快取，位於正式儲存與 Actions，本輪不可存取，也不是合格替代。 |
| 5 | quotes.csv（逐筆五檔） | 缺 | 無五檔歷史資料。 |
| 6 | opening_status.csv（實際開盤時間／延後開盤／開盤價量） | 缺 | 無逐日開盤狀態資料。 |
| 7 | order_events.csv（選用） | 缺（選用） | cancellation_ratio、spoofing_warning 永遠為 None，不推測。 |

外部取得嘗試：代理對 Yahoo／FinMind／TWSE 回 403（依規則不重試、不繞路）。公開來源亦無可免費、合規、完整涵蓋「集合競價試算＋逐筆＋五檔」的歷史（此類資料通常需交易所或券商付費授權／即時行情訂閱，依死規則不得繞過付費牆）。

備案（B 方案）：向交易所／券商取得歷史逐筆＋五檔＋試算揭示資料（須本人授權或付費）；或自今起以合規方式每日蒐集（影子紀錄，無法回補歷史，依死規則 4 僅為回測做不到時的補充）。兩者都需老闆本人決定，本輪不做。

成本參數已用網路查證（0.15% 當沖稅延長至 2027-12-31），見 DATA_CONTRACT.md §5。

真實執行輸出：BLOCKED、exit 2、events CSV 僅有 schema（0 列）、不含任何虛構數值。合成資料（SYNTHETIC）僅證明管線機制，不得引為績效。
