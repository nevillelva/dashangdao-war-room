"""PR-1 決策快照單元測試（離線；資料庫以假 client 模擬，不連 Supabase）。python3 test_decision_snapshot.py"""
import copy
import re

import numpy as np
import pandas as pd

import decision_snapshot as ds
import regime as rg

FAIL = []


def check(name, cond, extra=""):
    if not cond:
        FAIL.append(name)
        print("❌", name, extra)
    else:
        print("✅", name)


SHA = "a" * 40
ENV = {"GITHUB_SHA": SHA, "GITHUB_RUN_ID": "1234567", "GITHUB_RUN_ATTEMPT": "1", ds.WRITE_ENV: "1"}
CFG = {"k_slots": 20, "rules": ["chuan_e_ma60_40", "pullback_burst"], "breadth_min": 0.4}


def mkprices(n_sym=25, days=200, seed=3, start="2026-01-01"):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=days)
    out = {}
    for i in range(n_sym):
        c = 100 * np.cumprod(1 + rng.normal(0, 0.01, days))
        out[f"9{i:03d}"] = pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                                           "Volume": np.full(days, 1e6)}, index=idx)
    return out


# ------------------------------------------------------------------ 1. 正規化 JSON
check("JSON 鍵順序無關", ds.canonical_json({"b": 1, "a": 2}) == ds.canonical_json({"a": 2, "b": 1}))
check("NaN/Inf → null；tuple → list", ds.canonical_json({"x": float("nan"), "y": (1, 2), "z": float("inf")}) == '{"x":null,"y":[1,2],"z":null}')
check("numpy 純量可序列化", ds.canonical_json({"v": np.float64(1.5), "n": np.int64(3)}) == '{"n":3,"v":1.5}')
try:
    ds.canonical_json({"x": object()})
    check("不明型別拋 TypeError", False)
except TypeError:
    check("不明型別拋 TypeError", True)

# ------------------------------------------------------------------ 2. 版本識別
v = ds.version_identity(env=ENV, cfg=CFG, meta=ds.data_meta(mkprices(3, 10)))
check("五項版本識別齊全時 version_unknown 為空", v["version_unknown"] == [] and v["commit_sha"] == SHA and v["run_id"] == "1234567"
      and v["run_attempt"] == 1 and v["config_version"].startswith("cfg1:") and v["data_version"].startswith("dat1:"), v)
v0 = ds.version_identity(env={})
check("取不到版本 → None 並列入 version_unknown（不填 'local'）", v0["commit_sha"] is None and v0["run_id"] is None
      and v0["run_attempt"] is None and sorted(v0["version_unknown"]) == sorted(ds.VERSION_FIELDS), v0)
check("GITHUB_SHA='local' 不被當成 commit", ds.version_identity(env={"GITHUB_SHA": "local"})["commit_sha"] is None)
check("沒有 run_id 時 run_attempt 也是 None", ds.version_identity(env={"GITHUB_RUN_ATTEMPT": "2"})["run_attempt"] is None)
check("config_version 不受鍵順序影響", ds.config_version({"a": 1, "b": 2}) == ds.config_version({"b": 2, "a": 1}))
check("config_version 設定改變即改變", ds.config_version(CFG) != ds.config_version(dict(CFG, k_slots=19)))
check("config_version 含無法序列化值 → None", ds.config_version({"f": object()}) is None)
p1 = mkprices(3, 10)
p2 = copy.deepcopy(p1)
p2["9000"].iloc[0, p2["9000"].columns.get_loc("Close")] *= 0.97      # 模擬除權息後還原價改寫歷史
p3 = {k: v_.iloc[:-1] for k, v_ in p1.items()}                         # 少一根最新 K
dv1, dv2, dv3 = (ds.data_version(ds.data_meta(p)) for p in (p1, p2, p3))
check("data_version：還原價改寫歷史 → 改變", dv1 != dv2)
check("data_version：最新 K 日期不同 → 改變", dv1 != dv3)
check("data_version：同資料 → 相同", dv1 == ds.data_version(ds.data_meta(copy.deepcopy(p1))))
check("data_version：無資料 → None", ds.data_version(ds.data_meta({})) is None)

# ------------------------------------------------------------------ 3. decision 列與冪等鍵
PAY = {"sections": {"regime": {"data_status": "ok"}}}
r1 = ds.build_decision("bt_nightly", "2026-12-03", "completed", PAY, v, role="primary", run_date="2026-12-03",
                       data_asof="2026-12-03", data_status="ok")
check("decision 列通過驗證", ds.validate_row(r1) == [], ds.validate_row(r1))
r1b = ds.build_decision("bt_nightly", "2026-12-03", "completed", PAY, v, role="primary", data_status="ok")
check("同一 run attempt 重送 → 同一冪等鍵", r1["idempotency_key"] == r1b["idempotency_key"])
check("每列有自己的 decision_snapshot_id", r1["decision_snapshot_id"] != r1b["decision_snapshot_id"])
v_att2 = dict(v, run_attempt=2)
r2 = ds.build_decision("bt_nightly", "2026-12-03", "already_complete", PAY, v_att2, role="backup", data_status="ok")
check("不同 run attempt → 不同冪等鍵（重跑另留紀錄）", r2["idempotency_key"] != r1["idempotency_key"])
ru1 = ds.build_decision("bt_nightly", "2026-12-03", "completed", PAY, v0, data_status="ok")
ru2 = ds.build_decision("bt_nightly", "2026-12-03", "completed", {"sections": {"regime": {"data_status": "ok"}, "x": 1}}, v0, data_status="ok")
check("run_id 未知：內容相同才同鍵，不同內容不誤併", ru1["idempotency_key"] == ds.build_decision(
    "bt_nightly", "2026-12-03", "completed", PAY, v0, data_status="ok")["idempotency_key"] and ru1["idempotency_key"] != ru2["idempotency_key"])
check("run_id 未知的列仍可通過驗證（以 version_unknown 標示）", ds.validate_row(ru1) == [], ds.validate_row(ru1))

# ------------------------------------------------------------------ 4. 驗證負面案例
def bad(mut):
    r = copy.deepcopy(r1)
    mut(r)
    return ds.validate_row(r)


check("缺欄位被擋", bad(lambda r: r.pop("stage")))
check("多餘欄位被擋", bad(lambda r: r.__setitem__("foo", 1)))
check("日期格式錯誤被擋", bad(lambda r: r.__setitem__("signal_date", "2026/12/03")))
check("不存在的日期被擋", bad(lambda r: r.__setitem__("signal_date", "2026-02-30")))
check("evaluated_at 無時區被擋", bad(lambda r: r.__setitem__("evaluated_at", "2026-12-03T22:50:00")))
check("未知 outcome 被擋", bad(lambda r: r.__setitem__("outcome", "ok")))
check("payload 被竄改（雜湊不符）被擋", bad(lambda r: r["payload"].__setitem__("x", 1)))
check("decision 不可帶 supersedes_id", bad(lambda r: r.__setitem__("supersedes_id", r["decision_snapshot_id"])))
check("decision 不可帶延遲欄位", bad(lambda r: r.__setitem__("delay_trading_days", 0)))
check("version_unknown 與實際不一致被擋", bad(lambda r: r.__setitem__("commit_sha", None)))
check("commit_sha 格式錯誤被擋", bad(lambda r: (r.__setitem__("commit_sha", "local"))))
pi = {"sections": {"regime": {"data_status": "insufficient"}}}
ri = ds.build_decision("bt_nightly", "2026-12-03", "completed", pi, v, data_status="ok")
check("盤勢資料不足卻標 ok → 被擋（不得填正常值）", any("不得標成 ok" in x for x in ds.validate_row(ri)), ds.validate_row(ri))
ri2 = ds.build_decision("bt_nightly", "2026-12-03", "completed", pi, v, data_status=ds.derive_data_status(pi))
check("資料不足照實標 insufficient → 可保存", ds.validate_row(ri2) == [] and ri2["data_status"] == "insufficient", ds.validate_row(ri2))
check("沒有盤勢區塊 → not_evaluated（不預設 ok）", ds.derive_data_status({"sections": {}}) == "not_evaluated")

# ------------------------------------------------------------------ 5. 修正紀錄（append-only）
orig = copy.deepcopy(r1)
c1 = ds.build_correction(r1, {"sections": {"regime": {"data_status": "ok"}}, "fixed": True}, "營收資料晚到", v)
check("修正列通過驗證", ds.validate_row(c1) == [], ds.validate_row(c1))
check("原始列完全沒有被改動", r1 == orig)
check("修正列指向原列、保留原因、沿用訊號日", c1["supersedes_id"] == r1["decision_snapshot_id"] and c1["correction_reason"] == "營收資料晚到"
      and c1["signal_date"] == r1["signal_date"] and c1["decision_snapshot_id"] != r1["decision_snapshot_id"])
c1b = ds.build_correction(r1, {"sections": {"regime": {"data_status": "ok"}}, "fixed": True}, "營收資料晚到", v)
c2 = ds.build_correction(r1, {"sections": {"regime": {"data_status": "ok"}}, "fixed": True}, "另一原因", v)
check("同一修正重送 → 同鍵；不同原因 → 不同鍵", c1["idempotency_key"] == c1b["idempotency_key"] and c1["idempotency_key"] != c2["idempotency_key"])
for name, fn in (("修正原因空白被拒", lambda: ds.build_correction(r1, {}, "  ", v)),
                 ("修正沒有原列被拒", lambda: ds.build_correction({}, {}, "x", v))):
    try:
        fn()
        check(name, False)
    except ValueError:
        check(name, True)
check("修正自己被擋", bad(lambda r: (r.update(snapshot_kind="correction", outcome="correction", correction_reason="x",
                                            supersedes_id=r["decision_snapshot_id"]))))

# ------------------------------------------------------------------ 6. 延遲出場評估
TD = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]   # 12/05-06 週末
EX = {"reason": "stop_loss", "net_ret": -0.1, "days_held": 3}
e0 = ds.build_exit_eval("bt_nightly", 501, "2026-12-03", "2026-12-03", TD, EX, v)
check("當晚判定 → on_time、延遲 0", e0["delay_status"] == "on_time" and e0["delay_trading_days"] == 0 and ds.validate_row(e0) == [], ds.validate_row(e0))
e1 = ds.build_exit_eval("bt_nightly", 501, "2026-12-02", "2026-12-03", TD, EX, v)
check("晚一個交易日判定 → delayed、延遲 1、保留應評估日", e1["delay_status"] == "delayed" and e1["delay_trading_days"] == 1
      and e1["expected_eval_date"] == "2026-12-02" and e1["payload"]["evaluated_in_signal_date"] == "2026-12-03"
      and e1["payload"]["delayed_exit_evaluation"] is True)
e2 = ds.build_exit_eval("bt_nightly", 502, "2026-12-04", "2026-12-07", TD, EX, v)
check("跨週末只算交易日（12/04→12/07 = 1）", e2["delay_trading_days"] == 1)
eu = ds.build_exit_eval("bt_nightly", 503, "2026-12-04", "2026-12-07", None, EX, v)
check("沒有交易日曆 → unknown、天數 None、data_status 非 ok", eu["delay_status"] == "unknown" and eu["delay_trading_days"] is None
      and eu["data_status"] == "insufficient" and ds.validate_row(eu) == [], ds.validate_row(eu))
check("exit_eval 冪等鍵與執行無關（同一部位出場只一列）",
      e1["idempotency_key"] == ds.build_exit_eval("bt_nightly", 501, "2026-12-02", "2026-12-04", TD, EX, v_att2)["idempotency_key"])
check("exit_eval 的訊號日 = 觸及 K 棒日，不冒充決策日", e1["signal_date"] == "2026-12-02" and e1["snapshot_kind"] == "exit_eval")

# ------------------------------------------------------------------ 7. 漏跑偵測
m, st = ds.detect_missed_signal_dates("2026-12-01", "2026-12-04", TD)
check("12/01 完成、12/04 執行 → 漏 12/02、12/03", m == ["2026-12-02", "2026-12-03"] and st == "ok", m)
check("連續交易日 → 沒有漏跑", ds.detect_missed_signal_dates("2026-12-04", "2026-12-07", TD) == ([], "ok"))
check("不知道上次完成日 → unknown，不猜", ds.detect_missed_signal_dates(None, "2026-12-04", TD) == (None, "unknown"))
mr = ds.build_missed_run("bt_nightly", "2026-12-02", "2026-12-04", v)
check("漏跑列通過驗證、不補造訊號", ds.validate_row(mr) == [] and mr["payload"]["signals_backfilled"] is False
      and mr["data_status"] == "not_evaluated", ds.validate_row(mr))
check("同一漏跑日被不同執行偵測 → 同鍵", mr["idempotency_key"] == ds.build_missed_run("bt_nightly", "2026-12-02", "2026-12-07", v_att2)["idempotency_key"])

# ------------------------------------------------------------------ 8. 股票池逐層、盤勢、gates
L = ds.universe_layers(["1", "2", "3", "4", "5"], ["1", "2", "3", "4"], ["1", "2", "3", "4"], ["1", "2", "3"], ["1", "2"])
check("股票池逐層檔數", L["counts"] == {"target": 5, "downloaded_len300": 4, "after_cut_len300": 4, "uprices": 3, "valid_return_on_asof": 2}, L)
check("股票池逐層缺漏名單", L["dropped"]["target->downloaded_len300"] == ["5"] and L["dropped"]["uprices->valid_return_on_asof"] == ["3"])
P = mkprices(25, 200)
R = ds.regime_section(P, None)
d_, fl_, info_ = rg.today_flags(P)
check("盤勢區塊與既有 today_flags 結果一致", R["asof"] == d_ and R["flags"] == fl_ and R["raw"]["n"] == info_["n_stocks"], (R["asof"], d_))
check("資料充足 → data_status ok", R["data_status"] == "ok" and len(R["valid_return_symbols"]) == 25)
Rs = ds.regime_section(mkprices(10, 200), None)
check("成分少於 20 檔 → insufficient（不落入 NORMAL）", Rs["data_status"] == "insufficient" and not Rs["flags"]["stress"] and not Rs["flags"]["no_stress"])
Rw = ds.regime_section(mkprices(25, 40), None)
check("暖機期：指標不完整被標出；狀態與既有定義一致（有壓力旗標成立才算 ok，否則 insufficient）",
      Rw["indicators_complete"] is False and not Rw["flags"]["no_stress"]
      and Rw["data_status"] == ("ok" if Rw["flags"]["stress"] else "insufficient"), (Rw["data_status"], Rw["flags"]["stress"]))
check("資料充足 → indicators_complete True", R["indicators_complete"] is True)
Re = ds.regime_section({"x": "不是 DataFrame"}, None)
check("盤勢計算例外 → error，不拋出", Re["data_status"] == "error" and Re["flags"] is None)
INFO = {"signal_date": "2026-12-03", "breaker": "", "cap_dropped": [{"symbol": "9998", "why": "x"}], "by_rule": {"a": 1}}
INFO0 = copy.deepcopy(INFO)
G = ds.gates_section_from_bt_info(INFO)
check("gates 區塊只讀 info、不改動", INFO == INFO0 and G["cap_dropped"] == INFO["cap_dropped"] and G["slot_dropped"] == [])

# ------------------------------------------------------------------ 9. Collector 不拋例外
col = ds.Collector()
col.add("ok", lambda: {"a": 1})
col.add("boom", lambda: 1 / 0)
col.add("unserializable", lambda: {"x": object()})
col.fail_open("risk_budget", RuntimeError("x"))
pl = col.payload()
check("Collector：錯誤被記錄而非拋出", pl["sections"] == {"ok": {"a": 1}} and len(pl["collector_errors"]) == 2
      and pl["fail_open_events"] == [{"point": "risk_budget", "error": "RuntimeError"}], pl)


# ------------------------------------------------------------------ 10. 寫入器（假 client）
class PgErr(Exception):
    def __init__(self, code):
        super().__init__(f"pg error {code}")
        self.code = code


class FakeDB:
    """模擬 decision_snapshot 表：idempotency_key 唯一＋(stage, signal_date) 的 completed decision 唯一。呼叫 update/delete 直接失敗。"""

    def __init__(self):
        self.rows, self.calls, self.fail_next, self.empty_reply = [], [], [], False

    def table(self, name):
        assert name == ds.TABLE, name
        return Q(self)


class Q:
    def __init__(self, db):
        self.db, self.op, self.payload, self.filters = db, None, None, {}

    def upsert(self, row, on_conflict=None, ignore_duplicates=False):
        assert on_conflict == "idempotency_key" and ignore_duplicates is True
        self.op, self.payload = "insert_ignore", copy.deepcopy(row)
        return self

    def select(self, cols):
        self.op = "select"
        return self

    def eq(self, k, v_):
        self.filters[k] = v_
        return self

    def limit(self, n):
        return self

    def update(self, *a, **k):
        raise AssertionError("寫入器不得呼叫 update")

    def delete(self, *a, **k):
        raise AssertionError("寫入器不得呼叫 delete")

    def execute(self):
        db = self.db
        db.calls.append(self.op)
        if db.fail_next:
            raise db.fail_next.pop(0)

        class Resp:
            pass
        rsp = Resp()
        if self.op == "select":
            rsp.data = [r for r in db.rows if all(r.get(k) == v_ for k, v_ in self.filters.items())][:1]
            return rsp
        row = self.payload
        if any(r["idempotency_key"] == row["idempotency_key"] for r in db.rows):
            rsp.data = []
            return rsp
        if row["snapshot_kind"] == "decision" and row["outcome"] == "completed" and any(
                r["snapshot_kind"] == "decision" and r["outcome"] == "completed" and r["stage"] == row["stage"]
                and r["signal_date"] == row["signal_date"] for r in db.rows):
            raise PgErr("23505")
        db.rows.append(row)
        rsp.data = [] if db.empty_reply else [row]
        return rsp


db = FakeDB()
w_off = ds.SnapshotWriter(db, enabled=True, env={})
res = w_off.write(r1)
check("預設關閉：沒有環境變數 → disabled、未保存、未碰資料庫", res.status == "disabled" and not res.saved and db.calls == [])
check("enabled=False → disabled", ds.SnapshotWriter(db, enabled=False, env=ENV).write(r1).status == "disabled")
w = ds.SnapshotWriter(db, enabled=True, env=ENV)
res = w.write(r1)
check("寫入成功 → written、saved", res.status == "written" and res.saved and len(db.rows) == 1, res)
res = w.write(copy.deepcopy(r1))
check("同列重送 → duplicate、仍只有 1 列", res.status == "duplicate" and res.saved and len(db.rows) == 1, res)
r1x = copy.deepcopy(r1b)
r1x["payload"] = {"sections": {"regime": {"data_status": "ok"}}, "changed": 1}
r1x["payload_hash"] = ds.payload_hash(r1x["payload"])
r1x["idempotency_key"] = r1["idempotency_key"]
before = copy.deepcopy(db.rows)
res = w.write(r1x)
check("同鍵不同內容 → conflict、未保存、原列不被覆寫", res.status == "conflict" and not res.saved and db.rows == before, res)
r_other = ds.build_decision("bt_nightly", "2026-12-03", "completed", PAY, dict(v, run_id="999"), data_status="ok")
res = w.write(r_other)
check("同訊號日第二筆 completed 決策 → conflict（不產生重複決策）", res.status == "conflict" and not res.saved and len(db.rows) == 1, res)
res = w.write(r2)
check("同訊號日的 already_complete 重跑紀錄可保存", res.status == "written" and len(db.rows) == 2, res)

db2 = FakeDB()
db2.fail_next = [ConnectionError("t")]
res = ds.SnapshotWriter(db2, enabled=True, env=ENV).write(r1)
check("暫時錯誤重試一次後成功", res.status == "written" and db2.calls.count("insert_ignore") == 2, (res, db2.calls))
db3 = FakeDB()
db3.fail_next = [ConnectionError("a"), ConnectionError("b")]
res = ds.SnapshotWriter(db3, enabled=True, env=ENV).write(r1)
check("持續錯誤 → failed、未保存、不拋例外", res.status == "failed" and not res.saved and db3.rows == [], res)
db4 = FakeDB()
db4.fail_next = [PgErr("42P01")]
res = ds.SnapshotWriter(db4, enabled=True, env=ENV).write(r1)
check("表不存在 → failed、不重試", res.status == "failed" and db4.calls == ["insert_ignore"], (res, db4.calls))
db5 = FakeDB()
db5.empty_reply = True
res = ds.SnapshotWriter(db5, enabled=True, env=ENV).write(r1)
check("回應為空但查得到同內容 → duplicate（以查詢確認）", res.status == "duplicate" and db5.calls == ["insert_ignore", "select"], (res, db5.calls))


class Blackhole(FakeDB):
    def table(self, name):
        q = Q(self)
        q.execute = lambda: type("R", (), {"data": []})()
        return q


res = ds.SnapshotWriter(Blackhole(), enabled=True, env=ENV).write(r1)
check("回應為空且查無此鍵 → unconfirmed、未保存（不偽裝成功）", res.status == "unconfirmed" and not res.saved, res)
db6 = FakeDB()
bad_row = copy.deepcopy(r1)
bad_row["signal_date"] = "bad"
res = ds.SnapshotWriter(db6, enabled=True, env=ENV).write(bad_row)
check("不合格列 → invalid、不碰資料庫", res.status == "invalid" and db6.calls == [] and not res.saved, res)
src = open(ds.__file__, encoding="utf-8").read()
_writer_src = src.split("class SnapshotWriter")[1].split("\ndef log_line")[0]
check("寫入器類別沒有 update／delete 呼叫", not re.search(r"\.(update|delete)\(", _writer_src) and "upsert(" in _writer_src)
check("寫入器只使用 decision_snapshot 這張表", src.count('TABLE = "decision_snapshot"') == 1 and "system_portfolio" not in src.split("class SnapshotWriter")[1])

# ------------------------------------------------------------------ 11. 日誌不含代號／價格
rp = ds.build_decision("bt_nightly", "2026-12-03", "completed",
                       {"sections": {"regime": {"data_status": "ok"}, "universe": L,
                                     "gates": {"picked": [{"symbol": "9998", "ref_close": 123.45}]}}}, v, data_status="ok")
line = ds.log_line(rp, ds.WriteResult("written", rp["decision_snapshot_id"]))
check("日誌單行不含 4 位數代號或價格", not re.search(r"(?<![\d.])[1-9]\d{3}(?![\d.])", line.replace(rp["decision_snapshot_id"], ""))
      and "123" not in line and "counts[" in line, line)

# ------------------------------------------------------------------ 12. 保留期限
import db_maintenance as dm   # noqa: E402
check("decision_snapshot 不在任何自動刪除清單", "decision_snapshot" not in open(dm.__file__, encoding="utf-8").read())

print("\n結果：", "全部通過" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}")
raise SystemExit(1 if FAIL else 0)
