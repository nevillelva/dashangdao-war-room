# -*- coding: utf-8 -*-
"""【R54】真檔驗證工具的測試；測試用的 manifest 與檔案都是假的，但不含 SYNTHETIC 標記才走得到官方路徑，只存在暫存目錄。"""
import csv
import hashlib
import json

import pytest

import make_synthetic_fixtures_r53 as F
import verify_real_r54 as V

ROWS = [["113/01/02", "1,234,000", "123,400,000", "100.00", "101.50", "99.00", "100.50", "+0.50", "1,000", ""],
        ["113/01/03", "2,000,500", "202,050,500", "100.50", "102.00", "100.00", "101.00", "X0.00", "1,200", ""]]


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "in"
    (d / "raw").mkdir(parents=True)
    (d / "std").mkdir()
    doc = {"stat": "OK", "date": "20240101", "title": "113年01月 9999 測試           各日成交資訊", "fields": F.TWSE_HEAD, "data": ROWS, "notes": [], "total": 2}
    (d / "raw/9999_202401.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    std = "date,open,high,low,close,volume\n2024-01-02,100.0,101.5,99.0,100.5,1234000.0\n2024-01-03,100.5,102.0,100.0,101.0,2000500.0\n"
    (d / "std/9999.csv").write_text(std)
    man = {"items": [{"symbol": "9999", "kind": "STOCK", "std_csv": "std/9999.csv", "std_sha256": hashlib.sha256(std.encode()).hexdigest(),
                      "months": [{"ym": "202401", "http": 200, "rows": 2, "stat": "OK",
                                  "url": "https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date=20240101&stockNo=9999"}]}]}
    (d / "manifest.json").write_text(json.dumps(man))
    return d


def go(data, tmp_path, symbols=("9999",)):
    rc = V.verify(str(data), str(tmp_path / "out"), symbols)
    return rc, json.load(open(tmp_path / "out/summary.json", encoding="utf-8")), list(csv.DictReader(open(tmp_path / "out/real_files.csv", encoding="utf-8-sig")))


def test_good_file_passes_and_no_market_rows_are_written(data, tmp_path):
    rc, s, rows = go(data, tmp_path)
    assert rc == 0 and s["symbols"] == [{"symbol": "9999", "files": 1, "passed": 1, "rows": 2, "rejected": 0, "std_diff": 0}]
    assert rows[0]["result"] == "通過" and len(rows[0]["sha256"]) == 64 and rows[0]["url"].startswith("https://www.twse.com.tw/")
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["real_files.csv", "summary.json"]
    assert "100.5" not in (tmp_path / "out/real_files.csv").read_text(encoding="utf-8-sig")


def test_missing_file_fails(data, tmp_path):
    (data / "raw/9999_202401.json").unlink()
    rc, _, rows = go(data, tmp_path)
    assert rc == 1 and "缺檔" in rows[0]["result"]


def test_value_different_from_standard_csv_fails(data, tmp_path):
    p = data / "std/9999.csv"
    p.write_text(p.read_text().replace("101.0,2000500", "101.1,2000500"))
    rc, s, _ = go(data, tmp_path)
    assert rc == 1 and s["symbols"][0]["std_diff"] == 1


def test_non_official_url_fails(data, tmp_path):
    p = data / "manifest.json"
    p.write_text(p.read_text().replace("www.twse.com.tw", "example.com"))
    rc, _, rows = go(data, tmp_path)
    assert rc == 1 and "archive_mismatch" in rows[0]["result"]


def test_row_count_different_from_manifest_fails(data, tmp_path):
    p = data / "manifest.json"
    p.write_text(p.read_text().replace('"rows": 2', '"rows": 3'))
    assert go(data, tmp_path)[0] == 1


def test_symbol_absent_from_manifest_fails(data, tmp_path):
    assert go(data, tmp_path, ("9999", "8888"))[0] == 1
