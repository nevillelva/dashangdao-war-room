import datetime as dt, itertools, shutil
from conftest import FakeAPI, kb
from sj5m.remote import run_remote, ROOT

class FakeStore:
    def __init__(self):
        self.items, self.seq, self.log = {}, itertools.count(1), []   # id -> (parent, name, bytes|None)
    def _new(self, parent, name, data):
        i = str(next(self.seq)); self.items[i] = (parent, name, data); return i
    def find_folder(self, name):
        return next((i for i, (p, n, d) in self.items.items() if n == name and d is None), None)
    def mkdir(self, parent, name): return self._new(parent, name, None)
    def list(self, parent): return {n: i for i, (p, n, d) in self.items.items() if p == parent}
    def download(self, i): return self.items[i][2]
    def create(self, parent, name, data):
        assert name not in self.list(parent), "覆寫"
        self.log.append(("create", name)); return self._new(parent, name, data)
    def update(self, i, data):
        p, n, _ = self.items[i]; self.log.append(("update", n)); self.items[i] = (p, n, data)
    def path(self, i):
        p, n, _ = self.items[i]
        return n if p is None else self.path(p) + "/" + n
    def files(self): return {self.path(i): d for i, (p, n, d) in self.items.items() if d is not None}

def data(c, start, end): return kb([(f"{start} 09:01", 10, 10, 10, 10, 1)])

UNI = [{"stock_id": s, "market": "TSE", "first_date": "2023-04-01", "last_date": "2023-05-22"}
       for s in ("1101", "2330", "6861", "9999")]
NIGHT = dt.datetime(2026, 1, 5, 20, 0)

def go(store, work, api, day=0, **kw):
    shutil.rmtree(work, ignore_errors=True)   # 每次執行都是全新的機器
    return run_remote(api, store, UNI, work, contract_of=lambda s, m: s, multiplier=1000,
                      sleep=lambda s: None, now=lambda: NIGHT + dt.timedelta(days=day), **kw)

def test_first_run_is_three_stock_check_then_full(tmp_path):
    st = FakeStore()
    s = go(st, tmp_path / "w", FakeAPI(data=data))
    assert s["mode"] == "test" and s["passed"] and s["stocks_total"] == 3
    f = st.files()
    assert f"{ROOT}/驗證/5m/2330.csv.gz" in f and f"{ROOT}/驗證/通過.txt" in f
    s = go(st, tmp_path / "w", FakeAPI(data=data), day=1)
    assert s["mode"] == "full" and s["stocks_done"] == 4
    assert f"{ROOT}/全市場/5m/9999.csv.gz" in st.files()

def test_resume_across_fresh_machines_without_overwrite_or_refetch(tmp_path):
    st = FakeStore()
    go(st, tmp_path / "w", FakeAPI(data=data))
    api = FakeAPI(data=data, per_call=100_000_000)
    s1 = go(st, tmp_path / "w", api, day=1, reserve_bytes=0, budget_bytes=300_000_000)
    assert len(api.calls) == 3 and s1["tasks_left"] == 5
    before = {k: v for k, v in st.files().items() if "/state/" not in k}
    api2 = FakeAPI(data=data)
    s2 = go(st, tmp_path / "w", api2, day=2)
    assert len(api2.calls) == 5 and s2["tasks_left"] == 0 and s2["stocks_done"] == 4
    after = st.files()
    assert all(after[k] == v for k, v in before.items())
    s3 = go(st, tmp_path / "w", FakeAPI(data=data), day=3)
    assert s3["tasks_left"] == 0 and s3["audited_stocks"] == 0

def test_shard_uploaded_but_progress_lost_is_adopted(tmp_path):
    st = FakeStore()
    go(st, tmp_path / "w", FakeAPI(data=data))
    go(st, tmp_path / "w", FakeAPI(data=data), day=1)
    full = st.find_folder("全市場")
    state = st.list(full)["state"]
    del st.items[st.list(state)["ledger.sqlite"]]
    api = FakeAPI(data=data)
    s = go(st, tmp_path / "w", api, day=2)
    assert s["mode"] == "full" and s["tasks_left"] == 0 and api.calls == []
