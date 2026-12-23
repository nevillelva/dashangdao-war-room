# -*- coding: utf-8 -*-
"""【R54】證交所 STOCK_DAY 官方 JSON 版面。結構依 R47 既有 176 個原始檔；測試值全為 SYNTHETIC 假資料。"""
import json

import pytest

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M
import table_reader_r53 as T

ROWS = [["113/01/02", "1,234,000", "123,400,000", "100.00", "101.50", "99.00", "100.50", "+0.50", "1,000", ""],
        ["113/01/03", "2,000,500", "202,050,500", "100.50", "102.00", "100.00", "101.00", "X0.00", "1,200", "**"]]


def doc(**kw):
    d = {"stat": "OK", "date": "20240101", "title": "113年01月 9999 測試股份           各日成交資訊", "fields": list(F.TWSE_HEAD),
         "data": [list(r) for r in ROWS], "notes": ["符號說明:+/-/X表示漲/跌/不比價", "SYNTHETIC 編造測試資料"], "total": 2}
    d.update(kw)
    return {k: v for k, v in d.items() if v is not None}


def body(d):
    return json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def run(tmp, data, label=M.SYNTHETIC, **kw):
    p = tmp / "SYNTHETIC_2024.json"
    p.write_bytes(data)
    return M.import_file(str(p), str(tmp / "s"), "TWSE", label, today="2026-12-22", **kw)


def test_official_json_layout_is_imported(tmp_path):
    r = run(tmp_path, body(doc()))
    assert (r["status"], r["accepted"], r["rejected"], r["symbols"]) == ("imported", 2, 0, ["9999"])
    assert r["declared"]["month"] == "2024-01" and r["units"]["volume"]["unit"] == "股"
    assert "符號說明:+/-/X表示漲/跌/不比價" in r["skipped_notes"]


def test_synthetic_mark_in_json_still_blocks_official_label(tmp_path):
    r = run(tmp_path, body(doc()), label=M.OFFICIAL, source_page="https://www.twse.com.tw/exchangeReport/STOCK_DAY")
    assert r["fatal"][0]["code"] == "synthetic_labelled_official"


@pytest.mark.parametrize("bad", [
    {"stat": "很抱歉，沒有符合條件的資料!"}, {"stat": None}, {"total": 3}, {"date": "20240201"}, {"fields": None}, {"data": None},
    {"data": [ROWS[0], ROWS[1][:-1]]}, {"data": [ROWS[0], [None] + ROWS[1][1:]]}, {"data": {}}, {"surprise": "x"}, {"title": 5}])
def test_json_that_differs_from_known_layout_is_rejected(tmp_path, bad):
    r = run(tmp_path, body(doc(**bad)))
    assert r["exit_code"] == 3 and r["fatal"][0]["code"] == "unreadable"


@pytest.mark.parametrize("raw", [b'{"stat":"OK"', b'{"stat":"OK","stat":"OK"}', b"[]", b"{}"])
def test_broken_or_duplicate_key_json_is_rejected(raw):
    with pytest.raises(T.ReadError):
        T.read_tables(raw)
