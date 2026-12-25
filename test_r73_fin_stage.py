"""【R73-C】stage_financial_health_scan 接線：日曆季內查過但財報仍停在舊季的股票要重查（合成資料、假資料庫、無網路）。"""
import datetime as dt
import sys
import system_scheduler as S

FAILS, FETCHED, WRITTEN = [], [], []


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {info}"))
    if not ok:
        FAILS.append(name)


class _Now(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 25, 10, 0, tzinfo=tz)


ROWS = [{"symbol": "1101", "scan_quarter": "2026Q4", "quarter_date": "2026-06-30", "scan_date": "2026-10-05"},
        {"symbol": "1102", "scan_quarter": "2026Q4", "quarter_date": "2026-09-30", "scan_date": "2026-12-01"}]


class _Q:
    def __init__(self, t): self.t = t
    def select(self, *a, **k): return self
    def upsert(self, row, **k):
        WRITTEN.append(row["symbol"]); return self
    def insert(self, *a, **k): return self
    def execute(self):
        return type("R", (), {"data": ROWS if self.t == "financial_health_snapshot" else []})()


class _SB:
    def table(self, t): return _Q(t)


S.datetime = _Now
S.time.sleep = lambda *_: None
S.get_broker_flows_target_symbols = lambda sb: ["1101", "1102"]
S.fetch_financial_health = lambda code, token: (FETCHED.append(code), {"quarter_date": "2026-09-30"})[1]
S.compute_financial_risk_score = lambda fh: None
S.stage_financial_health_scan(_SB())
check("只重查停在 6/30 的那檔", FETCHED == ["1101"] and WRITTEN == ["1101"], (FETCHED, WRITTEN))
print("失敗", len(FAILS))
sys.exit(1 if FAILS else 0)
