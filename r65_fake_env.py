"""R65 驗收用的合成環境：假 Supabase（哨兵資料、記錄寫入、可切換雲端正常/拒絕/失聯）、合成回測引擎、斷網。
全部是捏造的測試值，不含任何真實持倉或研究結果。必須在工作目錄的可拋棄副本內使用。"""
import json, os

TODAY = "2026-12-23"
ADMIN_PIN, VIEWER_PIN = "adm-test-only", "view-test-only"
MODE = {"cloud": "ok", "quote": "fail"}
WRITES = []   # (op, table)
PAYLOADS = []   # (table, payload)
PREHEAT_TOKEN = "preheat-test-only"
QUOTE_PRICE = 123.45   # 合成的即時報價
# 哨兵：管理者看得到、唯讀一個都不能出現
SENTINELS = ["9911", "98765.4", "9922", "9923", "9924", "9925", "哨兵", "87654", "55443322", "55,443,322", "9933", "76543", "5555",
             "9944", "65432", "9955", "34567", "9966", "9977", "9988"]


def found(text, sentinels=None):
    """文字內出現的哨兵。數字哨兵左側不得接數字或小數點（避免時間戳、版面比例剛好含同樣數字而誤判）；
    右側可接數字，所以 65432.1、98765.43、34567 之類的真值仍抓得到。"""
    import re
    return sorted(s for s in (sentinels or SENTINELS)
                  if (re.search(r"(?<![0-9.])" + re.escape(s), text) if s[0].isdigit() else s in text))


def _sp(sym, status, trade_type, **k):
    return dict({"id": int(sym), "symbol": sym, "name": "哨兵倉", "status": status, "trade_type": trade_type, "side": "long",
                 "trigger_source": "manual", "entry_date": "2026-12-01", "entry_price": 87654.32, "shares": 6000, "capital": 100000,
                 "strategy_tag": "chuan_e_ma60_40", "select_reason": "哨兵理由", "def_line": 1.0, "take_profit": 2.0}, **k)


def _closed(sym, tt):
    return _sp(sym, "closed", tt, exit_date="2026-12-10", exit_price=99999.0, exit_reason="take_profit", realized_roi=12.3, realized_pnl=55443322)


TABLES = {
    "system_config": [{"config_key": "preheat_token", "config_value": PREHEAT_TOKEN}],
    "user_state": [{"state_key": "commander_main", "state_value": {
        "portfolio": {"9911": {"entry_price": 98765.43, "qty": 7, "side": "long"}},
        "pinned_stocks": {"2330": "哨兵標籤"}, "observe_stocks": {}, "analysis_history": {"9911": "哨兵分析"}}}],
    "system_portfolio": [_sp("9922", "holding", "swing_bt"), _sp("9923", "holding", "swing"), _closed("9924", "swing_bt"), _closed("9925", "swing")],
    "manual_paper_trades": [{"trade_id": 1, "symbol": "9933", "stock_name": "哨兵手動", "side": "多", "lots": 5555, "entry_price": 76543.21,
                             "status": "open", "entry_ts": TODAY}],
    "etf_trades": [{"id": 1, "symbol": "9966", "trade_date": "2026-01-02", "side": "buy", "shares": 4000, "price": 65432.1, "fee": 1, "note": "哨兵ETF"}],
    "system_run_log": [{"run_date": TODAY, "stage": "tail_entry", "note": "哨兵日誌", "picked_count": 1, "executed_count": 1,
                        "gate_status": "normal", "created_at": TODAY}],
    "nightly_analysis_report": [{"id": 1, "run_date": TODAY, "section_title": "哨兵報告", "content_markdown": "哨兵內容", "created_at": TODAY,
                                 "saved_permanently": True}],
    "backtest_runs": [{"run_id": 5, "run_time": TODAY, "stock_list": "9977", "years": 1, "atr_multiplier": 1.0, "enable_doomsday": 0,
                       "use_market_regime": 1, "sample_count": 1, "mode": m} for m in ("technical", "filter")],
    "api_key_usage_snapshot": [{"checked_at": TODAY + "T02:30:00+00:00", "source": "finmind", "token_label": "哨兵金鑰", "used_count": 1, "limit_count": 600}],
    "cleanup_flags": [{"id": 1, "table_name": "哨兵表", "trade_date": TODAY, "row_count": 1, "median_count": 9, "reason": "哨兵清理",
                       "status": "pending", "flagged_at": TODAY + "T00:00:00+00:00"}],
    "premarket_brief": [{"brief_date": TODAY, "status": "sent", "supplement": {}, "brief": {
        "generated_hm": "05:30", "us_line": "公開美股摘要", "ai_overview": "哨兵總評",
        "picks": [{"symbol": "9944", "name": "哨兵早盤", "own": True, "bias": "中性", "events": []},
                  {"symbol": "2317", "name": "公開個股", "own": False, "bias": "中性", "events": []}],
        "calendar": {"own_flags": ["哨兵提醒(9944)"], "meetings": []}}}],
}


class _Res:
    def __init__(self, data):
        self.data, self.count = data, len(data)


class _Query:
    def __init__(self, table, op="select", payload=None):
        self.t, self.op, self.f, self.p = table, op, [], payload

    def eq(self, k, v):
        self.f.append((k, v)); return self

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name == "not_":
            return self
        return lambda *a, **k: self

    def execute(self):
        if MODE["cloud"] == "down" and self.t.startswith("backtest_"):
            raise ConnectionError("synthetic outage")
        if self.op != "select":
            WRITES.append((self.op, self.t))
            PAYLOADS.append((self.t, self.p))
            if MODE["cloud"] == "refuse" and self.t.startswith("backtest_"):
                raise PermissionError("synthetic refusal")
            return _Res([{"run_id": 77}])
        return _Res([dict(r) for r in TABLES.get(self.t, []) if all(str(r.get(k, v)) == str(v) for k, v in self.f)])


class _Table:
    def __init__(self, name):
        self.n = name

    def select(self, *a, **k): return _Query(self.n)
    def insert(self, p=None, *a, **k): return _Query(self.n, "insert", p)
    def update(self, p=None, *a, **k): return _Query(self.n, "update", p)
    def upsert(self, p=None, *a, **k): return _Query(self.n, "upsert", p)
    def delete(self, *a, **k): return _Query(self.n, "delete")


class _Client:
    def table(self, name): return _Table(name)
    from_ = table
    def rpc(self, fn, *a, **k): return _Query("rpc:" + fn, "rpc")


def install():
    """在匯入 App 之前呼叫。"""
    import requests, supabase
    supabase.create_client = lambda *a, **k: _Client()

    def _offline(*a, **k):
        raise requests.exceptions.ConnectionError("offline test")
    requests.Session.request = _offline
    with open("54088_database.json", "w", encoding="utf-8") as f:
        json.dump({"portfolio": {"9955": {"entry_price": 34567.89, "qty": 3}}, "pinned_stocks": {"2330": "哨兵本機標籤"}}, f)
    import pandas as pd
    import yfinance
    import dashangdao_helpers as H
    import warroom_core as W

    class _Ticker:
        def __init__(self, *a, **k): self.info = {}
        @property
        def fast_info(self): raise ConnectionError("offline test")
        def history(self, *a, **k):
            if MODE["quote"] != "ok":
                raise ConnectionError("offline test")
            idx = pd.bdate_range(end=TODAY, periods=130)
            close = [100 + i * 0.18 for i in range(130)]
            return pd.DataFrame({"Open": close, "High": [c + 1 for c in close], "Low": [c - 1 for c in close],
                                 "Close": close, "Volume": [3_000_000.0] * 130}, index=idx)
    yfinance.Ticker = _Ticker
    _live = H._get_live_quotes_pair_cached

    def _quotes(pairs):
        if MODE["quote"] != "ok":
            return _live(pairs)
        q = {"ok": True, "price": QUOTE_PRICE, "time": "10:00:00", "date": TODAY.replace("-", ""), "change_pct": 1.0,
             "open": 122.0, "high": 124.0, "low": 121.0, "prev_close": 122.2, "bids": [], "asks": []}
        return {p[0]: dict(q) for p in pairs}, None
    H._get_live_quotes_pair_cached = _quotes
    rows = [{"stock": "2330", "date": "2026-01-02", "signal": "🔥 偏多攻擊", "future_3d_ret": 1.0, "future_5d_ret": 1.0,
             "future_10d_ret": 2.0, "is_breached": 0, "filter": "查1"}]
    summary = pd.DataFrame([{"訊號": "🔥 偏多攻擊", "樣本數": 1}])
    H.run_signal_backtest = lambda *a, **k: ([dict(r) for r in rows], summary)
    W.run_filter_backtest = lambda *a, **k: ([dict(r) for r in rows], None)
    H.run_filter_backtest = W.run_filter_backtest
    H.summarize_filter_backtest = lambda r: summary
    H.summarize_filter_backtest_walkforward = lambda r: pd.DataFrame()
    W.summarize_filter_backtest = H.summarize_filter_backtest
    W.summarize_filter_backtest_walkforward = H.summarize_filter_backtest_walkforward
