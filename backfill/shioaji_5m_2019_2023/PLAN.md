# 實作計畫（永豐 1 分 K → 5 分 K 回補）
| 步驟 | 檔案 | 驗證 |
|---|---|---|
| 1 合成 | sj5m/synth.py | tests/test_synth.py：結束時間戳、13:30 收盤根、張→股、格外列不併入 |
| 2 進度帳 | sj5m/ledger.py | tests/test_ledger.py：續傳不重抓、狀態四種 |
| 3 抓取/配額 | sj5m/fetcher.py | tests/test_fetcher.py：超量回空值不得記 done、退避、盤中不抓、分片 SHA256 |
| 4 稽核 | sj5m/audit.py | tests/test_audit.py：覆蓋表、缺漏區段、SHA256SUMS |
| 5 探針與閘門 | sj5m/probe.py, run.py | tests/test_probe.py：拿不到 2019-01 就停；不含下單呼叫 |
原則：只查詢不下單；不碰正式線與前瞻計數；金鑰只讀環境變數。
