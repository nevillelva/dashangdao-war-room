# DATA_SOURCE_INVENTORY_R40（2026-12-19）

> 結論先講：本輪**沒有取得任何真實 A/B 類資料**。9 個官方端點全部在本工作環境被網路政策以 HTTP 403（CONNECT 階段）擋下，3 個端點尚未識別。依規定不重試、不繞路、不用未授權鏡像。漲停當沖研究整體維持 **BLOCKED**。

## 一、實跑結果（2026-12-19 13:40 Taipei，範圍 2021-12-20～2026-12-18）
| 來源 id | 市場 | 端點（未經即時驗證） | 結果 |
|---|---|---|---|
| twse_daily | TWSE | www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX | SOURCE_BLOCKED（403，1 次請求） |
| tpex_daily | TPEX | www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php | SOURCE_BLOCKED |
| twse_index | TWSE | www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST | SOURCE_BLOCKED |
| tpex_index | TPEX | www.tpex.org.tw/web/stock/aftertrading/index_summary/summary_result.php | SOURCE_BLOCKED |
| twse_listed_current | TWSE | openapi.twse.com.tw/v1/opendata/t187ap03_L | SOURCE_BLOCKED |
| tpex_otc_current | TPEX | www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O | SOURCE_BLOCKED |
| twse_disposition | TWSE | openapi.twse.com.tw/v1/announcement/punish | SOURCE_BLOCKED |
| tpex_disposition | TPEX | www.tpex.org.tw/openapi/v1/tpex_disposal_information | SOURCE_BLOCKED |
| twse_delisting | TWSE | openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml | SOURCE_BLOCKED |
| tpex_delisting | TPEX | 未識別 | SOURCE_NOT_IDENTIFIED（不猜） |
| twse_altered_trading / tpex_altered_trading | 兩市 | 未識別 | SOURCE_NOT_IDENTIFIED（不猜） |

此外開跑前另以 curl 對上述主機＋三個 robots.txt 各探測一次（共 16 次），全部同樣 403。原始輸出見 `probe/`。三個 robots.txt 與各站使用條款頁**因此未能閱讀**，「條款是否禁止程式存取」目前是**未知**，不是「允許」。

## 二、各來源已知／未知
- **授權**：TPEX OpenAPI 資料集在 data.gov.tw 標示「政府資料開放授權條款－第1版」、免費、每日更新（data.gov.tw 資料集 43470、11396，經網頁搜尋確認）。TWSE OpenAPI 於 R39 已查證同授權；本輪未重新讀取。MI_INDEX、stk_quote_result 這類網頁後端 JSON 的條款**未讀**。
- **歷史深度**：全部**未驗證**。OpenAPI 的處置公告看起來只含近期（TWSE 處置頁以日期區間查詢，公告查詢資料自民國 90 年起，但 OpenAPI 端點是否同深度未知）。目前快照（公司基本資料）本質上只有「現在」，永不等於 PIT。
- **欄位映射**：解析器以文件／公開頁面描述的欄位名撰寫，只用本機 fixture 測試過，**未對真實回應驗證**。真實回應一旦欄位不同，工具會 DATA_INVALID 而非默默吃進去。
- **端點名稱**：皆來自公開文件與既有知識，`endpoint_verified_live=false`。

## 三、備案（死規則 2/6）逐項狀況
1. 瀏覽器渲染讀頁：Claude in Chrome 擴充本輪**未連線**（內建瀏覽器工具也未載入），無法執行。
2. GitHub Actions 執行器內執行本工具：CLAUDE.md 列為合規備案，但需新增 workflow 檔並觸發，屬部署設定／推送範圍，R40 禁止且需你同意，**本輪未做**。
3. 請 owner 在 claude.ai 的網路設定開放 openapi.twse.com.tw、www.twse.com.tw、www.tpex.org.tw 後重跑本工具（最直接）。
4. TWSE Data E-Shop（付費歷史檔）、投信／媒體等單一來源：屬授權／不同來源決策，未動。
5. 未授權鏡像：依指示不使用。

## 四、仍 BLOCKED 的資料
A 類（日線 OHLCV／成交值、兩市指數、公司基本資料）與 B 類（上市櫃／下市母體、處置、變更交易有效日期）本輪皆為 0 筆。C 類（8:30–9:00 試算、逐筆成交、逐筆五檔、開盤延遲與委託事件）仍需授權，未嘗試。
