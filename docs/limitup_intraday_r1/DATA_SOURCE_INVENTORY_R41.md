# DATA_SOURCE_INVENTORY_R41

日期 2026-12-19。實跑：`--start 2026-12-18 --end 2026-12-18 --sources all`（14 個 adapter、14 次請求，無重試繞路）。
結果：**14/14 SOURCE_BLOCKED（本環境網路政策對 www.twse.com.tw、openapi.twse.com.tw、www.tpex.org.tw 回 403），真實資料 0 列，0 個 staging 檔。** 整體研究 verdict 維持 BLOCKED。

| # | source id | 市場 | 端點 | adapter | 驗證等級 | 實跑結果 | 真實列數 |
|---|---|---|---|---|---|---|---|
| 1 | twse_listed_current | TWSE | openapi.twse.com.tw/v1/opendata/t187ap03_L | v1 | SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE（5 列） | SOURCE_BLOCKED | 0 |
| 2 | twse_disposition | TWSE | openapi.twse.com.tw/v1/announcement/punish | v1 | SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE（5 列） | SOURCE_BLOCKED | 0 |
| 3 | twse_altered_trading | TWSE | openapi.twse.com.tw/v1/exchangeReport/TWT85U | v1 | UNVERIFIED_LIVE（僅依公開回報建模 Code/Name/PeriodicCallAuctionTrading；無官方樣本） | SOURCE_BLOCKED | 0 |
| 4 | tpex_otc_current | TPEX | www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O | v1 | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |
| 5 | tpex_disposition | TPEX | …/openapi/v1/tpex_disposal_information | v1 | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |
| 5b | tpex_disposition_history | TPEX | …/www/zh-tw/bulletin/disposal | v2-web-history（alt_of 5，preference 1） | UNVERIFIED_LIVE（請求參數未驗證） | SOURCE_BLOCKED | 0 |
| 6 | tpex_altered_trading | TPEX | …/openapi/v1/tpex_cmode | v1 | UNVERIFIED_LIVE（僅 Date/SecuritiesCompanyCode/CompanyName/SuspensionOfTrading 見於公開回報） | SOURCE_BLOCKED | 0 |
| 7a | twse_daily | TWSE | www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX | v1 | UNVERIFIED_LIVE（R40 自製 fixture） | SOURCE_BLOCKED | 0 |
| 7b | tpex_daily_v2 | TPEX | …/www/zh-tw/afterTrading/dailyQuotes | v2-current-site（preference 0） | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |
| 7c | tpex_daily | TPEX | …/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php | v1-legacy（preference 1，保留） | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |
| 8a | twse_index | TWSE | …/rwd/zh/TAIEX/MI_5MINS_HIST | v1 | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |
| 8b | tpex_index | TPEX | …/web/stock/aftertrading/index_summary/summary_result.php | v1 | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |
| 9a | twse_delisting | TWSE | openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml | v1 | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |
| 9b | tpex_delisting | TPEX | www.tpex.org.tw/zh-tw/mainboard/listed/delisted.html（HTML 表格） | v1 | UNVERIFIED_LIVE | SOURCE_BLOCKED | 0 |

## 重要限制
- 「主要來源」尚未決定：新舊 TPEX 行情／處置 adapter 皆無真實回應，僅以 preference 排序；兩者同時成功時只選一個、交叉比對不一致即不發布。
- TWT85U 與 tpex_cmode 只有當下快照：complete=false、is_pit=false、research_eligibility=BLOCKED；不得回填歷史。
- TPEX 網頁版 cmode（web/stock/aftertrading/cmode）據公開資訊自民國 97/04/09 起有歷史查詢，是潛在歷史來源，但尚未建 adapter、未驗證，亦受本環境 403 限制。
- 官方樣本（fixture）合計 10 列，只驗 schema，不計入任何真實列數。
- 離線備案：`fetch_tw_market_public_data.py import-official --source SOURCE --input FILE --out DIR [--sha256 HEX|FILE.sha256] [--key] [--start --end] [--complete]`。
