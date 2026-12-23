# -*- coding: utf-8 -*-
"""【R53】官方行情人工匯入器測試。全部用 SYNTHETIC 假檔，不連網。"""
import csv
import json
import os
import subprocess
import sys

import pytest

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M

HERE = os.path.dirname(os.path.abspath(__file__))
SYN = M.SYNTHETIC
PAGE = "https://www.twse.com.tw/zh/trading/historical/stock-day.html"


def put(tmp, name, data):
    p = tmp / name
    p.write_bytes(data)
    return str(p)


def month(tmp, name="SYNTHETIC_m.csv", **kw):
    return put(tmp, name, F.csv_bytes(F.twse_month(**kw)))


def run(path, tmp, market="TWSE", label=SYN, **kw):
    return M.import_file(path, str(tmp / "store"), market, label, today="2026-12-22", **kw)


def prices(tmp, sym="9999", market="TWSE", cls="synthetic_test"):
    p = tmp / "store" / cls / "prices" / f"{market}_{sym}.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


# ---------- 正常匯入 ----------
def test_normal_import_reports_every_required_item(tmp_path):
    r = run(month(tmp_path), tmp_path)
    assert (r["status"], r["exit_code"]) == ("imported", 0)
    assert r["market"] == "TWSE" and r["source_file"] == "SYNTHETIC_m.csv" and len(r["sha256"]) == 64
    assert r["date_range"] == ["2024-01-02", "2024-01-08"] and r["symbols"] == ["9999"]
    assert r["field_mapping"]["open"]["header"] == "開盤價"
    assert r["units"]["volume"] == {"header": "成交股數", "unit": "股", "multiplier": 1}
    assert r["date_order"] == "ascending" and r["duplicate_keys"] == []
    assert r["missing_days"] == {"9999": ["2024-01-05"]} and "休市" in r["missing_days_basis"]
    assert r["blank_price_rows"] == 1 and r["zero_volume_rows"] == 1 and r["suspicious_ohlc"] == []
    assert r["overwrites_existing"] is False
    assert (r["data_rows"], r["accepted"], r["rejected"]) == (4, 4, 0)


def test_normal_import_writes_prices_original_and_manifest(tmp_path):
    p = month(tmp_path)
    r = run(p, tmp_path)
    rows = prices(tmp_path)
    assert [x["date"] for x in rows] == ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-08"]
    assert rows[0]["official_close"] == "100.5" and rows[0]["official_volume"] == "1234000"
    assert rows[2]["official_close"] == "" and "no_trade" in rows[2]["flags"]
    root = tmp_path / "store" / "synthetic_test"
    assert (root / r["original_kept"]).read_bytes() == open(p, "rb").read()
    man = [json.loads(x) for x in open(root / "manifest.jsonl", encoding="utf-8")]
    assert [m["sha256"] for m in man] == [r["sha256"]] and man[0]["is_official"] is False


def test_tpex_day_file_takes_date_from_title(tmp_path):
    r = run(put(tmp_path, "SYNTHETIC_d.csv", F.csv_bytes(F.tpex_day())), tmp_path, "TPEx")
    assert r["status"] == "imported" and r["symbols"] == ["9998", "9999"] and r["skipped_notes"] == ["共2筆"]
    assert prices(tmp_path, "9998", "TPEx")[0]["date"] == "2024-01-02"


def test_tpex_xlsx_converts_thousand_units(tmp_path):
    r = run(put(tmp_path, "SYNTHETIC_x.xlsx", F.xlsx_bytes({"s": F.tpex_month_rows()})), tmp_path, "TPEx")
    assert r["status"] == "imported" and r["units"]["volume"]["multiplier"] == 1000 and r["units"]["value"]["unit"] == "仟元"
    row = prices(tmp_path, "9998", "TPEx")[0]
    assert (row["official_volume"], row["official_value"], row["volume_precision"]) == ("300000", "15060000", "1000")


def test_xlsx_date_serial(tmp_path):
    rows = F.tpex_month_rows()
    rows[6][0] = 45293  # 2024-01-02
    r = run(put(tmp_path, "SYNTHETIC_x.xlsx", F.xlsx_bytes({"s": rows}, {(6, 0)})), tmp_path, "TPEx")
    assert r["date_range"][0] == "2024-01-02" and r["rejected"] == 0


def test_utf8_bom_and_compact_dates(tmp_path):
    rows = [["1130102", "9999", "測試", "1000", "100000", "100", "101", "99", "100", "0", "1"]]
    head = ["日期", "證券代號", "證券名稱", "成交股數", "成交金額", *F.OHLC, "漲跌價差", "成交筆數"]
    r = run(put(tmp_path, "SYNTHETIC_a.csv", F.csv_bytes([head] + rows, "utf-8-sig")), tmp_path)
    assert r["status"] == "imported" and r["date_range"] == ["2024-01-02", "2024-01-02"]


# ---------- 錯欄／來源／格式：整檔拒收 ----------
@pytest.mark.parametrize("name,why", [("開市", "missing_columns"), ("最高價", "ambiguous_columns")])
def test_wrong_or_ambiguous_columns_reject_whole_file(tmp_path, name, why):
    head = list(F.TWSE_HEAD)
    head[3] = name
    r = run(month(tmp_path, head=head), tmp_path)
    assert (r["status"], r["exit_code"]) == ("rejected", 3) and r["fatal"][0]["code"] == why
    assert prices(tmp_path) == [] and r["accepted"] == 0


def test_synthetic_file_cannot_be_labelled_official(tmp_path):
    r = run(month(tmp_path), tmp_path, label=M.OFFICIAL, source_page=PAGE)
    assert r["fatal"][0]["code"] == "synthetic_labelled_official"
    assert not (tmp_path / "store" / "official" / "prices").exists()


def test_synthetic_label_requires_marker(tmp_path):
    r = run(month(tmp_path, name="plain.csv", mark=False), tmp_path)
    assert r["fatal"][0]["code"] == "synthetic_without_marker"


@pytest.mark.parametrize("page", [None, "", "https://example.com/x", "https://www.twse.com.tw.evil.com/", "https://www.tpex.org.tw/x"])
def test_official_label_requires_page_on_that_markets_site(tmp_path, page):
    r = run(month(tmp_path, name="plain.csv", mark=False), tmp_path, label=M.OFFICIAL, source_page=page)
    assert r["fatal"][0]["code"] == "source_page_not_official"


def test_market_mismatch_rejected(tmp_path):
    r = run(put(tmp_path, "SYNTHETIC_d.csv", F.csv_bytes(F.tpex_day())), tmp_path, "TWSE")
    assert r["fatal"][0]["code"] == "market_mismatch"


def test_unknown_market_or_label_is_usage_error(tmp_path):
    with pytest.raises(M.UsageError):
        run(month(tmp_path), tmp_path, "NYSE")
    with pytest.raises(M.UsageError):
        run(month(tmp_path), tmp_path, label="official")


@pytest.mark.parametrize("name,body,code", [
    ("SYNTHETIC_e.csv", b"", "unreadable"), ("SYNTHETIC_h.csv", b"<html><body>SYNTHETIC</body></html>", "unreadable"),
    ("SYNTHETIC_o.xlsx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 99, "unreadable"),
    ("SYNTHETIC_n.xlsx", b"PK\x03\x04broken", "unreadable"), ("SYNTHETIC_b.csv", b"\xff\xfe\x81", "unreadable")])
def test_unreadable_files_rejected(tmp_path, name, body, code):
    r = run(put(tmp_path, name, body), tmp_path)
    assert r["status"] == "rejected" and r["fatal"][0]["code"] == code


def test_unit_mismatch_detected_from_value_over_volume(tmp_path):
    rows = [["113/01/02", "1,234", "123,400,000", "100.00", "101.50", "99.00", "100.50", "0", "1", ""]]
    r = run(month(tmp_path, rows=rows), tmp_path)
    assert r["fatal"][0]["code"] == "unit_mismatch"


def test_two_data_sheets_need_explicit_choice(tmp_path):
    p = put(tmp_path, "SYNTHETIC_x.xlsx", F.xlsx_bytes({"a": F.tpex_month_rows(), "b": F.tpex_month_rows()}))
    assert run(p, tmp_path, "TPEx")["fatal"][0]["code"] == "sheet_ambiguous"
    assert run(p, tmp_path, "TPEx", sheet="b")["status"] == "imported"


def test_symbol_argument_must_agree_with_title(tmp_path):
    r = run(month(tmp_path), tmp_path, symbol="9998")
    assert r["fatal"][0]["code"] == "symbol_mismatch"


# ---------- 逐列拒收 ----------
def reasons(r):
    return [x["reason"] for x in r["rejects"]]


GOOD = ["1,000", "100,000", "100.00", "101.00", "99.00", "100.00", "0", "1", ""]


def test_identical_duplicate_keeps_first_and_reports(tmp_path):
    r = run(month(tmp_path, rows=[["113/01/02", *GOOD], ["113/01/02", *GOOD]]), tmp_path)
    assert (r["status"], r["exit_code"]) == ("imported_with_rejects", 2)
    assert (r["accepted"], r["rejected"]) == (1, 1) and reasons(r) == ["duplicate_identical"]
    assert r["duplicate_keys"] == ["9999@2024-01-02"]


def test_conflicting_duplicate_rejects_every_copy(tmp_path):
    other = list(GOOD)
    other[5] = "100.50"
    r = run(month(tmp_path, rows=[["113/01/02", *GOOD], ["113/01/02", *other], ["113/01/03", *GOOD]]), tmp_path)
    assert reasons(r) == ["duplicate_conflict"] * 2 and [x["date"] for x in prices(tmp_path)] == ["2024-01-03"]


@pytest.mark.parametrize("d,why", [("113/02/30", "bad_date"), ("abc", "bad_date"), ("", "bad_date"),
                                   ("116/01/04", "future_date"), ("113/02/01", "date_outside_declared_period")])
def test_date_errors(tmp_path, d, why):
    title = "116年01月 9999 測試 各日成交資訊" if why == "future_date" else "113年01月 9999 測試 各日成交資訊"
    r = run(month(tmp_path, rows=[[d, *GOOD]], title=title), tmp_path)
    assert reasons(r) == [why] and r["status"] == "rejected" and prices(tmp_path) == []


@pytest.mark.parametrize("i,v,why", [(3, "98.00", "suspicious_ohlc"), (2, "0", "bad_price"), (5, "-3", "bad_price"),
                                     (1, "abc", "bad_number"), (0, "-5", "bad_number"), (0, "1,00", "bad_number"),
                                     (5, "", "partial_blank_price")])
def test_value_errors(tmp_path, i, v, why):
    row = list(GOOD)
    row[i] = v
    r = run(month(tmp_path, rows=[["113/01/02", *row], ["113/01/03", *GOOD]]), tmp_path)
    assert reasons(r) == [why] and r["accepted"] == 1
    assert r["rejects"][0]["raw"][0] == "113/01/02"
    if why == "suspicious_ohlc":
        assert r["suspicious_ohlc"] == ["9999@2024-01-02"]


def test_xlsx_symbol_with_lost_leading_zero_is_not_guessed(tmp_path):
    rows = F.tpex_day([[50, "x", 50.5, 0, 50.0, 51.0, 49.5, 50.2, 1000, 50200, 1]])
    r = run(put(tmp_path, "SYNTHETIC_x.xlsx", F.xlsx_bytes({"s": rows})), tmp_path, "TPEx")
    assert reasons(r) == ["bad_symbol"]


def test_descending_dates_are_reported_and_sorted_on_store(tmp_path):
    r = run(month(tmp_path, rows=[["113/01/03", *GOOD], ["113/01/02", *GOOD]]), tmp_path)
    assert r["date_order"] == "descending" and [x["date"] for x in prices(tmp_path)] == ["2024-01-02", "2024-01-03"]


# ---------- 拒絕覆寫 ----------
def changed(tmp):
    row = list(GOOD)
    row[5] = "100.50"
    return month(tmp, name="SYNTHETIC_c.csv", rows=[["113/01/02", *row], ["113/01/09", *GOOD]])


def test_same_file_twice_is_noop(tmp_path):
    p = month(tmp_path)
    run(p, tmp_path)
    before = prices(tmp_path)
    r = run(p, tmp_path)
    assert (r["status"], r["exit_code"]) == ("already_imported", 0) and prices(tmp_path) == before


def test_conflict_with_store_rejects_whole_file_without_writing(tmp_path):
    run(month(tmp_path, rows=[["113/01/02", *GOOD]]), tmp_path)
    r = run(changed(tmp_path), tmp_path)
    assert (r["status"], r["exit_code"]) == ("rejected", 3) and r["fatal"][0]["code"] == "would_overwrite"
    assert r["overwrites_existing"] is True and r["overwrite_conflicts"][0]["fields"] == ["close"]
    assert [(x["date"], x["official_close"]) for x in prices(tmp_path)] == [("2024-01-02", "100")]


def test_replace_needs_reason_and_keeps_old_rows(tmp_path):
    run(month(tmp_path, rows=[["113/01/02", *GOOD]]), tmp_path)
    p = changed(tmp_path)
    with pytest.raises(M.UsageError):
        run(p, tmp_path, allow_replace=True)
    r = run(p, tmp_path, allow_replace=True, replace_reason="測試更正")
    assert r["status"] == "imported" and r["replaced"] == 1
    assert prices(tmp_path)[0]["official_close"] == "100.5"
    with open(tmp_path / "store" / "synthetic_test" / "superseded.csv", encoding="utf-8", newline="") as f:
        old = list(csv.DictReader(f))
    assert old[0]["official_close"] == "100" and old[0]["replace_reason"] == "測試更正"


def test_overlapping_identical_rows_are_unchanged(tmp_path):
    run(month(tmp_path, rows=[["113/01/02", *GOOD]]), tmp_path)
    r = run(month(tmp_path, name="SYNTHETIC_2.csv", rows=[["113/01/02", *GOOD], ["113/01/03", *GOOD]]), tmp_path)
    assert (r["unchanged"], r["added"], r["accepted"]) == (1, 1, 2)


def test_dry_run_writes_nothing(tmp_path):
    r = run(month(tmp_path), tmp_path, dry_run=True)
    assert r["status"] == "valid" and not (tmp_path / "store").exists()


# ---------- 鏡像分欄 ----------
def mirror(tmp, close="100.50"):
    d = tmp / "raw"
    d.mkdir()
    (d / "9999.csv").write_text("date,symbol,market,open,high,low,close,volume,value,source\n"
                                f"2024-01-02,9999,TWSE,100.00,101.50,99.00,{close},1234000,123400000,mirror@x\n", encoding="utf-8")
    return str(d)


def test_mirror_kept_in_separate_columns_and_untouched(tmp_path):
    d = mirror(tmp_path, "100.40")
    before = open(os.path.join(d, "9999.csv"), "rb").read()
    r = run(month(tmp_path), tmp_path, mirror_dir=d)
    a, b = prices(tmp_path)[:2]
    assert (a["official_close"], a["mirror_close"], a["mirror_check"]) == ("100.5", "100.4", "diff:close")
    assert (b["mirror_close"], b["mirror_check"]) == ("", "no_mirror_row")
    assert r["mirror_compare"] == {"same": 0, "diff": 1, "no_mirror_row": 3}
    assert open(os.path.join(d, "9999.csv"), "rb").read() == before


def test_official_loader_refuses_synthetic(tmp_path):
    run(month(tmp_path), tmp_path)
    assert M.load_official(str(tmp_path / "store")) == []
    bad = tmp_path / "store" / "official" / "prices"
    bad.mkdir(parents=True)
    src = tmp_path / "store" / "synthetic_test" / "prices" / "TWSE_9999.csv"
    (bad / "TWSE_9999.csv").write_bytes(src.read_bytes())
    with pytest.raises(ValueError):
        M.load_official(str(tmp_path / "store"))


@pytest.mark.parametrize("d", ["r48_data", "r49_data", "r50_data"])
def test_store_inside_research_data_is_refused(tmp_path, d):
    with pytest.raises(M.UsageError):
        M.import_file(month(tmp_path), str(tmp_path / d / "x"), "TWSE", SYN)


def test_strategy_modules_do_not_read_import_store():
    for n in ("r48_backtest", "r49_engine", "r49_paired", "r50_engine", "r50_research", "run_r50", "system_scheduler", "warroom_core"):
        s = open(os.path.join(HERE, n + ".py"), encoding="utf-8").read()
        assert "official_import_r53" not in s and "synthetic_test" not in s


def test_official_path_with_unmarked_file(tmp_path):
    """未帶標記的檔用官方標籤可以走完流程（內容仍是測試臨時編造，只驗證路徑，不留存）。"""
    r = run(month(tmp_path, name="plain.csv", mark=False), tmp_path, label=M.OFFICIAL, source_page=PAGE)
    assert r["status"] == "imported" and r["is_official"] is True
    assert "使用者聲明" in r["source_evidence"] and len(M.load_official(str(tmp_path / "store"))) == 4


def test_cli_exit_codes_and_no_network_import(tmp_path):
    F.write_all(str(tmp_path / "fx"))
    def cli(name, *a):
        c = [sys.executable, os.path.join(HERE, "official_import_r53.py"), "import", str(tmp_path / "fx" / name),
             "--store", str(tmp_path / "s"), "--market", "TWSE", "--label", SYN, *a]
        return subprocess.run(c, capture_output=True, text=True, encoding="utf-8")
    assert cli("SYNTHETIC_TWSE_month_9999_11301.csv").returncode == 0
    x = cli("SYNTHETIC_TWSE_bad_rows.csv")
    assert x.returncode == 3 and "拒收" in x.stdout  # 與庫內不同值 → 不覆寫
    assert cli("SYNTHETIC_TWSE_wrong_column.csv").returncode == 3
    assert cli("nope.csv").returncode == 4
    src = open(os.path.join(HERE, "official_import_r53.py"), encoding="utf-8").read()
    assert not any(w in src for w in ("import requests", "urllib.request", "import socket", "http.client"))


def test_thousand_unit_rounding_is_not_a_conflict(tmp_path):
    """月檔單位仟股／仟元，日檔單位股／元：差在四捨五入內不算覆寫，保留庫內原值。"""
    rows = F.tpex_month_rows()[:7]
    run(put(tmp_path, "SYNTHETIC_x.xlsx", F.xlsx_bytes({"s": rows})), tmp_path, "TPEx")
    day = F.tpex_day([["9998", "測試", "50.50", "0", "50.00", "51.00", "49.50", "50.20", "300,400", "15,060,300", "210"]])
    r = run(put(tmp_path, "SYNTHETIC_d.csv", F.csv_bytes(day)), tmp_path, "TPEx")
    assert (r["status"], r["unchanged"], r["overwrites_existing"]) == ("imported", 1, False)
    assert r["precision_only_differences"] == ["9998@2024-01-02"]
    assert prices(tmp_path, "9998", "TPEx")[0]["official_volume"] == "300000"
    day[-2][8] = "302,000"
    r = run(put(tmp_path, "SYNTHETIC_d2.csv", F.csv_bytes(day)), tmp_path, "TPEx")
    assert r["fatal"][0]["code"] == "would_overwrite"


def test_mislabelled_synthetic_file_is_not_kept_in_official_area(tmp_path):
    r = run(month(tmp_path), tmp_path, label=M.OFFICIAL, source_page=PAGE)
    left = [n for _, _, fs in os.walk(tmp_path / "store" / "official") for n in fs if "SYNTHETIC" in n]
    assert left == [] and r["original_kept"] == ""
    assert len(M.manifest(str(tmp_path / "store" / "official"))) == 1      # 嘗試仍有紀錄
