# -*- coding: utf-8 -*-
"""【R50】產生單一自包含 HTML 報表（不連網、不含外部資源）。
用法：python3 build_report_r50.py [--data r50_data] [--r49 r49_data] → <r50_data>/report/R50_report.html
沒有任何可讀結果時仍輸出說明頁，結束碼 2。不產生任何示意數字。"""
import argparse
import html
import os
import sys

import build_report_r49 as B49
import r50_results_ui as V

U = V.U
table, fold = B49.table, B49.fold


def bars(df):
    """持有日分布長條（純 CSS，數字同上表）。"""
    if df.empty:
        return ""
    n = df["筆數"].astype(int)
    top = max(int(n.max()), 1)
    return "".join(f'<div class="bar"><span>{html.escape(k)}</span><i style="width:{v * 420 // top}px"></i>{v}</div>'
                   for k, v in zip(df["持有交易日"], n))


def build(r50=None, r49=None):
    d = V.load(r50, r49)
    ok = V.has_any(d)
    b = ["<h1>戰情室 R50：研究收尾報表（R49 vs R50）</h1>",
         '<p class="warn"><b>未驗證／探索性</b>：不構成買賣建議，未接入正式策略與風控。'
         f"樣本數小於 {U.SMALL_N} 標示「樣本不足」並以紅底顯示。</p>"]
    if not ok:
        b.append(f"<p>{U.NA}（找不到可讀的 R50 結果檔）。</p>")
    else:
        b += [f'<div class="bad">{html.escape(x)}</div>' for x in V.headline(d)]
        m = d["meta"]
        b.append(f"<p>資料截止 {html.escape(str(m.get('data_end') or U.NA))}；切分日 "
                 f"{html.escape(str(m.get('split_date') or U.NA))}；成本 {html.escape(str(m.get('cost', U.NA)))}。"
                 f"{html.escape(V.NOTES['sample'])}</p>")
        b.append("<h2>1. 資料可信度與樣本</h2>" + table(V.trust_table(d), "還原資料可信度")
                 + table(V.sample_table(d), "樣本切分"))
        if not d["unavailable"].empty:
            b.append(fold("不可用股票清單", table(d["unavailable"].astype(str))))
        b.append("<h2>2. R49 → R50 實際差異</h2>" + table(V.change_table(d), "R50 相對 R49 實際改變了多少"))
        for mode in U.MODES:
            b.append(table(V.status_table(d, mode), f"成交狀態筆數｜{mode}（主池）"))
            for s, sl in V.SAMPLES.items():
                b.append(fold(f"B4 事件各出場方式 R49 vs R50｜{mode}｜{sl}", table(V.version_table(d, mode, "dedupe60", s)),
                              mode == "conservative" and s == "oos"))
            for h in U.HORIZONS:
                for s, sl in V.SAMPLES.items():
                    b.append(fold(f"八訊號固定持有 R49 vs R50｜{mode}｜{h} 日｜{sl}", table(V.exec_table(d, mode, h, s)),
                                  mode == "conservative" and h == 10 and s == "oos"))
        b.append(table(V.unexit_table(d), "不可退出紀錄逐筆（含不在主池者）"))
        b.append(f"<h2>3. B4→S3 與固定持有</h2><p>{V.NOTES['paired']}</p>")
        for mode in U.MODES:
            for dd in ("dedupe60", "all"):
                for s, sl in V.SAMPLES.items():
                    body = (table(V.arm_table(d, mode, dd, s), "各出場方式")
                            + f"<p>{html.escape(V.holding_note(d, mode, dd, s))}</p>"
                            + table(V.holding_dist(d, mode, dd, s), "B4→S3 持有交易日分布")
                            + bars(V.holding_dist(d, mode, dd, s))
                            + table(V.diff_table(d, mode, dd, s), "配對差"))
                    b.append(fold(f"{mode}｜{dd}｜{sl}", body, mode == "conservative" and dd == "dedupe60" and s == "oos"))
        b.append("<h2>4. 可成交情況、估值 vs 可成交、含息可核算</h2>"
                 + table(V.funnel_table(d), "B4 訊號 → 可成交事件")
                 + f"<p>{V.NOTES['value']}</p><p>{V.NOTES['ledger']}</p>")
        for u, ul in (("all", "主池"), ("2330", "2330"), ("0050", "0050")):
            for mode in U.MODES:
                for h in U.HORIZONS:
                    for s, sl in V.SAMPLES.items():
                        body = (table(V.fill_table(d, mode, h, s, u), "可成交情況")
                                + table(V.valuation_table(d, mode, h, s, u), "估值 vs 實際可成交")
                                + table(V.ledger_table(d, mode, h, s, u), "連續價格近似 vs 可核算含息"))
                        b.append(fold(f"{ul}｜{mode}｜持有 {h} 日｜{sl}", body,
                                      u == "all" and mode == "conservative" and h == 10 and s == "oos"))
        b.append(f"<h2>5. 賣訊：下跌比例／上漲比例</h2><p>{V.NOTES['sell']}</p>")
        for mode in U.MODES:
            for h in U.HORIZONS:
                for s, sl in V.SAMPLES.items():
                    b.append(fold(f"{mode}｜{h} 日｜{sl}", table(V.sell_table(d, mode, h, s)),
                                  mode == "conservative" and h == 10 and s == "oos"))
    out = os.path.join(d["r50"], "report", "R50_report.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    css = B49.CSS + ".bar span{display:inline-block;width:70px;font-size:12px}.bar i{display:inline-block;height:12px;background:#4a78c2;margin-right:6px}"
    with open(out, "w", encoding="utf-8") as fh:
        fh.write('<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><title>R50 研究收尾報表</title>'
                 f"<style>{css}</style></head><body>{''.join(b)}</body></html>")
    return out, ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data")
    ap.add_argument("--r49")
    a = ap.parse_args()
    path, good = build(a.data, a.r49)
    print(path, "OK" if good else U.NA)
    sys.exit(0 if good else 2)
