"""R73-C 合成資料（全部捏造），給 test_r73_viewer_ui.py 與本機截圖用；接在 r65_fake_env 之後。"""
import datetime as _dt
import json

FAIL_TABLES = set()   # "表" 或 "system_config:鍵" → 讀取丟例外（模擬來源錯誤）


def drop_cfg(env, key):
    env.TABLES["system_config"] = [r for r in env.TABLES["system_config"] if r.get("config_key") != key]


def seed(env):
    T = env.TABLES
    for k in ("bt_last_scan", "etf_price_sync_state_v1"):
        drop_cfg(env, k)
    T["system_config"] += [
        {"config_key": "bt_last_scan", "config_value": json.dumps({"as_of": "2026-12-23", "breadth": 0.55, "n_scanned": 300, "n_candidates": 2,
                                                                   "picked": ["1101"], "gated": False})},
        {"config_key": "etf_price_sync_state_v1", "config_value": json.dumps({"0050": "2026-12-23", "00679B": "2026-12-23"})}]
    T["system_portfolio"] = [r for r in T["system_portfolio"] if r.get("symbol") != "1101"] + [
        env._sp("1101", "pending", "swing_bt", name="合成股", strategy_tag="pullback_burst")]
    T["entry_rule_symbol_stats"] = [{"symbol": "1101", "rule": "chuan_e_ma60_40", "n": 3, "wins": 2, "avg_pct": 1.0}]
    T["etf_master"] = [{"symbol": s, "name": n, "last_price": p, "price_date": "2026-12-23", "active": True} for s, n, p in
                       (("0050", "合成股票型", 100.0), ("00679B", "合成債券型", 30.0))]
    T["etf_price_daily"] = [{"symbol": s, "trade_date": f"2026-{m:02d}-{d:02d}", "close": base + m + d / 100, "source": "synthetic"}
                            for s, base in (("0050", 90.0), ("00679B", 28.0)) for m in range(1, 13) for d in (5, 20)]
    T["etf_price_qc"] = [{"symbol": "0050", "jump_date": "2026-06-05", "status": "confirmed_real", "factor": None,
                          "source_url": "https://example.invalid/a", "evidence": "合成", "checked_by": "合成查證人"}]
    # 掃描清單只顯示到隔天 13:30，所以要用實際的今天
    today = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8))).date().isoformat()
    T["overnight_scan_results"] = [{"symbol": s, "scan_date": today, "matched_commands": c, "price": 50.0, "score": 5, "name": "公開股"}
                                   for s, c in (("2330", ["查2.魚頭慢伏支撐", "查3.價值投資與循環", "查7.隔日沖漲停"]),
                                                ("2317", ["查3.價值投資與循環", "查4.投信作帳集團股"]),
                                                ("2454", ["查7.隔日沖漲停"]), ("2303", ["查8.昨日強勢動能延續"]))]
    T["financial_health_snapshot"] = [{"symbol": s, "scan_quarter": "2026Q4", "scan_date": d, "quarter_date": q, "risk_score": 20,
                                       "risk_level": "低風險", "roe": 10} for s, q, d in
                                      (("2330", "2026-09-30", "2026-11-20"), ("2317", "2026-06-30", "2026-10-05"))]
    _ex = env._Query.execute
    if getattr(_ex, "_r73", False):
        return

    def execute(self):
        keys = {self.t} | {f"{self.t}:{v}" for k, v in self.f if k == "config_key"}
        if self.op == "select" and keys & FAIL_TABLES:
            raise ConnectionError("synthetic source failure")
        return _ex(self)
    execute._r73 = True
    env._Query.execute = execute
