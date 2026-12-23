# -*- coding: utf-8 -*-
"""【R57】候選版結果頁：8 法則與 B4 兩種組合的實際研究結果。

用法：python build_candidate_r57.py --frozen <凍結輸出目錄> --out RESULTS.html
只讀 R50／R53 已交付的彙總輸出（雜湊固定，不符即停止）；不重做回測、不手填數字。"""
import argparse
import csv
import hashlib
import html
import io
import math
import os

import granville as G

SUMMARY = "R50_summary.csv"
COMBOS = "R53_sensitivity_B4_S3_B1_corrected.csv"
PINS = {SUMMARY: "836545a8f96ac7f6e96de4be1cace2246b3bce9edb5a2443cd84530fcbff8a88",
        COMBOS: "ef97ca2c91a93c67dfc600e50defe8112a56c2fb125c13300f13fa02a5b316ce"}
SOURCES = {SUMMARY: "R50 交付 r50_data/results/summary.csv（R50_research_close.tar.xz）",
           COMBOS: "R53 交付 audit/R53_sensitivity_B4_S3_B1_corrected.csv（R53_full.zip）"}
HORIZONS = (5, 10, 20)
POOLS = ("R50_conservative_161", "R52_research_222")
POOL_NAMES = {"R50_conservative_161": "161 檔（R50 主池）", "R52_research_222": "222 檔（R52 研究版，含上櫃）"}
NOTES = (
    "圖二的 ①、⑤ 包含季線走平；程式的 B1、S1 只收上揚、下彎，走平不觸發，走平情況沒有研究結果。",
    "圖一的均線沒有標天期；程式與所有結果只有 60MA。",
    "圖二的 ④ 畫在最低點；程式要等收紅且收高才觸發，不會買在最低點。⑧ 同理要等收黑。",
    "圖二的 ⑦ 畫成短暫越過季線再跌回；程式的 S3 要求收盤一直在季線下，越過再跌回可能算 S2。",
    "圖一畫的先後是 ⑤④⑦⑥，圖二是 ⑤⑥⑦；編號意義相同，順序只是示意。",
)


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _read(folder, name, pins):
    path = os.path.join(folder, name)
    if not os.path.isfile(path):
        raise SystemExit(f"缺少凍結輸出，停止：{path}")
    with open(path, "rb") as fh:
        raw = fh.read()
    if hashlib.sha256(raw).hexdigest() != pins[name]:
        raise SystemExit(f"{name} 與固定雜湊不符，停止（不用變動過的檔案出頁面）")
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))


def load(folder, pins=PINS):
    """→ (rules{(代碼,天數): 欄位}, combos[列])。任一格缺漏即停止。"""
    rows = [r for r in _read(folder, SUMMARY, pins) if r["universe"] == "all" and r["mode"] == "conservative"]
    cell = {(r["signal"], int(r["horizon"]), r["sample"]): r for r in rows}
    rules = {}
    for code in G.CODES:
        for h in HORIZONS:
            r = cell.get((code, h, "oos"))
            if r is None:
                raise SystemExit(f"凍結輸出缺 {code} {h} 日樣本外列，停止")
            t = cell.get((code, h, "train"), {})
            rules[(code, h)] = {"n": int(float(r["n"])), "mean": _f(r["mean_net"]), "win": _f(r["win_rate"]),
                                "excess": _f(r["excess_pool_mean"]), "holm": _f(r["pool_block_p_holm"]),
                                "train_excess": _f(t.get("excess_pool_mean")), "train_holm": _f(t.get("pool_block_p_holm")),
                                "family": sum(1 for x in rows if x["sample"] == "oos" and _f(x["pool_block_p_holm"]) is not None)}
    combos = [r for r in _read(folder, COMBOS, pins)
              if r["pool"] in POOLS and r["strategy"] in ("B4→S3", "B4→B1") and r["sample"] == "oos"]
    if len(combos) != 4:
        raise SystemExit("組合結果不是 2 個樣本池 × 2 種組合，停止")
    return rules, combos


def significant(rules, level=0.05):
    return [k for k, v in rules.items() if v["holm"] is not None and v["holm"] < level]


def _pct(x, sign=True):
    return "—" if x is None else (f"{x * 100:+.2f}%" if sign else f"{x * 100:.1f}%")


def _p(x):
    return "檔內無值" if x is None else f"{x:.3f}"


def _table(head, rows):
    return "<table><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr>" + "".join(rows) + "</table>"


def render(rules, combos, pins=PINS):
    names, e = G.names(), html.escape
    main = [f'<tr data-cell="{c}-{h}"><td>{c}</td><td>{h}</td><td>{v["n"]}</td><td>{_pct(v["mean"])}</td>'
            f'<td>{_pct(v["win"], False)}</td><td>{_pct(v["excess"])}</td><td>{_p(v["holm"])}</td>'
            f'<td>{_pct(v["train_excess"])}／{_p(v["train_holm"])}</td></tr>' for (c, h), v in rules.items()]
    sig = [f"<li><b>{k[0]} {e(names[k[0]])}，{k[1]} 日</b>：相對同池 {_pct(rules[k]['excess'])}，Holm p＝{_p(rules[k]['holm'])}"
           f"（訓練期 {_pct(rules[k]['train_excess'])}，p＝{_p(rules[k]['train_holm'])}）</li>" for k in significant(rules)]
    sig_html = ("<ul>" + "".join(sig) + "</ul>") if sig else "<p>沒有任何一格在 Holm 校正後 p&lt;0.05。</p>"
    comb = [f'<tr><td>{e(r["strategy"])}</td><td>{POOL_NAMES[r["pool"]]}</td><td>{int(float(r["n_traded"]))}／{int(float(r["n_events"]))}</td>'
            f'<td>{_pct(_f(r["net_mean"]))}</td><td>{_pct(_f(r["win_rate"]), False)}</td><td>{_pct(_f(r["excess_pool_exec_mean"]))}</td>'
            f'<td>{_p(_f(r["excess_pool_p_holm"]))}</td></tr>' for r in combos]
    defs = [f"<tr><td>{c}</td><td>{e(names[c])}</td><td>{e(G.rule_text(c))}</td></tr>" for c in G.CODES]
    family = next(iter(rules.values()))["family"]
    return f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>戰情室候選版：葛蘭碧研究結果</title>
<style>body{{font:15px/1.6 system-ui,sans-serif;margin:24px auto;max-width:1000px;padding:0 16px;color:#1b1f24}}
table{{border-collapse:collapse;width:100%;margin:8px 0 20px}}td,th{{border:1px solid #c9ced6;padding:4px 8px;text-align:left}}
th{{background:#eef1f5}}.tag{{background:#fff3cd;border:1px solid #e0b84b;padding:8px 12px}}code{{font-size:12px;word-break:break-all}}
.wrap{{overflow-x:auto}}</style></head><body>
<h1>葛蘭碧八法則（60MA）實際研究結果</h1>
<p class="tag">本機研究候選版。不是正式環境資料；正式設定待驗。不是投資建議，也沒有改動正式策略。</p>
<p>口徑：日線 60MA；T 日收盤判訊號、T+1 開盤進場；conservative（跌停賣不掉順延）；樣本外＝2024-03-31 之後到 2026-04-30，
<b>此區間已查看過</b>。B 訊號報扣成本 0.585% 後的淨報酬與勝率；S 訊號報訊號後的價格變化與上漲比例，<b>不是放空收益</b>。
超額＝同一股票池同期比較。多重檢定＝Holm（欄位 pool_block_p_holm），校正家族是同一情境、同一期間內有 p 值的訊號×天數（{family} 個），沒有跨情境或期間再校正。</p>
<h2>Holm 校正後 p&lt;0.05 的格子</h2>{sig_html}
<p>這些只是已查看區間內的描述結果，需新樣本驗證；沒有測過「拿它當出場規則」能否改善持股績效，也沒有比較交易成本後是否可用。</p>
<h2>八法則 × 持有天數（樣本外，161 檔）</h2><div class="wrap">
{_table(["代碼", "天數", "筆數", "平均（B 扣成本／S 價格變化）", "勝率（S 為上漲比例）", "同池超額", "Holm p", "訓練期超額／Holm p"], main)}</div>
<h2>組合：B4 買進後的兩種出場（樣本外）</h2><div class="wrap">
{_table(["組合", "樣本池", "成交／事件", "淨均", "勝率", "同池超額（可成交）", "Holm p"], comb)}</div>
<p>成交／事件比例偏低的組合，平均含大量現金，不能當可交易結果。這些結果只屬於 B4 的出場方式，不能套到其他法則。</p>
<h2>程式實際採用的條件</h2><div class="wrap">{_table(["代碼", "名稱", "條件"], defs)}</div>
<h2>原圖與程式的差異</h2><ul>{"".join(f"<li>{n}</li>" for n in NOTES)}</ul>
<h2>資料來源與限制</h2>
<ul>{"".join(f"<li>{SOURCES[n]}<br><code>SHA256 {pins[n]}</code></li>" for n in (SUMMARY, COMBOS))}</ul>
<p>欄位對應：筆數＝n、平均＝mean_net、勝率／上漲比例＝win_rate、超額＝excess_pool_mean、Holm p＝pool_block_p_holm；
組合表取 n_traded、n_events、net_mean、win_rate、excess_pool_exec_mean、excess_pool_p_holm。</p>
<p>限制：價格主要來自第三方鏡像（161 檔中 159 檔），授權未核實；公司行動用證交所官方表；上櫃官方公司行動 0／24；
2026-05 之後沒有新樣本。</p></body></html>
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description="產生候選版結果頁")
    ap.add_argument("--frozen", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    page = render(*load(a.frozen))
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(page)
    print(f"已產生 {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
