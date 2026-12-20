# DATA_SOURCE_INVENTORY_R43

日期 2026-12-20（台北）。分支 r43-offline-cache-provenance（父 R42 head 7faf0316cf885248ebd5629f6f84bb224d903f37）。**R43 只修 offline-import 快取 provenance，來源清單與驗證等級與 R42 相同；R43 未新增 live 抓取，下表 live 欄位沿用 R42 實跑結果（14/14 SOURCE_BLOCKED、live rows 0）。**研究整體 verdict 維持 **BLOCKED**。

## 三種資料來源狀態（本輪嚴格區分）

| 類別 | 定義 | 本輪結果 |
|---|---|---|
| **Claude live fetch** | Claude 執行環境直連官方端點取得的回應 | **14/14 SOURCE_BLOCKED**（代理網路政策 403：www.twse.com.tw、openapi.twse.com.tw、www.tpex.org.tw），**Claude live rows = 0**，無任何 staging 檔；無任何 HTTP 200，因此**沒有任何來源的 endpoint_verified_live 為 true** |
| **GPT official sample** | GPT 於其環境獨立自官方端點取得、交付原始位元組並以 SHA-256 釘住的樣本 | R40：t187ap03_L 5 列、punish 5 列（信封式 fixture）；**R42 新增：TWT85U 9 列（裸 JSON list，SHA-256 8d197f0c…945e）**。只證明 parser/schema 可解析，**不計入 Claude live rows** |
| **manual import** | 以 `import-official` + 參考 SHA-256 匯入人工/他方取得的官方原始檔 | R42 在乾淨暫存目錄匯入 TWT85U GPT 樣本：9 rows、published=true、complete=false、is_pit=false、research_eligibility=BLOCKED、raw meta `retrieved_via=offline-import`、`import_provenance=SHA256_MATCHES_REFERENCE`。這是「GPT official sample 的 manual import」，不是 live |

## 來源清單（R42 head 實跑 `--start 2026-12-18 --end 2026-12-18 --sources all --retries 0`，14 請求）

| # | source id | 市場 | 端點 | 驗證等級（R42） | endpoint_verified_live | Claude live | live rows | GPT official sample |
|---|---|---|---|---|---|---|---|---|
| 1 | twse_listed_current | TWSE | openapi.twse.com.tw/v1/opendata/t187ap03_L | SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE | false | SOURCE_BLOCKED | 0 | R40 5 列 |
| 2 | twse_disposition | TWSE | openapi.twse.com.tw/v1/announcement/punish | SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE | false | SOURCE_BLOCKED | 0 | R40 5 列 |
| 3 | twse_altered_trading | TWSE | openapi.twse.com.tw/v1/exchangeReport/TWT85U | **SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE（R42 由 UNVERIFIED_LIVE 升級）** | false | SOURCE_BLOCKED | 0 | **R42 9 列** |
| 4 | tpex_otc_current | TPEX | www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 5 | tpex_disposition | TPEX | …/openapi/v1/tpex_disposal_information | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 5b | tpex_disposition_history | TPEX | …/www/zh-tw/bulletin/disposal | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 6 | tpex_altered_trading | TPEX | …/openapi/v1/tpex_cmode | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 7a | twse_daily | TWSE | www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 7b | tpex_daily_v2 | TPEX | …/www/zh-tw/afterTrading/dailyQuotes | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 7c | tpex_daily | TPEX | …/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 8a | twse_index | TWSE | …/rwd/zh/TAIEX/MI_5MINS_HIST | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 8b | tpex_index | TPEX | …/web/stock/aftertrading/index_summary/summary_result.php | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 9a | twse_delisting | TWSE | openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |
| 9b | tpex_delisting | TPEX | www.tpex.org.tw/zh-tw/mainboard/listed/delisted.html | UNVERIFIED_LIVE | false | SOURCE_BLOCKED | 0 | 無 |

另以 curl 對 TWT85U、t187ap03_L、tpex_cmode 各直連一次：皆 `CONNECT tunnel failed, response 403`（`agent proxy: no rule or network setting allows this host`），未取得來源端任何回應。

## 限制與待辦
- TWT85U 只有當日快照、無日期、非 PIT；不得回填歷史、不得作回測 universe；匯入一律 complete=false。
- TPEX 8 個來源全部維持 UNVERIFIED_LIVE；待人工下載清單與 import-official 命令範本見 `TPEX_MANUAL_DOWNLOAD_R42.md`（不得自製 fixture、不得猜欄位）。
- R43 已修：live `run_source` resume 只接受 `retrieved_via=http`（缺欄位的舊 raw 視為 http）；`offline-import` 的 raw 不被 live 續用，live 會真的送 HTTP，403 回 SOURCE_BLOCKED、live rows=0、offline raw／meta 與既有 staging 位元組與 mtime 不變。`import_official` 的 build_group 仍用預設（不限來源）讀取 offline raw，匯入仍 9 rows、complete=false。
- 剩餘行為：若同一目錄先匯入、再 live 抓取成功，live 回應會寫入同一 raw 路徑並以 `retrieved_via=http` 標記（取代離線 raw 檔）；匯入證據請保留在匯入當時的報告（import_report_*.json）與 Drive 交付物中。
