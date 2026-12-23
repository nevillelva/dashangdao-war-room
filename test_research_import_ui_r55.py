# -*- coding: utf-8 -*-
"""【R55】研究資料匯入頁測試。全部用編造資料、暫存目錄，不連網。瀏覽器實際操作見 e2e_research_import_r55.py。"""
import ast
import csv
import hashlib
import os

import pytest
from streamlit.testing.v1 import AppTest

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M
import research_import_ui_r55 as UI
from test_archived_source_r55 import AT, URL, archived

HERE = os.path.dirname(os.path.abspath(__file__))
EVIL = "<img src=x onerror=alert(1)>"
SYN = {"market": "TWSE", "label": M.SYNTHETIC}


def syn(rows=None, name="SYNTHETIC_m.csv"):
    return name, F.csv_bytes(F.twse_month(rows))


CHANGED = [["113/01/02", "1,234,000", "123,400,000", "100.00", "101.50", "99.00", "101.00", "+1.00", "1,000", ""]]


def tree(root):
    return {os.path.relpath(os.path.join(d, f), root): hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest()
            for d, _, fs in os.walk(root) for f in fs}


# ---------- 預覽不寫入、匯入才寫入 ----------
def test_preview_writes_nothing_then_import_writes(tmp_path):
    s = str(tmp_path / "s")
    pre = UI.run_batch([syn()], SYN, s, True)
    assert pre[0]["status"] == "valid" and not os.path.exists(s)
    got = UI.run_batch([syn()], SYN, s, False)
    assert got[0]["status"] == "imported" and len(UI.stored_rows(s, M.SYNTHETIC)) == 4


def test_conflict_shows_in_preview_and_keeps_stored_value(tmp_path):
    s = str(tmp_path / "s")
    UI.run_batch([syn()], SYN, s, False)
    before = tree(s)
    r = UI.run_batch([syn(CHANGED, "SYNTHETIC_c.csv")], SYN, s, True)[0]
    assert not UI.importable(r) and r["overwrite_conflicts"][0]["fields"] == ["close"] and tree(s) == before


def test_one_bad_file_does_not_stop_the_batch(tmp_path):
    r = UI.run_batch([("SYNTHETIC_x.csv", b""), syn()], SYN, str(tmp_path / "s"), False)
    assert [x["status"] for x in r] == ["rejected", "imported"]


def test_unexpected_error_is_reported_as_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "import_file", lambda *a, **k: 1 / 0)
    r = UI.run_batch([syn()], SYN, str(tmp_path / "s"), False)[0]
    assert r["status"] == "crashed" and not UI.importable(r) and UI.file_rows([r])[0]["結果"] == "程式錯誤，未匯入"


def test_synthetic_stays_out_of_official_area(tmp_path):
    s = str(tmp_path / "s")
    UI.run_batch([syn()], SYN, s, False)
    assert UI.stored_rows(s, M.OFFICIAL) == [] and len(UI.stored_rows(s, M.SYNTHETIC)) == 4
    r = UI.run_batch([syn()], {"market": "TWSE", "label": M.OFFICIAL, "source_page": "https://www.twse.com.tw/"}, s, True)[0]
    assert r["fatal"][0]["code"] == "synthetic_labelled_official"


def test_archived_batch_shows_provenance(tmp_path):
    f, p = archived(tmp_path)
    opt = {"market": "TWSE", "label": M.ARCHIVED, "manifest": ("manifest.json", open(p, "rb").read()), "archive_location": "a.zip!/manifest.json"}
    r = UI.run_batch([("9999_202401.json", open(f, "rb").read())], opt, str(tmp_path / "s"), False)[0]
    ev = {x["項目"]: x["內容"] for x in UI.evidence_rows(r)}
    assert r["status"] == "imported" and ev["來源網址"] == URL and ev["抓取時間"] == AT and ev["原 manifest 位置"] == "a.zip!/manifest.json"
    assert "人工下載" not in "".join(map(str, ev.values()))


def test_only_the_store_changes(tmp_path):
    """匯入前後，程式目錄（含策略、設定、既有資料）逐檔相同。"""
    skip = (".git" + os.sep, "__pycache__")
    snap = lambda: {k: v for k, v in tree(HERE).items() if not k.startswith(skip[0]) and skip[1] not in k}   # noqa: E731
    before = snap()
    UI.run_batch([syn()], SYN, str(tmp_path / "s"), False)
    assert snap() == before


def test_fingerprint_changes_with_any_input(tmp_path):
    base = dict(SYN, symbol="", mirrors=[], manifest=None)
    fp = UI.fingerprint([syn()], base, "s")
    others = [([syn(CHANGED)], base, "s"), ([syn(name="SYNTHETIC_n.csv")], base, "s"), ([syn()], dict(base, market="TPEx"), "s"), ([syn()], base, "t"),
              ([syn()], dict(base, mirrors=[("9999.csv", b"x")]), "s"), ([syn()], dict(base, manifest=("m", b"1")), "s")]
    assert len({fp, *(UI.fingerprint(*o) for o in others)}) == 7 and fp == UI.fingerprint([syn()], dict(base), "s")


# ---------- 檔名與內容 ----------
@pytest.mark.parametrize("name,want", [("../../etc/passwd", "passwd"), ("C:\\a\\b.csv", "b.csv"), ("a\x00b\n.csv", "a_b_.csv"), ("..", "upload"), ("", "upload"), ("x" * 300 + ".csv", "x" * 116 + ".csv")])
def test_clean_name(name, want):
    assert UI.clean_name(name) == want


@pytest.mark.parametrize("name", ["../9999.csv", "9999.csv"])
def test_mirror_file_compares_without_being_modified(tmp_path, name):
    m = b"date,market,open,high,low,close,volume,value,source\n2024-01-02,TWSE,100,101.5,99,100.7,1234000,123400000,mirror-x\n"
    s = str(tmp_path / "s")
    r = UI.run_batch([syn()], dict(SYN, mirrors=[(name, m)]), s, False)[0]
    assert r["mirror_compare"] == {"same": 0, "diff": 1, "no_mirror_row": 3}
    assert UI.stored_mirror_diffs(UI.stored_rows(s, M.SYNTHETIC)) == [
        {"代號": "9999", "日期": "2024-01-02", "欄位": "收", "官方值": "100.5", "鏡像值": "100.7", "鏡像來源": "mirror-x"}]


@pytest.mark.parametrize("name", ["mirror.csv", "9999.txt", "a b.csv"])
def test_bad_mirror_name_is_refused(tmp_path, name):
    with pytest.raises(M.UsageError):
        UI.run_batch([syn()], dict(SYN, mirrors=[(name, b"")]), str(tmp_path / "s"), True)


def test_table_escapes_and_says_when_cut():
    h = UI.table_html([{EVIL: EVIL}] * 3, limit=2)
    assert "<img" not in h and "&lt;img" in h and "共 3 列" in h


# ---------- 畫面 ----------
def page(tmp_path, monkeypatch, body):
    monkeypatch.setenv("RESEARCH_IMPORT_STORE", str(tmp_path / "s"))
    at = AppTest.from_string(body, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def html(at):
    return "\n".join(e.proto.body for e in at.get("html"))


APP = open(os.path.join(HERE, "research_import_app_r55.py"), encoding="utf-8").read()


def test_page_shows_24_tpex_files_and_unknown_items(tmp_path, monkeypatch):
    at = page(tmp_path, monkeypatch, APP)
    h = html(at)
    assert h.count("待人工檔案") == 24 and "exDailyQ_2024" in h and "下市結算價" in h
    md = " ".join(m.value for m in at.markdown)
    assert "已匯入 0／24" in md and ("82 項" in md if os.path.isfile(UI.UNKNOWN_CSV) else "公開版不含完整清單" in " ".join(c.value for c in at.caption))
    assert at.button(key="ri55_preview").disabled


def test_hostile_file_name_and_cells_are_shown_as_text(tmp_path, monkeypatch):
    s = str(tmp_path / "s")
    rows = [["113/01/02", "1,000", EVIL, "100.00", "101.00", "99.00", "100.00", "0.00", "1", ""], ["113/01/03", "1,000", "100,000", "100.00", "101.00", "99.00", "100.00", "0.00", "1", ""]]
    r = UI.run_batch([syn(rows, f"SYNTHETIC_{EVIL}.csv")], SYN, s, False)[0]
    assert r["rejected"] == 1
    at = page(tmp_path, monkeypatch, APP)
    at.radio(key="ri55_area").set_value("測試區（假檔）").run()
    h = html(at)
    assert not at.exception and "<img" not in h and h.count("&lt;img") >= 2
    assert not any("<img" in m.value for k in ("markdown", "caption", "error", "info", "warning", "success") for m in getattr(at, k))
    assert any("不是市場價格" in w.value for w in at.warning)


def test_tampered_official_area_is_not_displayed(tmp_path, monkeypatch):
    s = str(tmp_path / "s")
    UI.run_batch([syn()], SYN, s, False)
    os.makedirs(tmp_path / "s/official/prices")
    (tmp_path / "s/official/prices/TWSE_9999.csv").write_bytes((tmp_path / "s/synthetic_test/prices/TWSE_9999.csv").read_bytes())
    at = page(tmp_path, monkeypatch, APP)
    assert any("讀取失敗" in e.value for e in at.error)


MAIN = os.path.join(HERE, "dashangdao.py")
needs_main = pytest.mark.skipif(not os.path.isfile(MAIN), reason="獨立包不含主程式 dashangdao.py，這項在 repo 內執行")


def main_block():
    src = open(MAIN, encoding="utf-8").read()
    got = [ast.get_source_segment(src, n) for n in ast.parse(src).body if isinstance(n, ast.If) and "lz_r55import" in ast.get_source_segment(src, n)]
    assert len(got) == 1
    lazy = [ast.get_source_segment(src, n) for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_lazy_panel"]
    return lazy[0] + "\n\n" + got[0]


@needs_main
@pytest.mark.parametrize("admin", [True, False])
def test_panel_inside_main_interface(tmp_path, monkeypatch, admin):
    """執行 dashangdao.py 裡真正的面板原始碼（不啟動整支主程式）。"""
    pre = f"import streamlit as st\nnav_section = '策略回測'\nis_admin = lambda: {admin}\nlog_perf = lambda *a, **k: None\n"
    at = page(tmp_path, monkeypatch, pre + main_block())
    assert not at.button and len(at.toggle) == 1
    at.toggle[0].set_value(True).run()
    assert not at.exception and not at.error and at.button(key="ri55_preview")
    # 預先放好預覽結果，檢查唯讀帳號的匯入鈕
    opt = {"market": "TWSE", "label": M.OFFICIAL, "source_page": "", "symbol": "", "sheet": "", "archive_location": "", "manifest": None, "mirrors": []}
    at.session_state["ri55_pre"] = dict(UI.preview_batch([syn()], SYN, str(tmp_path / "s")), fp=UI.fingerprint([], opt, str(tmp_path / "s")))
    at.run()
    assert at.button(key="ri55_import").disabled is (not admin)
    if not admin:
        at.button(key="ri55_import").click().run()
        assert not os.path.exists(tmp_path / "s")


@needs_main
def test_other_sections_do_not_run_the_panel(tmp_path, monkeypatch):
    at = page(tmp_path, monkeypatch, "import streamlit as st\nnav_section = '盤中作戰'\n" + main_block())
    assert not at.toggle
