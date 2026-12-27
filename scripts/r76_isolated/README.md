# R76 三帳隔離驗證與啟用條件

全部使用合成行情與注入日期。產生的帳本只證明程式行為，**不是前瞻紀錄，也不可搬到正式庫**。

## 一條命令重現

```
supabase start                                   # 本機站：PostgreSQL 17、PostgREST、storage-api、Kong
PYTHON=venv/bin/python scripts/r76_isolated/run_all.sh 輸出目錄 [私有 world.py]
```

只接受 127.0.0.1／localhost，其他主機直接拒絕。每次會清空本機站的 public 結構與 bucket 後重建。

| 檔案 | 用途 |
|---|---|
| `schema.sql` | 照正式庫唯讀查詢重建的表、RLS、授權（無資料） |
| `stack.py` | 真 Supabase 本機站；`local_pg.py`＋`fake_storage_server.py` 是沒有本機站時的替代（REST、Storage 為假件） |
| `paper_flow.py` | 私有程式 → PIN → 種子 → 預覽 → 寫入 → 重跑 → 封存 → 回讀 → 還原 → 再推進 |
| `long_run.py` | 日曆、公司行動、缺價凍結、長期保存、容量 |

## 啟用紙上前瞻的先決條件

`python paper_ledger.py preflight [日期]` 只讀實查下列各項；全部備妥才回傳 0。

1. **資料庫併發保護**：套用 `supabase_migration_r76_paper_ledger_guard.sql`（可重複執行，不改既有資料）。沒套用時程式拒絕寫入。
   套用後，舊版 `paper_daily.save()`（直接 insert／update）會被資料庫拒絕，所以要與新版程式同時上線。
2. **私有程式**：以 `private_code.py pack` 產生的 SQL 上傳，雜湊必須等於 `private_code.PIN`。
3. **私有種子**：`python private_code.py seed` 建一次（需 `FINMIND_TOKEN`）；已存在就不覆寫。
4. **當日法人**：觀察母體至少 90% 有法人資料。
5. **當日行情、除權息預告、休市日曆**：當日行情已入庫；預告表含未來事件；日曆涵蓋下一交易日。
6. **執行時間**：檢討日當晚執行（最多補跑 4 天）；首次以 `FORWARD_ACTIVATION=當日` 啟用。啟用日與樣本數只依實際成功推進記錄，不可回填。

啟用後每日執行：`REVIEW_WRITE=1 REVIEW_ARCHIVE=1 FORWARD_AUTO=1 python paper_daily.py`。

## 失敗與回復

| 情況 | 處理 |
|---|---|
| 寫入後斷線、封存失敗 | 直接重跑同一天：帳本不重複累加，缺少的封存會補上 |
| `same_day_changed`／`prior_changed` | 有另一個執行先寫入；重跑即可 |
| 資料庫帳本遺失 | `LEDGER_WRITE=1 python paper_ledger.py restore-chain`；已有同日或較新的帳本時會拒絕 |
| 要移除保護 | `supabase_migration_r76_paper_ledger_guard_rollback.sql`；不刪資料列，程式須同時退回舊版 |
