#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_pr1b_snapshot_wiring.py —— PR-1b：決策快照接入 bt_nightly 的行為等價與記錄正確性（離線、不連網）。

核心：同一串夜晚各跑兩遍——A＝現行正式 _ctx；B＝同一個 _ctx 再加上快照收集器並寫入（假資料庫）。
每一晚的 模擬倉內容／system_config／推播／執行紀錄／回傳值 必須完全相同 → 證明快照只記錄、不改任何交易結果。
另外驗證：開關關閉時入口不載入 decision_snapshot、收尾例外不影響回傳、核心例外照樣拋出、
fail-open 事件被記錄、出場延遲與漏跑偵測正確、日誌不含代號價格。
"""
import ast
import copy
import json
import os
import re
import sys
import types
from datetime import datetime, timedelta

import pandas as pd

import bt_strategy as bts
import decision_snapshot as ds
import risk_budget as rb
import test_bt_nightly as T          # 共用：假 Supabase、合成世界、抽出的 stage_bt_nightly（含 PR-1b 掛鉤）

FAILS = []


def check(name, cond, extra=""):
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else f" {extra}"))
    if not cond:
        FAILS.append(name)


ENV = {ds.WRITE_ENV: "1", "GITHUB_SHA": "b" * 40, "GITHUB_RUN_ID": "777", "GITHUB_RUN_ATTEMPT": "1"}


# ------------------------------------------------------------------ 假 decision_snapshot 表
class SnapQ:
    def __init__(self, store):
        self.store, self.op, self.row, self.f, self._ord = store, None, None, [], None

    def upsert(self, row, on_conflict=None, ignore_duplicates=False):
        assert on_conflict == "idempotency_key" and ignore_duplicates
        self.op, self.row = "ins", copy.deepcopy(row)
        return self

    def select(self, *_a):
        self.op = "sel"
        return self

    def eq(self, k, v):
        self.f.append(lambda r, k=k, v=v: r.get(k) == v)
        return self

    def lt(self, k, v):
        self.f.append(lambda r, k=k, v=v: str(r.get(k)) < str(v))
        return self

    def order(self, c, desc=False):
        self._ord = (c, desc)
        return self

    def limit(self, *_a):
        return self

    def update(self, *a, **k):
        raise AssertionError("不得 update decision_snapshot")

    def delete(self, *a, **k):
        raise AssertionError("不得 delete decision_snapshot")

    def execute(self):
        R = type("R", (), {})
        r = R()
        if self.op == "sel":
            out = [x for x in self.store if all(f(x) for f in self.f)]
            if self._ord:
                out.sort(key=lambda x: str(x.get(self._ord[0])), reverse=self._ord[1])
            r.data = out[:1]
            return r
        if any(x["idempotency_key"] == self.row["idempotency_key"] for x in self.store):
            r.data = []
            return r
        if (self.row["snapshot_kind"] == "decision" and self.row["outcome"] == "completed"
                and any(x["snapshot_kind"] == "decision" and x["outcome"] == "completed"
                        and x["signal_date"] == self.row["signal_date"] for x in self.store)):
            e = Exception("duplicate key 23505")
            e.code = "23505"
            raise e
        self.store.append(self.row)
        r.data = [self.row]
        return r


class SnapSB:
    """正式資料表交給 test_bt_nightly 的 FakeSB；decision_snapshot 交給 SnapQ。"""

    def __init__(self, base):
        self.base, self.snap = base, []

    def table(self, name):
        return SnapQ(self.snap) if name == ds.TABLE else self.base.table(name)


# ------------------------------------------------------------------ 執行一串夜晚
RUN_SEQ = [1000]

def run_series(days, with_snap, pre_rows=None, cfg=None, patch=None):
    T.CONFIG.clear()
    T.TG.clear()
    T.RUNLOG.clear()
    if cfg:
        T.CONFIG["bt_strategy_config"] = json.dumps(cfg)
    base = T.FakeSB()
    if pre_rows:
        base.db["system_portfolio"] = copy.deepcopy(pre_rows)
    sb = SnapSB(base) if with_snap else base
    trace, recs = [], []
    for day in days:
        T.CUR[0] = datetime(day.year, day.month, day.day, 22, 30, tzinfo=T.TZ)
        T.PRICES.clear()
        T.PRICES.update({s: d[d.index <= day] for s, d in FULL.items()})
        sd = day.strftime("%Y-%m-%d")
        ctx = {"signal_date": sd, "claim_id": 1, "run_sha": "x" * 40, "cand_source": "none",
               "cand_hash": None, "cand_hash_version": None}
        rec = None
        if with_snap:
            RUN_SEQ[0] += 1
            rec = ds.BtRunRecorder("backup", env=dict(ENV, GITHUB_RUN_ID=str(RUN_SEQ[0])))   # 每次執行都是新的 run
            rec.collector.mark("signal_date", sd)
            rec.collector.mark("run_date", sd)
            ctx["_snap"] = rec.collector
        if patch:
            patch()
        out = T.stage_bt_nightly(sb, name_map={s: f"測試{s}" for s in FULL}, _ctx=ctx)
        entry_out = {"result": "ran", "decision": "D1", "status": out.get("status")}
        if rec:
            rec.finish(sb, entry_out, sd, sd)
            recs.append(rec)
        trace.append({"day": sd, "ret": copy.deepcopy(out),
                      "portfolio": copy.deepcopy(base.db.get("system_portfolio", [])),
                      "config": copy.deepcopy(T.CONFIG), "tg": list(T.TG), "runlog": list(T.RUNLOG)})
    return trace, (sb.snap if with_snap else None), recs


S = pd.Timestamp("2026-10-02")
FULL = T.build_world(S)
T.UNIVERSE[:] = sorted(FULL)
NIGHTS = [S + pd.offsets.BDay(i) for i in range(0, 25)]

print("情境 1：連續 25 個交易夜（掛單→成交→出場）")
A, _, _ = run_series(NIGHTS, False)
B, SNAP, RECS = run_series(NIGHTS, True)
same = all(a == b for a, b in zip(A, B)) and len(A) == len(B)
diff_at = next((a["day"] for a, b in zip(A, B) if a != b), None)
check("每一晚：模擬倉／設定／推播／執行紀錄／回傳值 A、B 完全相同", same, f"首個差異日 {diff_at}")
n_closed = len([r for r in A[-1]["portfolio"] if r["status"] == "closed"])
check("情境有實際交易（有出場）", n_closed >= 1, f"closed={n_closed}")
dec = [r for r in SNAP if r["snapshot_kind"] == "decision"]
exits = [r for r in SNAP if r["snapshot_kind"] == "exit_eval"]
check("每晚各一筆 decision 快照", len(dec) == len(NIGHTS), f"{len(dec)} vs {len(NIGHTS)}")
check("全部列都通過欄位驗證", all(ds.validate_row(r) == [] for r in SNAP),
      str([ds.validate_row(r) for r in SNAP if ds.validate_row(r)][:2]))
check("每筆平倉都有一筆 exit_eval", len(exits) == n_closed, f"{len(exits)} vs {n_closed}")
closed_ids = {str(r["id"]) for r in A[-1]["portfolio"] if r["status"] == "closed"}
check("exit_eval 對到的部位 id 與實際平倉一致", {r["subject"] for r in exits} == closed_ids)
by_id = {str(r["id"]): r for r in A[-1]["portfolio"]}
check("exit_eval 的應評估日＝實際出場 K 棒日、出場原因一致",
      all(r["expected_eval_date"] == by_id[r["subject"]]["exit_date"]
          and r["payload"]["exit"]["reason"] == by_id[r["subject"]]["exit_reason"] for r in exits))
check("每晚都準時判定 → 全部 on_time", all(r["delay_status"] == "on_time" for r in exits))
d0 = dec[0]
cnt = d0["payload"]["sections"]["universe"]["counts"]
check("股票池五層檔數已記錄（合成世界：全數保留）", cnt["target"] == len(FULL) and cnt["uprices"] == len(FULL), str(cnt))
check("版本識別五項分開：commit／config／data／run_id 都有值", d0["commit_sha"] == "b" * 40 and d0["run_id"].isdigit()
      and d0["config_version"].startswith("cfg1:") and d0["data_version"].startswith("dat1:") and d0["version_unknown"] == [])
check("data_version 每晚隨資料改變", len({r["data_version"] for r in dec}) == len(dec))
check("盤勢區塊與當晚 regime_state_v1 一致（成分數、旗標）",
      all(json.loads(t["config"]["regime_state_v1"])["n_stocks"] == r["payload"]["sections"]["regime"]["raw"]["n"]
          for t, r in zip(B, dec) if "regime_state_v1" in t["config"]))
check("合成世界成分 < 20 檔 → 盤勢 insufficient，decision 照實標示、不填 ok",
      all(r["data_status"] == r["payload"]["sections"]["regime"]["data_status"] for r in dec)
      and d0["data_status"] == ("insufficient" if len(FULL) < 20 else d0["data_status"]))
check("decision outcome 皆為 completed", {r["outcome"] for r in dec} == {"completed"})
check("沒有 fail-open 事件（正常情境）", all(r["payload"]["fail_open_events"] == [] for r in dec))
check("寫入結果全部 written", all(res.status == "written" for rec in RECS for _, res in rec.results))

print("情境 2：同一晚重跑（冪等）＋漏跑兩晚")
skip = [NIGHTS[0], NIGHTS[1], NIGHTS[4]]      # 漏掉 NIGHTS[2]、NIGHTS[3]
A2, _, _ = run_series(skip + [NIGHTS[4]], False)
B2, SNAP2, RECS2 = run_series(skip + [NIGHTS[4]], True)
check("漏跑＋重跑情境 A、B 完全相同", A2 == B2)
missed = sorted(r["signal_date"] for r in SNAP2 if r["snapshot_kind"] == "missed_run")
check("偵測到兩個漏跑交易日、不補造訊號", missed == [NIGHTS[2].strftime("%Y-%m-%d"), NIGHTS[3].strftime("%Y-%m-%d")]
      and all(r["payload"]["signals_backfilled"] is False for r in SNAP2 if r["snapshot_kind"] == "missed_run"), str(missed))
last_rec = RECS2[-1]
check("同一晚第二次執行：第二筆 completed 被唯一約束擋下（conflict），不偽裝成已保存",
      any(k == "decision" and res.status == "conflict" and not res.saved for k, res in last_rec.results),
      str([(k, r.status) for k, r in last_rec.results]))
check("同一漏跑日不會被重複記錄", len(missed) == len(set(missed)))

print("情境 3：熔斷觸發（14 筆已平倉、2 勝 12 敗）")
PRE = [{"id": 900 + i, "symbol": f"9{i:03d}", "status": "closed", "trade_type": "swing_bt",
        "exit_date": f"2026-09-{10 + i:02d}", "realized_roi": (4.0 if i < 2 else -5.0)} for i in range(14)]
CF = {"max_new_per_day": 10, "k_slots": 20, "sector_gate": "off", "regime_gate": "off", "sector_cap": 0}
A3, _, _ = run_series(NIGHTS[:2], False, pre_rows=PRE, cfg=CF)
B3, SNAP3, _ = run_series(NIGHTS[:2], True, pre_rows=PRE, cfg=CF)
check("熔斷情境 A、B 完全相同（含熔斷推播與狀態）", A3 == B3)
br0 = [r for r in SNAP3 if r["snapshot_kind"] == "decision"][0]["payload"]["sections"]["breaker"]
check("熔斷區塊記錄：暫停、原因、讀取筆數、前後狀態", br0["paused"] is True and br0["n_closed_read"] == 14
      and "勝率" in br0["reason"] and br0["state_after"], str(br0))

print("情境 4：風險預算計算拋例外（現行 fail-open：本次不套用）")
_orig = rb.evaluate_breaker


def _boom(*a, **k):
    raise RuntimeError("模擬熔斷計算失敗")


rb.evaluate_breaker = _boom
try:
    A4, _, _ = run_series(NIGHTS[:2], False, pre_rows=PRE, cfg=CF)
    B4, SNAP4, _ = run_series(NIGHTS[:2], True, pre_rows=PRE, cfg=CF)
finally:
    rb.evaluate_breaker = _orig
check("fail-open 情境 A、B 完全相同（快照不改變放行行為）", A4 == B4)
fo = [r for r in SNAP4 if r["snapshot_kind"] == "decision"][0]["payload"]["fail_open_events"]
check("fail-open 事件被記錄（point=risk_budget）", fo == [{"point": "risk_budget", "error": "RuntimeError"}], str(fo))
check("對照：例外時新單照常掛出（證明現行確為 fail-open，快照只是看見它）",
      any(r["status"] == "pending" for r in A4[0]["portfolio"]) and not any(r["status"] == "pending" for r in A3[0]["portfolio"]))

print("情境 5：提前結束（停用／價格不足）")
A5, _, _ = run_series(NIGHTS[:1], False, cfg={"enabled": False})
B5, SNAP5, _ = run_series(NIGHTS[:1], True, cfg={"enabled": False})
check("停用：A、B 相同、decision outcome=disabled、data_status=not_evaluated", A5 == B5
      and SNAP5[0]["outcome"] == "disabled" and SNAP5[0]["data_status"] == "not_evaluated", str(SNAP5[0]["outcome"]))
_dl = T.br.download_prices
T.br.download_prices = lambda symbols, years: {}
try:
    A6, _, _ = run_series(NIGHTS[:1], False)
    B6, SNAP6, _ = run_series(NIGHTS[:1], True)
finally:
    T.br.download_prices = _dl
check("價格下載不足：A、B 相同、outcome=data_incomplete、五層計數顯示下載層歸零", A6 == B6
      and SNAP6[0]["outcome"] == "data_incomplete"
      and SNAP6[0]["payload"]["sections"]["universe"]["counts"]["downloaded_len300"] == 0, str(SNAP6[0]["outcome"]))

print("情境 6：快照寫入失敗不影響交易")


class BrokenSnapSB(SnapSB):
    def table(self, name):
        if name == ds.TABLE:
            raise ConnectionError("snapshot db down")
        return self.base.table(name)


T.CONFIG.clear(); T.TG.clear(); T.RUNLOG.clear()
base = T.FakeSB()
sbx = BrokenSnapSB(base)
T.CUR[0] = datetime(S.year, S.month, S.day, 22, 30, tzinfo=T.TZ)
T.PRICES.clear(); T.PRICES.update({s: d[d.index <= S] for s, d in FULL.items()})
rec = ds.BtRunRecorder("backup", env=ENV)
out = T.stage_bt_nightly(sbx, name_map={}, _ctx={"signal_date": "2026-10-02", "claim_id": 1, "run_sha": "x", "cand_source": "none",
                                                 "_snap": rec.collector})
r_ = rec.finish(sbx, {"result": "ran", "status": out["status"]}, "2026-10-02", "2026-10-02")
check("資料庫壞掉：交易照常（ok、有掛單）、快照狀態 failed 且 saved=False",
      out["status"] == "ok" and any(x["status"] == "pending" for x in base.db["system_portfolio"])
      and r_ and all(res.status == "failed" and not res.saved for _, res in r_), str([(k, v.status) for k, v in r_]))

print("情境 7：入口包裝（bt_nightly_entry）")
src = open("system_scheduler.py", encoding="utf-8").read()
node = [n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "bt_nightly_entry"][0]
CALLS = []


def fake_core(sb, role, name_map=None, mem_cands=None, _snap=None):
    CALLS.append({"role": role, "_snap": _snap})
    if _snap:
        _snap.mark("signal_date", "2026-10-02")
        _snap.mark("run_date", "2026-10-02")
    if role == "boom":
        raise ValueError("core failed")
    return {"result": "already_complete"}


ns = {"os": os, "_bt_nightly_entry_core": fake_core, "_DS_WRITE_ENV": ds.WRITE_ENV}
exec(compile(ast.Module([node], []), "entry", "exec"), ns)
entry = ns["bt_nightly_entry"]

sentinel = types.ModuleType("decision_snapshot")


def _explode(*a, **k):
    raise AssertionError("開關關閉時不得使用 decision_snapshot")


sentinel.recorder_if_enabled = _explode
real_mod = sys.modules["decision_snapshot"]
sys.modules["decision_snapshot"] = sentinel
os.environ.pop(ds.WRITE_ENV, None)
try:
    o = entry(None, "backup")
    check("開關關閉：直接呼叫原流程、不帶收集器、不碰 decision_snapshot", o == {"result": "already_complete"}
          and CALLS[-1]["_snap"] is None)
finally:
    sys.modules["decision_snapshot"] = real_mod

os.environ[ds.WRITE_ENV] = "1"
os.environ["BT_DRY_RUN"] = "1"
try:
    entry(None, "backup")
    check("乾跑時即使開關打開也不記錄", CALLS[-1]["_snap"] is None)
finally:
    os.environ.pop("BT_DRY_RUN")
_SAVED_ENV = {k: os.environ.get(k) for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA")}


def _as_run(run_id):
    """每次入口呼叫視為一次獨立的 GitHub 執行（真實情況下同一次執行只會呼叫入口一次）；
    不依賴執行環境本身的 GITHUB_RUN_ID（CI 上兩次呼叫會拿到同一個 run_id）。"""
    os.environ["GITHUB_RUN_ID"] = str(run_id)
    os.environ["GITHUB_RUN_ATTEMPT"] = "1"


store = SnapSB(T.FakeSB())
_as_run(5001)
o = entry(store, "backup")
check("開關打開：回傳值不變、寫入一筆 already_complete 決策",
      o == {"result": "already_complete"} and CALLS[-1]["_snap"] is not None
      and [r["outcome"] for r in store.snap] == ["already_complete"], str([r["outcome"] for r in store.snap]))
_as_run(5002)
try:
    entry(store, "boom")
    check("核心拋例外時照樣往外拋（不被吞掉）", False)
except ValueError:
    check("核心拋例外時照樣往外拋（不被吞掉）", store.snap[-1]["outcome"] == "error")
_orig_finish = ds.BtRunRecorder._finish
ds.BtRunRecorder._finish = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("finish broken"))
_as_run(5003)
try:
    o = entry(store, "backup")
    check("收尾本身壞掉：回傳值不受影響", o == {"result": "already_complete"})
finally:
    ds.BtRunRecorder._finish = _orig_finish
    os.environ.pop(ds.WRITE_ENV, None)
    for k_, v_ in _SAVED_ENV.items():
        if v_ is None:
            os.environ.pop(k_, None)
        else:
            os.environ[k_] = v_

print("情境 8：日誌安全")
import io
import contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    run_series(NIGHTS[:3], True)
snap_lines = [l for l in buf.getvalue().splitlines() if l.startswith("[decision_snapshot]")]
leak = [l for l in snap_lines if any(s in l for s in FULL) or re.search(r"\d+\.\d{2}(?!\d)", l)]
check("快照日誌行不含代號與價格", snap_lines and not leak, str(leak[:2]))

if FAILS:
    print(f"\n❌ {len(FAILS)} 項失敗：{FAILS}")
    sys.exit(1)
print("\n✅ PR-1b 接入測試全部通過")
