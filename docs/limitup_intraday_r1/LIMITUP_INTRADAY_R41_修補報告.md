# R41 修補報告：公開資料來源修正與真實 schema 驗證

範圍：只修 R40 的兩項 Medium；不讀取或執行 final holdout，不進 Phase 1，不動正式策略／風控／schema／部署，PR #25 未動。

## Medium 1：TWT85U / tpex_cmode 不再是 SOURCE_NOT_IDENTIFIED
- twse_altered_trading → https://openapi.twse.com.tw/v1/exchangeReport/TWT85U；tpex_altered_trading → https://www.tpex.org.tw/openapi/v1/tpex_cmode；各有解析器，欄位缺漏／格式異動一律 DATA_INVALID。
- 另註冊 tpex_daily_v2（現行每日行情）、tpex_disposition_history（處置歷史查詢）、tpex_delisting（終止上櫃頁，HTML 表格）。舊端點全部保留；adapter 版本化（adapter／alt_of／preference／verification），同鏈只選一個、不合併、重疊列交叉比對。
- 事件輸出欄位：symbol, market, event_type, effective_from, effective_to, announcement_date, trading_method, source_url, source_record_id, fetched_at, source_sha256, complete（另 is_pit、observed_date、flag_date_missing、research_eligibility、source_fields）。快照來源一律 complete=false、is_pit=false、research_eligibility=BLOCKED。

## Medium 2：真實 schema 驗證
- 納入 GPT 兩組官方樣本（見 tools/research/fixtures/PROVENANCE.md），測試釘 SHA-256；TWSE 快照 5 列、處置 5 列全數解析；民國 1151218→2026-12-18；上市日期維持西元；處置起訖正確；059664、911868 等代號維持字串；fixture 永遠不可發布／不可 PIT complete；樣本信封在 live 與 import-official 皆被拒收。
- 真實抓取仍 14/14 403（網路政策），未繞過、未探測其他主機；TWSE 的 listed／disposition 以官方樣本驗 schema，其餘（含 TPEX 全部）標 UNVERIFIED_LIVE。
- 新增回應檢查：HTTP 200 的 HTML 錯誤頁、矛盾 Content-Type 退回；resume 需 params／URL 相符，不同查詢不誤續用；daily/monthly 不得縮減既有 staging；失敗不建空檔、不覆蓋既有檔。
- 新增 import-official（SHA-256、必要欄位、日期範圍、重複鍵、OHLC、complete 旗標；預設 complete=false；竄改檔拒收）。

## 測試
舊 53 + 1（取代 T13 未識別測試並新增已註冊檢查）= 54；新增 44（test_r41_official_schema.py）；R39 原 66 項；PYTHONHASHSEED 0/1/2、-X dev -W error、py_compile、git diff --check（原始輸出見 Drive）。

## 不宣稱
無任何勝率、報酬或漲停命中提升證據；真實列數 0；研究整體 BLOCKED。
