# R42 修補報告：403 補件與 TWT85U 官方樣本接入

範圍：只做 TWT85U 官方原始樣本（GPT official sample）接入、驗證等級更新、403 fail-closed 證據與 TPEX 待人工下載清單。不讀 final holdout、不進 Phase 1、不改正式策略／風控開關／DB schema／部署、不啟用 switch、不動 PR #25、不繞過 403、不合併、不宣稱勝率或報酬改善。

## 程式與測試變更（commit c757e75）
- `tools/research/fixtures/gpt_r42_twse_twt85u_official_sample.json`：GPT 交付原檔逐位元複製，633 bytes，SHA-256 `8d197f0c2828eb7e10602dc1e40faa0adf499754d96a6e2d899348dfad6b945e`。
- `tools/research/fixtures/PROVENANCE.md`：新增 R42 列與說明（GPT official sample ≠ Claude live fetch；當日快照、非 PIT、complete=false；裸 list 不走 load_fixture）。
- `tools/research/fetch_tw_market_public_data.py`：只改 `twse_altered_trading` 的 `verification=SCHEMA_VERIFIED_BY_OFFICIAL_SAMPLE` 與 note；`endpoint_verified_live` 維持 False；Source 類別加 3 行等級說明註解。解析邏輯與其他 13 個來源未動。
- `tools/research/test_r42_twt85u_official_sample.py`：新增 29 項
  - hash／長度釘住、裸 list 被 load_fixture 拒收、PROVENANCE 列出樣本
  - 9/9 解析；3593、4943＝PERIODIC_CALL_AUCTION，其餘 7 列＝ALTERED_TRADING_METHOD；代號為 str 且與原始 Code 一致；列序保留
  - 驗證等級與旗標；所有來源 endpoint_verified_live 皆 False；tpex_altered_trading 仍 UNVERIFIED_LIVE
  - import-official 正確 hash：9 rows、published、complete=false、is_pit=false、raw meta offline-import
  - 錯誤 hash（3 種）拒收：exit 3、REJECTED: SHA256_MISMATCH、無 staging、無 raw
  - 9 種格式異動（缺欄、欄位改名、缺 Name、頂層 dict、fixture 信封、列為 list／字串、HTML 錯誤頁）皆帶自身正確 hash 仍被擋下（INVALID，非 hash 問題）
  - 既有 staging 在錯誤 hash／壞格式／空 list 匯入後內容與 mtime 不變
  - live 路徑 403：SOURCE_BLOCKED、exit 2、0 列、無 staging、不重試、不覆蓋既有 staging
  - 1 項 expectedFailure：記錄「先匯入再 live 會被標 SUCCESS」的已知缺陷（未修程式）
- 既有 98 項測試一行未改。

## 證據
- Claude live fetch（R42 head，14 來源）：14/14 SOURCE_BLOCKED、14 次請求皆 403、0 列、無 staging。
- curl 直連 3 端點：皆 CONNECT 403（代理政策）。
- 既有 staging 哨兵檔在 403 實跑後 SHA-256／mtime 不變。
- import-official（乾淨暫存目錄、固定 SHA-256）：9 rows、published=true、complete=false；錯誤 hash 拒收且只產生 import_report。

## 發現（本輪未修，列入待決策）
1. Medium 候選：同一 out 目錄先 import-official 再 live，live 會續用匯入 raw 並標 SUCCESS（http_requests_made=0）；endpoint_verified_live 仍 False、raw meta 仍為 offline-import，但 source_results 標籤誤導。
2. Low 候選：parser 接受 Code 為整數（轉字串、前導零無法保證）、Code 空字串、PeriodicCallAuctionTrading 未知值／null（靜默歸 ALTERED_TRADING_METHOD）。
3. Low 候選：import-official 沒有參考 hash 時不拒收，只標 UNVERIFIED_NO_REFERENCE_HASH；SHA256_MISMATCH 訊息只印前 16 碼，兩者前綴相同時無法辨識差異。
4. 觀察：events 類 staging 無 WOULD_DROP_EXISTING_ROWS 防護，同目錄後匯入會整檔取代；snapshot/events 的 key 為匯入當日而非下載日。

## 不宣稱
無勝率、報酬或漲停命中改善證據；Claude live rows 0；研究整體 BLOCKED。
