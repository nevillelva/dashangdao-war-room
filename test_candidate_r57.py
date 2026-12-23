# -*- coding: utf-8 -*-
"""【R57】候選版結果頁與單一入口。資料全為 SYNTHETIC；凍結實檔另以 R57_FROZEN 指定時才核對。"""
import csv
import hashlib
import os
import tempfile
import unittest

import build_candidate_r57 as B
import start_candidate as S

CODES = ["B1", "B2", "B3", "B4", "S1", "S2", "S3", "S4"]


def fixture(holm_s2="0.0111"):
    d = tempfile.mkdtemp()
    cols = "universe mode signal horizon sample view n win_rate mean_net excess_pool_mean pool_block_p_holm".split()
    with open(os.path.join(d, B.SUMMARY), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for c in CODES:
            for h in (5, 10, 20):
                view = "price_change" if c.startswith("S") else "long_net"
                p = holm_s2 if (c, h) == ("S2", 10) else "1.0"
                w.writerow(["all", "conservative", c, h, "oos", view, 100 + h, "0.5", "0.0100", "0.0200", p])
    cols2 = "pool strategy sample n_events n_traded net_mean win_rate excess_pool_exec_mean excess_pool_p_holm".split()
    with open(os.path.join(d, B.COMBOS), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(cols2)
        for pool in B.POOLS:
            w.writerow([pool, "B4→S3", "oos", 100, 100, "0.010", "0.50", "0.020", "1.0"])
            w.writerow([pool, "B4→B1", "oos", 100, 7, "0.010", "0.50", "0.020", "0.5"])
    pins = {n: hashlib.sha256(open(os.path.join(d, n), "rb").read()).hexdigest() for n in (B.SUMMARY, B.COMBOS)}
    return d, pins


class TestResultsPage(unittest.TestCase):
    def test_refuses_changed_source(self):
        d, pins = fixture()
        with open(os.path.join(d, B.SUMMARY), "a", encoding="utf-8") as fh:
            fh.write("\n")
        with self.assertRaises(SystemExit) as c:
            B.load(d, pins)
        self.assertIn(B.SUMMARY, str(c.exception))

    def test_every_rule_and_horizon_has_its_own_holm(self):
        d, pins = fixture()
        rules, _ = B.load(d, pins)
        self.assertEqual(sorted(rules), sorted((c, h) for c in CODES for h in (5, 10, 20)))
        self.assertAlmostEqual(rules[("S2", 10)]["holm"], 0.0111)

    def test_significant_cells_are_computed_from_data(self):
        d, pins = fixture()
        self.assertEqual(B.significant(B.load(d, pins)[0]), [("S2", 10)])
        d, pins = fixture(holm_s2="1.0")
        self.assertEqual(B.significant(B.load(d, pins)[0]), [])

    def test_missing_row_stops(self):
        d, pins = fixture()
        p = os.path.join(d, B.SUMMARY)
        lines = [x for x in open(p, encoding="utf-8").read().splitlines() if ",S3,20," not in x]
        open(p, "w", encoding="utf-8").write("\n".join(lines))
        pins[B.SUMMARY] = hashlib.sha256(open(p, "rb").read()).hexdigest()
        with self.assertRaises(SystemExit):
            B.load(d, pins)

    def test_page_states_limits_and_sources(self):
        d, pins = fixture()
        h = B.render(*B.load(d, pins), pins)
        for s in ("不是放空收益", "本機研究", "正式設定待驗", "0.585%", "60MA", "已查看", "需新樣本驗證",
                  "B4→S3", "B4→B1", "7／100", pins[B.SUMMARY], pins[B.COMBOS], "pool_block_p_holm"):
            self.assertIn(s, h)
        self.assertNotIn("尚未評估</td>", h)
        self.assertNotIn("<script", h)


class TestEntry(unittest.TestCase):
    def test_each_mode_is_labelled(self):
        self.assertIn("本機研究", S.plan(["results"])["label"])
        self.assertIn("本機研究", S.plan(["import"])["label"])
        self.assertIn("替身", S.plan(["main"])["label"])
        self.assertIn("正式設定待驗", S.plan(["main", "--existing"])["label"])

    def test_main_defaults_to_standin_even_if_settings_exist(self):
        cmd = S.plan(["main"])["cmd"]
        self.assertEqual(cmd[cmd.index("--mode") + 1], "standin")


@unittest.skipUnless(os.environ.get("R57_FROZEN"), "未提供凍結實檔")
class TestFrozen(unittest.TestCase):
    def test_page_numbers_equal_frozen_cells(self):
        d = os.environ["R57_FROZEN"]
        rules, combos = B.load(d, B.PINS)
        h = B.render(rules, combos, B.PINS)
        with open(os.path.join(d, B.SUMMARY), encoding="utf-8") as fh:
            src = [r for r in csv.DictReader(fh) if r["universe"] == "all" and r["mode"] == "conservative"
                   and r["sample"] == "oos" and r["signal"] in CODES]
        self.assertEqual(len(src), 24)
        for r in src:
            row = (f'<tr data-cell="{r["signal"]}-{r["horizon"]}"><td>{r["signal"]}</td><td>{r["horizon"]}</td>'
                   f'<td>{int(float(r["n"]))}</td><td>{float(r["mean_net"]) * 100:+.2f}%</td>'
                   f'<td>{float(r["win_rate"]) * 100:.1f}%</td><td>{float(r["excess_pool_mean"]) * 100:+.2f}%</td>'
                   f'<td>{float(r["pool_block_p_holm"]):.3f}</td>')
            self.assertIn(row, h)


if __name__ == "__main__":
    unittest.main()
