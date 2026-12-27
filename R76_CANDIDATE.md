# R76 候選版（合成資料）怎麼開

## 不用安裝：GitHub Codespaces
1. 在 repo 頁面選分支 `r76-candidate` → Code → Codespaces → `…` → New with options。
2. Dev container configuration 選「戰情室 R76 候選版（合成資料）」→ Create。
3. 等終端機印出網址與兩組登入碼（管理者、唯讀），點右下角跳出的預覽即可。轉發埠維持 Private。

## 本機
Python 3.11：`pip install -r requirements.txt`，再 `python start_candidate.py`
（`--scenario normal|gap|empty|fail`；`--strict-pe` 開啟本益比候選策略，預設關）。

畫面上的行情、財報、持倉、績效全部是捏造的；不連正式資料庫，不連外網。
三帳隔離驗證與啟用條件見 `scripts/r76_isolated/README.md`。
