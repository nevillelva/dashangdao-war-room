# R43 修補報告：offline-import 快取不得被誤報為 live SUCCESS

基線：R42 PR #30，branch r42-twt85u-official-sample，head 7faf0316cf885248ebd5629f6f84bb224d903f37（tree 73b9af57…）；Drive R42 bundle SHA-256 核對為 0da500e461d3912d33a3ca525717ffbdce764193138987dfa34a14894e32e3bd，與指令一致。

## 缺陷
`load_valid_raw` 未區分 `retrieved_via`；同一 out 目錄先 `import-official` 再 live，`run_source` 會 resume 離線 raw，不發 HTTP 即標 SUCCESS。

## 修補（唯一程式變更：fetch_tw_market_public_data.py，+5 行有效邏輯）
1. `load_valid_raw(..., require_via=None)`：指定時要求 `meta.retrieved_via` 相符，缺欄位視為 `http`。
2. `run_source` 的 resume 改用 `require_via="http"`。
3. `build_group`、`import_official` 呼叫不變（預設不限來源），匯入報告與 staging 仍可由 offline raw 產生；不刪 raw、不改 provenance。

## 測試
- R42 的 `expectedFailure` 移除，改為普通通過測試，並斷言：HTTP 確實被呼叫、狀態 SOURCE_BLOCKED、keys_data／keys_resumed 皆空、live rows=0、offline raw／meta 與既有 staging 位元組與 mtime 不變、provenance 仍為 offline-import。
- 新增 R43_01_CacheProvenance 6 項：require_via 行為、匯入仍 9 rows／complete=false／is_pit=false、舊 meta 缺欄位視為 http、http 快取仍 resume 不送請求、匯入後 live 成功標 http 且未走離線快取、HTTP 500／HTML 錯誤頁亦非 SUCCESS。
- 總數：54 + 44 + 35 = 133，無 expectedFailure；PYTHONHASHSEED 0/1/2、-X dev -W error 全過；R39 66 項、py_compile、git diff --check、空 repo bundle 還原後重跑見 Drive 原始輸出。

## 範圍
未改 parser Low 候選、SHA mismatch 訊息、schema、正式策略／風控／部署、PR #25；未讀 final holdout，未進 Phase 1；PR 不合併；無任何績效改善宣稱。研究整體仍 BLOCKED。

## 剩餘風險
- 匯入後 live 成功會覆寫同路徑的 raw（標 http），離線 raw 檔本身不再保留於該目錄；匯入證據在 import_report 與交付物。
- 仍無任何 endpoint_verified_live；TPEX 8 來源維持 UNVERIFIED_LIVE；Claude 環境對官方主機仍 403（本輪未重測）。
