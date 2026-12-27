"""歷史檢討補正：執行真 paper 模組，DB 與 Storage 僅用離線記憶體介面。"""
import copy

import paper_daily as P
import paper_forward as F
import paper_ledger as L
import test_paper_daily as T
import test_paper_forward as TF


class Store:
    def __init__(self):
        self.objects, self.times = {}, {}
        self.clock = 0

    def ensure_bucket(self):
        pass

    def put(self, path, data):
        self.clock += 1
        self.objects[path] = bytes(data)
        self.times[path] = f"{self.clock:012d}"

    def get(self, path):
        return self.objects.get(path)

    def list(self, prefix):
        return [(p, self.times[p]) for p in sorted(self.objects) if p.startswith(prefix + "/")]


def days(n=25):
    out = ["2026-06-01"]
    while len(out) < n:
        out.append(F.next_trading_day(out[-1], F.tw_calendar.CLOSED))
    return out


def update(db, day, text):
    rep = copy.deepcopy(P.load_report(db, day))
    rep["檢討補正"] = text
    P.save(db, rep, base=L.base(db, day))
    return rep


def test_slimmed_update_archives_full_book_and_restores_latest_review():
    db, store, ds = T.DB({}), Store(), days()
    for i, day in enumerate(ds):
        TF.step(db, day, closed=F.tw_calendar.CLOSED, **({"activation": day} if not i else {}))
    assert len(L.archive_missing(db, store)) == 25
    assert len(L.slim(db, store)["slimmed"]) == 15
    assert L.archive_missing(db, store) == []  # 瘦身本身不重複封存完整原文
    # 同時測最新頁外與最新頁內的已瘦身列。
    expected = {}
    for day in (ds[0], ds[10]):
        rep = update(db, day, "補齊歷史檢討 " + day)
        old = F.restore(store, rep["前瞻"]["帳封存"]["path"])
        expected[day] = {**rep, "前瞻": {**{k: v for k, v in rep["前瞻"].items() if k != "帳封存"}, "帳": old["前瞻"]["帳"]}}
    added = L.archive_missing(db, store)
    assert len(added) == 2
    for path in added:
        restored = F.restore(store, path)
        assert restored == expected[restored["日期"]]
        assert set(restored["前瞻"]["帳"]) == {"base", "chuan3", "near120"}
    assert L.archive_missing(db, store) == []
    assert L.slim(db, store)["slimmed"] == []
    db.src[P.TABLE] = []  # 隔離假庫模擬全部遺失
    assert L.restore_chain(db, store)["restored"] == ds
    for day, rep in expected.items():
        assert P.load_report(db, day) == rep
    nxt = F.next_trading_day(ds[-1], F.tw_calendar.CLOSED)
    assert len(TF.step(db, nxt, closed=F.tw_calendar.CLOSED)["帳"]["base"]["days"]) == 26


def test_old_page_unadvanced_review_updates_are_not_skipped():
    db, store, ds = T.DB({}), Store(), days()
    for day in ds:
        P.save(db, {"日期": day, "前瞻": {"狀態": "尚未啟用"}})
    assert len(L.archive_missing(db, store)) == 25
    rep = update(db, ds[0], "最新頁已封存仍須掃描舊頁")
    added = L.archive_missing(db, store)
    assert len(added) == 1 and F.restore(store, added[0]) == rep
    assert L.archive_missing(db, store) == []
    db.src[P.TABLE] = []
    assert len(L.restore_chain(db, store)["restored"]) == 25
    assert P.load_report(db, ds[0]) == rep


def test_missing_slim_archive_fails_without_archiving_incomplete_book():
    db, store, ds = T.DB({}), Store(), days(11)
    for i, day in enumerate(ds):
        TF.step(db, day, closed=F.tw_calendar.CLOSED, **({"activation": day} if not i else {}))
    L.slim(db, store)
    rep = update(db, ds[0], "不可用缺少帳的報告當備份")
    del store.objects[rep["前瞻"]["帳封存"]["path"]]
    before = set(store.objects)
    try:
        L.archive_missing(db, store)
    except RuntimeError:
        pass
    else:
        raise AssertionError("missing full archive must fail")
    assert set(store.objects) == before


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            print(name, "OK")
