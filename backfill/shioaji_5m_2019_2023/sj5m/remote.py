"""無狀態機器（GitHub Actions）上的一次執行：從雲端硬碟拉回必要檔案 → run_session → 上傳新檔。

raw/、5m/、reports/ 只新建、不覆寫；只有 state/ 的進度檔會更新。
第一次只跑 3 檔驗證，通過（寫下 通過.txt）後，下一次起跑全部。
"""
import json
import pathlib
import time

from .fetcher import taipei_now
from .ledger import Ledger
from .session import run_session

ROOT = "永豐5分K回補_GitHub"
TEST_IDS = ("2330", "1101", "6861")
PASS = "通過.txt"


class Tree:
    """雲端資料夾 ↔ 本機目錄。資料夾清單有快取。"""

    def __init__(self, store, root_id):
        self.store, self.root = store, root_id
        self._lists = {}

    def listing(self, folder_id):
        if folder_id not in self._lists:
            self._lists[folder_id] = self.store.list(folder_id)
        return self._lists[folder_id]

    def folder(self, parts, create=False):
        cur = self.root
        for name in parts:
            found = self.listing(cur).get(name)
            if found is None:
                if not create:
                    return None
                found = self.store.mkdir(cur, name)
                self._lists[cur][name] = found
                self._lists[found] = {}
            cur = found
        return cur

    def pull(self, rel, local):
        """下載 rel 資料夾內的檔案（不含子資料夾）。"""
        fid = self.folder(rel.split("/"))
        if fid is None:
            return
        (local / rel).mkdir(parents=True, exist_ok=True)
        for name, i in self.listing(fid).items():
            (local / rel / name).write_bytes(self.store.download(i))

    def push(self, rel, path, overwrite=False):
        parts = rel.split("/")
        fid = self.folder(parts[:-1], create=True)
        names = self.listing(fid)
        if parts[-1] not in names:
            names[parts[-1]] = self.store.create(fid, parts[-1], path.read_bytes())
        elif overwrite:
            self.store.update(names[parts[-1]], path.read_bytes())


def _push_all(tree, home, pushed):
    """先分片、再成品與報告、最後進度檔：中途被砍時，進度檔不會超前資料。"""
    files = sorted(p for p in home.rglob("*") if p.is_file() and p.suffix != ".tmp")
    for p in sorted(files, key=lambda p: (p.relative_to(home).parts[0] == "state", str(p))):
        rel = p.relative_to(home).as_posix()
        state = rel.startswith("state/")
        mark = (rel, p.stat().st_mtime_ns)
        if p.stat().st_size and mark not in pushed:
            tree.push(rel, p, overwrite=state)
            pushed.add(mark)


def _prepare(tree, home):
    """拉回進度檔，以及「還沒抓完」股票已上傳的分片；已發佈的股票放佔位檔避免重做。"""
    tree.pull("state", home)
    ledger = home / "state" / "ledger.sqlite"
    done = set()
    if ledger.exists():
        book = Ledger(ledger)
        rows = book.all()
        book.close()
        done = {r["stock_id"] for r in rows} - {r["stock_id"] for r in rows if r["status"] != "done"}
    audited_file = home / "state" / "audited.txt"
    audited = set(audited_file.read_text().split()) if audited_file.exists() else set()
    five = tree.folder(["5m"])
    published = {n.split(".")[0] for n in (tree.listing(five) if five else {}) if n.endswith(".sha256")}
    for sid in published:
        (home / "5m").mkdir(parents=True, exist_ok=True)
        for name in (f"{sid}.csv.gz", f"{sid}.csv.gz.sha256"):
            path = home / "5m" / name
            path.write_bytes(b"" if sid in audited else tree.store.download(tree.listing(five)[name]))
    raw = tree.folder(["raw"])
    for sid in (tree.listing(raw) if raw else {}):
        if not (sid in done and sid in published):  # 進度檔遺失時也能從分片救回，不必重抓
            tree.pull(f"raw/{sid}", home)


def run_remote(api, store, universe, work, contract_of, multiplier, sleep=time.sleep, now=taipei_now,
               log=print, **session_args):
    work = pathlib.Path(work)
    root = store.find_folder(ROOT) or store.mkdir(None, ROOT)
    top = Tree(store, root)
    test_id = top.folder(["驗證"])
    testing = test_id is None or PASS not in top.listing(test_id)
    mode_name = "驗證" if testing else "全市場"
    if testing:
        universe = [u for u in universe if u["stock_id"] in TEST_IDS]
    tree = Tree(store, top.folder([mode_name], create=True))
    home, local = work / "home", work / "local"
    home.mkdir(parents=True, exist_ok=True)
    _prepare(tree, home)
    # 下載回來的檔案視為已在雲端，不再上傳（state 有變動時 mtime 會不同）
    pushed = {(p.relative_to(home).as_posix(), p.stat().st_mtime_ns) for p in home.rglob("*") if p.is_file()}
    summary = run_session(api, universe, home, local, contract_of, multiplier, sleep=sleep, now=now, log=log,
                          on_checkpoint=lambda: _push_all(tree, home, pushed), **session_args)
    _push_all(tree, home, pushed)
    summary["mode"] = "test" if testing else "full"
    summary["passed"] = bool(testing and summary["tasks_left"] == 0
                             and summary.get("audited_symbol_days_with_data", 0) > 0)
    if summary["passed"]:
        mark = work / PASS
        mark.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        top.push(f"驗證/{PASS}", mark)
    return summary
