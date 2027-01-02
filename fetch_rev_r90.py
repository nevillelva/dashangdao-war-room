"""研究用：逐檔抓 FinMind 月營收，寫入私有表 bt_dataset（不碰任何正式資料表）。

股票清單與期間放在私有控制列 set_name='r90_rev_control'（不放公開 repo）。
節流 8 秒一次（≤450 次/小時），只用一組 token；限流就等，不換帳號。可中斷續抓。公開日誌只印數量。
"""
import base64
import datetime
import hashlib
import json
import math
import os
import time
import zlib

CONTROL_SET = "r90_rev_control"
OUT_SET = "r90_rev"
API = "https://api.finmindtrade.com/api/v4/data"
LIMIT_CODES = (402, 429)


def validate(sym, rows, start, end):
    """回傳 ('ok'|'empty'|'reject', [[年, 月, 營收, 公布日期], ...] 或原因)。"""
    if not rows:
        return "empty", []
    seen = {}
    for x in rows:
        try:
            if str(x["stock_id"]) != sym:
                return "reject", "symbol_mismatch"
            date = str(x["date"])[:10]
            datetime.date.fromisoformat(date)
            y, m = int(x["revenue_year"]), int(x["revenue_month"])
            rev = float(x["revenue"])
        except (KeyError, TypeError, ValueError):
            return "reject", "bad_field"
        if not start <= date <= end:
            return "reject", "date_out_of_range"
        if not (2000 <= y <= int(end[:4]) and 1 <= m <= 12):
            return "reject", "period_out_of_range"
        if not math.isfinite(rev) or rev < 0:
            return "reject", "bad_revenue"
        if (y, m) in seen and seen[(y, m)][2] != rev:
            return "reject", "conflicting_duplicate"
        seen[(y, m)] = [y, m, int(rev), date]
    return "ok", [seen[k] for k in sorted(seen)]


def run(store, http, sleep, now, batch=50, interval=8.0, max_seconds=19800):
    """http(sym, start) -> (status_code, json 或 None)。回傳只含數量與狀態的摘要。"""
    ctrl = store.read_control()
    start, end = ctrl["start"], ctrl["end"]
    metas = store.read_metas()
    done = set()
    for m in metas:
        done.update(m.get("symbols", []), m.get("empty", []), m.get("rejected", {}))
    todo = [s for s in ctrl["symbols"] if s not in done]
    part = len(metas)
    buf, empty, rejected = {}, [], {}
    total = {"ok": 0, "empty": 0, "rejected": 0}
    t0, last = now(), None

    def flush():
        nonlocal part, buf, empty, rejected
        if not (buf or empty or rejected):
            return
        raw = json.dumps(buf, separators=(",", ":")).encode()
        meta = {"format": "r90-rev-batch", "symbols": list(buf), "empty": empty, "rejected": rejected,
                "rows": sum(len(v) for v in buf.values()), "sha256": hashlib.sha256(raw).hexdigest(),
                "start": start, "end": end, "source": API + "?dataset=TaiwanStockMonthRevenue",
                "retrieved_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        store.write(part, meta, base64.b64encode(zlib.compress(raw, 9)).decode())
        part += 1
        total["ok"] += len(buf)
        total["empty"] += len(empty)
        total["rejected"] += len(rejected)
        buf, empty, rejected = {}, [], {}

    def finish(state):
        flush()
        return dict(total, state=state, todo=len(todo))

    for sym in todo:
        limited = errors = 0
        while True:
            if now() - t0 >= max_seconds:
                return finish("time_budget")
            if last is not None and now() - last < interval:
                sleep(interval - (now() - last))
            last = now()
            code, js = http(sym, start)
            if code == 200 and isinstance(js, dict) and js.get("status") == 200:
                break
            if code in LIMIT_CODES:
                limited += 1
                if limited > 8:
                    return finish("rate_limited")
                sleep(600)
                continue
            errors += 1
            if errors > 3:
                return finish("provider_http_%s" % code)
            sleep(30)
        state, out = validate(sym, js.get("data") or [], start, end)
        if state == "ok":
            buf[sym] = out
        elif state == "empty":
            empty.append(sym)
        else:
            rejected[sym] = out
        if len(buf) + len(empty) + len(rejected) >= batch:
            flush()
    return finish("complete")


class SupabaseStore:
    """每次請求都開新連線：抓資料時兩次寫入相隔數分鐘，閒置連線會被雲端網路靜默切斷。"""

    def __init__(self, url, key, send=None, sleep=time.sleep):
        import requests
        self.url = url.rstrip("/") + "/rest/v1/bt_dataset"
        self.headers = {"apikey": key, "Authorization": "Bearer " + key,
                        "Content-Type": "application/json", "Connection": "close"}
        self._send, self._sleep = send or requests.request, sleep
        self._errors = (requests.exceptions.Timeout, requests.exceptions.ConnectionError)

    def _call(self, method, **kw):
        for attempt in range(5):
            try:
                r = self._send(method, self.url, headers=self.headers, timeout=60, **kw)
            except self._errors:
                r = None
            if r is not None and r.status_code < 500:
                return r
            self._sleep(10 * (attempt + 1))
        raise RuntimeError("private store unreachable")

    def _get(self, params):
        r = self._call("GET", params=params)
        r.raise_for_status()
        return r.json()

    def read_control(self):
        return self._get({"set_name": "eq." + CONTROL_SET, "part": "eq.0", "select": "meta"})[0]["meta"]

    def read_metas(self):
        return [x["meta"] for x in self._get({"set_name": "eq." + OUT_SET, "select": "part,meta", "order": "part"})]

    def write(self, part, meta, payload):
        r = self._call("POST", json={"set_name": OUT_SET, "part": part, "meta": meta, "payload": payload})
        if r.ok:
            return
        if r.status_code == 409:   # 前次逾時但其實已寫入：只有內容雜湊相同才算成功
            got = self._get({"set_name": "eq." + OUT_SET, "part": "eq.%d" % part, "select": "meta"})
            if got and got[0]["meta"].get("sha256") == meta.get("sha256"):
                return
        raise RuntimeError("private write failed HTTP %s" % r.status_code)


def main():
    import requests
    tokens = [t.strip() for t in os.environ.get("FINMIND_TOKEN", "").split(",") if t.strip()]
    if not tokens:
        raise SystemExit("FINMIND_TOKEN missing")
    token = tokens[0]

    def http(sym, start):
        try:
            r = requests.get(API, params={"dataset": "TaiwanStockMonthRevenue", "data_id": sym,
                                          "start_date": start, "token": token}, timeout=60)
        except requests.RequestException:
            return 0, None
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    res = run(SupabaseStore(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"]), http, time.sleep, time.monotonic)
    print("r90 月營收：本次成功 %(ok)d、無資料 %(empty)d、驗證退回 %(rejected)d、待抓 %(todo)d、狀態 %(state)s" % res)
    return 0 if res["state"] in ("complete", "time_budget") else 2


if __name__ == "__main__":
    raise SystemExit(main())
