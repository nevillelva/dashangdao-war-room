# 戰情室第 39 輪最小修補報告｜2026-12-19

分支 `r39-limitup-final-lock-atomic`（基底＝漲停研究 head `bc44e3ed9af4c7ac3fae3768126d8f66c67b7fbc`，tree `dde6ed14be712324f7410ed9c0dce9466d13c17c`，base `5679182edf2a766e7b199f67caf4fdbd9bb1cd10`）。只處理 R38 三項 Medium；未進 Phase 1。**真實研究仍為 BLOCKED；不宣稱勝率、報酬或漲停命中率提升。**

## 基線核對
- 漲停研究 head／tree／base 與指示完全一致；L01b 與我方原 L01 位元組相同（SHA-256 `f6d4f15e…ec131a`）。
- PR #25：open、draft、head `da5b1c793324ebccffc215ddddf8c86b99012c8a`，未動。
- Medium 1（bundle prerequisite）：L01b 在本輪的空 repository 中 `git bundle verify` 顯示「records a complete history」、可 fetch／checkout、`git cat-file -t 5679182…`＝commit、tree 一致。**我無法重現 GPT 看到的「缺 prerequisite」**（同一位元組檔在我方空 repo 通過）。為避免依賴單一環境，R39 另行重建單一自包含 bundle，並在空 repo 逐項驗證（見證據）。

## Medium 2：final holdout 競態（已修）
- 新增 `acquire_final_lock()`：`os.open(path, O_CREAT|O_EXCL|O_WRONLY)` 原子取得；沒有 `exists()` 後再寫的 check-then-act。
- 閘門位置：訓練與驗證完成、選出規格之後、**讀 final 日期之前**。取得鎖後才呼叫 `final_dates()`、`pit_check()`、`Runner.events(final)`；`split_dates(include_final=False)` 使鎖前完全不產生 final 日期。
- 第二程序：鎖已存在（含空檔、損壞內容、同名目錄、懸空連結）→ 擲出 `FinalLockError`（`ProbeError` 子類），不讀、不刪、不覆寫鎖；CLI 回 exit 5（LOCKED），且不寫入 out_dir、不覆蓋既有 report。
- 取得鎖後任何例外（含 KeyboardInterrupt）：鎖保留，狀態標記 `FAILED_AFTER_LOCK` 與例外型別；硬崩潰則鎖內狀態停在 `ACQUIRED_RUNNING`。皆禁止自動重跑 final。
- 鎖內容：狀態、PID、UTC 與 Taipei 取得／結束時間、head SHA、參數 SHA-256 與截斷至 512 字元的參數摘要。
- 無 out_dir、空值、不可寫位置：拒絕執行 final（fail-closed），不再有「無鎖也能跑 final」的路徑。
- 未讀取、執行或調參任何真實 final holdout（真實資料尚不存在）。
- 揭露：`Store(frames)` 在鎖之前載入並清理全部資料列（含 final 期間），但鎖前不計算任何 final 期間的特徵、事件、標籤或統計；測試以插樁驗證鎖前未對 final 日期呼叫 `Runner.events`。

## 新增測試（11 項）與驗證
跨 16 個獨立程序同時取鎖恰一個成功；兩個完整管線程序共用同一 out_dir，恰一個完成、另一個被拒絕且未呼叫 final_dates／pit_check／對 final 日期算事件；取鎖後注入例外→鎖仍在、再次執行未讀 final、鎖內容位元組不變；鎖內容欄位與時區；無 out_dir／空值；不可寫位置（父層為檔案；非 root 時含唯讀目錄）；既有損壞鎖（空、亂碼、20 萬位元組、他人完成鎖、同名目錄、懸空連結）；超長參數；非 ASCII 路徑；CLI exit 5 且不覆蓋；原始碼含 O_EXCL、不含 exists／remove。
變異驗證：把取鎖改成「exists 檢查後延遲再開檔」的非原子版本，16 程序測試立刻失敗（3 個程序取得鎖）。
原有 55 項測試全數保持通過；總計 66 項，PYTHONHASHSEED=0／1／2 各一次，`python -W error`，見原始輸出。測試不連資料庫、Storage、券商或交易服務。

## Medium 3：資料可得性（已修）
新增 `DATA_AVAILABILITY_R2.md`，拆成 A 公開可補／B 僅能部分補／C 需授權付費；R1 兩份文件加註已被取代。不得把日 K、5 分 K、合成資料說成 C 類；補入 A 類不解除 BLOCKED；缺有效日期或完整下市資料仍不得 PASS（程式既有強制）。本輪未驗證各公開資料集的歷史深度。

## 限制
- 鎖是單機檔案系統層級的互斥（O_EXCL）；不涵蓋 NFS 等不保證 O_EXCL 原子性的共享儲存，也不防止有人手動刪除鎖檔。
- canonical `PROJECT_HANDOFF.md` 對本連接器 canEdit=false，無法在原檔最上方寫入；改以新檔 `PROJECT_HANDOFF_R39_TOP_20261219.md` 提供要置頂的段落，並於索引揭露（非就地更新）。
