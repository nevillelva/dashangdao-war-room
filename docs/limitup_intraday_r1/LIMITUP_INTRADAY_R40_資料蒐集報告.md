# R40：A/B 類公開資料實際補齊與品質盤點 — 報告（2026-12-19）

## 結果摘要
- 完成：research-only 蒐集工具 `tools/research/fetch_tw_market_public_data.py` 與 53 項測試；對真實官方來源實跑一次。
- 未達成：**實際資料 0 筆**。9 個官方端點被本環境網路政策 403；3 個端點未識別。已保存原始證據，未重試、未繞過、未用鏡像。
- 漲停當沖研究 verdict 維持 **BLOCKED**；未讀取或執行任何真實 final holdout；未連正式 Supabase／Storage／券商。未宣稱任何勝率、報酬或漲停命中率改善。

## 工具重點
- TWSE／TPEX 來源與欄位映射完全分開；日期範圍必填；timeout、有限重試與指數退避。
- 403/407→SOURCE_BLOCKED（不重試）；429/5xx/timeout→HTTP_ERROR；空回應、欄位改名、驗證不過→DATA_INVALID；全空資料→非零。exit：0/2/3/4/5/64。
- 臨時檔＋`os.replace` 原子發布；發布以 `O_CREAT|O_EXCL` 鎖防兩程序同時發布；失敗或驗證不過不覆蓋既有檔、不產生空檔。
- 每個原始回應存 URL、參數、擷取時間（UTC＋Taipei）、HTTP status、SHA-256、授權頁、映射版本 `r40-map-1`；resume 只信任 meta.validated 且 SHA-256 相符者。
- 預設不發布不完整範圍（`--allow-partial` 才發布且 `complete=false`）。目前快照 `is_pit=false`；`pit_complete` 預設 false；缺 flag_date → `research_eligibility=BLOCKED`。

## 測試
新增 53 項，涵蓋空回應、403/429/500、timeout、欄位改名／缺欄、NaN/±Inf/負量/OHLC 矛盾/非正價、重複鍵（相同／衝突）、8 程序搶發布鎖、下載中斷 resume、舊檔不被失敗覆蓋、兩市同代號不碰撞、民國／西元與 Taipei 時區、空資料不得 exit 0、B 類跨表檢查。測試只連 127.0.0.1。

## 限制（誠實揭露）
1. 解析器對**真實**回應格式未驗證（站台被擋），僅對依文件描述撰寫的 fixture 驗證。
2. 品質報告 `DATA_QUALITY_REPORT_R40.json` 記錄的是 SOURCE_BLOCKED，不含任何資料品質數字。
3. 3 個端點（TPEX 終止上櫃、兩市變更交易）尚未識別。
4. 條款／robots 未能閱讀，授權合規只確認到 data.gov.tw 公開的 OGDL v1（TPEX OpenAPI 資料集）。
5. 發布鎖只保證單機檔案系統；崩潰留下的陳舊鎖需人工移除（工具不會自動刪除，避免競態）。
