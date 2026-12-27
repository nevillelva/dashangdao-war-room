# -*- coding: utf-8 -*-
"""隔離驗證用：本機臨時 PostgreSQL（真的資料庫）＋最小查詢客戶端（PostgREST 的替身，不是 PostgREST）。

  · Cluster：用已安裝的 initdb／pg_ctl 起一個只聽 unix socket 的臨時庫，套用測試用 Supabase 角色與本倉庫 migration。
  · Client：把 supabase-py 的 table()/rpc() 用法轉成 SQL，經 psql 以 service_role（或指定角色）執行；每次呼叫一個交易，與 PostgREST 相同。
只給合成資料與隔離驗證使用，永遠不連正式庫。
"""
import glob
import json
import os
import secrets
import shutil
import subprocess
import tempfile
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
MIGRATION = os.path.join(REPO, "supabase_migration_r76_paper_ledger_guard.sql")
ROLLBACK = os.path.join(REPO, "supabase_migration_r76_paper_ledger_guard_rollback.sql")


def bindir():
    """已安裝的 PostgreSQL 伺服器程式目錄；沒有就回 None（不下載、不安裝）。"""
    if os.environ.get("R76_PG_BIN"):
        return os.environ["R76_PG_BIN"]
    found = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"), key=lambda p: int(p.split("/")[4]))
    return os.path.dirname(found[-1]) if found else None


class PgError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class Cluster:
    def __init__(self, migrate=True):
        self.bin = bindir()
        if not self.bin:
            raise RuntimeError("本機沒有 PostgreSQL 伺服器程式")
        self.dir = tempfile.mkdtemp(prefix="r76pg_", dir="/tmp")
        self.sock, self.data = self.dir, os.path.join(self.dir, "data")
        os.chmod(self.dir, 0o777)
        if os.getuid() == 0:                                  # initdb 不允許 root
            shutil.chown(self.dir, "postgres")
        self._run([f"{self.bin}/initdb", "-D", self.data, "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-locale", "-N"])
        self._run([f"{self.bin}/pg_ctl", "-D", self.data, "-w", "-l", os.path.join(self.dir, "log"),
                   "-o", f"-c listen_addresses='' -k {self.sock} -c fsync=off", "start"])
        self.sql(open(os.path.join(HERE, "schema.sql"), encoding="utf-8").read())
        if migrate:
            self.file(MIGRATION)

    def _run(self, cmd):
        if os.getuid() == 0:
            cmd = ["runuser", "-u", "postgres", "--", *cmd]
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, cwd="/tmp")
        if r.returncode:
            raise RuntimeError(r.stderr[-800:])

    def argv(self):
        return [f"{self.bin}/psql", "-h", self.sock, "-U", "postgres", "-d", "postgres", "-XqAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose"]

    def sql(self, text):
        r = subprocess.run(self.argv(), input=text, capture_output=True, text=True)
        if r.returncode:
            line = next((x for x in r.stderr.splitlines() if "ERROR:" in x), r.stderr[-300:])
            code, _, msg = line.partition("ERROR:")[2].strip().partition(": ")
            raise PgError(code, msg)
        return r.stdout

    def file(self, path):
        return self.sql(open(path, encoding="utf-8").read())

    def client(self, role="service_role"):
        return Client(self, role)

    def close(self):
        try:
            self._run([f"{self.bin}/pg_ctl", "-D", self.data, "-m", "immediate", "stop"])
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def lit(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    v = json.dumps(v, ensure_ascii=False, allow_nan=False) if isinstance(v, (dict, list)) else str(v)
    tag = "$q" + secrets.token_hex(6) + "$"
    return f"{tag}{v}{tag}"


def ident(n):
    if not n.replace("_", "").isalnum():
        raise ValueError("欄位名無效")
    return f'"{n}"'


class Client:
    def __init__(self, cluster, role):
        self.c, self.role = cluster, role

    def run(self, stmt):
        out = self.c.sql(f"begin;\nset local role {self.role};\n{stmt};\ncommit;\n").strip()
        return SimpleNamespace(data=json.loads(out) if out else None)

    def table(self, t):
        return Query(self, t)

    def rpc(self, name, params):
        args = ", ".join(f"{ident(k)} => {lit(v)}" for k, v in params.items())
        return SimpleNamespace(execute=lambda: self.run(f"select to_jsonb(public.{ident(name)}({args}))"))


class Query:
    def __init__(self, c, t, where=(), neg=False):
        self.c, self.t, self.where, self.cols, self.sort, self.lim, self.off = c, t, list(where), "*", [], None, 0
        self.mode, self.row, self.neg = "select", None, neg

    def _w(self, k, op, v):
        self.where.append(("not " if self.neg else "") + f"{ident(k)} {op} {v}")
        self.neg = False
        return self

    def select(self, cols="*", **_):
        self.cols = ", ".join(ident(x.strip()) for x in cols.split(",")) if cols != "*" else "*"
        return self

    def eq(self, k, v): return self._w(k, "=", lit(v))
    def lt(self, k, v): return self._w(k, "<", lit(v))
    def gt(self, k, v): return self._w(k, ">", lit(v))
    def lte(self, k, v): return self._w(k, "<=", lit(v))
    def gte(self, k, v): return self._w(k, ">=", lit(v))
    def like(self, k, v): return self._w(k, "like", lit(v))
    def in_(self, k, v): return self._w(k, "in", "(" + ", ".join(lit(x) for x in v) + ")")
    def overlaps(self, k, v): return self._w(k, "&&", "array[" + ", ".join(lit(x) for x in v) + "]::text[]")

    @property
    def not_(self):
        self.neg = True
        return self

    def order(self, k, desc=False):
        self.sort.append(ident(k) + (" desc" if desc else ""))
        return self

    def limit(self, n):
        self.lim = n
        return self

    def range(self, a, b):
        self.off, self.lim = a, b - a + 1
        return self

    def insert(self, r):
        self.mode, self.row = "insert", r
        return self

    def update(self, r):
        self.mode, self.row = "update", r
        return self

    def delete(self):
        self.mode = "delete"
        return self

    def execute(self):
        w = " where " + " and ".join(self.where) if self.where else ""
        t = f"public.{ident(self.t)}"
        if self.mode == "select":
            q = f"select {self.cols} from {t}{w}" + (" order by " + ", ".join(self.sort) if self.sort else "") + (f" limit {self.lim} offset {self.off}" if self.lim is not None else "")
        elif self.mode == "insert":
            q = f"insert into {t} ({', '.join(map(ident, self.row))}) values ({', '.join(map(lit, self.row.values()))}) returning *"
        elif self.mode == "update":
            q = f"update {t} set {', '.join(f'{ident(k)} = {lit(v)}' for k, v in self.row.items())}{w} returning *"
        else:
            q = f"delete from {t}{w} returning *"
        r = self.c.run(f"with q as ({q}) select coalesce(json_agg(q), '[]'::json) from q")
        return SimpleNamespace(data=r.data or [])
