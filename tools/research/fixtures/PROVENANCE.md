# 官方樣本（fixture）來源與限制 — R41

| 檔案 | SHA-256 | 位元組 | 來源 URL | retrieved_via | complete |
|---|---|---|---|---|---|
| gpt_r40_twse_official_schema_fixture.json | 7daf327a263ec714631a757eb9f040576913cf9d57403974282b83658579169b | 1009 | https://openapi.twse.com.tw/v1/opendata/t187ap03_L | official indexed public response | false |
| gpt_r40_twse_disposition_schema_fixture.json | 9bc69810ebc85bee4c017324ff77c112414337f62a0cce643ebb4c914a38b9e7 | 751 | https://openapi.twse.com.tw/v1/announcement/punish | official indexed public response | false |

- 由獨立審查者（GPT）於 R40 審查提供，Claude 環境無法連官方站台，故未能自行重現；位元組與 Drive 原檔逐位元相同（SHA-256 已釘在測試中）。
- 各 5 列，僅供 schema 回歸：保留原始欄位名（出表日期／公司代號／…；Number/Date/Code/Name/DispositionPeriod）、民國出表日期、西元上市日期。
- 永遠 complete=false、is_pit=false、不可發布為正式 staging；live 路徑與 import-official 皆拒收此「樣本信封」。
