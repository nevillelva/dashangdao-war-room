# -*- coding: utf-8 -*-
"""隔離驗證用：本機 Supabase 站（真的 PostgreSQL 17、PostgREST、storage-api、Kong），由 `supabase start` 啟動。

  · 只接受 127.0.0.1／localhost；其他主機一律拒絕，不可能碰到正式庫。
  · reset() 會清掉本機站 public 結構與測試 bucket 後，重建與正式庫相同的表、RLS、授權，再套用 migration。
  · 權杖以 Supabase CLI 本機站公開的預設 JWT 密鑰自簽（只在本機有效；自訂時用 R76_JWT_SECRET）。
"""
import base64
import hashlib
import hmac
import json
import os
import subprocess
import time
from urllib.parse import urlparse

import requests

import local_pg

URL = os.environ.get("R76_URL", "http://127.0.0.1:54321")
DSN = os.environ.get("R76_PSQL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")
SECRET = os.environ.get("R76_JWT_SECRET", "super-secret-jwt-token-with-at-least-32-characters-long")


def token(role, secret=None):
    b = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=")
    now = int(time.time())
    body = b(b'{"alg":"HS256","typ":"JWT"}') + b"." + b(json.dumps({"role": role, "iss": "supabase-demo", "iat": now, "exp": now + 7200}).encode())
    return (body + b"." + b(hmac.new((secret or SECRET).encode(), body, hashlib.sha256).digest())).decode()


class Stack:
    """與 local_pg.Cluster 同介面；client() 回傳真正的 supabase-py 用戶端。"""

    def __init__(self, migrate=True):
        for u in (URL, DSN):
            if urlparse(u).hostname not in ("127.0.0.1", "localhost"):
                raise SystemExit("只接受本機隔離環境，拒絕執行")
        self.url, self.key = URL, token("service_role")
        self.reset(migrate)

    def argv(self):
        return ["psql", DSN, "-XqAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose"]

    sql, file = local_pg.Cluster.sql, local_pg.Cluster.file

    def client(self, role="service_role"):
        from supabase import create_client
        c = create_client(self.url, token(role))
        c.c = self                                   # 測試清庫用
        return c

    def http(self, method, path, role="service_role", **k):
        t = token(role)
        return requests.request(method, self.url + path, headers={"apikey": t, "Authorization": f"Bearer {t}"}, timeout=30, **k)

    def drop_bucket(self, name):
        self.http("POST", f"/storage/v1/bucket/{name}/empty")
        self.http("DELETE", f"/storage/v1/bucket/{name}")

    def reset(self, migrate=True):
        for b in self.http("GET", "/storage/v1/bucket").json():
            self.drop_bucket(b["id"])
        self.sql("drop schema public cascade; create schema public;")
        self.file(os.path.join(local_pg.HERE, "schema.sql"))
        if migrate:
            self.file(local_pg.MIGRATION)
        self.sql("notify pgrst, 'reload schema'")
        for _ in range(60):
            r = self.http("GET", "/rest/v1/ui_selftest_reports?select=id&limit=1")
            q = self.http("POST", "/rest/v1/rpc/paper_ledger_base", json={"p_day": "2000-01-01"})
            if r.status_code == 200 and (q.status_code == 200) == migrate:
                return
            time.sleep(.5)
        raise RuntimeError(f"PostgREST 未就緒：{r.status_code} {q.status_code} {q.text[:200]}")

    def versions(self):
        out = {"PostgreSQL": self.sql("select version()").strip()}
        try:
            out["容器"] = subprocess.run(["docker", "ps", "--format", "{{.Image}}"], capture_output=True, text=True, timeout=20).stdout.split()
        except Exception:  # noqa: BLE001
            out["容器"] = "未知"
        return out

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
