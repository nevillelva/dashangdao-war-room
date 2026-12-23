# -*- coding: utf-8 -*-
"""【R53】櫃買公司行動人工匯入器測試（SYNTHETIC 假檔，不連網）。"""
import csv
import json
import os
import subprocess
import sys

import pytest

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M
import tpex_actions_import_r53 as A

HERE = os.path.dirname(os.path.abspath(__file__))
SYN, OFF = M.SYNTHETIC, M.OFFICIAL
PAGE = "https://www.tpex.org.tw/zh-tw/announce/market/ex/cal.html"


def put(tmp, rows, name="SYNTHETIC_ex.csv"):
    p = tmp / name
    p.write_bytes(F.csv_bytes(rows))
    return str(p)


def run(path, tmp, key="exDailyQ_2024", label=SYN, **kw):
    return A.import_file(path, str(tmp / "s"), key, label, **kw)


def status(tmp, label=SYN):
    return {r["key"]: r for r in A.status_rows(str(tmp / "s"), label)}


def test_24_items_all_waiting_and_nothing_filled_in(tmp_path):
    s = status(tmp_path, OFF)
    assert len(s) == 24 and {r["status"] for r in s.values()} == {"待人工檔案"}
    for r in s.values():
        assert [r[k] for k in ("symbol", "effective_date", "raw_values", "normalized_values")] == ["unknown"] * 4
        assert r["source_file"] == "" and r["sha256"] == "" and r["review_status"] == "未審查" and r["event_type"]


def test_synthetic_import_is_isolated_and_not_counted_as_official(tmp_path):
    r = run(put(tmp_path, F.tpex_exright()), tmp_path)
    assert (r["status"], r["exit_code"], r["rows"]) == ("已匯入", 0, 1)
    assert status(tmp_path)["exDailyQ_2024"]["status"] == "已匯入" and status(tmp_path)["exDailyQ_2024"]["is_official"] == "False"
    assert {x["status"] for x in status(tmp_path, OFF).values()} == {"待人工檔案"}
    assert A.official_progress(str(tmp_path / "s")) == {"已匯入": 0, "待人工檔案": 24, "解析失敗": 0, "已核對": 0}


def test_event_keeps_raw_and_normalized_values(tmp_path):
    r = run(put(tmp_path, F.tpex_exright()), tmp_path)
    e = A.event_rows(str(tmp_path / "s"), SYN)[0]
    assert (e["symbol"], e["event_type"], e["effective_date"]) == ("9998", "除息", "2024-07-15")
    assert json.loads(e["raw_values"])["除權息參考價"] == "48.00"
    assert json.loads(e["normalized_values"]) == {"prev_close": 50.0, "ref_price": 48.0, "share_factor": 1.0}
    assert e["sha256"] == r["sha256"] and e["source_file"] == "SYNTHETIC_ex.csv" and e["review_status"] == "未審查"
    assert e["unknown_fields"] == ""


def row(**kw):
    r = list(F.tpex_exright()[-1])
    for k, v in kw.items():
        r[int(k[1:])] = v
    return r


def test_rights_issue_and_missing_ratio_stay_unknown(tmp_path):
    run(put(tmp_path, F.tpex_exright([row(c8="除權", c14="", c15="1000000", c16="20.00")])), tmp_path)
    e = A.event_rows(str(tmp_path / "s"), SYN)[0]
    assert json.loads(e["normalized_values"])["share_factor"] == "unknown"
    assert "無償配股率" in e["unknown_fields"] and "現增權利價值" in e["unknown_fields"]


def test_rights_issue_makes_share_factor_unknown_even_with_stock_ratio(tmp_path):
    run(put(tmp_path, F.tpex_exright([row(c8="除權", c14="100", c15="1000000", c16="20.00")])), tmp_path)
    e = A.event_rows(str(tmp_path / "s"), SYN)[0]
    assert "現增權利價值" in e["unknown_fields"] and json.loads(e["normalized_values"])["share_factor"] == 1.1


def reduction(mark=True, title="上櫃公司減資恢復買賣參考價"):
    return ([[F.MARK]] if mark else []) + [[title], ["資料日期:113/01/01~113/12/31"],
            ["恢復買賣日期", "股票代號", "名稱", "最後交易日之收盤價格", "減資恢復買賣開始日參考價格", "減資原因"],
            ["113/05/06", "9998", "測試", "10.00", "20.00", "彌補虧損"]]


def test_reduction_details_unknown(tmp_path):
    run(put(tmp_path, reduction()), tmp_path, "revivt_2024")
    e = A.event_rows(str(tmp_path / "s"), SYN)[0]
    assert e["event_type"] == "減資" and "減資換股率" in e["unknown_fields"] and "每股退還股款" in e["unknown_fields"]
    assert json.loads(e["normalized_values"])["share_factor"] == "unknown"


@pytest.mark.parametrize("rows,word", [
    (F.tpex_exright(year=112), "未涵蓋"), (F.tpex_exright([row(), row()]), "重複"),
    (F.tpex_exright([row(c0="113/02/30")]), "日期"), (F.tpex_exright([row(c1="12")]), "代號"),
    ([[F.MARK], ["資料日期:113/01/01~113/12/31"], ["甲", "乙"], ["1", "2"]], "表頭"), (reduction(), "除權息")])
def test_bad_files_are_marked_parse_failed(tmp_path, rows, word):
    r = run(put(tmp_path, rows), tmp_path)
    s = status(tmp_path)["exDailyQ_2024"]
    assert (r["status"], r["exit_code"], s["status"]) == ("解析失敗", 3, "解析失敗")
    assert word in s["error"] and A.event_rows(str(tmp_path / "s"), SYN) == []


def test_swapped_reduction_and_par_change_tables_rejected(tmp_path):
    assert run(put(tmp_path, reduction()), tmp_path, "pvChgRslt_2024")["status"] == "解析失敗"


def test_failed_file_does_not_undo_earlier_import(tmp_path):
    run(put(tmp_path, F.tpex_exright()), tmp_path)
    r = run(put(tmp_path, F.tpex_exright(year=112), "SYNTHETIC_2.csv"), tmp_path)
    assert r["status"] == "解析失敗" and status(tmp_path)["exDailyQ_2024"]["status"] == "已匯入"


def test_no_silent_overwrite(tmp_path):
    p = put(tmp_path, F.tpex_exright())
    run(p, tmp_path)
    assert run(p, tmp_path)["result"] == "already_imported"
    p2 = put(tmp_path, F.tpex_exright([row(c4="47.00")]), "SYNTHETIC_2.csv")
    r = run(p2, tmp_path)
    assert (r["result"], r["exit_code"]) == ("would_overwrite", 3)
    assert json.loads(A.event_rows(str(tmp_path / "s"), SYN)[0]["normalized_values"])["ref_price"] == 48.0
    with pytest.raises(M.UsageError):
        run(p2, tmp_path, allow_replace=True)
    assert run(p2, tmp_path, allow_replace=True, replace_reason="更正")["status"] == "已匯入"
    assert json.loads(A.event_rows(str(tmp_path / "s"), SYN)[0]["normalized_values"])["ref_price"] == 47.0
    log = [json.loads(x) for x in open(tmp_path / "s" / "synthetic_test" / "tpex_actions" / "manifest.jsonl", encoding="utf-8")]
    assert log[-1]["replaced_sha256"] and log[-1]["replace_reason"] == "更正"


def test_xlsx_supported(tmp_path):
    p = tmp_path / "SYNTHETIC_x.xlsx"
    p.write_bytes(F.xlsx_bytes({"s": F.tpex_exright()}))
    assert run(str(p), tmp_path)["rows"] == 1


def test_empty_year_is_imported_with_zero_rows(tmp_path):
    r = run(put(tmp_path, reduction()[:-1] + [["共0筆"]]), tmp_path, "revivt_2024")
    assert (r["status"], r["rows"]) == ("已匯入", 0) and status(tmp_path)["revivt_2024"]["symbol"] == "（該年 0 筆）"


def test_official_label_rules_shared_with_price_importer(tmp_path):
    p = put(tmp_path, F.tpex_exright())
    r = run(p, tmp_path, label=OFF, source_page=PAGE)
    assert r["result"] == "rejected" and r["error"].startswith("synthetic_labelled_official")
    assert status(tmp_path, OFF)["exDailyQ_2024"]["status"] == "待人工檔案"     # 標籤錯不算解析過
    assert not (tmp_path / "s" / "official" / "tpex_actions" / "rejected_originals").exists()


def test_review_requires_import_reviewer_note_and_intact_original(tmp_path):
    s = str(tmp_path / "s")
    with pytest.raises(M.UsageError):
        A.review(s, "exDailyQ_2024", SYN, "g", "ok")
    r = run(put(tmp_path, F.tpex_exright()), tmp_path)
    with pytest.raises(M.UsageError):
        A.review(s, "exDailyQ_2024", SYN, "", "ok")
    A.review(s, "exDailyQ_2024", SYN, "測試審查者", "逐列看過")
    x = status(tmp_path)["exDailyQ_2024"]
    assert x["status"] == "已核對" and "測試審查者" in x["review_status"]
    assert "已核對" in A.event_rows(s, SYN)[0]["review_status"]
    with open(os.path.join(s, "synthetic_test", "tpex_actions", r["original_kept"]), "ab") as f:
        f.write(b"x")
    with pytest.raises(ValueError):
        A.review(s, "exDailyQ_2024", SYN, "測試審查者", "再看")


def test_unknown_items_are_listed_not_estimated():
    u = A.UNKNOWN_FIXED
    assert [x["symbol"] for x in u] == ["6289"] and u[0]["value"] == "unknown" and "結算價" in u[0]["item"]


def test_unknown_items_from_ledger(tmp_path):
    p = tmp_path / "cap.csv"
    p.write_text("symbol,ex_date,event_type,market,evidence,missing,in_main_pool,quarantined\n"
                 "1111,2024-01-02,reduction,TWSE,unknown,減資換股率;每股退還股款,1,0\n"
                 "2222,2024-01-03,rights,TPEx,mirror,官方原文未取得;實際認股率,0,1\n"
                 "3333,2024-01-04,cash_div,TWSE,official,發放日,1,0\n", encoding="utf-8")
    got = A.unknown_items(str(p))
    assert [(x["symbol"], x["value"]) for x in got] == [("6289", "unknown"), ("1111", "unknown"), ("2222", "unknown")]


def test_cli(tmp_path):
    p = put(tmp_path, F.tpex_exright())
    def cli(*a):
        return subprocess.run([sys.executable, os.path.join(HERE, "tpex_actions_import_r53.py"), *a, "--store", str(tmp_path / "s")],
                              capture_output=True, text=True, encoding="utf-8")
    assert cli("import", p, "--key", "exDailyQ_2024", "--label", SYN).returncode == 0
    assert cli("import", p, "--key", "nope", "--label", SYN).returncode == 4
    x = cli("status", "--out", str(tmp_path / "o"))
    assert x.returncode == 0 and "官方：已匯入 0／24" in x.stdout
    with open(tmp_path / "o" / "R53_tpex_24_status.csv", encoding="utf-8-sig", newline="") as f:
        assert len(list(csv.DictReader(f))) == 24
