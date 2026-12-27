#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三帳端到端流程（隔離環境專用，合成行情；永遠不碰正式庫）。

私有程式取得 → 固定版本核對 → seed → 預覽 → save → 同日重跑 → 封存 → 回讀 → 還原 → 再次推進。
每一步呼叫的都是正式程式本體（private_code.load、paper_daily.main、paper_ledger.*、bt_cache_store.SupabaseStorage）。

  python3 scripts/r76_isolated/paper_flow.py 收據.json                     本機 PostgreSQL＋psql 客戶端＋假 Storage（HTTP）
  python3 scripts/r76_isolated/paper_flow.py 收據.json --stack              真的 supabase-py → PostgREST → PostgreSQL 與 storage-api（見 stack.py，只接受本機）
  加 --world 檔案.py                                                         換成私有程式與其合成行情（檔案留在私有目錄，不進 repo）

時鐘是注入的（固定在合成交易日當晚）；本流程產生的帳本只證明程式行為，不是前瞻紀錄，也不可搬到正式庫。
"""
import argparse
import contextlib
import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import types
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [REPO, HERE]
import bt_cache_store  # noqa: E402
import fake_storage_server  # noqa: E402
import local_pg  # noqa: E402
import paper_daily as P  # noqa: E402
import paper_forward as F  # noqa: E402
import paper_ledger as L  # noqa: E402
import private_code  # noqa: E402

DAYS = ["2026-12-22", "2026-12-23", "2026-12-24"]
BUCKET = "db-archive"
LEDGER_ROWS = f"public.{P.TABLE} where summary like 'paper\\_daily:%'"


class SyntheticWorld:
    """公開版：私有模組用合成替身（只有介面，沒有任何訊號邏輯）。"""
    label = "合成替身模組（非私有程式）"
    pin = None                                   # None＝用 files() 自己的雜湊
    INPUTS = '''
import gzip, json
SEED_PATH = "paper_daily/seed-v1.json.gz"
class InputError(ValueError): pass
def build_seed(sb, store, token, **k):
    if store.get(SEED_PATH) is not None: raise InputError("種子已存在，不覆寫")
    data = gzip.compress(json.dumps({"symbols": ["1111", "2222"]}).encode(), mtime=0)
    store.ensure_bucket(); store.put(SEED_PATH, data)
    if store.get(SEED_PATH) != data: raise InputError("種子回讀校驗失敗")
    return {"symbols": 2, "bytes": len(data), "last": "2026-12-21"}
def from_sources(sb, day, store, token="", closed=(), **k):
    raw = store.get(SEED_PATH)
    if raw is None: raise InputError("私有種子不存在（需先建置一次）")
    syms = json.loads(gzip.decompress(raw))["symbols"]
    p = 100.0 + int(day[-2:]) / 10
    return {"date": day, "bars": {s: [p, p * 1.01, p * .99, p] for s in syms}, "prev_close": {}, "expected": syms, "sector": {s: s for s in syms},
            "signals": [{"symbol": s, "rule": "chuan", "score": 1.0, "gate": None, "near_high": True} for s in syms]}
'''

    def files(self):
        return {"paper_inputs.py": self.INPUTS}

    def prepare(self, sql, days):                # 需要的隔離庫資料
        pass

    def patch(self, inputs, days):               # 把外部行情來源換成合成資料
        pass


class LocalBackend:
    layers = {"資料庫": "真：本機 PostgreSQL（隔離、用完即刪）", "REST 層": "假：psql 客戶端替代 supabase-py＋PostgREST",
              "Storage 服務": "假：本機 HTTP 替身", "Storage 客戶端": "真：bt_cache_store.SupabaseStorage"}

    def __init__(self):
        self.pg, self.srv = local_pg.Cluster(), fake_storage_server.start()
        self.url, self.key = self.srv.url, self.srv.key
        self.sql, self.anon = self.pg.sql, lambda: self.pg.client("anon")

    def create_client(self, url, key):
        assert (url, key) == (self.url, self.key)
        return self.pg.client()

    def close(self):
        self.pg.close(); self.srv.shutdown()


class StackBackend:
    layers = {"資料庫": "真：Supabase 本機站 PostgreSQL 17（隔離）", "REST 層": "真：supabase-py → Kong → PostgREST", "Storage 服務": "真：Supabase storage-api（私有 bucket）", "Storage 客戶端": "真：bt_cache_store.SupabaseStorage"}

    def __init__(self):
        import stack
        from supabase import create_client
        self.pg = stack.Stack()                      # 每次重建空的隔離結構；只接受本機
        self.url, self.key, self.sql, self.create_client = self.pg.url, self.pg.key, self.pg.sql, create_client

    def close(self):
        pass


class LostReply:
    """資料庫已寫入成功、回應卻沒送達：讓 paper_ledger_put 執行完才斷線。"""

    def __init__(self, sb):
        self.sb = sb

    def __getattr__(self, k):
        return getattr(self.sb, k)

    def rpc(self, name, params):
        q = self.sb.rpc(name, params)
        if name != "paper_ledger_put":
            return q

        def execute():
            q.execute()
            raise ConnectionError("模擬：寫入後斷線")
        return types.SimpleNamespace(execute=execute)


def clock(day):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(day + "T23:30:00+08:00").astimezone(tz)
    return Fixed


class Flow:
    def __init__(self, backend, world):
        self.b, self.w, self.steps = backend, world, []

    def note(self, name, ok, **detail):
        self.steps.append({"步驟": name, "結果": "通過" if ok else "失敗", **detail})
        print(("通過" if ok else "失敗"), name, json.dumps(detail, ensure_ascii=False, default=str))
        if not ok:
            raise SystemExit(f"流程中止於：{name}")

    def daily(self, day, client=None, **env):
        """呼叫真正的 paper_daily.main()；回傳 (結束碼, 公開日誌)。"""
        base = {"SUPABASE_URL": self.b.url, "SUPABASE_KEY": self.b.key, "REVIEW_DAY": day, "FORWARD_AUTO": "1", "GITHUB_RUN_ID": "isolated"}
        drop = ("REVIEW_WRITE", "REVIEW_ARCHIVE", "FORWARD_ACTIVATION", "FORWARD_CLOSED", "FORWARD_INPUT", "REVIEW_OUT", "DB_ARCHIVE_BUCKET", "SUPABASE_STORAGE_KEY", "FINMIND_TOKEN")
        saved, mod, dt = dict(os.environ), sys.modules.get("supabase"), P.datetime
        for k in drop:
            os.environ.pop(k, None)
        os.environ.update(base, **env)
        sys.modules["supabase"] = types.SimpleNamespace(create_client=client or self.b.create_client)
        P.datetime = clock(day)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = P.main()
        finally:
            os.environ.clear(); os.environ.update(saved)
            P.datetime = dt
            sys.modules.pop("supabase") if mod is None else sys.modules.__setitem__("supabase", mod)
        return rc, buf.getvalue().strip().splitlines()

    def rows(self):
        out = self.b.sql(f"select summary, id, ledger_rev, md5(report::text), report #>> '{{前瞻,狀態}}' from {LEDGER_ROWS} order by summary")
        return [r.split("|") for r in out.split()] if out.strip() else []

    def run(self):
        sql, days = self.b.sql, DAYS
        sb = self.b.create_client(self.b.url, self.b.key)
        store = bt_cache_store.SupabaseStorage(self.b.url, self.b.key, BUCKET)
        # 1–2 私有程式與固定版本
        digest, row = private_code.pack(self.w.files())
        pin = self.w.pin or digest
        for _ in range(2):
            sql(private_code._sql(row))
        n = int(sql(f"select count(*) from public.{P.TABLE} where summary like 'private\\_code:%'"))
        self.note("私有程式上傳兩次只有一列", n == 1, 列數=n, 程式=self.w.label)
        self.note("固定版本核對", digest == pin, 固定雜湊=pin, 實際雜湊=digest, 等於repo內PIN=digest == private_code.PIN)
        private_code.PIN = pin
        bad = copy.deepcopy(row); bad["report"]["gz_b64"] = private_code.pack({"paper_inputs.py": "X = 1\n"})[1]["report"]["gz_b64"]
        sql(f"update public.{P.TABLE} set report = {local_pg.lit(bad['report'])}::jsonb where summary = '{row['summary']}'")
        try:
            private_code.load(sb, pin); refused = ""
        except private_code.PrivateCodeError as e:
            refused = str(e)
        sql(f"update public.{P.TABLE} set report = {local_pg.lit(row['report'])}::jsonb where summary = '{row['summary']}'")
        self.note("內容被改就拒絕載入", "雜湊不符" in refused, 訊息=refused)
        private_code.load(sb, pin)
        import paper_inputs
        self.note("由資料庫取回並載入", os.path.basename(os.path.dirname(paper_inputs.__file__)).startswith("private_code_"))
        # 3 種子
        self.w.prepare(sql, days); self.w.patch(paper_inputs, days)
        rc, log = self.daily(days[0], REVIEW_WRITE="1", REVIEW_ARCHIVE="1", FORWARD_ACTIVATION=days[0])
        self.note("私有 bucket 不存在：視為設定錯誤，整次中止不寫入", rc == 1 and not self.rows(), 結束碼=rc, 日誌=log)
        store.ensure_bucket(); store.ensure_bucket()
        rc, log = self.daily(days[0], REVIEW_WRITE="1", REVIEW_ARCHIVE="1", FORWARD_ACTIVATION=days[0])
        r0 = P.load_report(sb, days[0])
        self.note("沒有種子時不推進、不登記啟用日", rc == 2 and not (r0 or {}).get("前瞻", {}).get("帳"), 結束碼=rc, 日誌=log)
        seed = paper_inputs.build_seed(sb, store, "")
        try:
            paper_inputs.build_seed(sb, store, ""); again = ""
        except paper_inputs.InputError as e:
            again = str(e)
        self.note("種子建一次、不可覆寫", "不覆寫" in again, 種子=seed)
        # 4 預覽
        before = self.rows()
        rc, log = self.daily(days[0], FORWARD_ACTIVATION=days[0])
        self.note("預覽不寫入", rc == 0 and self.rows() == before, 結束碼=rc, 日誌=log, 寫入列數=len(self.rows()) - len(before))
        # 5–6 寫入與重跑
        rc, log = self.daily(days[0], client=lambda u, k: LostReply(self.b.create_client(u, k)), REVIEW_WRITE="1", REVIEW_ARCHIVE="1", FORWARD_ACTIVATION=days[0])
        lost = self.rows()
        self.note("寫入成功但回應遺失：該次回報失敗", rc == 1 and len(lost) == 1 and lost[0][4] == F.ADVANCED, 結束碼=rc, 日誌=log, 列=lost)
        if isinstance(self.b, StackBackend):
            limit = lambda n: self.b.pg.http("PUT", f"/storage/v1/bucket/{BUCKET}", json={"public": False, "file_size_limit": n}).raise_for_status()
            limit(1)
            rc, log = self.daily(days[0], REVIEW_WRITE="1", REVIEW_ARCHIVE="1")
            limit(None)
            self.note("真 Storage 拒收上傳：回報失敗，帳本已寫入且不受影響", rc == 1 and self.rows() == lost and not store.list("paper_daily/" + days[0]), 結束碼=rc, 日誌=log)
        rc, log = self.daily(days[0], REVIEW_WRITE="1", FORWARD_ACTIVATION=days[0])
        first = self.rows()
        self.note("失敗後續跑首日：仍是同一列、不重複累加", rc == 0 and first == lost and len(first) == 1 and first[0][4] == F.ADVANCED, 結束碼=rc, 日誌=log, 列=first)
        # 7 封存在寫入後才失敗 → 重跑補上
        rc, log = self.daily(days[0], REVIEW_WRITE="1", REVIEW_ARCHIVE="1")
        self.note("同日重跑：同一列、版次與內容不變，並補上缺少的封存", rc == 0 and self.rows() == first and any(x.startswith("封存 ") for x in log), 結束碼=rc, 日誌=log, 列=self.rows())
        rc, log = self.daily(days[1], REVIEW_WRITE="1", REVIEW_ARCHIVE="1")
        two = self.rows()
        self.note("推進次日", rc == 0 and [r[4] for r in two] == [F.ADVANCED] * 2, 結束碼=rc, 日誌=log, 列=two)
        paths = [F.archive_path(P.load_report(sb, d)) for d in days[:2]]
        self.note("封存回讀與資料庫一致", [F.restore(store, p) for p in paths] == [P.load_report(sb, d) for d in days[:2]], 路徑=paths)
        try:
            L.restore_row(sb, store, paths[0]); why = "unchanged"
            old = copy.deepcopy(F.restore(store, paths[0])); old["說明"] = "較舊的同日版本"
            L.restore_row(sb, store, F.archive(store, old)["path"])
        except L.LedgerConflict as e:
            why = e.reason
        self.note("舊封存不能覆蓋較新帳本", why == "same_day_exists" and self.rows() == two, 原因=why)
        if isinstance(self.b, StackBackend):
            for role in ("anon", "authenticated"):
                code = {k: self.b.pg.http(*q, role=role).status_code for k, q in {
                    "讀帳本表": ("GET", f"/rest/v1/{P.TABLE}?select=summary"), "公開網址": ("GET", f"/storage/v1/object/public/{BUCKET}/{paths[0]}"),
                    "登入網址": ("GET", f"/storage/v1/object/authenticated/{BUCKET}/{paths[0]}")}.items()}
                code["呼叫寫入函式"] = self.b.pg.http("POST", "/rest/v1/rpc/paper_ledger_put", role=role, json={"p_day": days[0], "p_report": {}, "p_run_id": "x", "p_mode": "save"}).status_code
                seen = self.b.pg.http("POST", f"/storage/v1/object/list/{BUCKET}", role=role, json={"prefix": "paper_daily", "limit": 10}).json()
                self.note(f"{role} 讀不到帳本與封存、不能寫入", min(code.values()) >= 400 and not (seen if isinstance(seen, list) else []), HTTP狀態=code, 可列出物件=seen)
            meta = self.b.pg.http("GET", f"/storage/v1/bucket/{BUCKET}").json()
            self.note("bucket 為私有", meta.get("public") is False, 設定={k: meta.get(k) for k in ("id", "public", "file_size_limit")})
        # 8 資料庫遺失 → 還原 → 再推進
        sql(f"set session_replication_role = replica; delete from {LEDGER_ROWS}")
        gone = len(self.rows())
        out = L.restore_chain(sb, store, head=paths[1])
        self.note("由私有封存還原", gone == 0 and [(r[0], r[3]) for r in self.rows()][1] == (two[1][0], two[1][3]), 還原=out["restored"], 還原後=self.rows(),
                  備註="首日有刻意放入的同輸入檢討版本，帳本內容相同")
        same = P.load_report(sb, days[0])["前瞻"] == F.restore(store, paths[0])["前瞻"]
        self.note("還原後首日帳本相同", same)
        rc, log = self.daily(days[2], REVIEW_WRITE="1", REVIEW_ARCHIVE="1")
        sec = P.load_report(sb, days[2])["前瞻"]
        cum = [x["date"] for x in sec["帳"]["base"]["days"]]
        self.note("還原後再次推進，累積紀錄連續", rc == 0 and cum == days and len(self.rows()) == 3, 結束碼=rc, 日誌=log, 累積日=cum,
                  三帳平倉數={k: v["已平倉"] for k, v in sec["彙總"].items()}, 列=self.rows())
        return self.steps


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out"); ap.add_argument("--stack", action="store_true"); ap.add_argument("--world")
    a = ap.parse_args(argv)
    world = SyntheticWorld()
    if a.world:
        spec = importlib.util.spec_from_file_location("r76_world", a.world)
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        world = m.World()
    b = StackBackend() if a.stack else LocalBackend()
    f, ok = Flow(b, world), False
    pin = private_code.PIN
    try:
        f.run(); ok = True
    finally:
        private_code.PIN = pin
        rec = {"說明": "隔離環境、合成行情、注入時鐘；不是前瞻紀錄", "產生時間": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "commit": subprocess.run(["git", "-C", REPO, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
               "未提交變更": bool(subprocess.run(["git", "-C", REPO, "status", "--porcelain", "-uno"], capture_output=True, text=True).stdout.strip()),
               "元件": {**b.layers, "私有程式": world.label, "行情": "合成"}, "資料庫版本": b.pg.versions() if a.stack else b.sql("select version()").strip(), "全部通過": ok, "步驟": f.steps}
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False, indent=1, default=str)
        b.close()
    print(f"✅ {len(f.steps)} 步通過")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
