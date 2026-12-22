# -*- coding: utf-8 -*-
"""【R49】產生單一自包含 HTML 報表（不連網、不含外部資源）。
用法：python3 build_report_r49.py [--data r49_data] [--r48 r48_data] → <r49_data>/report/R49_report.html
沒有任何可讀結果時仍輸出說明頁，結束碼 2。不產生任何示意數字。"""
import argparse
import html
import os
import sys

import r49_results_ui as U

CSS = """body{font-family:'Noto Sans CJK TC','Noto Sans TC','Microsoft JhengHei',sans-serif;margin:24px;color:#1a1a1a;background:#fff}
h1{font-size:22px}h2{font-size:18px;border-bottom:2px solid #333;margin-top:28px}h3{font-size:14px;margin:14px 0 4px}
table{border-collapse:collapse;font-size:12px;margin:4px 0 12px;white-space:nowrap}th,td{border:1px solid #bbb;padding:3px 7px;text-align:right}
th{background:#eee}td:first-child,th:first-child{text-align:left}.warn{background:#fff3cd;border:1px solid #e0b400;padding:10px}
.bad{background:#fbdada;border:2px solid #b00020;padding:10px;font-weight:bold;color:#7a0000;margin:8px 0}
tr.small td{background:#fbdada;color:#7a0000}.wrap{overflow-x:auto}summary{cursor:pointer;margin:6px 0}"""


def table(df, title=""):
    head = f"<h3>{html.escape(title)}</h3>" if title else ""
    if df.empty:
        return head + f"<p>{U.NA}</p>"
    k = U.small_count(df)
    if k:
        head += f'<p style="color:#b00020"><b>本表 {len(df)} 列中有 {k} 列樣本不足或無樣本（紅底）。</b></p>'
    rows = []
    for r in df.astype(str).to_dict("records"):
        cls = ' class="small"' if ("樣本不足" in r.get("樣本註記", "") or "無樣本" in r.get("樣本註記", "")) else ""
        rows.append(f"<tr{cls}>" + "".join(f"<td>{html.escape(v)}</td>" for v in r.values()) + "</tr>")
    th = "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns)
    return head + f'<div class="wrap"><table><tr>{th}</tr>{"".join(rows)}</table></div>'


def fold(title, body, open_=False):
    return f"<details{' open' if open_ else ''}><summary><b>{html.escape(title)}</b></summary>{body}</details>"


def build(r49=None, r48=None):
    d = U.load(r49, r48)
    ok = U.has_any(d)
    b = ["<h1>戰情室 R49：R48 vs R49 研究比較報表</h1>",
         '<p class="warn"><b>未驗證／探索性</b>：尚未經獨立驗證，不構成買賣建議，未接入正式策略與風控。'
         f"樣本數小於 {U.SMALL_N} 標示「樣本不足」。</p>"]
    if not ok:
        b.append(f"<p>{U.NA}（找不到可讀的 R49 結果檔）。</p>")
    else:
        b += [f'<div class="bad">{html.escape(x)}</div>' for x in U.coverage_alerts(d)]
        b += [f'<p class="warn">{html.escape(x)}</p>' for x in U.consistency(d)]
        m = d["meta"]
        b.append(f"<p>資料截止 {html.escape(str(m.get('data_end') or U.NA))}；樣本外＝訊號日 &gt; "
                 f"{html.escape(str(m.get('split_date') or U.NA))}；成本 {html.escape(str(m.get('cost', U.NA)))}；"
                 f"主口徑 {html.escape(str(m.get('primary_mode') or U.NA))}。</p>")
        b.append("<h2>1. 資料覆蓋與品質</h2>" + table(U.restore_table(d), "還原前後：使用還原價的檔數")
                 + table(U.action_facts(d), "公司行動資料狀態"))
        for mode in U.MODES:
            b.append(table(U.quality_table(d, mode), f"順延／不可評估／品質旗標｜{mode}（全部訊號與持有日合計）"))
        b.append("<h2>2. 出場修正前後（R48 → R49）</h2>" + f"<p>{U.NOTES['exec']}</p>"
                 + table(U.exec_facts(d), "R48 既有問題筆數"))
        us = U.universes(d)
        for u in us:
            for mode in U.MODES:
                for h in U.HORIZONS:
                    body = "".join(table(U.exec_table(d, u, mode, h, s), f"各版自身成交集合｜{v}")
                                   + table(U.matched_table(d, u, mode, h, s), f"同一批訊號（兩版皆成交）｜{v}")
                                   for s, v in U.SAMPLES.items())
                    b.append(fold(f"{U.universe_label(d, u)}｜{mode}｜持有 {h} 日", body,
                                  u == us[0] and mode == "conservative" and h == 10))
        b.append("<h2>2a. 同一批官方完整還原股票：還原前後</h2>")
        for mode in U.MODES:
            for h in U.HORIZONS:
                body = "".join(table(U.same_restore_table(d, mode, h, s), v) for s, v in U.SAMPLES.items())
                b.append(fold(f"官方還原前後｜{mode}｜持有 {h} 日", body, mode == "conservative" and h == 10))
        b.append("<h2>2b. 含上櫃鏡像還原的研究版（上櫃非官方確認）</h2>"
                 + f'<div class="bad">{html.escape(U.MIRROR_WARNING)}</div><p>{U.NOTES["mirror"]}</p>')
        for mode in U.MODES:
            for h in U.HORIZONS:
                body = "".join(table(U.mirror_table(d, mode, h, s), f"各自成交集合｜{v}")
                               + table(U.mirror_matched_table(d, mode, h, s), f"同一批訊號｜{v}")
                               for s, v in U.SAMPLES.items())
                b.append(fold(f"研究用鏡像｜{mode}｜持有 {h} 日", body, mode == "conservative" and h == 10))
        b.append("<h2>3. R49 主結果（含樣本外）</h2>" + f"<p>{U.NOTES['main']}</p>")
        for u in us:
            for mode in U.MODES:
                for h in U.HORIZONS:
                    body = "".join(table(U.main_table(d, u, mode, h, s, False), f"買訊｜{v}")
                                   + table(U.main_table(d, u, mode, h, s, True), f"賣訊（僅價格變化）｜{v}")
                                   for s, v in U.SAMPLES.items())
                    b.append(fold(f"{U.universe_label(d, u)}｜{mode}｜持有 {h} 日", body,
                                  u == us[0] and mode == "conservative" and h == 10))
        b.append("<h2>4. 配對出場（B4 事件）</h2>" + f"<p>{U.NOTES['paired']}</p>")
        msg = U.paired_status(d)
        if msg:
            b.append(f'<div class="bad">{html.escape(msg)}</div>')
        for g, gl in U.GROUPS.items():
            for mode in U.MODES:
                for dd in ("dedupe60", "all"):
                    body = "".join(table(U.paired_table(d, g, mode, dd, s), f"配對差｜{v}")
                                   + table(U.arm_table(d, g, mode, dd, s), f"各出場臂｜{v}")
                                   for s, v in U.SAMPLES.items())
                    b.append(fold(f"{gl}｜{mode}｜{dd}", body, g == "unadjusted" and mode == "conservative" and dd == "dedupe60"))
    out = os.path.join(d["r49"], "report", "R49_report.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write('<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><title>R49 研究比較報表</title>'
                 f"<style>{CSS}</style></head><body>{''.join(b)}</body></html>")
    return out, ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data")
    ap.add_argument("--r48")
    a = ap.parse_args()
    path, good = build(a.data, a.r48)
    print(path, "OK" if good else U.NA)
    sys.exit(0 if good else 2)
