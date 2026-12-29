# 永豐 1 分K → 5 分K 回補（2019-01-02～2023-05-22）

獨立目錄，只呼叫行情查詢，不下單、不啟用憑證、不寫資料庫、不碰正式線與前瞻計數。

## 目前狀態
只做過離線測試（合成資料）。覆蓋率尚無實測值；探針結果見 probe_report.json。
永豐官方文件寫股票 1 分K 起點是 **2020-03-02**；探針若拿不到 2019-01 會停機。

## 執行（Python 3.11 以上）
    pip install -r requirements.txt
    export SHIOAJI_API_KEY=...  SHIOAJI_SECRET_KEY=...
    python run.py probe --delisted 2823:TSE   # 產生 probe_report.json；平日 08:30～14:00 不執行
    python run.py universe --daily daily.csv  # 欄位 date,stock_id,market（TSE/OTC）
    python run.py fetch                       # 中斷後重跑即續抓；改起點加 --start 2020-03-02
    python run.py build                       # 改過起點時同樣要加 --start

輸出在 output/：5m/{代號}.csv、symbol_day_coverage.csv、missing_periods.csv、off_grid_minutes.csv、summary.json、SHA256SUMS.txt。
原始分片在 work/raw/（雜湊記在 work/ledger.sqlite）。

## 規則
- datetime_tw 是起始時間（永豐 ts 是結束時間，已減 1 分鐘）；13:30 收盤單獨一根；張×1000＝股（單位由探針用成交額÷(價×量) 判定）。
- 預設保留 150 MB 流量給正式線（`--reserve-mb`），可用 `--budget-mb` 限制本程式每日用量。
- 永豐超量時回空值而非錯誤，空回應會先查流量，不會誤記為完成。

## 還沒確認的事
- 下市股能否查到（探針加測 2823）。
- daily.csv（當時上市櫃逐日名單）尚未備妥；規格的 1,063 天、2,137,014 symbol-days 未驗證。
- 既有 intraday_hist 回補（GitHub Actions 快取，約 2021-10 起）與本區間部分重疊，且共用同一份每日流量。
