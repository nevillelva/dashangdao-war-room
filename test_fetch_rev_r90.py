"""fetch_rev_r90 離線測試（合成資料、假 HTTP、假儲存）。python3 test_fetch_rev_r90.py"""
import base64
import hashlib
import json
import zlib

import fetch_rev_r90 as F

FAIL = []


def check(name, cond, extra=""):
    if cond:
        print("✅", name)
    else:
        FAIL.append(name)
        print("❌", name, extra)


def row(sym, y, m, rev, date=None):
    return {"stock_id": sym, "revenue_year": y, "revenue_month": m, "revenue": rev,
            "date": date or f"{y + (m == 12)}-{m % 12 + 1:02d}-01"}


S, E = "2018-01-01", "2026-12-31"

# ---- 驗證
st, out = F.validate("1101", [row("1101", 2020, 2, 20), row("1101", 2020, 1, 10), row("1101", 2020, 1, 10)], S, E)
check("正常資料排序且去除完全重複", st == "ok" and [r[:3] for r in out] == [[2020, 1, 10], [2020, 2, 20]], (st, out))
check("代號不符就拒絕", F.validate("1101", [row("9999", 2020, 1, 1)], S, E)[0] == "reject")
check("同月營收互相矛盾就拒絕", F.validate("1101", [row("1101", 2020, 1, 1), row("1101", 2020, 1, 2)], S, E)[0] == "reject")
check("負營收拒絕", F.validate("1101", [row("1101", 2020, 1, -5)], S, E)[0] == "reject")
check("月份超出範圍拒絕", F.validate("1101", [row("1101", 2020, 13, 5, "2020-02-01")], S, E)[0] == "reject")
check("日期超出範圍拒絕", F.validate("1101", [row("1101", 2020, 1, 5, "2030-01-01")], S, E)[0] == "reject")
check("缺值拒絕", F.validate("1101", [row("1101", 2020, 1, None)], S, E)[0] == "reject")
check("空回應記為 empty，不算失敗", F.validate("1101", [], S, E) == ("empty", []))


# ---- 執行流程
class Store:
    def __init__(self, control, parts=None):
        self.control, self.parts = control, list(parts or [])

    def read_control(self):
        return self.control

    def read_metas(self):
        return [p["meta"] for p in self.parts]

    def write(self, part, meta, payload):
        assert part == len(self.parts), "part 必須連號，不覆蓋"
        self.parts.append({"meta": meta, "payload": payload})


class Clock:
    def __init__(self):
        self.t, self.slept = 0.0, []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def ok(sym):
    return 200, {"status": 200, "data": [row(sym, 2020, 1, 100)]}


syms = [str(1000 + i) for i in range(7)]
ctrl = {"symbols": syms, "start": S, "end": E}

calls = []
st_ = Store(ctrl)
ck = Clock()


def http(sym, start):
    calls.append((sym, ck.now()))
    if sym == "1002":
        return 200, {"status": 200, "data": []}
    if sym == "1003":
        return 200, {"status": 200, "data": [row("XXXX", 2020, 1, 1)]}
    return ok(sym)


res = F.run(st_, http, ck.sleep, ck.now, batch=3, interval=8.0, max_seconds=10000)
check("全部處理完", res["state"] == "complete" and res["ok"] == 5 and res["empty"] == 1 and res["rejected"] == 1, res)
check("分 3 批寫入", len(st_.parts) == 3 and [len(p["meta"]["symbols"]) + len(p["meta"]["empty"]) + len(p["meta"]["rejected"]) for p in st_.parts] == [3, 3, 1])
check("請求間隔不小於 8 秒（≤450 次/小時）", min(b[1] - a[1] for a, b in zip(calls, calls[1:])) >= 8.0)
p0 = st_.parts[0]
raw = zlib.decompress(base64.b64decode(p0["payload"]))
check("內容可解壓且雜湊一致", hashlib.sha256(raw).hexdigest() == p0["meta"]["sha256"] and set(json.loads(raw)) == {"1000", "1001"})

# 續抓：已處理過（含 empty/rejected）不再請求
calls.clear()
st2 = Store(ctrl, st_.parts[:1])
res = F.run(st2, http, ck.sleep, ck.now, batch=3, interval=8.0, max_seconds=10000)
check("續抓只打剩下的", [c[0] for c in calls] == ["1003", "1004", "1005", "1006"] and res["state"] == "complete", [c[0] for c in calls])

# 402：等待後重試同一檔，不跳過、不換 token
seq = {"n": 0}


def limited(sym, start):
    seq["n"] += 1
    return (402, None) if seq["n"] == 1 else ok(sym)


ck = Clock()
st3 = Store({"symbols": ["1101"], "start": S, "end": E})
res = F.run(st3, limited, ck.sleep, ck.now, batch=3, interval=8.0, max_seconds=10000)
check("402 等 10 分鐘再試同一檔", res["ok"] == 1 and 600 in ck.slept and seq["n"] == 2, (res, ck.slept))

# 一直 402：停止並保留已抓到的
ck = Clock()
st4 = Store({"symbols": ["1101", "1102"], "start": S, "end": E})
res = F.run(st4, lambda s, d: ok(s) if s == "1101" else (402, None), ck.sleep, ck.now, batch=50, interval=8.0, max_seconds=100000)
check("持續限流就停，已抓的仍寫入", res["state"] == "rate_limited" and st4.parts and st4.parts[0]["meta"]["symbols"] == ["1101"], res)

# 其他錯誤：重試 3 次後停
ck = Clock()
n = {"c": 0}


def broken(sym, start):
    n["c"] += 1
    return 500, None


res = F.run(Store({"symbols": ["1101"], "start": S, "end": E}), broken, ck.sleep, ck.now, batch=3, interval=8.0, max_seconds=10000)
check("HTTP 500 重試 3 次後停", res["state"] == "provider_http_500" and n["c"] == 4, (res, n))

# 時間預算
ck = Clock()
st5 = Store(ctrl)
res = F.run(st5, lambda s, d: ok(s), ck.sleep, ck.now, batch=50, interval=8.0, max_seconds=20)
check("超過時間預算就收尾寫入", res["state"] == "time_budget" and 0 < res["ok"] < 7 and len(st5.parts) == 1, res)

# ---- 儲存層：閒置連線會被雲端網路切斷（run 53291423381 在第一次寫入逾時）
class Resp:
    def __init__(self, code, body=None):
        self.status_code, self.ok, self._b = code, code < 300, body

    def json(self):
        return self._b

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


def make_send(script, log):
    def send(method, url, **kw):
        log.append((method, kw))
        x = script.pop(0)
        if isinstance(x, Exception):
            raise x
        return x
    return send


import requests

log = []
store = F.SupabaseStore("https://x.invalid", "k", send=make_send([requests.exceptions.ReadTimeout(), Resp(201)], log), sleep=lambda s: None)
store.write(0, {"sha256": "aa"}, "p")
check("寫入逾時會重試", [m for m, _ in log] == ["POST", "POST"])
check("每次都要求不重用連線", all(k["headers"].get("Connection") == "close" for _, k in log))

log = []
store = F.SupabaseStore("https://x.invalid", "k", send=make_send([requests.exceptions.ReadTimeout(), Resp(409), Resp(200, [{"meta": {"sha256": "aa"}}])], log), sleep=lambda s: None)
store.write(0, {"sha256": "aa"}, "p")
check("前次其實已寫入（409）且雜湊相同視為成功", [m for m, _ in log] == ["POST", "POST", "GET"])

log = []
store = F.SupabaseStore("https://x.invalid", "k", send=make_send([Resp(409), Resp(200, [{"meta": {"sha256": "bb"}}])], log), sleep=lambda s: None)
try:
    store.write(0, {"sha256": "aa"}, "p")
    check("雜湊不同不得視為成功", False)
except RuntimeError:
    check("雜湊不同不得視為成功", True)

log = []
store = F.SupabaseStore("https://x.invalid", "k", send=make_send([requests.exceptions.ConnectionError()] * 5, log), sleep=lambda s: None)
try:
    store.write(0, {"sha256": "aa"}, "p")
    check("一直失敗要丟錯", False)
except RuntimeError:
    check("一直失敗要丟錯", len(log) == 5)

print("失敗", len(FAIL))
raise SystemExit(1 if FAIL else 0)
