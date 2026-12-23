# -*- coding: utf-8 -*-
"""【R54】把 run_r53_demo.sh 的實際輸出檔做成一頁 HTML，並逐項核對內容。

用法：python build_demo_page_r54.py --out <示範輸出目錄> [--real <真檔驗證 summary.json>]
結束碼：0 核對全過、1 有任何一項不符（頁面仍會產生並標「失敗」）。數字全部讀自輸出檔，不寫死在頁面。
"""
import argparse
import csv
import glob
import html
import json
import os
import sys

PAGE = "R54_DEMO_RESULT.html"
SYN = '<span class="syn">SYNTHETIC 假檔</span>'
KIND = {"imported": "已匯入", "imported_with_rejects": "部分列拒收", "rejected": "整檔拒收"}
COL = {"open": "開盤價", "high": "最高價", "low": "最低價", "close": "收盤價", "volume": "成交量", "value": "成交金額", "market": "市場"}
CSS = """:root{--bg:#f7f7f5;--card:#fff;--fg:#1d1d1f;--mut:#5f6368;--line:#dcdcd7;--ok:#116b3a;--bad:#a61b1b;--syn:#8a4b00;--synbg:#fff1d6}
@media(prefers-color-scheme:dark){:root{--bg:#17181a;--card:#212327;--fg:#ececec;--mut:#a9adb3;--line:#3a3d43;--ok:#6fd39a;--bad:#ff9b94;--syn:#ffd08a;--synbg:#3d2d10}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 "Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 16px 60px}h1{font-size:26px;margin:0 0 6px}h2{font-size:19px;margin:0 0 8px}
section{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:18px;margin:16px 0}.wrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-weight:600;white-space:nowrap}td.n{text-align:right;font-variant-numeric:tabular-nums}code{font-size:12.5px;overflow-wrap:anywhere}
td{overflow-wrap:anywhere}td.ok,td.bad{white-space:nowrap}.ok{color:var(--ok);font-weight:700}.bad{color:var(--bad);font-weight:700}.syn{background:var(--synbg);color:var(--syn);border-radius:4px;padding:1px 6px;font-size:12.5px;font-weight:700;white-space:nowrap}
.mut{color:var(--mut);font-size:14px}p{margin:6px 0}"""


def e(x):
    return html.escape(str(x))


def rows_of(path, delimiter=","):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def table(head, rows, cls="data"):
    return ('<div class="wrap"><table><tr>' + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>"
            + "".join(f'<tr class="{cls}">' + "".join(r) + "</tr>" for r in rows) + "</table></div>")


def td(x, n=False):
    return f'<td class="n">{e(x)}</td>' if n else f"<td>{e(x)}</td>"


def section(title, body, tag=SYN):
    return f"<section><h2>{e(title)} {tag}</h2>{body}</section>"


def mirror_text(c):
    if c == "same":
        return "與鏡像相同"
    if c.startswith("diff:"):
        return "、".join(COL.get(k, k) for k in c[5:].split(",")) + "不同"
    return "鏡像無此列"


def reports(out, store, cls):
    got = []
    for p in sorted(glob.glob(os.path.join(glob.escape(out), store, cls, "reports", "*.json"))):
        with open(p, encoding="utf-8") as f:
            got.append(json.load(f))
    return got


def build(out, real=None):
    checks, parts = [], []

    def check(name, ok, seen):
        checks.append((name, bool(ok), seen))
    try:
        parts = _parts(out, check)
    except (OSError, KeyError, ValueError, IndexError, StopIteration) as x:      # 缺檔或欄位不符：頁面照出，結果是失敗
        check("輸出檔齊全且可讀", False, f"{type(x).__name__}：{os.path.basename(str(getattr(x, 'filename', '') or x))}")
    good = all(c[1] for c in checks)
    top = section("核對結果", f'<p class="{"ok" if good else "bad"}">示範核對：{"通過" if good else "失敗"}（{sum(c[1] for c in checks)}／{len(checks)} 項符合）</p>'
                  + table(["核對項目", "結果", "實際"], [[td(n), f'<td class="{"ok" if ok else "bad"}">{"符合" if ok else "不符合"}</td>', td(s)]
                                                for n, ok, s in checks], cls="check"))
    if real:
        parts.append(real_section(real))
    doc = ('<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f"<title>R54 匯入示範結果</title><style>{CSS}</style></head><body><main><h1>戰情室 R54 匯入示範結果</h1>"
           "<p>示範資料全部是編造的 SYNTHETIC 假檔（代號 9999、9998），不是市場資料，不計入官方資料進度。</p>"
           + top + "".join(parts) + "</main></body></html>")
    with open(os.path.join(out, PAGE), "w", encoding="utf-8") as f:
        f.write(doc)
    for n, ok, s in checks:
        print(("符合  " if ok else "不符合 ") + f"{n}：{s}")
    print(f"結果頁：{PAGE}")
    return 0 if good else 1


def _parts(out, check):
    parts = []
    steps = rows_of(os.path.join(out, "steps.tsv"), "\t")
    bad = [s["step"] for s in steps if s["ok"] != "符合" or s["expected"] != s["actual"]]
    check("每步結束碼符合預期", steps and not bad, f"{len(steps)} 步，不符合 {len(bad)}" + (f"（第 {'、'.join(bad)} 步）" if bad else ""))
    main, wrong_store = reports(out, "store", "synthetic_test"), reports(out, "store", "official")

    price = rows_of(os.path.join(out, "store/synthetic_test/prices/TWSE_9999.csv"))
    first = next(r for r in main if r["status"] == "imported" and r["market"] == "TWSE")
    check("上市單月匯入 4 列", len(price) == first["accepted"] == first["added"] == 4, f"價格檔 {len(price)} 列，報告新增 {first['added']} 列")
    check("來源標籤都是測試標籤", price and {r["source_label"] for r in price} == {"synthetic_parser_test"}, "、".join(sorted({r["source_label"] for r in price})))
    marks = [r["mirror_check"] for r in price]
    check("鏡像差異有標出", sorted(marks) == ["diff:close", "no_mirror_row", "no_mirror_row", "same"], "、".join(map(mirror_text, marks)))
    parts.append(section("1. 價格匯入與鏡像差異", f"<p>匯入值與鏡像值分欄保存，鏡像不會被改寫。單位：{e(first['units']['volume']['unit'])}、{e(first['units']['value']['unit'])}。</p>" + table(
        ["資料", "日期", "代號", "開", "高", "低", "收", "成交量", "鏡像收盤", "鏡像比對", "來源標籤"],
        [[f"<td>{SYN}</td>", td(r["date"]), td(r["symbol"])] + [td(r["official_" + k] or "無成交", True) for k in ("open", "high", "low", "close")]
         + [td(r["official_volume"], True), td(r["mirror_close"] or "—", True), td(mirror_text(r["mirror_check"])), td(r["source_label"])] for r in price])))

    with open(os.path.join(out, "store/synthetic_test/prices/TWSE_9999.csv"), "rb") as f, open(os.path.join(out, "price_after_first_import.csv"), "rb") as g:
        same = f.read() == g.read()
    dup = next(s for s in steps if s["section"].startswith("2 "))
    with open(os.path.join(out, "steps", f"{int(dup['step']):02d}.txt"), encoding="utf-8") as f:
        said = "同一檔已匯入過，未重寫" in f.read()
    n_same = sum(r["sha256"] == first["sha256"] for r in main)
    check("重複匯入不重寫", same and said and n_same == 1, f"價格檔{'與第一次匯入逐位元相同' if same else '已改變'}，同一檔匯入紀錄 {n_same} 筆")
    parts.append(section("2. 重複匯入不重寫", f"<p>同一檔第二次匯入，工具回覆「{'同一檔已匯入過，未重寫' if said else '（沒有預期訊息）'}」；"
                         f"價格檔在重複匯入與衝突拒收後{'逐位元相同' if same else '已改變'}。</p>"))

    broken = reports(out, "store_bad_rows", "synthetic_test")[0]
    fatal = [(r, x) for r in main + wrong_store for x in r["fatal"]]
    codes = sorted(x["code"] for _, x in fatal)
    check("三種整檔拒收", codes == ["missing_columns", "synthetic_labelled_official", "would_overwrite"], "、".join(codes))
    why = [x["reason"] for x in broken["rejects"]]
    check("壞檔接受 2 列、拒收 4 列", (broken["accepted"], broken["rejected"]) == (2, 4) and why == ["duplicate_identical", "bad_date", "suspicious_ohlc", "bad_number"],
          f"接受 {broken['accepted']}、拒收 {broken['rejected']}：" + "、".join(why))
    parts.append(section("3. 拒收原因", table(["資料", "檔案", "範圍", "原因代碼", "說明"],
                         [[f"<td>{SYN}</td>", td(r["source_file"]), td("整檔"), td(x["code"]), td(x["detail"])] for r, x in fatal]
                         + [[f"<td>{SYN}</td>", td(broken["source_file"]), td(f"第 {x['line']} 列"), td(x["reason"]), td(x["detail"])] for x in broken["rejects"]])))

    otc = [r for r in main if r["market"] == "TPEx"] + reports(out, "store_xlsx", "synthetic_test")
    check("上櫃 CSV 與 XLSX 匯入", [(r["status"], r["accepted"]) for r in otc] == [("imported", 2), ("imported", 3)], "、".join(f"{KIND[r['status']]} {r['accepted']} 列" for r in otc))
    parts.append(section("4. 上櫃價格檔", table(["資料", "檔案", "結果", "接受", "成交量單位", "成交金額單位"], [
        [f"<td>{SYN}</td>", td(r["source_file"]), td(KIND[r["status"]]), td(r["accepted"], True), td(r["units"]["volume"]["unit"]), td(r["units"]["value"]["unit"])] for r in otc])))

    st = rows_of(os.path.join(out, "tpex_status/R53_tpex_24_status.csv"))
    done = sum(r["status"] in ("已匯入", "已核對") for r in st)
    waiting = sum(r["status"] == "待人工檔案" for r in st)
    ev = rows_of(os.path.join(out, "store/synthetic_test/tpex_actions/events.csv"))
    official_files = [f for f in glob.glob(os.path.join(glob.escape(out), "store", "official", "**", "*"), recursive=True)
                      if os.path.isfile(f) and (os.sep + "prices" + os.sep in f or "originals" in f or "tpex_actions" in f)]
    check("官方進度維持 0／24", len(st) == 24 and done == 0 and waiting == 24, f"已匯入 {done}、待人工檔案 {waiting}、共 {len(st)}")
    check("假檔沒有進官方區", not official_files and ev and {r["is_official"] for r in ev} == {"False"}, f"官方區資料檔 {len(official_files)} 個，假事件 {len(ev)} 筆都標非官方")
    parts.append(section("5. 上櫃公司行動狀態", f"<p>官方已匯入 {done}／{len(st)}，待人工檔案 {waiting}。下表是測試用假事件，不計入官方進度。</p>" + table(
        ["資料", "表_年", "代號", "事件", "生效日", "審查狀態"],
        [[f"<td>{SYN}</td>", td(r["key"]), td(r["symbol"]), td(r["event_type"]), td(r["effective_date"]), td(r["review_status"])] for r in ev])))
    # 命令只留檔名，不顯示本機路徑
    short = [" ".join(os.path.basename(w) if os.sep in w and "://" not in w else w for w in s["command"].split(" ")) for s in steps]
    parts.append(section("6. 步驟與結束碼", table(["資料", "步", "預期", "實際", "判定", "命令"], [
        [f"<td>{SYN}</td>", td(s["step"], True), td(s["expected"], True), td(s["actual"], True),
         f'<td class="{"ok" if s["ok"] == "符合" else "bad"}">{e(s["ok"])}</td>', f"<td><code>{e(c)}</code></td>"] for s, c in zip(steps, short)])))
    return parts


def real_section(path):
    with open(path, encoding="utf-8") as f:
        r = json.load(f)
    return section("7. 真實官方檔的格式驗證", f"<p>{e(r['summary'])}</p>" + table(
        ["代號", "檔數", "通過", "資料列", "拒收列", "與標準化檔不同的列"],
        [[td(s["symbol"])] + [td(s[k], True) for k in ("files", "passed", "rows", "rejected", "std_diff")] for s in r["symbols"]], cls="real")
        + f'<p class="mut">{e(r["limits"])}</p>', tag="（真實資料，與上面的假檔分開）")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--real")
    a = ap.parse_args()
    raise SystemExit(build(a.out, a.real))
