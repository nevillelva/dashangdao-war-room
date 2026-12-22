# -*- coding: utf-8 -*-
"""【R48】由 results/summary.json、results/trades.csv 產生單一自包含 HTML 報表（不連網、不含外部資源）。
用法：python3 build_report_r48.py [r48_data 目錄]　→　<目錄>/report/R48_report.html
沒有可用的 summary.json 時仍輸出說明頁，結束碼 2。不產生任何示意數字。"""
import csv
import glob
import hashlib
import html
import os
import sys

import pandas as pd

import granville_results_ui as R

CSS = """body{font-family:'Noto Sans CJK TC','Noto Sans TC','Microsoft JhengHei',sans-serif;margin:24px;color:#1a1a1a;background:#fff}
h1{font-size:22px}h2{font-size:18px;border-bottom:2px solid #333;margin-top:28px}h3{font-size:15px}
table{border-collapse:collapse;font-size:12px;margin:6px 0 14px}th,td{border:1px solid #bbb;padding:3px 7px;text-align:right}
th{background:#eee}td:first-child,th:first-child{text-align:left}.warn{background:#fff3cd;border:1px solid #e0b400;padding:10px}
.wrap{overflow-x:auto}code{font-size:11px;word-break:break-all}"""


def table(df):
    return '<div class="wrap">' + df.to_html(index=False, border=0, escape=True) + "</div>"


def file_info(path):
    with open(path, "rb") as fh:
        blob = fh.read()
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        rows = list(csv.reader(fh))
    return (rows[0] if rows else []), max(len(rows) - 1, 0), hashlib.sha256(blob).hexdigest()


def sources_section(base):
    out = ["<h2>來源 CSV 說明</h2>"]
    groups = (("回測逐筆與彙總", "results/*.csv", "逐筆交易、彙總、年度／多空分解（回測程式輸出）"),
              ("公司行動紀錄", "actions/*.csv", "除權息／分割紀錄；逐筆來源網址見 source_url 欄"),
              ("原始行情", "raw/*.csv", "未還原日K；來源見 source 欄"),
              ("還原行情", "adjusted/*.csv", "原始欄位＋還原價；adj_status 標示是否可用"))
    for title, pat, note in groups:
        files = sorted(glob.glob(os.path.join(base, pat)))
        out.append(f"<h3>{title}（{len(files)} 個檔案）</h3><p>{note}</p>")
        if not files:
            out.append(f"<p>{R.NA}</p>")
            continue
        recs = []
        for f in files:
            cols, n, sha = file_info(f)
            recs.append({"檔案": os.path.relpath(f, base), "資料列數": n, "欄位": ",".join(cols), "SHA256": sha})
        t = table(pd.DataFrame(recs))
        out.append(f"<details><summary>檔案清單（{len(files)}）</summary>{t}</details>" if len(files) > 10 else t)
    return "".join(out)


def trades_section(base):
    path = os.path.join(base, "results", "trades.csv")
    out = ["<h2>逐筆交易（trades.csv）</h2>"]
    try:
        d = pd.read_csv(path, dtype=str)
    except (OSError, ValueError):
        return out[0] + f"<p>{R.NA}</p>"
    out.append(f"<p>共 {len(d)} 列；完整內容請開啟 results/trades.csv。</p>")
    keys = [c for c in ("signal", "H", "status") if c in d.columns]
    if keys:
        out.append("<h3>逐筆列數（依訊號／持有日／狀態）</h3>"
                   + "<details><summary>展開</summary>" + table(d.groupby(keys).size().reset_index(name="列數")) + "</details>")
    out.append("<h3>前 20 列（原樣）</h3>" + table(d.head(20).fillna("")))
    return "".join(out)


def build(base):
    data = R.load_results(os.path.join(base, "results"))
    body = ["<h1>戰情室 R48：葛蘭碧 MA60 八大法則實測回測報表</h1>",
            f'<p class="warn"><b>未驗證／探索性</b>：尚未經獨立驗證，不構成買賣建議，未接入正式策略與風控。'
            f"樣本數小於 {R.SMALL_N} 標示「樣本不足」。</p>"]
    if data is None:
        body.append(f"<p>{R.NA}（results/summary.json 不存在或格式不符）。</p>")
    else:
        m = data["meta"]
        body.append("<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in R.meta_lines(m) + [R.adjust_line(m)]) + "</ul>")
        if m.get("notes"):
            body.append("<h3>回測口徑（回測程式原文）</h3><pre style='white-space:pre-wrap'>"
                        + html.escape(str(m["notes"])) + "</pre>")
        extra = {k: v for k, v in m.items() if k not in
                 ("data_start", "data_end", "symbols_listed", "symbols_otc", "split_date", "cost", "notes", "inputs")}
        if extra:
            body.append("<details><summary>回測程式附註（meta）</summary><ul>" + "".join(
                f"<li><b>{html.escape(str(k))}</b>：{html.escape(str(v))}</li>" for k, v in extra.items()) + "</ul></details>")
        if isinstance(m.get("inputs"), dict):
            recs = [{"代號": k, **v} for k, v in m["inputs"].items() if isinstance(v, dict)]
            body.append(f"<details><summary>回測實際讀取的輸入檔與 SHA256（{len(recs)}）</summary>"
                        + table(pd.DataFrame(recs)) + "</details>")
        for u in R.universes(data):
            body.append(f"<h2>股票池：{html.escape(R.ulabel(u))}</h2>")
            for h in R.HORIZONS:
                for s, label in R.SAMPLES.items():
                    body.append(f"<h3>八大法則分項｜持有 {h} 日｜{label}</h3>" + table(R.signal_table(data, u, h, s)))
            for s, label in R.SAMPLES.items():
                body.append(f"<h3>B4／S3／組合訊號比較｜{label}</h3>" + table(R.compare_table(data, u, s)))
    body.append(trades_section(base))
    body.append(sources_section(base))
    os.makedirs(os.path.join(base, "report"), exist_ok=True)
    out = os.path.join(base, "report", "R48_report.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(f'<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><title>R48 葛蘭碧回測報表</title>'
                 f"<style>{CSS}</style></head><body>{''.join(body)}</body></html>")
    return out, data is not None


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    path, ok = build(os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "..", "r48_data")))
    print(path, "OK" if ok else R.NA)
    sys.exit(0 if ok else 2)
