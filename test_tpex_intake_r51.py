# -*- coding: utf-8 -*-
"""R51 上櫃官方補件收件工具測試（不連網）。"""
import csv, json, os
import pytest
import tpex_intake_r51 as T

def _csv(path, rows, header_lines=("資料日期:108/01/01~108/12/31",)):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        for h in header_lines: fh.write(h + "\n")
        w = csv.writer(fh)
        for r in rows: w.writerow(r)

def test_expected_has_24_files_with_page_and_target():
    e = T.expected_files()
    assert len(e) == 24
    assert {x["table"] for x in e} == {"exDailyQ", "revivt", "pvChgRslt"}
    assert all(x["page_url"].startswith("https://www.tpex.org.tw/") for x in e)
    assert all(x["target"].startswith("r49_data/official/tpex_actions/") for x in e)
    assert [x for x in e if x["year"] == 2026][0]["range_end"] == "2026-04-30"

def test_normalize_symbol():
    assert T.norm_symbol(" 6556 ") == "6556"
    assert T.norm_symbol("６５５６") == "6556"
    assert T.norm_symbol('="006201"') == "006201"
    assert T.norm_symbol("") == ""

def test_missing_files_reported_and_manual_list(tmp_path):
    rep = T.scan(str(tmp_path), symbols={"6556"})
    assert rep["summary"]["missing"] == 24 and rep["summary"]["valid"] == 0
    assert all(r["status"] == "missing" for r in rep["files"])
    assert len(rep["manual_download"]) == 24

def test_unknown_columns_are_invalid_not_guessed(tmp_path):
    d = tmp_path / "official" / "tpex_actions"; d.mkdir(parents=True)
    _csv(d / "exDailyQ_2019.csv", [["A", "B"], ["1", "2"]])
    rep = T.scan(str(tmp_path), symbols=set())
    row = [r for r in rep["files"] if r["file"] == "exDailyQ_2019"][0]
    assert row["status"] == "invalid" and row["sha256"]
    assert row["error"]

def test_duplicate_rows_detected():
    rows = [{"symbol": "6556", "ex_date": "2019-06-24", "ref_price": 40.3},
            {"symbol": "6556", "ex_date": "2019-06-24", "ref_price": 40.3},
            {"symbol": "8279", "ex_date": "2019-06-28", "ref_price": 10.0}]
    assert T.duplicates(rows) == [("6556", "2019-06-24")]

def test_symbol_coverage_lists_present_and_absent():
    got = T.symbol_coverage([{"symbol": "6556"}, {"symbol": "6556"}], {"6556", "8279"})
    assert got == {"present": ["6556"], "absent": ["8279"], "events": {"6556": 2}}
