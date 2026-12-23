# -*- coding: utf-8 -*-
"""【R53】S3／B1 對固定持有配對檢定稽核表測試（手算小例，不讀市場資料）。"""
import os
import sys

import pandas as pd
import pytest

import paired_fixed_audit_r53 as A

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "r52_tools"))
import sens_table as S  # noqa: E402

RAW = {"s3_minus_H5": .006, "s3_minus_H10": .03, "s3_minus_H20": .08, "s3_minus_H60": .3, "wait_sw_minus_direct": .007,
       "wait_H5_minus_direct": .2, "wait_H10_minus_direct": .002, "wait_H20_minus_direct": .0005, "wait_H60_minus_direct": .013}
HOLM = {"wait_H20_minus_direct": .0045, "wait_H10_minus_direct": .016, "s3_minus_H5": .042, "wait_sw_minus_direct": .042,
        "wait_H60_minus_direct": .065, "s3_minus_H10": .12, "s3_minus_H20": .24, "wait_H5_minus_direct": .4, "s3_minus_H60": .4}


def diffs(**over):
    rows = []
    for smp in ("all", "train", "oos", "purged"):
        for c, p in RAW.items():
            rows.append(dict(universe="trusted", mode="conservative", dedupe="dedupe60", comparison=c, subset="all_events", sample=smp,
                             n=100, n_blocks=9, a_traded=100, a_cash=0, a_net_mean=.05, b_net_mean=.02,
                             diff_mean=-.1 if c.startswith("wait") else .07, diff_excess_pool_mean=-.005, diff_ci_lo=-1., diff_ci_hi=1.,
                             diff_p=p, diff_p_holm=HOLM[c], **over))
    rows.append(dict(rows[0], mode="base", diff_p=.9, diff_p_holm=1.))
    rows.append(dict(rows[0], subset="noflag", diff_p=.9, diff_p_holm=float("nan")))
    return pd.DataFrame(rows)


def one(t, **kw):
    for k, v in kw.items():
        t = t[t[k] == v]
    assert len(t) == 1
    return t.iloc[0]


def test_every_horizon_and_sample_is_listed_and_untested_ones_say_so():
    t = A.audit(diffs(), "P")
    for st in ("B4→S3", "B4→B1"):
        x = t[t.strategy == st]
        assert sorted(zip(x.fixed_horizon, x["sample"])) == sorted((h, s) for h in ("H5", "H10", "H20", "H60") for s in ("all", "train", "oos"))
    n = one(t, strategy="B4→B1", fixed_horizon="H5", sample="oos")
    assert not n.tested and pd.isna(n.raw_p) and pd.isna(n.holm_p) and "未檢定" in n.note
    assert one(t, strategy="B4→B1", fixed_horizon="H60", sample="oos").tested


def test_same_holm_value_from_two_different_tests():
    t = A.audit(diffs(), "P")
    s, b = one(t, comparison="s3_minus_H5", sample="all"), one(t, comparison="wait_sw_minus_direct", sample="all")
    assert (s.raw_p, s.holm_rank, s.holm_multiplier) == (.006, 3, 7) and (b.raw_p, b.holm_rank, b.holm_multiplier) == (.007, 4, 6)
    assert s.holm_p == b.holm_p and s.direction == "策略較高" and b.direction == "策略較低"
    assert s.family_size == 9 and s.family_name == b.family_name


def test_full_and_train_rows_never_claim_oos():
    t = A.audit(diffs(), "P")
    assert set(t[t["sample"] != "oos"].evidence_scope) == {"含訓練期，不是 OOS 證據", "訓練期，不是 OOS 證據"}


def test_mismatched_holm_is_refused():
    d = diffs()
    d.loc[0, "diff_p_holm"] = .5
    with pytest.raises(ValueError):
        A.audit(d, "P")


def test_corrected_table_replaces_ambiguous_column_only():
    old = pd.DataFrame([{"pool": "P", "strategy": "B4→S3", "sample": "all", "net_mean": .09, "paired_vs_fixed_min_holm_p": .042, "z": 1},
                        {"pool": "P", "strategy": "B4→B1", "sample": "all", "net_mean": -.01, "paired_vs_fixed_min_holm_p": .042, "z": 2},
                        {"pool": "P", "strategy": "B4 H10", "sample": "all", "net_mean": .01, "paired_vs_fixed_min_holm_p": None, "z": 3}])
    new = A.correct_table(old, A.audit(diffs(), "P"))
    assert "paired_vs_fixed_min_holm_p" not in new and list(new.z) == [1, 2, 3] and list(new.net_mean) == [.09, -.01, .01]
    assert list(new.paired_min_comparison)[:2] == ["s3_minus_H5", "wait_sw_minus_direct"]
    assert list(new.paired_min_direction)[:2] == ["策略較高", "策略較低"] and pd.isna(new.paired_min_holm_p[2])


def test_corrected_table_refuses_number_that_cannot_be_traced():
    old = pd.DataFrame([{"pool": "P", "strategy": "B4→S3", "sample": "all", "paired_vs_fixed_min_holm_p": .01}])
    with pytest.raises(ValueError):
        A.correct_table(old, A.audit(diffs(), "P"))


def test_sens_table_generator_names_the_comparison(tmp_path):
    diffs().to_csv(tmp_path / "paired_diffs.csv", index=False)
    pd.DataFrame([dict(mode="conservative", dedupe="dedupe60", arm=a, sample=s, n_events=1, n_traded=1, n_unexitable=0, holding_mean=1,
                       holding_median=1, net_mean=0, net_median=0, win_rate=0, excess_pool_exec_mean=0, excess_pool_mtm_mean=0,
                       excess_pool_exec_p_holm=1, excess_taiex_mean=0) for a in S.ARMS for s in ("all", "oos")]
                 ).to_csv(tmp_path / "events_arm_metrics.csv", index=False)
    r = {(x["strategy"], x["sample"]): x for x in S.arm_rows(str(tmp_path), "R50_conservative_161")}
    x = r["B4→B1", "all"]
    assert "paired_vs_fixed_min_holm_p" not in x and x["paired_min_comparison"] == "wait_sw_minus_direct"
    assert x["paired_min_direction"] == "策略較低" and x["paired_min_raw_p"] == .007 and x["paired_family_size"] == 9
