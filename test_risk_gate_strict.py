# -*- coding: utf-8 -*-
"""PR-B：risk_gate 單元測試（離線）。四項控制各自 unknown、授權檢查、補派計數、一次性告警、送單前去重。"""
import json
from datetime import datetime, timedelta, timezone

import bt_strategy as bts
import risk_budget as rb
import risk_gate as rg

FAILS = []
N = 0


def ck(name, cond, extra=""):
    global N
    N += 1
    if not cond:
        FAILS.append(name)
        print("FAIL", name, extra)


class R:
    def __init__(self, d):
        self.data = d


class Q:
    def __init__(self, fk, tbl):
        self.fk, self.t, self.f, self.lim = fk, tbl, [], None

    def select(self, *_a):
        return self

    def eq(self, c, v):
        self.f.append(("eq", c, v)); return self

    def gte(self, c, v):
        self.f.append(("gte", c, v)); return self

    def order(self, c, desc=False):
        self.f.append(("order", c, desc)); return self

    def limit(self, n):
        self.lim = n; return self

    def execute(self):
        if self.t in self.fk.fail:
            raise RuntimeError("boom")
        rows = [dict(r) for r in self.fk.tables.get(self.t, [])]
        for op, c, v in self.f:
            if op == "eq":
                rows = [r for r in rows if r.get(c) == v]
            elif op == "gte":
                rows = [r for r in rows if str(r.get(c)) >= v]
            elif op == "order":
                rows.sort(key=lambda r: str(r.get(c)), reverse=v)
        if self.lim:
            rows = rows[:self.lim]
        if self.t in self.fk.override:
            return R(self.fk.override[self.t])
        return R(rows)


class FK:
    def __init__(self):
        self.tables, self.fail, self.override = {}, set(), {}

    def table(self, t):
        return Q(self, t)


NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
CFG = bts.merge_cfg({})
SMAP = {"map": {"2330": "半導體", "2317": "電子"}}


def mk(cfg_rows=None):
    fk = FK()
    fk.tables["system_config"] = [{"config_key": "sector_map_v1", "config_value": json.dumps(SMAP)}]
    fk.tables["system_portfolio"] = []
    return fk


def setcfg(fk, k, v):
    fk.tables["system_config"] = [r for r in fk.tables["system_config"] if r["config_key"] != k]
    if v is not None:
        fk.tables["system_config"].append({"config_key": k, "config_value": v})


def gate(gs, name):
    return next(g for g in gs if g["name"] == name)


SIGS = [{"symbol": "2330", "rule": "A"}, {"symbol": "2317", "rule": "A"}]

# ---- sector cap
fk = mk()
g, k, d = rg.eval_sector_cap(fk, CFG, SIGS, [], rb)
ck("sc ok", g["status"] == "ok" and len(k) == 2)
for label, val, code in [("missing", None, "SECTOR_MAP_MISSING"), ("empty_str", "", "SECTOR_MAP_EMPTY"),
                         ("empty_obj", "{}", "SECTOR_MAP_EMPTY"), ("bad_json", "{x", "SECTOR_MAP_INVALID"),
                         ("no_map", '{"a":1}', "SECTOR_MAP_INVALID"), ("map_list", '{"map":[1]}', "SECTOR_MAP_INVALID"),
                         ("map_empty", '{"map":{}}', "SECTOR_MAP_EMPTY")]:
    fk = mk(); setcfg(fk, "sector_map_v1", val)
    g, _, _ = rg.eval_sector_cap(fk, CFG, SIGS, [], rb)
    ck("sc " + label, g["status"] == "unknown" and g["reason_code"] == code, g)
fk = mk(); fk.fail.add("system_config")
g, _, _ = rg.eval_sector_cap(fk, CFG, SIGS, [], rb)
ck("sc read fail", g["reason_code"] == "SECTOR_MAP_READ_FAILED")
g, _, _ = rg.eval_sector_cap(mk(), dict(CFG, sector_cap="x"), SIGS, [], rb)
ck("sc cfg invalid", g["reason_code"] == "CONFIG_INVALID")
g, _, _ = rg.eval_sector_cap(mk(), dict(CFG, sector_cap=True), SIGS, [], rb)
ck("sc bool invalid", g["reason_code"] == "CONFIG_INVALID")
fk = mk(); setcfg(fk, "sector_map_v1", None)
g, k, _ = rg.eval_sector_cap(fk, dict(CFG, sector_cap=0), SIGS, [], rb)
ck("sc cap0 不需族群表", g["status"] == "ok" and len(k) == 2)
class BadRB:
    @staticmethod
    def sector_cap_filter(*a, **k): raise ValueError("x")
g, _, _ = rg.eval_sector_cap(mk(), CFG, SIGS, [], BadRB)
ck("sc compute", g["reason_code"] == "COMPUTE_ERROR")

# ---- cooldown
fk = mk(); fk.tables["system_portfolio"] = [{"symbol": "2330", "entry_date": "2026-12-08", "trade_type": "swing_bt"}]
g, rec = rg.eval_cooldown(fk, CFG, datetime(2026, 12, 9), "swing_bt")
ck("cd ok", g["status"] == "ok" and rec == {"2330"})
fk = mk(); fk.fail.add("system_portfolio")
g, rec = rg.eval_cooldown(fk, CFG, datetime(2026, 12, 9), "swing_bt")
ck("cd read fail", g["reason_code"] == "COOLDOWN_READ_FAILED" and rec == set())
fk = mk(); fk.override["system_portfolio"] = [{"entry_date": "2026-12-08"}]
g, _ = rg.eval_cooldown(fk, CFG, datetime(2026, 12, 9), "swing_bt")
ck("cd data invalid", g["reason_code"] == "COOLDOWN_DATA_INVALID")
g, _ = rg.eval_cooldown(mk(), dict(CFG, cooldown_days=0), datetime(2026, 12, 9), "swing_bt")
ck("cd cfg invalid", g["reason_code"] == "CONFIG_INVALID")

# ---- rule slots
g, k, _ = rg.eval_rule_slots(CFG, SIGS, [], [], bts)
ck("slots ok", g["status"] == "ok")
g, _, _ = rg.eval_rule_slots(dict(CFG, rule_slots="x"), SIGS, [], [], bts)
ck("slots cfg invalid", g["reason_code"] == "RULE_SLOTS_CONFIG_INVALID")
g, _, _ = rg.eval_rule_slots(dict(CFG, rule_slots={"A": -1}), SIGS, [], [], bts)
ck("slots neg invalid", g["reason_code"] == "RULE_SLOTS_CONFIG_INVALID")
g, _, _ = rg.eval_rule_slots(CFG, SIGS, [None], [], bts)
ck("slots open tags invalid", g["reason_code"] == "OPEN_TAGS_READ_FAILED")

# ---- breaker
def closed_rows(n, roi):
    return [{"symbol": str(i), "trade_type": "swing_bt", "status": "closed", "exit_date": f"2026-11-{i % 28 + 1:02d}", "realized_roi": roi} for i in range(n)]

def br(fk, cfg=CFG, raw=None):
    return rg.eval_breaker(fk, cfg, raw or {}, "2026-12-09", "swing_bt", rb, NOW)

fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
g, ns, st, notes = br(fk)
ck("br ok", g["status"] == "ok" and ns is None)
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, -5.0)
g, ns, st, notes = br(fk)
ck("br paused", g["status"] == "paused" and ns and ns["until"] == "2026-12-14")
fk = mk(); fk.fail.add("system_portfolio")
g, *_ = br(fk); ck("br db fail", g["status"] == "unknown" and g["reason_code"] == "DB_READ_FAILED")
fk = mk(); setcfg(fk, "risk_breaker_v1", "{bad"); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
g, *_ = br(fk); ck("br state corrupt", g["reason_code"] == "STATE_CORRUPT")
fk = mk(); setcfg(fk, "risk_breaker_v1", "[1]"); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
g, *_ = br(fk); ck("br state not obj", g["reason_code"] == "STATE_CORRUPT")
fk = mk(); setcfg(fk, "risk_breaker_v1", None); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
g, *_ = br(fk); ck("br state missing=ok", g["status"] == "ok")
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
g, *_ = br(fk, dict(CFG, breaker_n="x")); ck("br cfg invalid", g["reason_code"] == "CONFIG_INVALID")
g, *_ = br(fk, dict(CFG, breaker_min_win=float("nan"))); ck("br nan invalid", g["reason_code"] == "CONFIG_INVALID")
fk = mk(); fk.tables["system_portfolio"] = [dict(r, realized_roi=None) for r in closed_rows(20, 1.0)]
g, *_ = br(fk); ck("br data degraded", g["reason_code"] == "DATA_DEGRADED")
fk = mk(); fk.tables["system_portfolio"] = closed_rows(3, 1.0)
g, *_ = br(fk); ck("br sample insufficient ok", g["status"] == "ok" and g["reason_code"] == "sample_insufficient")
class BadRB2:
    @staticmethod
    def evaluate_breaker(*a, **k): raise ValueError("x")
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
g, *_ = rg.eval_breaker(fk, CFG, {}, "2026-12-09", "swing_bt", BadRB2, NOW)
ck("br compute", g["reason_code"] == "COMPUTE_ERROR")

# ---- 例外授權
def auth(**kw):
    a = {"operator": "boss", "reason": "維護", "created_at": "2026-12-09T10:00:00+00:00", "expires_at": "2026-12-09T20:00:00+00:00"}
    a.update(kw); return a
ck("auth ok", rg.check_authorization(auth(), NOW)[0])
for label, a, why in [("none", None, "AUTH_MISSING"), ("no operator", auth(operator=""), "AUTH_FIELD_MISSING"),
                      ("no reason", auth(reason=None), "AUTH_FIELD_MISSING"),
                      ("naive time", auth(expires_at="2026-12-09T20:00:00"), "AUTH_TIME_INVALID"),
                      ("garbage", auth(created_at="abc"), "AUTH_TIME_INVALID"),
                      ("over 24h", auth(expires_at="2026-12-10T11:00:00+00:00"), "AUTH_WINDOW_INVALID"),
                      ("exp<=created", auth(expires_at="2026-12-09T10:00:00+00:00"), "AUTH_WINDOW_INVALID"),
                      ("expired", auth(expires_at="2026-12-09T11:00:00+00:00"), "AUTH_EXPIRED"),
                      ("future created", auth(created_at="2026-12-09T13:00:00+00:00", expires_at="2026-12-09T20:00:00+00:00"), "AUTH_NOT_YET_VALID")]:
    ok, w = rg.check_authorization(a, NOW)
    ck("auth " + label, (not ok) and w == why, (ok, w))
ck("auth exactly 24h ok", rg.check_authorization(auth(expires_at="2026-12-10T10:00:00+00:00"), datetime(2026, 12, 9, 12, tzinfo=timezone.utc))[0])
ck("auth tz offset", rg.check_authorization(auth(created_at="2026-12-09T18:00:00+08:00", expires_at="2026-12-10T04:00:00+08:00"), NOW)[0])

fk = mk(); fk.fail.add("system_portfolio")
g, *_ = br(fk, dict(CFG, breaker_error_policy="open"))
ck("policy open 無授權被忽略", g["status"] == "unknown")
g, _, _, notes = br(fk, dict(CFG, breaker_error_policy="open"), {"breaker_exception_auth": auth()})
ck("policy open 有授權放行", g["status"] == "ok" and g["reason_code"] == "OPEN_BY_AUTH" and g["masked_unknown"] == "DB_READ_FAILED")
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, -5.0)
g, *_ = br(fk, dict(CFG, breaker_enabled=False))
ck("enabled=false 無授權被忽略（仍熔斷）", g["status"] == "paused")
g, *_ = br(fk, dict(CFG, breaker_enabled=False), {"breaker_exception_auth": auth()})
ck("enabled=false 有授權", g["status"] == "ok" and g["reason_code"] == "DISABLED_BY_AUTH")
g, *_ = br(fk, dict(CFG, breaker_enabled=False), {"breaker_exception_auth": auth(expires_at="2026-12-09T11:00:00+00:00")})
ck("enabled=false 授權過期", g["status"] == "paused")

# ---- evaluate_all／decide
def run_all(fk, cfg=CFG, state="ok"):
    return rg.evaluate_all(fk, cfg, state, {}, list(SIGS), datetime(2026, 12, 9), "2026-12-09", [], [], bts, rb, NOW)
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
r = run_all(fk)
ck("all ok", rg.decide(r["gates"])[0] == "ok" and len(r["gates"]) == 4)
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, -5.0)
ck("all paused", rg.decide(run_all(fk)["gates"])[0] == "paused")
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, -5.0); setcfg(fk, "sector_map_v1", None)
st, unk = rg.decide(run_all(fk)["gates"])
ck("unknown 優先於 paused", st == "unknown" and any("sector_cap_unknown" in u for u in unk), unk)
fk = mk(); fk.fail.add("system_portfolio")
r = run_all(fk)
names = {g["name"] for g in r["gates"] if g["status"] == "unknown"}
ck("四項各自獨立評估（portfolio 壞→冷卻+熔斷 unknown，族群/名額仍判定）", names == {"cooldown", "breaker"}, names)
r = run_all(mk(), state="read_failed")
ck("風險參數不可信→四項 unknown", rg.decide(r["gates"])[0] == "unknown" and len(rg.decide(r["gates"])[1]) == 4)
ck("machine_gates 無設定值", all(set(g) <= {"name", "status", "reason_code"} for g in rg.machine_gates(r["gates"])))

# ---- PR-B2：pending 讀取、decide 額外 unknown、參數不一致
fk = mk(); fk.tables["system_portfolio"] = [{"symbol": "2330", "entry_date": "2026-12-08", "status": "pending", "trade_type": "swing_bt"}]
ok_, rows_ = rg.read_open_pending(fk, "swing_bt")
ck("B2 pending 讀取正常", ok_ and [r["symbol"] for r in rows_] == ["2330"])
fk.fail.add("system_portfolio")
ck("B2 pending 讀取失敗 → (False, [])，不丟例外", rg.read_open_pending(fk, "swing_bt") == (False, []))
fk = mk(); fk.override["system_portfolio"] = [{"entry_date": "2026-12-08"}]
ck("B2 pending 格式不對 → False", rg.read_open_pending(fk, "swing_bt")[0] is False)
# PR #18 第二輪：只有合法 list（含空 list）才算讀取成功；None／非 list／元素不完整一律失敗
fk = mk(); fk.tables["system_portfolio"] = []
ck("B2r2-1 正常空 list → 成功", rg.read_open_pending(fk, "swing_bt") == (True, []))
fk = mk(); fk.tables["system_portfolio"] = [{"symbol": "2330", "entry_date": "2026-12-08", "status": "pending", "trade_type": "swing_bt"}]
ck("B2r2-2 正常非空 list → 成功", rg.read_open_pending(fk, "swing_bt")[0] is True)
for _lbl, _val in [("data=None", None), ("data={}", {}), ("data=字串", "x"),
                   ("元素非 dict", [{"symbol": "2330"}, "x"]), ("缺 symbol", [{"symbol": "2330"}, {"entry_date": "2026-12-08"}]),
                   ("symbol 空字串", [{"symbol": ""}])]:
    fk = mk(); fk.override["system_portfolio"] = _val
    ck(f"B2r2 {_lbl} → (False, [])", rg.read_open_pending(fk, "swing_bt") == (False, []), rg.read_open_pending(fk, "swing_bt"))
fk = mk(); fk.tables["system_portfolio"] = closed_rows(20, 1.0)
_g = run_all(fk)["gates"]
st_, unk_ = rg.decide(_g, ("pending_read_unknown(OPEN_PENDING_READ_FAILED)",))
ck("B2 decide：額外 unknown 會阻擋", st_ == "unknown" and unk_ == ["pending_read_unknown(OPEN_PENDING_READ_FAILED)"])
ck("B2 decide：無額外時維持原判定", rg.decide(_g)[0] == "ok")
r_ = run_all(mk(), state="inconsistent")
st_, unk_ = rg.decide(r_["gates"])
ck("B2 參數不一致 → 四項 CONFIG_INCONSISTENT", st_ == "unknown" and len(unk_) == 4 and all("CONFIG_INCONSISTENT" in u for u in unk_), unk_)

# ---- 送單前去重
fk = mk(); fk.tables["system_portfolio"] = [{"symbol": "2330", "entry_date": "2026-12-08", "status": "pending", "trade_type": "swing_bt"}]
out = rg.dedupe_pending(fk, "swing_bt", [{"symbol": "2330"}, {"symbol": "2317"}], "2026-12-08")
ck("dedupe", [x["symbol"] for x in out] == ["2317"])
ck("dedupe 不同訊號日不擋", len(rg.dedupe_pending(fk, "swing_bt", [{"symbol": "2330"}], "2026-12-09")) == 1)
fk.fail.add("system_portfolio")
try:
    rg.dedupe_pending(fk, "swing_bt", [{"symbol": "2330"}], "2026-12-08"); ck("dedupe 讀取失敗要丟例外", False)
except Exception:
    ck("dedupe 讀取失敗要丟例外", True)

# ---- send_once / finish_unknown
class Store:
    def __init__(self, claim_ok=True, send_ok=True, claim_raises=False):
        self.d, self.claim_ok, self.send_ok, self.claim_raises, self.sent = {}, claim_ok, send_ok, claim_raises, []

    def claim(self, k, v):
        if self.claim_raises: raise RuntimeError("x")
        if k in self.d: return False
        self.d[k] = v; return True

    def io(self):
        return dict(claim=self.claim, read_state=lambda k: self.d.get(k), write_state=lambda k, v: self.d.__setitem__(k, v), send=self._send)

    def _send(self, t):
        self.sent.append(t); return self.send_ok

s = Store()
ck("once 1", rg.send_once("k", "t", **s.io()) == "sent")
ck("once 2 skipped", rg.send_once("k", "t", **s.io()) == "skipped" and len(s.sent) == 1)
s = Store(send_ok=False)
ck("fail→failed", rg.send_once("k", "t", **s.io()) == "failed")
for _ in range(5): rg.send_once("k", "t", **s.io())
ck("重試至多 3 次", len(s.sent) == rg.ALERT_MAX_SENDS, len(s.sent))
s = Store(claim_raises=True)
ck("claim 失敗仍發送", rg.send_once("k", "t", **s.io()) == "sent" and len(s.sent) == 1)
ck("dry 不發", rg.send_once("k", "t", dry=True, **Store().io()) == "dry")
ck("告警無錯誤訊息與代號", "2330" not in rg.alert_text("exhausted", "2026-12-09", 4, ["sector_cap_unknown(SECTOR_MAP_MISSING)"], "RuntimeError"))

def marker_fn(kind, **kw):
    return "[MK " + json.dumps(dict(kind=kind, **kw), sort_keys=True) + "]"
def parse_marker(note):
    try: return json.loads(str(note).split("[MK ", 1)[1].split("]", 1)[0])
    except Exception: return None

class LogSB:
    def __init__(self): self.rows = []
def mklog(lsb):
    def log(sb, stage, run_date, a, b, gate, note): lsb.rows.append({"stage": stage, "gate_status": gate, "note": note})
    def recent(sb, stage, sd): return [r for r in lsb.rows if r["stage"] == stage]
    return log, recent

lsb, s = LogSB(), Store()
log, recent = mklog(lsb)
outs = []
for i in range(1, 6):
    outs.append(rg.finish_unknown(None, signal_date="2026-12-09", run_date="2026-12-09", unknown=["sector_cap_unknown(X)"],
                                  marker_fn=marker_fn, parse_marker=parse_marker, recent_runlog=recent, log=log, io=s.io(),
                                  run_id=f"r{i}", run_attempt="1"))
ck("attempt 序號 1..", [o["attempt_no"] for o in outs[:4]] == [1, 2, 3, 4])
ck("第 4 次才 exhausted", [o["exhausted"] for o in outs[:4]] == [False, False, False, True])
ck("bt_nightly 只在 exhausted 寫且 gate=unknown_exhausted", [r["gate_status"] for r in lsb.rows if r["stage"] == "bt_nightly"] and
   all(r["gate_status"] == "unknown_exhausted" for r in lsb.rows if r["stage"] == "bt_nightly"))
ck("blocked 列在 backup stage", all(r["gate_status"] == "blocked_unknown" for r in lsb.rows if r["stage"] == "bt_nightly_backup"))
ck("告警：進入 unknown 一則＋用盡一則", len(s.sent) == 2, len(s.sent))
# 同 (run_id, run_attempt) 重複不重複計數
lsb2, s2 = LogSB(), Store(); log2, rec2 = mklog(lsb2)
a = [rg.finish_unknown(None, signal_date="d", run_date="d", unknown=["u"], marker_fn=marker_fn, parse_marker=parse_marker,
                       recent_runlog=rec2, log=log2, io=s2.io(), run_id="same", run_attempt="1")["attempt_no"] for _ in range(3)]
ck("同 run_id/run_attempt 不重複計數", a == [1, 1, 1], a)
b = rg.finish_unknown(None, signal_date="d", run_date="d", unknown=["u"], marker_fn=marker_fn, parse_marker=parse_marker,
                      recent_runlog=rec2, log=log2, io=s2.io(), run_id="same", run_attempt="2")
ck("同 run_id 不同 run_attempt 計為新次", b["attempt_no"] == 2, b)
def bad_recent(sb, st, sd): raise RuntimeError("x")
o = rg.finish_unknown(None, signal_date="d2", run_date="d", unknown=["u"], marker_fn=marker_fn, parse_marker=parse_marker,
                      recent_runlog=bad_recent, log=log2, io=Store().io(), run_id="z")
ck("計數讀取失敗不放行也不崩", o["attempt_no"] == 1 and not o["exhausted"])
# 源碼檢查：risk_gate 不得有任何資料庫寫入呼叫（寫入一律經呼叫端注入的 log／write_state），也不得寫授權鍵
import ast as _ast
def _db_writes(src):
    bad = []
    for n in _ast.walk(_ast.parse(src)):
        if isinstance(n, _ast.Call) and isinstance(n.func, _ast.Attribute) and n.func.attr in ("insert", "update", "upsert", "delete"):
            bad.append((n.lineno, n.func.attr))
        if isinstance(n, _ast.Subscript) and isinstance(n.ctx, _ast.Store) and isinstance(n.slice, _ast.Constant) \
                and n.slice.value == "breaker_exception_auth":
            bad.append((n.lineno, "auth_store"))
    return bad
_rg_src = open("risk_gate.py", encoding="utf-8").read()
ck("源碼無資料庫寫入呼叫、不寫授權鍵", _db_writes(_rg_src) == [], _db_writes(_rg_src))
ck("源碼檢查本身能抓到寫入（自我驗證）", _db_writes('sb.table("system_config").upsert({}).execute()') == [(1, "upsert")]
   and _db_writes('raw["breaker_exception_auth"] = {}') == [(1, "auth_store")])

print(f"\nrisk_gate: {N} 檢查，{len(FAILS)} 失敗")
raise SystemExit(1 if FAILS else 0)
