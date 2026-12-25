"""【R72】上櫃每日收盤接入測試（離線、全部合成資料）。"""
import sys

import tpex_close as tc

fails = []


def check(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)
    if not cond:
        fails.append(name)


class R:
    def __init__(self, d): self.data = d


class Q:
    def __init__(self, db, name):
        self.db, self.name, self.f, self.lt_, self.ord, self.lim, self.rng, self.up, self.kw = db, name, {}, None, None, None, None, None, {}
        self.ne, self.ge = {}, None

    def select(self, *_): return self
    def eq(self, k, v): self.f[k] = v; return self
    def neq(self, k, v): self.ne[k] = v; return self
    def gte(self, k, v): self.ge = (k, v); return self
    def lt(self, k, v): self.lt_ = (k, v); return self
    def order(self, k, desc=False): self.ord = (k, desc); return self
    def limit(self, n): self.lim = n; return self
    def range(self, a, b): self.rng = (a, b); return self
    def upsert(self, rows, **kw): self.up, self.kw = rows, kw; return self

    def execute(self):
        t = self.db.setdefault(self.name, [])
        if self.up is not None:
            key = lambda r: (r["dataset"], r["data_date"], r["symbol"])
            have = {key(r): r for r in t}
            for r in self.up:
                if key(r) not in have:
                    t.append(dict(r))
                elif not self.kw.get("ignore_duplicates"):
                    have[key(r)].update(r)
            return R([])
        rows = [dict(x) for x in t if all(x.get(k) == v for k, v in self.f.items())]
        if self.lt_:
            rows = [x for x in rows if x[self.lt_[0]] < self.lt_[1]]
        rows = [x for x in rows if all(x.get(k) != v for k, v in self.ne.items())]
        if self.ge:
            rows = [x for x in rows if x[self.ge[0]] >= self.ge[1]]
        if self.ord:
            rows.sort(key=lambda x: x[self.ord[0]], reverse=self.ord[1])
        if self.rng:
            rows = rows[self.rng[0]: self.rng[1] + 1]
        if self.lim:
            rows = rows[: self.lim]
        return R(rows)


class SB:
    def __init__(self, db=None): self.db = db if db is not None else {}
    def table(self, n): return Q(self.db, n)


def row(code, date="1151013", close=50.0, **kw):
    r = {"Date": date, "SecuritiesCompanyCode": code, "CompanyName": "合成", "Close": f"{close:.2f}", "Change": "+0.50",
         "Open": f"{close:.2f}", "High": f"{close + 1:.2f}", "Low": f"{close - 1:.2f}",
         "TradingShares": "10000", "TransactionAmount": str(int(close * 10000))}
    r.update(kw)
    return r


def api(n=800, **kw):
    return [row(str(3000 + i), **kw) for i in range(n)] + [row("00679B"), row("70000U")]


def run(sb, rows, today="2026-10-14", td=lambda d: True, **kw):
    return tc.sync(sb, lambda: rows, today, td, **kw)


def stored(sb):
    return sb.db.get("official_open_data", [])


sb = SB()
res = run(sb, api())
check("正常寫入 800 檔", res["status"] == "filled" and res["written"] == 800)
check("只收 4 碼普通股", {r["symbol"] for r in stored(sb)} == {str(3000 + i) for i in range(800)})
r0 = stored(sb)[0] if stored(sb) else {"dataset": None, "data_date": None, "source_url": None, "payload": {"close": None, "volume": None, "retrieved_at": "", "batch_sha256": ""}}
check("寫到獨立資料集並保留來源", r0["dataset"] == "close_otc" and r0["data_date"] == "2026-10-13" and r0["source_url"] == tc.URL)
check("payload 有價量與取得時間", r0["payload"]["close"] == 50.0 and r0["payload"]["volume"] == 10000
      and r0["payload"]["retrieved_at"] and len(r0["payload"]["batch_sha256"]) == 64)
check("不碰上市快照表", not sb.db.get("twse_market_snapshot"))
check("重跑冪等", run(sb, api())["status"] == "already_ok" and len(stored(sb)) == 800)

sb = SB()
run(sb, api(750))
res = run(sb, api(800, close=50.5))
check("部分到齊後重跑只補缺", res["status"] == "filled" and res["written"] == 50 and len(stored(sb)) == 800)
check("既有值不覆蓋", next((r["payload"]["close"] for r in stored(sb) if r["symbol"] == "3000"), None) == 50.0)


def rejected(name, rows, reason, **kw):
    s = SB()
    out = run(s, rows, **kw)
    check(f"{name} → 整批退回", out["status"] == "rejected" and out["reason"] == reason and not stored(s))


rejected("筆數不足", api(300), "too_few_rows")
rejected("混入兩個資料日", api() + [row("8888", date="1151012")], "mixed_dates")
rejected("資料日晚於今天", api(), "bad_date", today="2026-10-12")
rejected("資料過舊", api(), "stale", today="2026-10-30")
rejected("非交易日", api(), "bad_date", td=lambda d: False)
rejected("代號重複", api() + [row("3000")], "duplicate_code")
rejected("高低價矛盾過多", api(760) + [row(str(8000 + i), High="1.00") for i in range(40)], "too_many_bad_rows")
rejected("均價落在高低價外過多", api(760) + [row(str(8000 + i), TransactionAmount="1") for i in range(40)], "too_many_bad_rows")
rejected("漲跌幅整批不合理", api(Change="+20.00"), "move_check_failed")

sb = SB()
res = run(sb, api(800) + [row("8001", Close="----", Open="----", High="----", Low="----", TradingShares="0", TransactionAmount="0"),
                          row("8002", High="1.00")])
check("無成交與零星壞列略過並計數", res["written"] == 800 and res["no_trade"] == 1 and res["bad_rows"] == 1)

sb = SB({"twse_market_snapshot": [{"trade_date": "2026-10-13", "symbol": str(3000 + i)} for i in range(100)]})
check("與上市快照代號大量重疊 → 退回（市場分流）", run(sb, api())["reason"] == "market_overlap" and not stored(sb))
sb = SB({"twse_market_snapshot": [{"trade_date": "2026-10-13", "symbol": "3000"}]})
res = run(sb, api())
check("零星重疊代號不寫入上櫃", res["written"] == 799 and res["overlap"] == 1)

sb = SB()
run(sb, api(date="1151012"), today="2026-10-13")
check("與前一日已存收盤差太多 → 退回", run(sb, api(close=100.0))["reason"] == "prev_check_failed" and len(stored(sb)) == 800)

sb = SB()
check("空回應 → no_data", run(sb, [])["status"] == "no_data")
check("非列表 → 退回", run(sb, {"error": 1})["reason"] == "bad_format")
check("dry 不寫入", run(sb, api(), dry=True)["status"] == "dry" and not stored(sb))

# 上櫃收盤量大（每檔每天一列），不可把戰卡要讀的其他公開資料擠出 80 列上限
import datetime as dt
import official_open_data as od

today = dt.date.today()
sb = SB({"official_open_data": [{"dataset": "close_otc", "data_date": today.isoformat(), "symbol": "3000", "payload": {}} for _ in range(90)]
         + [{"dataset": "pledge", "data_date": (today - dt.timedelta(days=9)).isoformat(), "symbol": "3000", "payload": {"ratio": 1}}]})
got = od.load_symbol(sb, "3000")
check("戰卡讀取排除 close_otc", "pledge" in got and "close_otc" not in got)

# ── 【R73】workflow 要有看得見的乾跑選項、預設乾跑、確實傳 TPEX_CLOSE_DRY ──
import os
import re
from pathlib import Path

yml = (Path(__file__).parent / ".github/workflows/system_scheduler.yml").read_text(encoding="utf-8")


def block(text, key):
    """取出 yml 中某個 key 底下（縮排更深）的內容；CI 沒有 PyYAML，用縮排解析。"""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.split("#")[0].strip() == key + ":":
            ind, out = len(ln) - len(ln.lstrip()), []
            for x in lines[i + 1:]:
                if x.strip() and len(x) - len(x.lstrip()) <= ind:
                    break
                out.append(x)
            return "\n".join(out)
    return ""


inputs = block(block(yml, "workflow_dispatch"), "inputs")
mode = block(inputs, "tpex_close_mode")
check("yml：有 tpex_close_mode 輸入、choice、預設 dry",
      "type: choice" in mode and re.search(r"default:\s*'dry'", mode) is not None
      and re.findall(r"^\s*-\s*(\w+)\s*$", mode, re.M) == ["dry", "write"])
expr = re.search(r"^\s*TPEX_CLOSE_DRY:\s*\$\{\{(.+?)\}\}\s*$", block(yml, "env"), re.M)
m = re.fullmatch(r"\s*github\.event\.inputs\.tpex_close_mode\s*(==|!=)\s*'(\w+)'\s*&&\s*'(\d)'\s*\|\|\s*'(\d)'\s*",
                 expr.group(1) if expr else "")


def env_value(choice):
    op, lit, a, b = m.groups()
    return a if (choice == lit) == (op == "==") else b


check("yml：只有明選 write 才不乾跑（空值／排程觸發／dry 都乾跑）",
      bool(m) and [env_value(c) for c in ("", "dry", "write")] == ["1", "1", "0"])

import requests as rq
import system_scheduler as ss

seen, logs = [], []
orig = (tc.sync, ss._log_stage_run)
tc.sync = lambda sb, f, today, td, dry=False: (seen.append(dry), {"status": "dry" if dry else "filled"})[1]
ss._log_stage_run = lambda *a, **_k: logs.append(a)
old_env = os.environ.pop("TPEX_CLOSE_DRY", None)
try:
    for v in (None, "", "1", "0"):
        if v is not None:
            os.environ["TPEX_CLOSE_DRY"] = v
        ss.stage_tpex_close_sync(SB())
    check("程式：未設定／空值／1 都乾跑，只有 0 才寫入", seen == [True, True, True, False])
finally:
    tc.sync, ss._log_stage_run = orig
    os.environ.pop("TPEX_CLOSE_DRY", None)
    if old_env is not None:
        os.environ["TPEX_CLOSE_DRY"] = old_env

if fails:
    print(f"\n{len(fails)} 項失敗"); sys.exit(1)
print("\n全部通過")
