# -*- coding: utf-8 -*-
"""【R55】官方封存回應的來源標籤。測試值全是編造；沒有 SYNTHETIC 標記才走得到官方路徑，只存在暫存目錄。"""
import csv
import hashlib
import json

import pytest

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M
import tpex_actions_import_r53 as A

PAGE = "https://www.twse.com.tw/zh/trading/historical/stock-day.html"
URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date=20240101&stockNo=9999"
AT = "2026-12-20T14:26:50.255922+00:00"
ROWS = [["113/01/02", "1,234,000", "123,400,000", "100.00", "101.50", "99.00", "100.50", "+0.50", "1,000", ""],
        ["113/01/03", "2,000,500", "202,050,500", "100.50", "102.00", "100.00", "101.00", "X0.00", "1,200", ""]]


def archived(tmp, rows=ROWS, **month):
    doc = {"stat": "OK", "date": "20240101", "title": "113年01月 9999 測試           各日成交資訊", "fields": F.TWSE_HEAD,
           "data": rows, "notes": [], "total": len(rows)}
    f = tmp / "9999_202401.json"
    f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    top = {k: month.pop(k) for k in ("source", "fetched_at", "symbol") if k in month}
    m = {"ym": "202401", "url": URL, "http": 200, "rows": month.pop("man_rows", len(rows)), "stat": "OK", **month}
    man = {"source": top.get("source", "TWSE"), "fetched_at": top.get("fetched_at", AT), "items": [{"symbol": top.get("symbol", "9999"), "months": [m]}]}
    p = tmp / "manifest.json"
    p.write_text(json.dumps(man), encoding="utf-8")
    return str(f), str(p)


def go(tmp, f, p, **kw):
    kw.setdefault("archive_location", "R47_validation_package.zip!/raw/manifest.json")
    return M.import_file(f, str(tmp / "s"), "TWSE", M.ARCHIVED, archive_manifest=p, today="2026-12-22", **kw)


def lines(tmp):
    return [json.loads(x) for x in open(tmp / "s/official/manifest.jsonl", encoding="utf-8")]


def test_archived_json_is_never_recorded_as_manual_download(tmp_path):
    f, p = archived(tmp_path)
    r = go(tmp_path, f, p)
    assert r["status"] == "imported" and r["is_official"] is True and "人工下載" not in r["source_evidence"]
    with open(tmp_path / "s/official/prices/TWSE_9999.csv", encoding="utf-8", newline="") as h:
        assert {x["source_label"] for x in csv.DictReader(h)} == {"official_archived_response"}
    assert lines(tmp_path)[0]["source_label"] == "official_archived_response"
    for q in (tmp_path / "s/official").rglob("*"):
        if q.is_file():
            assert b"official_manual_download" not in q.read_bytes(), q
    assert "官方人工下載" not in M.summary(r)


def test_provenance_keeps_method_url_manifest_hashes_and_time(tmp_path):
    f, p = archived(tmp_path)
    r = go(tmp_path, f, p)
    want = {"source_url": URL, "http_status": 200, "fetched_at": AT, "manifest_location": "R47_validation_package.zip!/raw/manifest.json",
            "manifest_sha256": hashlib.sha256(open(p, "rb").read()).hexdigest(), "original_sha256": hashlib.sha256(open(f, "rb").read()).hexdigest()}
    for got in (r["provenance"], lines(tmp_path)[0]["provenance"]):
        assert {k: got[k] for k in want} == want
        assert "程式抓取" in got["fetch_method"] and "整批" in got["fetched_at_scope"] and "未記錄" in got["manifest_file_hash"]
    kept = tmp_path / "s/official" / r["provenance"]["manifest_kept"]
    assert kept.read_bytes() == open(p, "rb").read()


def test_missing_fetch_time_is_unknown_not_guessed(tmp_path):
    f, p = archived(tmp_path, fetched_at=None)
    assert go(tmp_path, f, p)["provenance"]["fetched_at"] == "unknown"


@pytest.mark.parametrize("kw", [{}, {"source_page": PAGE}])
def test_json_labelled_manual_download_is_rejected(tmp_path, kw):
    f, _ = archived(tmp_path)
    r = M.import_file(f, str(tmp_path / "s"), "TWSE", M.OFFICIAL, today="2026-12-22", **kw)
    assert r["exit_code"] == 3 and r["accepted"] == 0
    if kw:
        assert r["fatal"][0]["code"] == "json_labelled_manual"
    assert not (tmp_path / "s/official/prices").exists()


@pytest.mark.parametrize("bad", [{"http": 403}, {"man_rows": 3}, {"ym": "202402"}, {"symbol": "8888"}, {"source": "TPEx"},
                                 {"url": URL.replace("www.twse.com.tw", "twse.com.tw.example.com")}, {"url": URL.replace("9999", "2330")},
                                 {"url": URL.replace("20240101", "20240201")}, {"sha256": "0" * 64}])
def test_file_that_does_not_match_its_manifest_is_rejected(tmp_path, bad):
    f, p = archived(tmp_path, **bad)
    r = go(tmp_path, f, p)
    assert r["exit_code"] == 3 and r["fatal"][0]["code"] == "archive_mismatch"
    assert not (tmp_path / "s/official/prices").exists()


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"items": 5}', b'{"items": [{"symbol": "9999"}]}', b"\xff\xfe"])
def test_unusable_manifest_is_rejected_not_crash(tmp_path, raw):
    f, p = archived(tmp_path)
    open(p, "wb").write(raw)
    assert go(tmp_path, f, p)["fatal"][0]["code"] == "archive_mismatch"


def test_label_and_manifest_must_agree(tmp_path):
    f, p = archived(tmp_path)
    with pytest.raises(M.UsageError):
        M.import_file(f, str(tmp_path / "s"), "TWSE", M.ARCHIVED)
    with pytest.raises(M.UsageError):
        M.import_file(f, str(tmp_path / "s"), "TWSE", M.OFFICIAL, PAGE, archive_manifest=p)
    with pytest.raises(M.UsageError):
        go(tmp_path, f, p, source_page=PAGE)
    with pytest.raises(M.UsageError):
        go(tmp_path, f, p, archive_location=" ")


def test_synthetic_mark_blocks_archived_label(tmp_path):
    f, p = archived(tmp_path)
    g = tmp_path / "SYNTHETIC_9999_202401.json"
    g.write_bytes(open(f, "rb").read())
    r = go(tmp_path, str(g), p)
    assert r["fatal"][0]["code"] == "synthetic_labelled_official" and r["original_kept"] == ""


def old_store(tmp):
    """R54 以前的庫：人工下載標籤、manifest 沒有 provenance 欄。"""
    c = tmp / "manual.csv"
    c.write_bytes(F.csv_bytes(F.twse_month(ROWS, mark=False)))
    M.import_file(str(c), str(tmp / "s"), "TWSE", M.OFFICIAL, PAGE, today="2026-12-22")
    root = tmp / "s/official"
    old = lines(tmp)[0]
    assert "provenance" not in old and old["source_label"] == "official_manual_download"
    return root, (root / "manifest.jsonl").read_bytes(), (root / "prices/TWSE_9999.csv").read_bytes()


def test_old_store_still_loads_and_is_not_rewritten(tmp_path):
    root, man, price = old_store(tmp_path)
    f, p = archived(tmp_path)
    r = go(tmp_path, f, p)
    assert (r["status"], r["unchanged"], r["added"]) == ("imported", 2, 0)
    assert (root / "prices/TWSE_9999.csv").read_bytes() == price and (root / "manifest.jsonl").read_bytes().startswith(man)
    assert {x["source_label"] for x in M.load_official(str(tmp_path / "s"))} == {"official_manual_download"}


def test_same_file_already_recorded_as_manual_is_reported_not_rewritten(tmp_path):
    f, p = archived(tmp_path)
    r0 = go(tmp_path, f, p)
    mp = tmp_path / "s/official/manifest.jsonl"
    old = mp.read_text(encoding="utf-8").replace("official_archived_response", "official_manual_download")
    mp.write_text(old, encoding="utf-8")            # 模擬 R54 把同一個 JSON 記成人工下載的舊庫
    r = go(tmp_path, f, p)
    assert r["status"] == "already_imported" and mp.read_text(encoding="utf-8") == old
    assert r["already_recorded"] == {"import_id": r0["import_id"], "imported_at": r0["imported_at"], "source_label": "official_manual_download"}
    assert "未改寫" in M.summary(r)


def test_new_rows_added_to_old_store_keep_each_label(tmp_path):
    root, *_ = old_store(tmp_path)
    f, p = archived(tmp_path, rows=ROWS + [["113/01/04", "1,000", "101,000", "101.00", "101.00", "101.00", "101.00", "0.00", "1", ""]])
    assert go(tmp_path, f, p)["added"] == 1
    assert [x["source_label"] for x in M.load_official(str(tmp_path / "s"))] == ["official_manual_download"] * 2 + ["official_archived_response"]


def test_tpex_actions_do_not_accept_archived_label(tmp_path):
    with pytest.raises(M.UsageError):
        A.status_rows(str(tmp_path), M.ARCHIVED)


def test_cli_archived_import(tmp_path, capsys):
    f, p = archived(tmp_path)
    a = ["import", f, "--store", str(tmp_path / "s"), "--market", "TWSE", "--label", M.ARCHIVED, "--archive-manifest", p,
         "--archive-location", "x.zip!/manifest.json"]
    assert M.main(a) == 0
    out = capsys.readouterr().out
    assert "官方封存回應" in out and URL in out and AT in out


def test_mirror_differences_are_listed_with_both_values(tmp_path):
    f, p = archived(tmp_path)
    d = tmp_path / "mirror"
    d.mkdir()
    (d / "9999.csv").write_text("date,market,open,high,low,close,volume,value,source\n"
                                "2024-01-02,TWSE,100,101.5,99,100.5,1234000,123400000,m\n2024-01-03,TWSE,100.5,102,100,101.5,2000500,202050500,m\n")
    r = go(tmp_path, f, p, mirror_dir=str(d))
    assert r["mirror_compare"] == {"same": 1, "diff": 1, "no_mirror_row": 0} and r["mirror_sources"] == {"m": 2}
    assert r["mirror_differences"] == [{"symbol": "9999", "date": "2024-01-03", "field": "close", "official": "101", "mirror": "101.5"}]


@pytest.mark.parametrize("raw", [b"date,close\n2024-01-02,abc\n", b"\xff\xfe\x00", b"x\n1\n"])
def test_unreadable_mirror_is_rejected_not_crash(tmp_path, raw):
    f, p = archived(tmp_path)
    d = tmp_path / "mirror"
    d.mkdir()
    (d / "9999.csv").write_bytes(raw)
    assert go(tmp_path, f, p, mirror_dir=str(d))["fatal"][0]["code"] == "mirror_unreadable"


def test_dry_run_shows_sample_rows_and_writes_nothing(tmp_path):
    f, p = archived(tmp_path)
    r = go(tmp_path, f, p, dry_run=True)
    assert r["status"] == "valid" and not (tmp_path / "s").exists()
    assert r["sample_rows"][0] == {"symbol": "9999", "date": "2024-01-02", "open": "100", "high": "101.5", "low": "99", "close": "100.5",
                                   "volume": "1234000", "value": "123400000"}
