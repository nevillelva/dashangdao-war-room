# -*- coding: utf-8 -*-
"""【R56】上櫃公司行動頁：上傳→選年度／表別→預覽→確認匯入→核對。只用 SYNTHETIC 假檔；官方計數維持 0／24。"""
import os

import pytest

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M
import research_import_ui_r55 as UI
import tpex_actions_import_r53 as A
from test_research_import_ui_r55 import APP, EVIL, html, page, tree
from test_tpex_actions_import_r53 import PAGE, reduction, row

KEY = "exDailyQ_2024"
GOOD = ("SYNTHETIC_ex.csv", F.csv_bytes(F.tpex_exright()))


def go(tmp_path, f=GOOD, key=KEY, label=M.SYNTHETIC, dry=True, page_url=""):
    return UI.run_tpex(f, key, label, page_url, str(tmp_path / "s"), dry)


def test_preview_returns_events_and_writes_nothing(tmp_path):
    r = go(tmp_path)
    assert r["result"] == "valid" and r["rows"] == 1 and r["events"][0]["symbol"] == "9998" and not os.path.exists(tmp_path / "s")


def test_preview_and_import_use_the_same_parser(tmp_path):
    seen = go(tmp_path)["events"]
    r = go(tmp_path, dry=False)
    kept = A.event_rows(str(tmp_path / "s"), M.SYNTHETIC)
    assert r["result"] == "imported" and [{k: e[k] for k in seen[0]} for e in kept] == seen


@pytest.mark.parametrize("rows,key,word", [(F.tpex_exright(year=112), KEY, "未涵蓋"), (reduction(), KEY, "除權息"), (F.tpex_exright(), "revivt_2024", "減資"),
                                           (F.tpex_exright([row(), row()]), KEY, "重複")])
def test_wrong_year_table_or_rows_are_refused_in_preview(tmp_path, rows, key, word):
    r = go(tmp_path, ("SYNTHETIC_x.csv", F.csv_bytes(rows)), key)
    assert r["result"] == "rejected" and word in r["error"] and not os.path.exists(tmp_path / "s")


def test_preview_flags_existing_and_different_files(tmp_path):
    go(tmp_path, dry=False)
    before = tree(tmp_path / "s")
    assert go(tmp_path)["result"] == "already_imported"
    assert go(tmp_path, ("SYNTHETIC_2.csv", F.csv_bytes(F.tpex_exright([row(c4="47.00")]))))["result"] == "would_overwrite"
    assert tree(tmp_path / "s") == before


def test_synthetic_never_reaches_official_count(tmp_path):
    r = go(tmp_path, label=M.OFFICIAL, dry=False, page_url=PAGE)
    assert r["result"] == "rejected" and "synthetic_labelled_official" in r["error"]
    go(tmp_path, dry=False)
    A.review(str(tmp_path / "s"), KEY, M.SYNTHETIC, "測試審查者", "看過")
    p = A.official_progress(str(tmp_path / "s"))
    assert p["已匯入"] + p["已核對"] == 0 and p["待人工檔案"] == 24


def test_unreadable_file_and_bad_key_are_reported_not_raised(tmp_path):
    assert go(tmp_path, ("SYNTHETIC_x.xlsx", b"PK\x03\x04junk"))["result"] == "rejected"
    r = go(tmp_path, key="nope")
    assert r["result"] == "usage_error" and r["error"]


# ---------- 畫面 ----------
def with_preview(at, tmp_path, f=GOOD):
    at.selectbox(key="ri55_tx_source").set_value("測試假檔（含 SYNTHETIC 標記）")
    at.selectbox(key="ri55_tx_year").set_value(2024).run()
    r = go(tmp_path, f)
    at.session_state["ri55_tx_pre"] = {"fp": UI.tpex_fingerprint(None, KEY, M.SYNTHETIC, "", str(tmp_path / "s")), "rep": r, "file": f}
    return at.run()


def test_page_preview_import_review(tmp_path, monkeypatch):
    s = str(tmp_path / "s")
    at = with_preview(page(tmp_path, monkeypatch, APP), tmp_path)
    assert not at.exception and "除息" in html(at) and not os.path.exists(s)
    at.button(key="ri55_tx_import").click().run()
    assert not at.exception and A.event_rows(s, M.SYNTHETIC)[0]["review_status"] == "未審查"
    assert "已匯入 0／24" in " ".join(m.value for m in at.markdown)
    assert at.button(key="ri55_tx_review").disabled                       # 沒填姓名與說明
    at.text_input(key="ri55_tx_reviewer").set_value("測試審查者")
    at.text_input(key="ri55_tx_note").set_value("逐列看過").run()
    at.button(key="ri55_tx_review").click().run()
    st = {r["key"]: r for r in A.status_rows(s, M.SYNTHETIC)}[KEY]
    assert not at.exception and st["status"] == "已核對" and "測試審查者" in st["review_status"]
    assert "已匯入 0／24" in " ".join(m.value for m in at.markdown)


RO = "import streamlit as st\nimport research_import_ui_r55 as UI\nUI.render(st, can_write=False)\n"


def test_read_only_cannot_import_or_review(tmp_path, monkeypatch):
    s = str(tmp_path / "s")
    at = with_preview(page(tmp_path, monkeypatch, RO), tmp_path)
    assert at.button(key="ri55_tx_import").disabled
    at.button(key="ri55_tx_import").click().run()
    assert not os.path.exists(s)
    go(tmp_path, dry=False)
    before = tree(s)
    at.run()
    at.text_input(key="ri55_tx_reviewer").set_value("x")
    at.text_input(key="ri55_tx_note").set_value("y").run()
    assert at.button(key="ri55_tx_review").disabled
    at.button(key="ri55_tx_review").click().run()
    assert tree(s) == before


def test_tampered_original_is_not_marked_reviewed(tmp_path, monkeypatch):
    s = str(tmp_path / "s")
    r = go(tmp_path, dry=False)
    with open(os.path.join(s, "synthetic_test", "tpex_actions", r["original_kept"]), "ab") as f:
        f.write(b"x")
    at = page(tmp_path, monkeypatch, APP)
    at.text_input(key="ri55_tx_reviewer").set_value("x")
    at.text_input(key="ri55_tx_note").set_value("y").run()
    at.button(key="ri55_tx_review").click().run()
    assert not at.exception and any("核對沒有完成" in e.value for e in at.error)
    assert {x["key"]: x for x in A.status_rows(s, M.SYNTHETIC)}[KEY]["status"] == "已匯入"


def test_hostile_cells_are_text(tmp_path, monkeypatch):
    f = ("SYNTHETIC_h.csv", F.csv_bytes(F.tpex_exright([row(c2=EVIL)])))
    at = with_preview(page(tmp_path, monkeypatch, APP), tmp_path, f)
    assert "<img" not in html(at) and "&lt;img" in html(at)


def test_official_page_link_does_not_swallow_following_text(tmp_path, monkeypatch):
    """網址後面直接接中文標點，瀏覽器會把整句當成連結；要用明確的連結。"""
    at = page(tmp_path, monkeypatch, APP)
    assert not any("html。" in m.value for m in at.caption) and any("](https://www.tpex.org.tw/" in m.value for m in at.caption)


def test_long_cells_keep_a_readable_width():
    assert "min-width:14em" in UI.table_html([{"a": "x" * 60}]) and "min-width:14em" not in UI.table_html([{"a": "x"}])


def test_read_only_is_told_up_front(tmp_path, monkeypatch):
    assert any("唯讀帳號" in i.value for i in page(tmp_path, monkeypatch, RO).info)
    assert not any("唯讀帳號" in i.value for i in page(tmp_path, monkeypatch, APP).info)
