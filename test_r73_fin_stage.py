"""【R73-C】stage_financial_health_scan 接線：日曆季內查過但財報仍停在舊季的股票要重查（合成資料、假資料庫、無網路）。"""
import datetime as dt
import sys
import system_scheduler as S

FAILS, FETCHED, WRITTEN, LOGS = [], [], [], []


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  -> {info}"))
    if not ok:
        FAILS.append(name)


class _Now(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 25, 10, 0, tzinfo=tz)


ROWS = [{"symbol": "1101", "scan_quarter": "2026Q4", "quarter_date": "2026-06-30", "scan_date": "2026-10-05"},
        {"symbol": "1102", "scan_quarter": "2026Q4", "quarter_date": "2026-09-30", "scan_date": "2026-12-01"},
        {"symbol": "9901", "scan_quarter": "2026Q3", "quarter_date": "2026-06-30", "scan_date": "2026-09-01"}]


class _Q:
    def __init__(self, t): self.t = t
    def select(self, *a, **k): return self
    def upsert(self, row, **k):
        WRITTEN.append(row["symbol"])
        for r in ROWS:
            if r["symbol"] == row["symbol"]:
                r.update(row)
        return self
    def insert(self, row=None, **k):
        LOGS.append(row or {}); return self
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
note = LOGS[-1].get("note", "")
check("執行紀錄印落後剩餘：範圍內 0、範圍外 1", "範圍內落後0檔" in note and "範圍外落後1檔" in note, note)

# 分批大小：可用環境變數控制；不合法值回到預設 20，上限 100
import os
for raw, want in (("", 20), ("abc", 20), ("0", 20), ("-3", 20), ("50", 50), ("999", 100)):
    os.environ["FINANCIAL_HEALTH_BATCH_SIZE"] = raw
    got = S._fin_health_batch_size()
    check(f"分批 {raw!r}→{want}", got == want, got)
os.environ["FINANCIAL_HEALTH_BATCH_SIZE"] = ""

# 抓回來沒有季度：不得蓋掉既有有效值
FETCHED.clear(); WRITTEN.clear()
ROWS[0].update(quarter_date="2026-06-30", scan_date="2026-10-05")
S.fetch_financial_health = lambda code, token: {"quarter_date": None}
S.stage_financial_health_scan(_SB())
check("無季度的結果不覆蓋既有 6/30", WRITTEN == [], WRITTEN)

src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".github/workflows/system_scheduler.yml"), encoding="utf-8").read()
check("workflow 有分批輸入並接到環境變數",
      "financial_health_batch_size:" in src and "FINANCIAL_HEALTH_BATCH_SIZE: ${{ github.event.inputs.financial_health_batch_size }}" in src)
print("失敗", len(FAILS))
sys.exit(1 if FAILS else 0)
