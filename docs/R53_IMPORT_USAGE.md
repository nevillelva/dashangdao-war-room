# 官方檔人工匯入（R53，R54 更新）使用說明

不連網、不自動下載。你從證交所或櫃買網站手動下載檔案，存成 CSV 或 XLSX（舊版 .xls 請先另存），再用下面的指令匯入。

## 1. 股價
```
python official_import_r53.py validate 檔案.csv --market TWSE --label official_manual_download --source-page "你下載的那一頁網址"
python official_import_r53.py import 檔案.csv --store official_store --market TWSE --label official_manual_download --source-page "你下載的那一頁網址" --mirror-dir r48_data/raw
python official_import_r53.py list --store official_store
```
- 上櫃改 `--market TPEx`。`validate` 只檢查，不寫入。`--mirror-dir` 可省略；給了就把鏡像價寫在旁邊的 `mirror_*` 欄並標 same／diff，鏡像原檔不動。
- 檔內沒有代號時加 `--symbol 2330`；XLSX 有多張行情表時加 `--sheet 表名`；加 `--json` 看完整報告。
- 支援的版面：證交所 STOCK_DAY 的 JSON 回應（R54 新增，已用 176 個既有真檔驗證；R55 起要用 `official_archived_response` 標籤並附原 manifest，見 `R55_IMPORT_UI_USAGE.md`）、個股單月逐日表（標題含代號與年月）、單日全市場表（標題含日期）、有「日期＋代號」欄的整批表。欄名不在對映表內就整檔拒收，不猜。

| 結束碼 | 意思 |
|---|---|
| 0 | 全部接受，或同一檔已匯入過 |
| 2 | 有寫入，但部分列拒收（看 `reports/*_rejects.csv`） |
| 3 | 整檔拒收，價格檔沒有變動 |
| 4 | 指令或路徑寫錯 |

不同值不會覆寫。確定要更正時加 `--allow-replace --replace-reason "原因"`，舊列會留在 `superseded.csv`。
仟股／仟元檔與股／元檔重疊時，差在進位範圍內不算衝突，保留先匯入的值，列在 `precision_only_differences`。

## 2. 上櫃公司行動（24 份）
```
python tpex_actions_import_r53.py import 檔案.csv --key exDailyQ_2024 --store official_store --label official_manual_download --source-page "櫃買頁網址"
python tpex_actions_import_r53.py review --key exDailyQ_2024 --store official_store --label official_manual_download --reviewer 姓名 --note "核對說明"
python tpex_actions_import_r53.py status --store official_store --out 輸出目錄 --ledger r50_data/actions/capital_events.csv
```
- key 是 `表_年`：exDailyQ（除權息）、revivt（減資）、pvChgRslt（變更面額），2019–2026。各份的頁面網址與日期範圍在 `R53_tpex_24_status.csv`。
- 查詢區間要涵蓋整年（2026 年到 04-30），檔案要保留網站原本的標題與起訖列。
- 狀態：待人工檔案、已匯入、解析失敗、已核對。減資換股率、每股退還股款、現增權利價值等檔內沒有的值寫 `unknown`。
- 匯入後不會自動進回測；要用於還原需另一輪審查。

## 3. 測試假檔
`make_synthetic_fixtures_r53.py` 產生的檔案都帶 SYNTHETIC 標記、代號 9999／9998，只能用 `synthetic_parser_test` 標籤，放在 `synthetic_test/`，`load_official()` 讀不到。
示範：`OUT=某個空目錄 bash run_r53_demo.sh`。每步宣告預期結束碼，任何一步不符，整體結束碼為 1；結果頁是輸出目錄的 `R54_DEMO_RESULT.html`。
從頭還原：`python3 restore_r54.py --work 某個空目錄`（完整包）；加 `--repo` 則從基準 commit 套補丁。

## 限制
- 欄名對映依專案既有解析器與已知版面撰寫，證交所 STOCK_DAY 的 JSON 真檔已驗證（`verify_real_r54.py`）；網站「下載 CSV」檔與所有櫃買檔仍未用真檔驗證。第一次請先 `validate`；遇到新欄名會拒收並列出檔內欄名。
- 「官方」是使用者聲明加網域、版面、數值檢查；檔案沒有數位簽章，工具不能證明出處。
- 缺日用 `data/twse_calendar_2019_2026.csv` 的休市日，個股停牌也會列出，需人工判斷。
