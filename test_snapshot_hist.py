"""【R74-B】歷史日收盤抓取階段（FinMind → 私有暫存 bt_dataset）。合成資料、假 Supabase、假 HTTP；不連網。"""
import os
import sys

import snapshot_hist as sh

fails = []


def check(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)
    if not cond:
        fails.append(name)


class R:
    def __init__(self, d): self.data = d


class Q:
    def __init__(self, db, name):
        self.db, self.name, self.t = db, name, db.setdefault(name, [])
        self.f, self.rng, self.up, self.kw = [], None, None, {}
    def select(self, *_a, **_k): return self
    def eq(self, k, v): self.f.append((k, v)); return self
    def order(self, *_a, **_k): return self
    def range(self, a, b): self.rng = (a, b); return self
    def upsert(self, rows, **kw): self.up, self.kw = rows, kw; return self
    def execute(self):
        if self.up is not None:
            assert self.name == "bt_dataset", "只能寫私有暫存"
            assert self.kw.get("ignore_duplicates") is True and self.kw.get("on_conflict") == "set_name,part", "不得覆蓋"
            have = {(r["set_name"], r["part"]) for r in self.t}
            self.t.extend(dict(r) for r in self.up if (r["set_name"], r["part"]) not in have)
            return R([])
        rows = [x for x in self.t if all(x.get(k) == v for k, v in self.f)]
        return R(rows[self.rng[0]: self.rng[1] + 1] if self.rng else rows)


class SB:
    def __init__(self, db): self.db = db
    def table(self, n): return Q(self.db, n)


D, P = "2026-12-02", "2026-12-01"
LISTED, OTC = ["1101", "1102", "1103"], ["3001", "3002"]


def db(extra=None):
    d = {"bt_dataset": [{"set_name": sh.CONTROL_SET, "part": 0, "payload": "",
                         "meta": {"date": D, "prev_date": P, "listed": LISTED, "otc": OTC}}],
         "twse_market_snapshot": [{"trade_date": D, "symbol": "1103", "close_price": 50.0}],
         "official_open_data": []}
    d.update(extra or {})
    return d


def bar(sym, date, close=100.0, **kw):
    r = {"date": date, "stock_id": sym, "open": close, "max": close, "min": close, "close": close, "spread": 0,
         "Trading_Volume": 2000, "Trading_money": int(close * 2000)}
    r.update(kw)
    return r


def http(bars=None, status=200, calls=None):
    def get(sym, start, end):
        if calls is not None:
            calls.append((sym, start, end))
        if status != 200:
            return status, None
        if bars and sym in bars:
            return 200, bars[sym]
        return 200, [bar(sym, P), bar(sym, D, 101.0)]
    return get


def staged(d):
    return {r["meta"]["symbol"]: r["meta"] for r in d["bt_dataset"] if r["set_name"] == sh.SET_PREFIX + D}


nosleep = lambda _s: None
# 乾跑預設：不寫入、只抽樣
d, calls = db(), []
r = sh.run(SB(d), http(calls=calls), sleep=nosleep, sample=2)
check("乾跑預設：不寫任何列、只抽樣 2 次", r["status"] == "dry" and not staged(d) and len(calls) == 2 and r["valid"] == 2)
check("目標扣掉正式表已有收盤者", r["targets"] == 4)
# 寫入暫存
d, calls = db(), []
r = sh.run(SB(d), http(calls=calls), dry=False, sleep=nosleep)
s = staged(d)
check("寫入：4 檔進暫存、市場別正確、正式表不動",
      r["status"] == "complete" and sorted(s) == ["1101", "1102", "3001", "3002"] and s["3001"]["market"] == "otc"
      and s["1101"]["market"] == "listed" and len(d["twse_market_snapshot"]) == 1 and not d["official_open_data"])
check("列內容：日期、價量、前收、來源", s["1101"]["date"] == D and s["1101"]["close"] == 101.0 and s["1101"]["volume"] == 2000
      and s["1101"]["prev_close"] == 100.0 and s["1101"]["source"] == "FinMind TaiwanStockPrice" and s["1101"]["state"] == "ok")
check("查詢區間＝前一交易日～目標日", calls[0][1:] == (P, D))
# 續跑不重抓
calls = []
r = sh.run(SB(d), http(calls=calls), dry=False, sleep=nosleep)
check("續跑：已暫存者不再請求", r["status"] == "complete" and not calls and r["targets"] == 0)
# 分批上限
d, calls = db(), []
r = sh.run(SB(d), http(calls=calls), dry=False, max_requests=3, sleep=nosleep)
check("分批：達上限停在 3 次、回報剩 1", r["status"] == "partial" and len(calls) == 3 and r["remaining"] == 1 and len(staged(d)) == 3)
# 限速
d, slept = db(), []
sh.run(SB(d), http(), dry=False, sleep=slept.append, interval=1.5)
check("限速：每次請求間隔", slept.count(1.5) >= 3)
# 驗證不過
d = db()
r = sh.run(SB(d), http(bars={
    "1101": [bar("1101", P), bar("1101", D, 101.0, max=90.0)],          # 高低價矛盾
    "1102": [bar("9999", D)],                                            # 代號不符
    "3001": [bar("3001", P), bar("3001", D, 0.0, Trading_Volume=0, Trading_money=0)],   # 無成交
    "3002": [bar("3002", P), bar("3002", D, 130.0)],                     # 漲幅超限 → 標記
}), dry=False, sleep=nosleep)
s = staged(d)
check("壞列不入暫存、只計數", "1101" not in s and "1102" not in s and r["bad"] == 2)
check("無成交記狀態列（不含價）", s["3001"]["state"] == "no_trade" and "close" not in s["3001"] and r["no_trade"] == 1)
check("漲跌超限：入暫存但標記", s["3002"]["state"] == "flag_move" and r["flagged"] == 1)
d = db()
r = sh.run(SB(d), http(bars={"1101": []}), dry=False, sleep=nosleep, max_requests=1)
check("當日查無資料：不寫、計 missing", r["missing"] == 1 and not staged(d))
# 被拒即停
for code in (400, 402, 403, 429):
    d, calls = db(), []
    r = sh.run(SB(d), http(status=code, calls=calls), dry=False, sleep=nosleep)
    check(f"HTTP {code}：立即停、不重試", r["status"] == f"stopped_http_{code}" and len(calls) == 1 and not staged(d))
# 傳輸錯誤有限重試
d, calls = db(), []


def flaky(sym, start, end):
    calls.append(sym)
    raise TimeoutError("x")


r = sh.run(SB(d), flaky, dry=False, sleep=nosleep)
check("傳輸錯誤：重試 2 次後停", r["status"] == "stopped_transport" and len(calls) == 3)
check("缺控制列：拒絕", sh.run(SB({}), http(), sleep=nosleep)["status"] == "no_control")
check("公開摘要不含代號與價格", all(k in ("status", "date", "targets", "requests", "valid", "written", "no_trade", "bad",
                                     "flagged", "missing", "remaining") for k in r))

# 回看區間（前一日無成交 → 用區間內最近一個有成交的收盤當前收），另存不同暫存集
d = db({"bt_dataset": [{"set_name": sh.CONTROL_SET, "part": 0, "payload": "",
                        "meta": {"date": D, "prev_date": "2026-11-20", "listed": ["1101"], "otc": ["3001"], "suffix": "_lookback"}}],
        "twse_market_snapshot": []})
d["bt_dataset"].append({"set_name": sh.SET_PREFIX + D, "part": 1101, "payload": "", "meta": {}})
r = sh.run(SB(d), http(bars={
    "1101": [bar("1101", "2026-11-24", 90.0), bar("1101", "2026-11-27", 95.0),
             bar("1101", P, 0.0, Trading_Volume=0, Trading_money=0), bar("1101", D, 101.0)],
    "3001": [bar("3001", D, 101.0)]}), dry=False, sleep=nosleep)
s = {x["meta"]["symbol"]: x["meta"] for x in d["bt_dataset"] if x["set_name"] == sh.SET_PREFIX + D + "_lookback"}
check("回看：前收＝區間內最近有成交收盤（含日期）", s["1101"]["prev_close"] == 95.0 and s["1101"]["prev_close_date"] == "2026-11-27"
      and s["1101"]["state"] == "ok")
check("回看：區間內都沒有前收仍是 None", s["3001"]["prev_close"] is None)
check("回看：不被原暫存集擋住、目標日不變", r["status"] == "complete" and r["written"] == 2 and s["1101"]["date"] == D)
d = db()
r = sh.run(SB(d), http(bars={"1101": [bar("1101", "2026-11-30"), bar("1101", D)]}), dry=False, sleep=nosleep, max_requests=1)
check("超出控制區間的列仍拒收", r["bad"] == 1 and not staged(d))

# 對帳重抓：recheck=True 時不跳過已有收盤者，並帶回前一日成交量值（一次請求兩天）
d = db()
d["bt_dataset"][0]["meta"].update({"recheck": True, "suffix": "_value", "otc": []})
r = sh.run(SB(d), http(), dry=False, sleep=nosleep)
s = {x["meta"]["symbol"]: x["meta"] for x in d["bt_dataset"] if x["set_name"] == sh.SET_PREFIX + D + "_value"}
check("recheck：已有收盤的 1103 也抓", r["targets"] == 3 and "1103" in s)
check("帶回前一日成交量與成交值", s["1101"]["prev_volume"] == 2000 and s["1101"]["prev_value"] == 200000
      and s["1101"]["value"] == 202000)

# 排程接線
here = os.path.dirname(os.path.abspath(__file__))
yml = open(os.path.join(here, ".github/workflows/system_scheduler.yml"), encoding="utf-8").read()
src = open(os.path.join(here, "system_scheduler.py"), encoding="utf-8").read()
check("yml：stage 與 hist_mode（預設 dry）", "- snapshot_hist_fetch" in yml and "hist_mode:" in yml
      and "SNAP_HIST_DRY: ${{ github.event.inputs.hist_mode != 'write' && '1' || '0' }}" in yml)
check("scheduler：choices 與分派", src.count('"snapshot_hist_fetch"') >= 2 and "def stage_snapshot_hist_fetch" in src)

if fails:
    print(f"\n{len(fails)} 項失敗"); sys.exit(1)
print("\n全部通過")
