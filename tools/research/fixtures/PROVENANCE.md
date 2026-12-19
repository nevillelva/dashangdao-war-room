# 官方樣本（fixture）來源與限制 — R41/R42

| 檔案 | SHA-256 | 位元組 | 來源 URL | retrieved_via | complete |
|---|---|---|---|---|---|
| gpt_r40_twse_official_schema_fixture.json | 7daf327a263ec714631a757eb9f040576913cf9d57403974282b83658579169b | 1009 | https://openapi.twse.com.tw/v1/opendata/t187ap03_L | official indexed public response | false |
| gpt_r40_twse_disposition_schema_fixture.json | 9bc69810ebc85bee4c017324ff77c112414337f62a0cce643ebb4c914a38b9e7 | 751 | https://openapi.twse.com.tw/v1/announcement/punish | official indexed public response | false |
| gpt_r42_twse_twt85u_official_sample.json | 8d197f0c2828eb7e10602dc1e40faa0adf499754d96a6e2d899348dfad6b945e | 633 | https://openapi.twse.com.tw/v1/exchangeReport/TWT85U | GPT 獨立官方端點擷取（official sample provenance, 2026-12-19 台北） | false |

## R40 樣本（兩個 gpt_r40_* 信封式 fixture）

- 由獨立審查者（GPT）於 R40 審查提供，Claude 環境無法連官方站台，故未能自行重現；位元組與 Drive 原檔逐位元相同（SHA-256 已釘在測試中）。
- 各 5 列，僅供 schema 回歸：保留原始欄位名（出表日期／公司代號／…；Number/Date/Code/Name/DispositionPeriod）、民國出表日期、西元上市日期。
- 永遠 complete=false、is_pit=false、不可發布為正式 staging；live 路徑與 import-official 皆拒收此「樣本信封」。

## R42 樣本（gpt_r42_twse_twt85u_official_sample.json）

- 資料來源狀態：**GPT official sample**，不是 Claude live fetch。由 GPT 於 2026-12-19（台北時間）獨立自官方端點擷取；檔案以 `cp` 逐位元自 GPT 交付原檔複製，未重新序列化、未改換行或空白，SHA-256 已釘在 `test_r42_twt85u_official_sample.py`。
- Claude 執行環境對官方端點仍為 HTTP 403（`SOURCE_BLOCKED`）；Claude live rows 仍為 0。此樣本不得算作 Claude 直連成功，`twse_altered_trading` 的 `endpoint_verified_live` 維持 False。
- 用途僅限證明 parser／schema 可解析：9 列（Code/Name/PeriodicCallAuctionTrading），其中 3593、4943 為 `PERIODIC_CALL_AUCTION`，其餘 7 列為 `ALTERED_TRADING_METHOD`；股票代號維持字串。
- 限制：TWT85U 只有當日快照、資料本身不含日期，不具 point-in-time 歷史，不可作回測 universe，亦不可宣稱研究資料完整；匯入一律 complete=false、is_pit=false。
- 格式為官方原始的「裸 JSON list」，不是 R40 那種含 source/retrieved_via/complete/records 的信封，所以**不走 `load_fixture` 信封路徑**；改以 `import-official --source twse_altered_trading --sha256 8d197f0c2828eb7e10602dc1e40faa0adf499754d96a6e2d899348dfad6b945e`（hash 固定）或直接呼叫 `SOURCES["twse_altered_trading"].parser` 驗證。
