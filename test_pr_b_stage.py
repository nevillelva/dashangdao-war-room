# -*- coding: utf-8 -*-
"""PR-B：stage_bt_nightly 開關開啟時的整夜流程（沿用 test_bt_nightly 的合成世界）。A1–A9＋開關關閉等價。"""
import ast, json, os
import pandas as pd
import test_bt_nightly as T

SRC = open("system_scheduler.py", encoding="utf-8").read()
tree = ast.parse(SRC)
fn = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("bt_parse_marker",)}
exec(compile(ast.Module(list(fn.values()), []), "s", "exec"), T.ns)
T.ns["_bt_run_id"] = lambda: os.environ.get("GITHUB_RUN_ID") or "local"
T.ns["_bt_recent_runlog"] = lambda sb, stage, sd: [{"gate_status": r[3], "note": r[4]} for r in T.RUNLOG if r[0] == stage]
T.ns["_tg_send_telegram"] = lambda t: (T.TG.append(t) or True, "")
T.ns["_log_raw_probe"] = None

FAILS = []
def ck(n, c, x=""):
    if not c:
        FAILS.append(n); print("FAIL", n, x)
    else:
        print("ok  ", n)

class SB(T.FakeSB):
    def table(self, name):
        if name == "system_config":
            self.db["system_config"] = [{"config_key": k, "config_value": v} for k, v in T.CONFIG.items()]
        return super().table(name)

S = pd.Timestamp("2026-10-02")
full = T.build_world(S)
T.UNIVERSE[:] = sorted(full)
cfg_json = json.dumps({"max_new_per_day": 10, "k_slots": 20, "sector_gate": "off", "regime_gate": "off"})

def reset(map_ok=True, switch="1"):
    T.CONFIG.clear(); T.TG.clear(); T.RUNLOG.clear()
    T.CONFIG["bt_strategy_config"] = cfg_json
    if map_ok:
        T.CONFIG["sector_map_v1"] = json.dumps({"map": {s: f"族群{i}" for i, s in enumerate(sorted(full))}})
    if switch is None: os.environ.pop("BT_RISK_FAIL_CLOSED", None)
    else: os.environ["BT_RISK_FAIL_CLOSED"] = switch
    return SB()

def night(sb, day, run_id="r1", attempt="1"):
    os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"] = run_id, attempt
    T.CUR[0] = T.datetime(day.year, day.month, day.day, 22, 30, tzinfo=T.TZ)
    T.PRICES.clear(); T.PRICES.update({s: d[d.index <= day] for s, d in full.items()})
    return T.stage_bt_nightly(sb, name_map={s: f"測試{s}" for s in full})

def pend(sb): return [x for x in sb.db.get("system_portfolio", []) if x["status"] == "pending"]
def stages(g=None): return [r for r in T.RUNLOG if r[0] == "bt_nightly" and (g is None or r[3] == g)]

# A0 開關開、全部可判定 → 正常掛單＋完成列
sb = reset(); night(sb, S)
ck("A0 健康：掛單且寫 bt_nightly normal", len(pend(sb)) >= 1 and stages("normal") and not stages("unknown_exhausted"))
# 開關關閉＋缺族群表 → 舊行為（fail-open 仍掛單）
sb = reset(map_ok=False, switch=None); night(sb, S)
ck("OFF 等價：缺族群表仍掛單（舊行為）", len(pend(sb)) >= 1 and stages("normal"))
sb = reset(map_ok=False, switch="0"); night(sb, S)
ck("OFF('0')：仍舊行為", len(pend(sb)) >= 1)

# A1–A4 開關開、缺族群表 → 不掛單、blocked_unknown、無完成
sb = reset(map_ok=False); r = night(sb, S)
ck("A1 不建新 pending", not pend(sb))
ck("A2 寫 bt_nightly_backup/blocked_unknown", [x for x in T.RUNLOG if x[0] == "bt_nightly_backup" and x[3] == "blocked_unknown"])
ck("A3 不寫 bt_nightly 完成列（normal/gated 皆無）", not stages("normal") and not stages("gated") and not stages())
ck("A4 紀錄含原因代碼、無設定值", any("SECTOR_MAP_MISSING" in x[4] for x in T.RUNLOG))
ck("A4b 告警一則且不含標的", len([m for m in T.TG if "風險控制無法判定" in m]) == 1 and not any(s in m for m in T.TG for s in full))
# 重跑：attempt 2、3 不重複告警；第 4 次用盡
for i in (2, 3):
    night(sb, S, run_id=f"r{i}")
ck("A6 補派期間仍不掛單", not pend(sb))
ck("A6b 補派期間告警仍只有進入那一則", len([m for m in T.TG if "風險控制無法判定，本夜" in m]) == 1)
night(sb, S, run_id="r4")
ck("A9 第 4 次寫 unknown_exhausted（非完成）", len(stages("unknown_exhausted")) == 1 and not stages("normal"))
ck("A9b 用盡告警一則", len([m for m in T.TG if "自動補派已達上限" in m]) == 1)
night(sb, S, run_id="r4")   # 同 run_id 重複不再多算、不重複告警
ck("A9c 同 run_id 重送不重複告警", len([m for m in T.TG if "自動補派已達上限" in m]) == 1, len(T.TG))
ck("A9d 全程 CONFIG 無人工授權鍵被程式寫入", "breaker_exception_auth" not in json.dumps(T.CONFIG))
ck("A9e 告警認領鍵為 bt_unknown_ 系統類前綴", any(k.startswith("bt_unknown_") for k in T.CONFIG))

# 修復後同夜可再跑（rerun 允許）：補上族群表 → 正常掛單
T.CONFIG["sector_map_v1"] = json.dumps({"map": {s: f"族群{i}" for i, s in enumerate(sorted(full))}})
night(sb, S, run_id="r5")
ck("A7 修復後重跑可正常掛單且寫完成列", len(pend(sb)) >= 1 and stages("normal"))
n1 = len(pend(sb)); night(sb, S, run_id="r6")
ck("A8 再重跑不重複掛同標的", len(pend(sb)) == n1, f"{n1}->{len(pend(sb))}")

# 其他三項各自 unknown
for label, mut, code in [("rule_slots 非法", {"rule_slots": "x"}, "RULE_SLOTS_CONFIG_INVALID"),
                         ("breaker 參數非法", {"breaker_n": "x"}, "CONFIG_INVALID"),
                         ("cooldown 參數非法", {"cooldown_days": 0}, "CONFIG_INVALID")]:
    sb = reset(); T.CONFIG["bt_strategy_config"] = json.dumps({**json.loads(cfg_json), **mut})
    night(sb, S)
    # merge_cfg 之後仍是非法值 → unknown
    ck(f"U {label} → 阻擋", not pend(sb) and any(code in x[4] for x in T.RUNLOG if x[0] == "bt_nightly_backup"), T.RUNLOG[-1:])
sb = reset(); T.CONFIG["risk_breaker_v1"] = "{bad"; night(sb, S)
ck("U 熔斷狀態損毀 → STATE_CORRUPT 阻擋", not pend(sb) and any("STATE_CORRUPT" in x[4] for x in T.RUNLOG))
sb = reset(); T.CONFIG["bt_strategy_config"] = "{bad"; night(sb, S)
ck("U bt_strategy_config 壞 JSON → 全部 unknown", not pend(sb) and any("CONFIG_INVALID" in x[4] for x in T.RUNLOG))

# 例外授權：breaker_enabled=false 無授權被忽略（熔斷仍生效）
sb = reset(); T.CONFIG["bt_strategy_config"] = json.dumps({**json.loads(cfg_json), "sector_cap": 0, "breaker_enabled": False})
sb.db["system_portfolio"] = [{"id": 900 + i, "symbol": f"9{i:03d}", "status": "closed", "trade_type": "swing_bt",
                              "exit_date": f"2026-09-{10 + i:02d}", "realized_roi": -5.0} for i in range(14)]
night(sb, S)
ck("X enabled=false 無授權 → 仍熔斷不掛單", not pend(sb))
sb = reset(); T.CONFIG["bt_strategy_config"] = json.dumps({**json.loads(cfg_json), "sector_cap": 0, "breaker_enabled": False,
    "breaker_exception_auth": {"operator": "boss", "reason": "t", "created_at": "2026-10-02T00:00:00+00:00", "expires_at": "2026-10-02T23:00:00+00:00"}})
sb.db["system_portfolio"] = [{"id": 900 + i, "symbol": f"9{i:03d}", "status": "closed", "trade_type": "swing_bt",
                              "exit_date": f"2026-09-{10 + i:02d}", "realized_roi": -5.0} for i in range(14)]
night(sb, S)
ck("X 有效授權（<24h、UTC）→ 放行掛單", len(pend(sb)) >= 1)

# 出場/成交不受影響：S 夜掛單後，隔夜缺族群表 → 仍成交
sb = reset(); night(sb, S); n = len(pend(sb))
T.CONFIG.pop("sector_map_v1")
day2 = S + pd.offsets.BDay(1); T.RUNLOG.clear()
night(sb, day2, run_id="r9")
held = [x for x in sb.db["system_portfolio"] if x["status"] == "holding"]
ck("E 隔夜 unknown 仍成交既有 pending（出場/成交不受影響）", n >= 1 and len(held) >= 1, f"n={n} held={len(held)}")
ck("E 同夜不新增 pending", not [x for x in pend(sb) if str(x["entry_date"])[:10] == str(day2)[:10]])

print(f"\nPR-B stage：失敗 {len(FAILS)}")
raise SystemExit(1 if FAILS else 0)
