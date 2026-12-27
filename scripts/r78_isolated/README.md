# R78 G04 真服務驗收

`paper_updates_stack.py` 重用 R76 的 `stack.py` 與 `schema.sql` fixture，透過真正的 supabase-py → Kong → PostgREST → PostgreSQL，以及 SupabaseStorage → storage-api。沒有假 REST／記憶體 Storage fallback。行情、日期與報告均為合成，無私有模組、無正式資料或 secrets。

**會清空指定本機 Supabase 站所有 public 表與 buckets**。只在新建的 disposable project 執行；既有 fixture 拒絕非 loopback URL/DSN。可重現方式：

```sh
# 先有 Docker、psql、Supabase CLI 2.75.0、Python 3.11。
python -m pip install supabase==2.34.1 requests==2.34.2
mkdir /tmp/r78-fresh-stack
cd /tmp/r78-fresh-stack
supabase init
supabase start -x studio,imgproxy,edge-runtime,logflare,vector,supavisor,realtime
cd /absolute/path/to/repository
R78_ISOLATED=1 python scripts/r78_isolated/paper_updates_stack.py /tmp/r78-g04.json
R76_STACK=1 R76_REQUIRE_PG=1 python test_r76_paper_ledger.py
cd /tmp/r78-fresh-stack
supabase stop --no-backup
```

`.github/workflows/r78_paper_stack.yml` 在 GitHub hosted runner 上執行相同步驟。workflow 不讀 `secrets`、不 deploy，只有 read contents 權限；測試使用本機公開 fixture JWT。建立本機 stack 不需要 Supabase 雲端 access token。

覆蓋：25 交易日／15 列瘦身、最新頁內與跨頁歷史補正、完整三帳封存回讀、同內容不重複封存、瘦身不抹補正、完整遺失後 restore-chain 保留最新檢討與三帳、還原後再推進；另測未啟用報告跨頁補正與還原。

同一 workflow 接著重跑既有 `test_r76_paper_ledger.py`，強制 `R76_STACK=1`：包含真連線競寫／阻塞後 CAS、前日改寫、直接寫入拒絕、anon/authenticated 權限、migration 重跑與 rollback。該套件也含明示的記憶體基線，只有標成 Supabase 本機站的部分才是真服務證據。

只有收據 `status=passed` 且 `all_passed=true` 才算真整合通過。缺少 docker/psql 回傳 2 並產生 blocked 收據；依賴、啟動或任何檢查失敗為非零，不降級假件。workflow artifact 保留 JSON、執行 log、CLI、Python 依賴與容器版本。本機語法／記憶體回歸通過不能代替此收據。
