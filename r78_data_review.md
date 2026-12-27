# R78 資料回復、母體報表與唯讀核對

本輪只讀既有 receipts/data 與 source；未讀寫正式DB、未觸發Actions/secrets。R76 WRITE_RECEIPT 是歷史敘述，不能當作本輪現況驗證；未重稱全市場或來源已核實。

## 已確認問題

`pack/receipts/data/sql/07_rollback.sql` 7c 的收據 `r76_ins_inst` 只存 date/symbols，刪除時重新 JOIN 當下 r75/r67 stage 的三個值。stage 更新、修正或刪除後，原插入值已無法從這份收據證明，可能漏刪；若其他作者後來恰好改成新stage值，也可能錯刪。7a/7b與07b old/new已凍結，優於7c，但只比較欲回復欄位，無法保證整列其他欄位仍屬同一版本。數值CAS也無法識別值改後又改回的ABA，沒有row版本就不能聲稱完全識別所有後續作者。

## 新實作與驗證

- `r78_data_freeze.py`：從已核對的完整 before/after 計畫建立獨占新檔；已存在則失敗、不覆寫。rollback_preview 只用凍結映像與目前完整列比較，保留第三方變更；不連DB、不執行回復。凍結檔仍需外部安全保存；檔案擁有者可修改，這不是防惡意管理員保護。
- `r78_data_rollback.sql`：**僅隔離schema彩排**，不含public/正式資料表。transaction apply 在目標與stage上鎖、一次保存完整before/after、同交易寫入；journal禁止update/delete/truncate；重跑apply 0。rollback 完全不讀stage，完整列CAS還原或刪除，回傳衝突數，保留journal。正式版本尚需依真實schema、權限、序號/trigger、row-version與容量改寫，不可直接上線。
- `r78_data_rehearsal.py`：純合成模型測 stage/plan後改、插入刪除、更新還原、第三方改值保留、重跑0；母體計數守恆及重複/越界拒絕。兩項實跑通過；隔離真PG一項SKIP，因本機無Postgres binary。**SQL未在真PG通過，不算已驗證rollback**。環境有PG後同命令自動啟用Unix-socket臨時庫並清除，不使用正式DSN。
- 收據：`pack/receipts/r78_data/rehearsal.log`。

命令：`PYTHONPATH=/workspace/scratch/35b26a0d141f/r75_deps python r78_data_rehearsal.py`。

## 完整母體入池/拒絕原因工具

`python r78_data_pool_report.py input.json new_report.json`。輸入必須有按date/market/symbol列出的universe，以及有state(candidate/rejected)、reason、evidence的真實pipeline decision。缺收據會留下unknown/missing_pipeline_receipt，不會自判拒絕或成功。輸出每一母體列、原因計數與候選＋拒絕＋未知＝母體；duplicate/outside universe會中止。只證明輸入範圍守恆，母體來源是否完整仍須獨立核實；不把score門檻當完整選股流程。不從現有171檔乾跑推稱全市場。

## 可安全執行的正式唯讀方式（未執行）

既有Actions使用`SUPABASE_URL`及`SUPABASE_KEY`。根目錄 `r78_data_audit_workflow.yml` 為未啟用草案；主代理審查後才能移到workflow目錄。僅workflow_dispatch、contents:read，無schedule、PR trigger或artifact上傳；`r78_data_readonly_counts.py` 僅發送Supabase HEAD count=exact，兩個允許表與日期欄固定，不讀持倉、不取資料列、不輸出HTTP錯誤內容/URL/key。輸出只含日期和總列數。service key本身可能可寫，因此這是程式唯讀，不是DB權限唯讀；可提供只SELECT的專用role更佳。未拿到count時null，不能當0。此腳本尚未對正式端點執行。

## 尚需最小資料與條件

1. **目前是否回補仍存在**：兩表限定日期之aggregate列數、有效欄位計數、缺值/重複鍵數；HEAD草案只解決存在列數，不等於有效度。
2. **來源對帳**：凍結來源批次版本/擷取時間與原始值，正式表同鍵快照；只在私有受控環境逐列比較，公開僅差異/缺漏計數。未知/無來源維持未知。
3. **歷史插入rollback**：原寫入當時after影像與可識別寫入版本；若只有date/symbol收據及可變stage，不能重建保證安全回復，須標不可證實，不可用當下stage補造原值。
4. **全母體報表**：當日交易所/市場可追溯母體、每檔每關輸入與入池/拒絕收據（含停牌/無成交/下市等理由），非只最終入選清單。未有逐關收據時只能unknown。
5. **回復驗收**：同schema隔離PG凍結備份、首次/重跑/第三方衝突/交易中斷/rollback指紋測試，確認容量與權限後才可提出正式可審核計畫。正式寫入未在本輪範圍內。

CI補充：`.github/workflows/r78_data_rehearsal.yml` 已加入Ubuntu24 PG16安裝與`bindir`前置assert，沒有正式secrets，跑純合成模型與真SQL。尚未在本機/CI取得真PG成功收據，不能把本機skip當SQL完成。`ServicePG`另支援明確指定loopback且DB名固定r78_rehearsal之合成服務，拒絕其他host/DB；不接受正式連線。
