# -*- coding: utf-8 -*-
"""【R54】結果頁由示範的實際輸出檔產生；內容不符就回傳非 0，且頁面要寫出是哪一項。"""
import csv
import os
import re
import subprocess
import sys

import pytest

import build_demo_page_r54 as B

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.fixture
def out(tmp_path):
    o = tmp_path / "o"
    r = subprocess.run(["bash", os.path.join(HERE, "run_r53_demo.sh")], env=dict(os.environ, PY=sys.executable, OUT=str(o)),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return o


def page(out):
    return (out / B.PAGE).read_text(encoding="utf-8")


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<style.*?</style>", "", html, flags=re.S)))


def test_page_shows_every_required_item(out):
    t = text(page(out))
    for want in ("通過", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-08", "synthetic_parser_test", "收盤價不同", "鏡像無此列",
                 "同一檔已匯入過，未重寫", "would_overwrite", "missing_columns", "duplicate_identical", "bad_date", "suspicious_ohlc",
                 "bad_number", "synthetic_labelled_official", "官方已匯入 0／24", "9998"):
        assert want in t, want


def test_every_data_section_is_labelled_synthetic(out):
    h = page(out)
    secs = re.findall(r"<section.*?</section>", h, flags=re.S)
    assert len(secs) >= 5 and all("SYNTHETIC" in s for s in secs)
    for row in re.findall(r'<tr class="data">.*?</tr>', h, flags=re.S):
        assert "SYNTHETIC" in row


def test_page_does_not_leak_local_paths(out):
    assert str(out) not in page(out)


def test_wrong_price_row_count_fails(out):
    p = out / "store/synthetic_test/prices/TWSE_9999.csv"
    p.write_text("\n".join(p.read_text(encoding="utf-8").splitlines()[:-1]) + "\n", encoding="utf-8")
    assert B.build(str(out)) == 1 and "失敗" in text(page(out))


def test_synthetic_counted_as_official_fails(out):
    p = out / "tpex_status/R53_tpex_24_status.csv"
    rows = list(csv.DictReader(open(p, encoding="utf-8-sig", newline="")))
    rows[0]["status"] = "已匯入"
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    assert B.build(str(out)) == 1


def test_official_price_directory_fails(out):
    (out / "store/official/prices").mkdir(parents=True)
    (out / "store/official/prices/TWSE_9999.csv").write_text("x\n")
    assert B.build(str(out)) == 1


def test_failed_step_makes_page_fail(out):
    p = out / "steps.tsv"
    p.write_text(p.read_text(encoding="utf-8").replace("\t0\t0\t符合\t2 ", "\t0\t1\t不符合\t2 ", 1), encoding="utf-8")
    assert B.build(str(out)) == 1 and "失敗" in text(page(out))


def test_missing_report_fails_without_traceback(out):
    for p in (out / "store_bad_rows/synthetic_test/reports").iterdir():
        p.unlink()
    assert B.build(str(out)) == 1
