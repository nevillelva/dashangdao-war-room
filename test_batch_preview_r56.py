# -*- coding: utf-8 -*-
"""【R56】同批檔案跨檔比對：預覽就看得到相同重複與異值衝突，衝突檔預設不匯入，逐檔選擇後才寫。全部用編造資料。"""
import os

import pytest

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M
import research_import_ui_r55 as UI
from test_research_import_ui_r55 import APP, CHANGED, SYN, html, page, syn, tree

ROW = F.twse_month()[3]                                                     # 113/01/02 收 100.50
FEB = [["113/02/01", "1,000", "100,000", "100.00", "101.00", "99.00", "100.00", "0.00", "1", ""]]


def feb(name="SYNTHETIC_feb.csv"):
    return name, F.csv_bytes(F.twse_month(FEB, title="113年02月 9999 測試股份           各日成交資訊"))


def pre(tmp_path, files, opt=SYN):
    return UI.preview_batch(files, opt, str(tmp_path / "s"))


# ---------- 案例一：同鍵同值 ----------
def test_same_key_same_value_is_reported_and_counted_once(tmp_path):
    files = [syn(name="SYNTHETIC_a.csv"), syn([ROW], "SYNTHETIC_b.csv")]
    p = pre(tmp_path, files)
    assert p["cross"]["pairs"] == [{"a": 0, "b": 1, "same": 1, "conflicts": []}] and not p["cross"]["conflict"]
    plan = UI.make_plan(p, set())
    assert plan["files"] == [0, 1] and not plan["clash"]
    assert [(r["檔案序"], r["日期"], r["動作"]) for r in plan["rows"]] == [
        (1, "2024-01-02", "新增"), (1, "2024-01-03", "新增"), (1, "2024-01-04", "新增"), (1, "2024-01-08", "新增"),
        (2, "2024-01-02", "不變（第 1 檔已有相同值）")]
    got = UI.run_batch([files[i] for i in plan["files"]], SYN, str(tmp_path / "s"), False)
    assert [(r["added"], r["unchanged"]) for r in got] == [(4, 0), (0, 1)] and len(UI.stored_rows(str(tmp_path / "s"), M.SYNTHETIC)) == 4


# ---------- 案例二：同鍵異值 ----------
def test_same_key_different_value_blocks_both_files_by_default(tmp_path):
    p = pre(tmp_path, [syn(name="SYNTHETIC_a.csv"), syn(CHANGED, "SYNTHETIC_b.csv"), feb()])
    assert not os.path.exists(tmp_path / "s")                               # 預覽不碰匯入庫
    assert p["cross"]["pairs"][0]["conflicts"] == [{"market": "TWSE", "symbol": "9999", "date": "2024-01-02", "fields": ["close"],
                                                    "a_values": {"close": "100.5"}, "b_values": {"close": "101"}}]
    assert p["cross"]["conflict"] == {0: {1}, 1: {0}}
    plan = UI.make_plan(p, set())
    assert plan["files"] == [2] and {r["檔案序"] for r in plan["rows"]} == {3}


def test_choosing_one_conflicting_file_imports_only_that_one(tmp_path):
    files = [syn(name="SYNTHETIC_a.csv"), syn(CHANGED, "SYNTHETIC_b.csv"), feb()]
    p = pre(tmp_path, files)
    plan = UI.make_plan(p, {1})
    assert plan["files"] == [1, 2] and not plan["clash"]
    got = UI.run_batch([files[i] for i in plan["files"]], SYN, str(tmp_path / "s"), False)
    assert {r["status"] for r in got} == {"imported"}
    rows = UI.stored_rows(str(tmp_path / "s"), M.SYNTHETIC)
    assert [(r["date"], r["official_close"]) for r in rows] == [("2024-01-02", "101"), ("2024-02-01", "100")]
    assert len(rows) == sum(r["動作"] == "新增" for r in plan["rows"])


def test_choosing_both_sides_of_a_conflict_is_refused(tmp_path):
    p = pre(tmp_path, [syn(name="SYNTHETIC_a.csv"), syn(CHANGED, "SYNTHETIC_b.csv")])
    plan = UI.make_plan(p, {0, 1})
    assert plan["clash"] == [(0, 1)]


# ---------- 邊界 ----------
def test_identical_content_is_imported_once(tmp_path):
    p = pre(tmp_path, [syn(name="SYNTHETIC_a.csv"), syn(name="SYNTHETIC_copy.csv")])
    assert p["cross"]["duplicate"] == {1: 0} and UI.make_plan(p, set())["files"] == [0]


def test_rejected_file_cannot_be_picked_and_does_not_conflict(tmp_path):
    p = pre(tmp_path, [("SYNTHETIC_x.csv", b""), syn()])
    assert not p["cross"]["conflict"] and UI.make_plan(p, {0})["files"] == [1]


def test_rows_already_in_store_are_marked_unchanged(tmp_path):
    s = str(tmp_path / "s")
    UI.run_batch([syn([ROW], "SYNTHETIC_b.csv")], SYN, s, False)
    before = tree(s)
    plan = UI.make_plan(pre(tmp_path, [syn()]), set())
    assert [r["動作"] for r in plan["rows"]] == ["不變（庫內已有相同值）", "新增", "新增", "新增"] and tree(s) == before


def test_unit_rounding_between_files_is_not_a_conflict(tmp_path):
    """仟股檔與股檔只差進位：和匯入器對庫內值的規則相同，不算衝突。"""
    opt = {"market": "TPEx", "label": M.SYNTHETIC}
    a = [["9998", "測試櫃一", "50.50", "+0.50", "50.00", "51.00", "49.50", "50.20", "300,400", "15,060,400", "210"]]
    files = [("SYNTHETIC_d.csv", F.csv_bytes(F.tpex_day(a))), ("SYNTHETIC_m.xlsx", F.xlsx_bytes({"s": F.tpex_month_rows()}))]
    p = pre(tmp_path, files, opt)
    assert [r["status"] for r in p["reps"]] == ["valid", "valid"] and not p["cross"]["conflict"] and p["cross"]["pairs"][0]["same"] == 1
    assert [r["status"] for r in UI.run_batch(files, opt, str(tmp_path / "s"), False)] == ["imported", "imported"]


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 2, 0)])
def test_plan_matches_what_import_really_does(tmp_path, order):
    pool = [syn(name="SYNTHETIC_a.csv"), syn([ROW], "SYNTHETIC_b.csv"), feb()]
    files = [pool[i] for i in order]
    plan = UI.make_plan(pre(tmp_path, files), set())
    got = UI.run_batch([files[i] for i in plan["files"]], SYN, str(tmp_path / "s"), False)
    want = [sum(r["檔案序"] == i + 1 and r["動作"] == "新增" for r in plan["rows"]) for i in plan["files"]]
    assert [r["added"] for r in got] == want and all(r["status"] == "imported" for r in got)


def test_plan_csv_neutralises_formula_names():
    c = UI.plan_csv([{"檔案序": 1, "檔案": "=cmd.csv", "動作": "新增"}]).decode("utf-8-sig")
    assert "'=cmd.csv" in c


# ---------- 部分成功要講明 ----------
def test_partial_success_is_never_called_complete(tmp_path):
    ok = UI.run_batch([syn()], SYN, str(tmp_path / "s"), False)
    bad = UI.run_batch([syn(CHANGED, "SYNTHETIC_c.csv")], SYN, str(tmp_path / "s"), False)
    level, text = UI.outcome(ok + bad, [])
    assert level == "warning" and text.startswith("部分成功") and "已寫入 1 檔" in text and "沒有寫入 1 檔" in text
    assert UI.outcome(ok, [("SYNTHETIC_z.csv", "同批衝突，未選")])[1].startswith("部分匯入")
    assert UI.outcome(ok, [])[0] == "success"
    assert UI.outcome(bad, [])[0] == "error"


# ---------- 畫面 ----------
def put_preview(at, tmp_path, files):
    p = pre(tmp_path, files)
    opt = {"market": "TWSE", "label": M.OFFICIAL, "source_page": "", "symbol": "", "sheet": "", "archive_location": "", "manifest": None, "mirrors": []}
    at.session_state["ri55_pre"] = dict(p, fp=UI.fingerprint([], opt, str(tmp_path / "s")))
    return at.run()


def test_page_shows_conflict_and_requires_a_choice(tmp_path, monkeypatch):
    at = put_preview(page(tmp_path, monkeypatch, APP), tmp_path, [syn(name="SYNTHETIC_a.csv"), syn(CHANGED, "SYNTHETIC_b.csv")])
    assert not at.exception and at.button(key="ri55_import").disabled
    h = html(at)
    assert "同批衝突，預設不匯入" in h and "100.5" in h and "101" in h
    boxes = [c for c in at.checkbox if "改為匯入" in c.label]
    assert len(boxes) == 2 and not any(c.value for c in boxes)
    boxes[1].check().run()
    assert not at.button(key="ri55_import").disabled and "1 個檔案" in at.button(key="ri55_import").label
    assert "同批衝突，已選擇匯入" in html(at) and html(at).count("同批衝突，預設不匯入") == 1        # 勾選後，表格也要跟著變
    [c for c in at.checkbox if "改為匯入" in c.label][0].check().run()
    assert at.button(key="ri55_import").disabled and any("互相衝突" in e.value for e in at.error)
    assert not os.path.exists(tmp_path / "s")
