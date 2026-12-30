import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import datetime as dt
import calendar as _cal

def ns(s):
    """台北牆鐘時間字串 → 永豐 ts（naive epoch 奈秒）"""
    t = dt.datetime.strptime(s, "%Y-%m-%d %H:%M")
    return _cal.timegm(t.timetuple()) * 1_000_000_000

def kb(rows):
    """rows: (時間, o, h, l, c, 張數) → 永豐 kbars 形狀的 dict"""
    d = {k: [] for k in ("ts", "Open", "High", "Low", "Close", "Volume", "Amount")}
    for t, o, h, l, c, v in rows:
        d["ts"].append(ns(t)); d["Open"].append(o); d["High"].append(h); d["Low"].append(l)
        d["Close"].append(c); d["Volume"].append(v); d["Amount"].append(c * v * 1000)
    return d

class Usage:
    def __init__(self, used, limit): self.bytes, self.limit_bytes, self.remaining_bytes = used, limit, limit - used

class FakeAPI:
    """假的永豐：只實作查詢。script 依序給 kbars 回應（dict 或 Exception）"""
    def __init__(self, script=None, limit=500_000_000, per_call=1_000_000, data=None):
        self.script, self.data = list(script or []), data
        self.used, self.limit, self.per_call, self.calls = 0, limit, per_call, []
    def usage(self): return Usage(self.used, self.limit)
    def kbars(self, contract, start, end, timeout=30000):
        self.calls.append((contract, start, end)); self.used += self.per_call
        if self.data is not None: return self.data(contract, start, end)
        r = self.script.pop(0) if self.script else kb([])
        if isinstance(r, Exception): raise r
        return r
