# -*- coding: utf-8 -*-
"""R52 新工具測試：price_audit（上游比對、缺日、控制組）、sens_table（並列表）、sens_r52_events（池子與排除）。"""
import csv
import os
import subprocess
import sys
import types

import pandas as pd
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "r52_tools"))
import price_audit as PA  # noqa: E402
import sens_table as ST  # noqa: E402

HDR = "Date,Code,Name,TradeVolume,TradeValue,OpeningPrice,HighestPrice,LowestPrice,ClosingPrice,Change,Transaction\n"
RAWH = ["date", "symbol", "market", "open", "high", "low", "close", "volume", "value", "source"]


def _w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _raw(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(RAWH)
        w.writerows(rows)


@pytest.fixture
def world(tmp_path):
    m = tmp_path / "mirror"
    subprocess.run(["git", "init", "-q", str(m)], check=True)
    d1, d2, d3 = "2019-01-02", "2019-01-03", "2019-01-04"
    _w(str(m / f"data/stock_day_all/2019/{d1}.csv"),
       "\ufeff" + HDR + "1080102,1104,環泥,100,1000,10.00,10.50,9.90,10.20,0.1,5\n"
                        "1080102,2330,台積電,500,99000,200.00,201.00,198.00,199.50,1,9\n"
                        "1080102,9999,假,10,100,5.00,5.00,5.00,5.00,0,1\n")
    _w(str(m / f"data/stock_day_all/2019/{d2}.csv"),
       "\ufeff" + HDR + "1080103,1104,環泥,200,2000,10.20,10.40,10.00,10.30,0.1,5\n"
                        "1080103,2330,台積電,600,99000,199.50,202.00,199.00,201.00,1,9\n"
                        "1080103,9999,假,10,100,5.00,5.00,5.00,5.10,0,1\n")
    _w(str(m / f"data/stock_day_all/2019/{d3}.csv"),
       "\ufeff" + HDR + "1080104,2330,台積電,700,99000,201.00,203.00,200.00,202.00,1,9\n"
                        "1080104,9999,假,10,100,5.00,5.00,5.00,5.20,0,1\n")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "-C", str(m), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(m), "commit", "-qm", "x"], check=True, env=env)
    commit = subprocess.run(["git", "-C", str(m), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    raw = tmp_path / "raw"
    src = lambda d: f"joy40217/TWSE-daily@{commit[:7]}:data/stock_day_all/2019/{d}.csv"  # noqa: E731
    _raw(str(raw / "1104.csv"), [[d1, "1104", "TWSE", "10.00", "10.50", "9.90", "10.20", "100", "1000", src(d1)],
                                 [d2, "1104", "TWSE", "10.20", "10.40", "10.00", "10.30", "200", "2000", src(d2)]])
    # 9999：第二天收盤與上游不同、第三天缺列（上游其實有）
    _raw(str(raw / "9999.csv"), [[d1, "9999", "TWSE", "5.00", "5.00", "5.00", "5.00", "10", "100", src(d1)],
                                 [d2, "9999", "TWSE", "5.00", "5.00", "5.00", "5.15", "10", "100", src(d2)]])
    off = "https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date=20190101&stockNo={}"
    _raw(str(raw / "2330.csv"), [[d1, "2330", "TWSE", "200.00", "201.00", "198.00", "199.50", "500", "99000", off.format(2330)],
                                 [d2, "2330", "TWSE", "199.50", "202.00", "199.00", "201.00", "600", "99000", off.format(2330)],
                                 [d3, "2330", "TWSE", "201.00", "203.00", "200.00", "202.00", "700", "99000", off.format(2330)]])
    _raw(str(raw / "0050.csv"), [[d1, "0050", "TWSE", "1", "1", "1", "1", "1", "1", off.format("0050")]])
    _raw(str(raw / "TAIEX.csv"), [[d, "TAIEX", "TWSE", "1", "1", "1", "1", "", "", "x"] for d in (d1, d2, d3)])
    cov = tmp_path / "coverage.csv"
    shas = {s: PA.sha256(str(raw / f"{s}.csv")) for s in ("1104", "9999", "2330", "0050")}
    shas["9999"] = "0" * 64
    _w(str(cov), "symbol,market,level,raw_sha256\n" + "".join(f"{s},TWSE,full,{h}\n" for s, h in shas.items()))
    pool = tmp_path / "pool.txt"
    _w(str(pool), "1104\n2330\n")
    out = tmp_path / "out"
    a = types.SimpleNamespace(raw=str(raw), coverage=str(cov), mirror=str(m), commit=commit, pool=str(pool), out=str(out))
    per, ctrl = PA.main(a)
    return {r["symbol"]: r for r in per}, {r["symbol"]: r for r in ctrl}, out


def test_mirror_rows_match_upstream(world):
    per, _, _ = world
    r = per["1104"]
    assert r["price_source_class"] == "mirror" and r["in_r50_conservative_161"] is True
    assert r["upstream_rows_compared"] == 2 and r["upstream_match"] == 2 and r["upstream_mismatch"] == 0
    assert r["r49_coverage_raw_sha256_match"] is True and len(r["commits"]) == 7


def test_mismatch_and_hash_mismatch_reported(world):
    per, _, out = world
    r = per["9999"]
    assert r["upstream_mismatch"] == 1 and r["mismatch_fields"] == "close:1"
    assert abs(r["max_abs_price_diff"] - 0.05) < 1e-9
    assert r["r49_coverage_raw_sha256_match"] is False
    d = pd.read_csv(out / "R52_mirror_vs_upstream_diffs.csv", dtype=str)
    assert len(d) == 1 and d.iloc[0].field == "close" and d.iloc[0].upstream == "5.10"


def test_missing_day_checks_upstream(world):
    per, _, out = world
    # 1104 首末日 01-02～01-03，曆內不缺；9999 末日 01-03 也不缺（第三天在末日之後，不算缺）
    assert per["1104"]["missing_days_vs_taiex"] == 0 and per["9999"]["missing_days_vs_taiex"] == 0
    assert (out / "R52_missing_days_vs_taiex.csv").exists()


def test_control_group(world):
    _, ctrl, out = world
    assert ctrl["2330"]["n_match"] == 3 and ctrl["2330"]["mismatch_fields"] == ""
    assert ctrl["0050"].get("n_mirror_row_missing") == 1      # 上游沒有 0050 這一列
    u = pd.read_csv(out / "R52_upstream_files_used.csv")
    assert len(u) == 2 and u.git_blob_sha1_at_commit.str.len().eq(40).all()
    c = pd.read_csv(out / "R52_calendar_check.csv")
    assert c.in_taiex_official.all() and c.in_upstream_stock_day_all.all()


def test_parse_source_and_roc():
    assert PA.parse_source("joy40217/TWSE-daily@7b4bb6a:data/tpex_stock_day_all/2019/2019-01-02.csv")[0] == "mirror_tpex"
    assert PA.parse_source("https://www.twse.com.tw/x")[0] == "official_twse_url"
    assert PA.roc_to_iso("1150430") == "2026-04-30"
    assert PA.num("--") is None and PA.num("1,234.50") == 1234.5


def _metrics(tmp, prefix=""):
    rows = []
    for arm in ("s3", "wait_sw", "direct_H60"):
        for smp in ("all", "oos"):
            rows.append({"universe": "trusted", "mode": "conservative", "dedupe": "dedupe60", "arm": arm, "sample": smp,
                         "n_events": 10, "n_traded": 10 if arm != "wait_sw" else 1, "n_unexitable": 0,
                         "holding_mean": 40.0, "holding_median": 50.0, "net_mean": 0.01, "net_median": 0.0,
                         "win_rate": 0.5, "excess_pool_exec_mean": -0.01, "excess_pool_mtm_mean": -0.01,
                         "excess_pool_exec_p_holm": 1.0, "excess_taiex_mean": 0.0})
    pd.DataFrame(rows).to_csv(tmp / f"events_arm_metrics{prefix}.csv", index=False)
    from test_paired_fixed_audit_r53 import diffs  # 【R53】稽核要求完整 9 項家族，改用同一份手算小例
    diffs().to_csv(tmp / f"paired_diffs{prefix}.csv", index=False)


def test_sens_table_arm_rows(tmp_path):
    _metrics(tmp_path, "_research")
    rows = ST.arm_rows(str(tmp_path), "R52_research_222", "_research")
    assert len(rows) == 6
    s3 = [r for r in rows if r["strategy"] == "B4→S3" and r["sample"] == "oos"][0]
    assert (s3["paired_min_comparison"], s3["paired_min_holm_p"]) == ("s3_minus_H5", 0.042) and s3["n_traded"] == 10
    b1 = [r for r in rows if r["strategy"] == "B4→B1"][0]
    assert (b1["paired_min_comparison"], b1["paired_min_direction"]) == ("wait_sw_minus_direct", "策略較低") and b1["n_traded"] == 1


def test_sens_events_pool_and_exclude(monkeypatch):
    import sens_r52_events as S

    class St:
        def __init__(self, r):
            self.restored, self.universe = r, "all"

    fake = types.SimpleNamespace(stocks={"0050": St(True), "6423": St(True), "3452": St(False)},
                                 markets={"6423": "TWSE"}, sources={"0050": "a", "6423": "b", "TAIEX": "c"})
    seen = {}

    def load(data, r49, adj_dir="adjusted", r50=None, **k):
        seen["adj_dir"] = adj_dir
        return fake

    monkeypatch.setattr(S.E, "load", load)
    m, info = S.load_research("d", "r", None, exclude=("6423",))
    assert seen["adj_dir"] == "adjusted_research"
    assert info["pool"] == ["0050"] and info["excluded"] == ["6423"]
    assert all(s.universe == S.R.UNIVERSE for s in m.stocks.values())
    assert set(m.sources) == {"0050", "TAIEX"}
