# -*- coding: utf-8 -*-
"""【假服務】本機 HTTP 版 Storage 替身：讓真正的 bt_cache_store.SupabaseStorage 走完整 HTTP 路徑。

回應格式照正式站實測過的行為（重複 bucket 與找不到物件都回 HTTP 400，本文帶 statusCode）。
它不是 Supabase Storage；真元件驗證用 stack.py（同一組流程加 --stack）。
"""
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self):
        s = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Authorization") != f"Bearer {s.key}":
            return self.reply(400, {"statusCode": "403", "error": "Unauthorized"})
        p = self.path.removeprefix("/storage/v1/")
        if self.command == "POST" and p == "bucket":
            name = json.loads(body)["name"]
            if name in s.buckets:
                return self.reply(400, {"statusCode": "409", "error": "Duplicate", "message": "The resource already exists"})
            s.buckets[name] = {}
            return self.reply(200, {"name": name})
        if self.command == "POST" and p.startswith("object/list/"):
            objs, q = s.buckets.get(p.split("/", 2)[2], {}), json.loads(body)
            pre = q["prefix"].rstrip("/") + "/"
            out = {}
            for k, (_, at) in objs.items():
                if k.startswith(pre):
                    head, sep, _rest = k[len(pre):].partition("/")
                    out[head] = {"name": head, "id": None if sep else "x", "created_at": None if sep else at}
            rows = [out[k] for k in sorted(out)]
            return self.reply(200, rows[q.get("offset", 0):q.get("offset", 0) + q.get("limit", 100)])
        if self.command == "POST" and p.startswith("object/"):
            bucket, _, key = p[7:].partition("/")
            if bucket not in s.buckets:
                return self.reply(400, {"statusCode": "404", "error": "Bucket not found"})
            s.buckets[bucket][key] = (body, datetime.now(timezone.utc).isoformat())
            return self.reply(200, {"Key": f"{bucket}/{key}"})
        if self.command == "GET" and p.startswith("object/authenticated/"):
            bucket, _, key = p[21:].partition("/")
            if bucket not in s.buckets:
                return self.reply(400, {"statusCode": "404", "error": "Bucket not found", "code": "NoSuchBucket"})
            hit = s.buckets.get(bucket, {}).get(key)
            return self.reply(200, hit[0], "application/octet-stream") if hit else self.reply(400, {"statusCode": "404", "error": "not_found"})
        return self.reply(404, {})

    do_POST = do_GET = handle_any


def start(key="isolated-test-key", port=0):
    s = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    s.daemon_threads, s.key, s.buckets = True, key, {}
    threading.Thread(target=s.serve_forever, daemon=True).start()
    s.url = f"http://127.0.0.1:{s.server_address[1]}"
    return s
