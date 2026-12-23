# -*- coding: utf-8 -*-
"""【R55，R56 加同批跨檔比對與上櫃公司行動匯入】研究資料匯入頁（Streamlit）：選檔 → 預覽驗證 → 明確按「匯入」才寫入研究匯入庫。

- 只包裝 official_import_r53 的驗證與匯入，不另寫一套規則；不連網、不寫資料庫、不改正式策略資料與回測輸入。
- 匯入庫位置：參數 → 環境變數 RESEARCH_IMPORT_STORE → 程式旁的 research_import_store/。
- 檔名、檔案內容與錯誤訊息一律當成文字：進 st.html 前先 esc()，不放進會解析 Markdown 的元件。
主介面由 dashangdao.py「策略回測」分頁呼叫 render()；單獨啟動用 research_import_app_r55.py。
"""
import csv
import hashlib
import io
import json
import os
import re
import tempfile

import official_import_r53 as M
import tpex_actions_import_r53 as A
from safe_html import esc

HERE = os.path.dirname(os.path.abspath(__file__))
UNKNOWN_CSV = os.path.join(HERE, "data", "tpex_unknown_items_r53.csv")
LIMIT = 200
MARKETS = {"上市（證交所 TWSE）": "TWSE", "上櫃（櫃買 TPEx）": "TPEx"}
SOURCES = {"官網人工下載（CSV／XLSX）": M.OFFICIAL, "官方封存回應（JSON，需附原 manifest）": M.ARCHIVED, "測試假檔（含 SYNTHETIC 標記）": M.SYNTHETIC}
TPEX_TABLES = {label: t for t, (label, _) in A.r51.PAGES.items()}
TPEX_SOURCES = {"官網人工下載": M.OFFICIAL, "測試假檔（含 SYNTHETIC 標記）": M.SYNTHETIC}
AREAS = {"官方區": M.OFFICIAL, "測試區（假檔）": M.SYNTHETIC}
TEST_BANNER = "測試資料：以下是編造的假檔，不是市場價格，不計入官方資料。"
VALUE_ZH = {"open": "開", "high": "高", "low": "低", "close": "收", "volume": "量", "value": "成交金額", "market": "市場"}
ACTION_ZH = {"prev_close": "前收盤價", "ref_price": "參考價", "share_factor": "股數倍率"}
TPEX_ZH = {"valid": "驗證通過（未寫入）", "imported": "已匯入", "rejected": "拒收", "would_overwrite": "已有不同內容的檔，不覆寫", "already_imported": "同一檔已匯入過，未重寫",
           "usage_error": "無法處理"}
PROV_ZH = (("fetch_method", "取得方式"), ("source_url", "來源網址"), ("http_status", "HTTP 狀態"), ("fetched_at", "抓取時間"), ("fetched_at_scope", "時間範圍"),
           ("manifest_location", "原 manifest 位置"), ("manifest_sha256", "原 manifest SHA256"), ("manifest_entry", "對應項目"),
           ("manifest_file_hash", "雜湊核對"), ("original_sha256", "原始檔 SHA256"))


# ------------------------------------------------------------------ 不依賴畫面的部分
def default_store():
    return os.environ.get("RESEARCH_IMPORT_STORE") or os.path.join(HERE, "research_import_store")


def clean_name(name):
    """上傳檔名 → 只留最後一段；控制字元與路徑符號換掉，其餘照原樣（顯示時才跳脫）。"""
    s = re.sub(r"[\x00-\x1f\x7f/\\]", "_", re.split(r"[/\\]", str(name))[-1]).strip()
    return s[-120:] if s.strip(".") else "upload"


def fingerprint(files, opt, store):
    """預覽時的選項與檔案內容；匯入前再算一次，不同就要重新預覽。files／鏡像／manifest 都是 (檔名, bytes)。"""
    def sig(items):
        return [(n, hashlib.sha256(b).hexdigest()) for n, b in items]
    o = dict(opt, mirrors=sig(opt.get("mirrors") or []), manifest=sig([opt["manifest"]] if opt.get("manifest") else []))
    return hashlib.sha256(json.dumps([sig(files), o, os.path.realpath(store)], sort_keys=True).encode()).hexdigest()


def run_batch(files, opt, store, dry_run, collect=None):
    """逐檔驗證或匯入；一個檔出錯不影響其他檔。回傳報告清單（與 files 同序）。collect：逐檔附上接受列（list of list）。"""
    out = []
    with tempfile.TemporaryDirectory() as d:
        kw = {"source_page": (opt.get("source_page") or "").strip() or None, "symbol": (opt.get("symbol") or "").strip() or None,
              "sheet": opt.get("sheet") or None}
        if opt.get("mirrors"):
            kw["mirror_dir"] = os.path.join(d, "mirror")
            os.makedirs(kw["mirror_dir"])
            for n, b in opt["mirrors"]:
                n = clean_name(n)
                if not M.SYMBOL_RE.fullmatch(n[:-4]) or not n.lower().endswith(".csv"):
                    raise M.UsageError(f"鏡像檔名要是「代號.csv」，收到「{n}」")
                with open(os.path.join(kw["mirror_dir"], n[:-4] + ".csv"), "wb") as f:
                    f.write(b)
        if opt.get("manifest"):
            kw["archive_manifest"] = os.path.join(d, clean_name(opt["manifest"][0]))
            kw["archive_location"] = opt.get("archive_location") or ""
            with open(kw["archive_manifest"], "wb") as f:
                f.write(opt["manifest"][1])
        for i, (n, b) in enumerate(files):
            os.makedirs(os.path.join(d, "f", str(i)))
            p = os.path.join(d, "f", str(i), clean_name(n))
            with open(p, "wb") as f:
                f.write(b)
            rows = []
            if collect is not None:
                collect.append(rows)
            try:
                out.append(M.import_file(p, store, opt["market"], opt["label"], dry_run=dry_run, collect=rows, **kw))
            except M.UsageError as e:
                out.append({"source_file": clean_name(n), "status": "usage_error", "error": str(e), "accepted": 0})
            except Exception as e:          # 未預期的錯誤也要看得到，不能當成功
                out.append({"source_file": clean_name(n), "status": "crashed", "error": f"{type(e).__name__}：{e}", "accepted": 0})
    return out


def importable(rep):
    return rep["status"] in ("valid", "valid_with_rejects")


def cross_file(reps, rows):
    """可匯入的檔兩兩比對同一市場／代號／日期。規則與匯入器比對庫內值相同（只差仟股／仟元進位不算衝突）。
    回傳 pairs（相同筆數與異值明細）、conflict {檔: {與它衝突的檔}}、duplicate {檔: 內容完全相同的前一檔}。序號從 0 起。"""
    first, dup, by, pairs, conflict = {}, {}, {}, {}, {}
    for i, r in enumerate(reps):
        if importable(r):
            if r["sha256"] in first:
                dup[i] = first[r["sha256"]]
                continue
            first[r["sha256"]] = i
            for x in rows[i]:
                by.setdefault((x["market"], x["symbol"], x["date"]), []).append((i, x))
    for (m, s, d), g in sorted(by.items()):
        for n, (j, y) in enumerate(g):
            for i, x in g[:n]:
                p = pairs.setdefault((i, j), {"a": i, "b": j, "same": 0, "conflicts": []})
                f, rounding = M.value_diff(x, y)
                if f and not rounding:
                    p["conflicts"].append({"market": m, "symbol": s, "date": d, "fields": f, "a_values": {k: x[k] for k in f}, "b_values": {k: y[k] for k in f}})
                    conflict.setdefault(i, set()).add(j)
                    conflict.setdefault(j, set()).add(i)
                else:
                    p["same"] += 1
    return {"pairs": [pairs[k] for k in sorted(pairs)], "conflict": conflict, "duplicate": dup}


def preview_batch(files, opt, store):
    """逐檔驗證＋同批跨檔比對；不寫入任何東西。"""
    rows = []
    reps = run_batch(files, opt, store, True, rows)
    return {"reps": reps, "rows": rows, "cross": cross_file(reps, rows)}


def make_plan(pre, picked):
    """按下匯入會寫哪些檔、哪些列。同批衝突的檔只有列在 picked 才納入；picked 之間仍衝突就列在 clash，不准匯入。"""
    reps, cross = pre["reps"], pre["cross"]
    use = [i for i, r in enumerate(reps) if importable(r) and i not in cross["duplicate"] and (i not in cross["conflict"] or i in picked)]
    seen, out = {}, []
    for i in use:
        for x in pre["rows"][i]:
            k = (x["market"], x["symbol"], x["date"])
            act = "不變（庫內已有相同值）" if x["in_store"] else f"不變（第 {seen[k] + 1} 檔已有相同值）" if k in seen else "新增"
            seen.setdefault(k, i)
            out.append({"檔案序": i + 1, "檔案": reps[i]["source_file"], "市場": x["market"], "代號": x["symbol"], "日期": x["date"], "動作": act,
                        **{VALUE_ZH[v]: x[v] or "空白" for v in M.VALUES}})
    return {"files": use, "rows": out, "clash": [(i, j) for i in use for j in sorted(cross["conflict"].get(i, ())) if i < j and j in use]}


def plan_csv(rows):
    """匯入計畫 CSV；開頭像公式的文字前面加單引號。"""
    s = io.StringIO()
    w = csv.DictWriter(s, fieldnames=list(rows[0]) if rows else ["檔案序"], lineterminator="\n")
    w.writeheader()
    w.writerows({k: "'" + v if isinstance(v, str) and v[:1] in "=+-@\t" and v else v for k, v in r.items()} for r in rows)
    return s.getvalue().encode("utf-8-sig")


def excluded(pre, use):
    """預覽時就沒有納入的檔與原因。"""
    c = pre["cross"]
    return [(r["source_file"], f"內容與第 {c['duplicate'][i] + 1} 檔完全相同" if i in c["duplicate"] else "同批衝突，未選擇匯入" if i in c["conflict"]
             else status_zh(r)) for i, r in enumerate(pre["reps"]) if i not in use]


def outcome(reps, skipped):
    """匯入後的一句話結論。有任何檔沒寫入就不能說成整批完成。"""
    good = [r for r in reps if r["status"].startswith("imported")]
    bad = [r for r in reps if r not in good]
    n = f"已寫入 {len(good)} 檔，新增 {sum(r['added'] for r in good)} 列、不變 {sum(r['unchanged'] for r in good)} 列、拒收 {sum(r['rejected'] for r in good)} 列"
    left = (f"；沒有寫入 {len(bad)} 檔" if bad else "") + (f"；預覽時就排除 {len(skipped)} 檔" if skipped else "")
    if not good:
        return "error", f"沒有寫入任何檔案：{len(bad)} 檔都失敗{'' if not skipped else f'，另有 {len(skipped)} 檔預覽時就排除'}。"
    if bad:
        return "warning", f"部分成功，不是整批成功：{n}{left}。已寫入的檔不會自動撤回。"
    if skipped:
        return "warning", f"部分匯入：{n}{left}。"
    return "success", f"整批匯入完成：{n}。"


def status_zh(rep):
    return M.ZH.get(rep["status"]) or {"usage_error": "無法處理", "crashed": "程式錯誤，未匯入"}[rep["status"]]


def _batch_note(i, reps, cross):
    """這個檔在同批比對的結果。"""
    if i in cross["duplicate"]:
        return f"內容與第 {cross['duplicate'][i] + 1} 檔完全相同"
    note = []
    for p in cross["pairs"]:
        if i in (p["a"], p["b"]):
            n = (p["b"] if i == p["a"] else p["a"]) + 1
            note += [f"與第 {n} 檔衝突 {len(p['conflicts'])} 筆"] * bool(p["conflicts"]) + [f"與第 {n} 檔相同 {p['same']} 筆"] * bool(p["same"])
    return "、".join(note) or "—"


def file_rows(reps, cross=None, use=()):
    """每檔一列；預覽（尚未寫入）不列新增／不變，以免被看成寫入結果。cross：同批比對結果，只有預覽時給；use：目前會匯入的檔序。"""
    rows = []
    for i, r in enumerate(reps, 1):
        why = r.get("error") or "；".join(x["detail"] for x in r.get("fatal", []))
        if r["status"] == "already_imported":
            why = f"既有紀錄的來源標籤是 {r['already_recorded']['source_label']}，未改寫"
        res = status_zh(r) if not cross else ("同批衝突，已選擇匯入" if i - 1 in use else "同批衝突，預設不匯入") if i - 1 in cross["conflict"] else "同批重複檔，不匯入" if i - 1 in cross["duplicate"] else status_zh(r)
        rows.append({"#": i, "檔案": r["source_file"], "結果": res, **({"同批比對": _batch_note(i - 1, reps, cross)} if cross and len(reps) > 1 else {}), "日期範圍": "～".join(r.get("date_range") or []) or "—",
                     "代號": "、".join((r.get("symbols") or [])[:5]) or "—", "資料列": r.get("data_rows", "—"), "接受": r["accepted"],
                     "拒收": r.get("rejected", "—"),
                     **({"新增": r["added"], "不變": r["unchanged"]} if r["status"].startswith("imported") else {}), "原因或說明": why or "—"})
    keys = max(rows, key=len, default={})
    return [{k: r.get(k, "—") for k in keys} for r in rows]


def evidence_rows(rep):
    rows = [("來源標籤", f"{M.LABEL_ZH[rep['source_label']]}（{rep['source_label']}）"), ("證據說明", rep.get("source_evidence", "")),
            ("檔案", rep["source_file"]), ("原始檔 SHA256", rep["sha256"])]
    if rep.get("provenance"):
        rows += [(zh, rep["provenance"][k]) for k, zh in PROV_ZH if k != "original_sha256"]
    elif rep.get("source_page"):
        rows.append(("下載頁（使用者填寫）", rep["source_page"]))
    if rep.get("market_evidence"):
        rows.append(("市場線索", rep["market_evidence"]))
    return [{"項目": k, "內容": v} for k, v in rows]


def table_html(rows, limit=LIMIT):
    """list[dict] → 跳脫過的 HTML 表，太長在框內捲動；超過上限只畫前幾列並寫明總數。"""
    if not rows:
        return "<p>沒有資料</p>"
    cell = "padding:4px 8px;border-bottom:1px solid rgba(128,128,128,.35);text-align:left;vertical-align:top;overflow-wrap:anywhere;min-width:3.5em"
    head = "".join(f'<th style="{cell};white-space:nowrap">{esc(k)}</th>' for k in rows[0])
    body = "".join("<tr>" + "".join(f'<td style="{cell}{";white-space:nowrap" if len(str(v)) <= 24 else ";min-width:14em"}">{esc(v)}</td>' for v in r.values()) + "</tr>" for r in rows[:limit])
    more = f"<p>只顯示前 {limit} 列，共 {len(rows)} 列。</p>" if len(rows) > limit else ""
    return f'<div style="overflow:auto;max-height:420px"><table style="border-collapse:collapse;font-size:.875rem">' \
           f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>{more}"


def stored_rows(store, label):
    """匯入庫某一區的全部價格列；官方區用 load_official 的標籤檢查，混入其他標籤會丟錯。"""
    if label != M.SYNTHETIC:
        return M.load_official(store)
    d = os.path.join(store, M.CLASS_DIR[label], "prices")
    return [r for n in sorted(os.listdir(d)) if n.endswith(".csv") for r in M.read_csv(os.path.join(d, n))] if os.path.isdir(d) else []


def stored_mirror_diffs(rows):
    out = []
    for r in rows:
        if r["mirror_check"].startswith("diff:"):
            for k in r["mirror_check"][5:].split(","):
                out.append({"代號": r["symbol"], "日期": r["date"], "欄位": VALUE_ZH.get(k, k), "官方值": r.get("official_" + k, r["market"]),
                            "鏡像值": r.get("mirror_" + k, "—"), "鏡像來源": r["mirror_source"] or "未註明"})
    return out


def run_tpex(f, key, label, source_page, store, dry_run):
    """上櫃公司行動年度表：直接呼叫既有匯入器（解析、年度與表別檢查都在那裡）。f 是 (檔名, bytes)。"""
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, clean_name(f[0]))
        with open(p, "wb") as g:
            g.write(f[1])
        try:
            return A.import_file(p, store, key, label, source_page.strip() or None, dry_run=dry_run)
        except (M.UsageError, OSError) as e:
            return {"key": key, "result": "usage_error", "source_file": clean_name(f[0]), "sha256": "", "rows": 0, "error": str(e), "events": []}


def tpex_fingerprint(f, key, label, source_page, store):
    return hashlib.sha256(repr((f and (f[0], hashlib.sha256(f[1]).hexdigest()), key, label, source_page, os.path.realpath(store))).encode()).hexdigest()


def tpex_event_rows(events):
    """事件 → 顯示列：原始欄位、換算值與 unknown 項分開列。"""
    return [{"代號": e["symbol"], "類別": e["event_type"], "生效日": e["effective_date"],
             "換算值": "、".join(f"{ACTION_ZH.get(k, k)} {v}" for k, v in json.loads(e["normalized_values"]).items()),
             "unknown 項": e["unknown_fields"].replace(";", "、") or "—",
             "檔內原始欄位": "｜".join(f"{k}：{v}" for k, v in json.loads(e["raw_values"]).items())} for e in events]


def unknown_rows():
    return M.read_csv(UNKNOWN_CSV) or A.unknown_items()


# ------------------------------------------------------------------ 畫面
def _table(st, rows, limit=LIMIT):
    st.html(table_html(rows, limit))


def _detail(st, rep):
    if rep["status"] in ("usage_error", "crashed"):
        st.error(status_zh(rep))
        st.text(rep["error"])
        return
    st.markdown("**來源證據**")
    _table(st, evidence_rows(rep))
    if rep["status"] == "already_imported":
        st.info("這個檔案的內容之前已匯入，這次沒有寫入任何東西。")
        return
    if rep["fatal"]:
        st.error("整檔拒收，沒有寫入價格。")
        _table(st, [{"原因代碼": x["code"], "說明": x["detail"]} for x in rep["fatal"]])
    if rep["overwrite_conflicts"]:
        st.markdown(f"**與庫內既有值衝突 {len(rep['overwrite_conflicts'])} 列**（既有值保留不動）")
        _table(st, [{"代號": x["symbol"], "日期": x["date"], "欄位": VALUE_ZH.get(k, k), "庫內值": x["stored"][k] or "空白", "這個檔的值": x["incoming"][k] or "空白"}
                    for x in rep["overwrite_conflicts"] for k in x["fields"]])
    if rep["rejects"]:
        st.markdown(f"**拒收 {len(rep['rejects'])} 列**")
        _table(st, [{"檔案第幾列": x["line"], "原因代碼": x["reason"], "說明": x["detail"], "代號": x["symbol"] or "—", "日期": x["date"] or "—",
                     "原始內容": " | ".join(x["raw"])} for x in rep["rejects"]])
    elif not rep["fatal"]:
        st.caption("沒有拒收列。")
    if rep.get("mirror_compare"):
        c = rep["mirror_compare"]
        st.markdown(f"**官方與鏡像比較**：相同 {c['same']} 列、不同 {c['diff']} 列、鏡像沒有 {c['no_mirror_row']} 列")
        st.text("鏡像檔自己註明的來源：" + ("；".join(f"{k or '未註明'}（{n} 列）" for k, n in rep["mirror_sources"].items()) or "—"))
        if rep["mirror_differences"]:
            _table(st, [{"代號": x["symbol"], "日期": x["date"], "欄位": VALUE_ZH[x["field"]], "官方值": x["official"] or "空白", "鏡像值": x["mirror"] or "空白"}
                        for x in rep["mirror_differences"]])
    if rep.get("sample_rows"):
        st.markdown("**讀到的前幾列**")
        _table(st, [{"代號": x["symbol"], "日期": x["date"], **{VALUE_ZH[k]: x[k] or "空白" for k in M.VALUES}} for x in rep["sample_rows"]])
    miss = [{"代號": s, "缺少的平日": "、".join(v[:30]) + (f" 等 {len(v)} 天" if len(v) > 30 else "")} for s, v in rep["missing_days"].items()]
    if miss:
        st.caption("日期範圍內沒有資料的平日，可能是停牌，需人工判斷：")
        _table(st, miss)


def _results(st, reps, key, cross=None, use=()):
    _table(st, file_rows(reps, cross, use), 500)
    i = st.selectbox("查看單檔細節", range(len(reps)), format_func=lambda n: f"{n + 1}. {reps[n]['source_file']}（{status_zh(reps[n])}）",
                     index=next((n for n, r in enumerate(reps) if not importable(r) and not r["status"].startswith("imported")), 0), key=key)
    _detail(st, reps[i])


def _import_tab(st, store, can_write, key):
    K = lambda s: f"{key}_{s}"        # noqa: E731
    ss = st.session_state
    a, b = st.columns(2)
    market = MARKETS[a.selectbox("市場", list(MARKETS), key=K("market"))]
    label = SOURCES[b.selectbox("來源方式", list(SOURCES), key=K("source"))]
    opt = {"market": market, "label": label, "source_page": "", "symbol": "", "sheet": "", "archive_location": "", "manifest": None, "mirrors": []}
    if label == M.SYNTHETIC:
        st.warning(TEST_BANNER)
    if label == M.OFFICIAL:
        opt["source_page"] = st.text_input("你下載檔案的那一頁網址（只記錄，不會連線）", key=K("page"), placeholder=f"https://www.{M.HOSTS[market]}/…")
    if label == M.ARCHIVED:
        st.caption("用在程式先前抓下並封存的官方回應，例如 R47 套件的 0050、2330 月檔。網址、抓取時間、列數都從原 manifest 讀取並逐項核對，不會記成人工下載。")
        up = st.file_uploader("原 manifest.json", type=["json"], key=K("manifest"))
        opt["manifest"] = (up.name, up.getvalue()) if up else None
        opt["archive_location"] = st.text_input("原 manifest 放在哪裡", key=K("where"), placeholder="R47_validation_package.zip!/raw/manifest.json")
    ups = st.file_uploader("要匯入的檔案（可一次選多個，單檔上限 50 MB）", type=["csv", "xlsx", "json"], accept_multiple_files=True, key=K("files"))
    files = [(u.name, u.getvalue()) for u in ups or []]
    with st.expander("選填：代號、工作表、鏡像比對"):
        opt["symbol"] = st.text_input("檔內沒有代號時填寫", key=K("symbol"))
        opt["sheet"] = st.text_input("XLSX 有多張行情表時填工作表名稱", key=K("sheet"))
        mir = st.file_uploader("鏡像檔（檔名為 代號.csv；只拿來比較，不會寫進官方價格欄，也不會被修改）", type=["csv"], accept_multiple_files=True, key=K("mirrors"))
        opt["mirrors"] = [(u.name, u.getvalue()) for u in mir or []]
    need = "請先選檔案。" if not files else "請附上原 manifest.json，並填寫它原本放在哪裡。" \
        if label == M.ARCHIVED and not (opt["manifest"] and opt["archive_location"].strip()) else ""
    fp = fingerprint(files, opt, store)
    if st.button("① 預覽驗證（不寫入）", key=K("preview"), disabled=bool(need)):
        ss.pop(K("done"), None)
        try:
            ss[K("pre")] = dict(preview_batch(files, opt, store), fp=fp)
        except M.UsageError as e:
            ss.pop(K("pre"), None)
            st.error("無法預覽")
            st.text(str(e))
    if need:
        st.caption(need)
    pre = ss.get(K("pre"))
    if pre and pre["fp"] != fp:
        st.info("檔案或選項和預覽時不同，請重新按「預覽驗證」。")
        pre = None
    if pre:
        reps, cross = pre["reps"], pre["cross"]
        st.subheader("預覽結果（尚未寫入）")
        picked = _conflicts(st, reps, cross, f"{key}_pick_{fp[:12]}")
        plan = make_plan(pre, picked)
        use, new = plan["files"], sum(r["動作"] == "新增" for r in plan["rows"])
        out = excluded(pre, use)
        st.markdown(f"可匯入 **{len(use)}** 檔、**{len(plan['rows'])}** 列（新增 {new}、不變 {len(plan['rows']) - new}）；不匯入 **{len(out)}** 檔。")
        for a_, b_ in plan["clash"]:
            st.error(f"第 {a_ + 1} 檔與第 {b_ + 1} 檔互相衝突，只能選一個。")
        ready = bool(use) and not plan["clash"] and can_write
        if len(reps) > 1 and use:
            st.caption("逐檔寫入，不是整批一起成功或失敗：某一檔寫入失敗時，其他檔仍會寫入，結果會逐檔列出。")
        if st.button(f"② 匯入這 {len(use)} 個檔案到研究匯入庫", key=K("import"), type="primary", disabled=not ready) and ready:
            with st.spinner("匯入中…"):
                ss[K("done")] = {"reps": run_batch([files[i] for i in use], opt, store, False), "skipped": out}
            ss.pop(K("pre"))
            st.rerun(scope=ss.get(K("scope"), "app"))
        _plan(st, plan, reps, K)
        _results(st, reps, K("pre_pick"), cross, use)
    done = ss.get(K("done"))
    if done:
        level, msg = outcome(done["reps"], done["skipped"])
        st.subheader("匯入結果")
        getattr(st, level)(msg + "到「已匯入資料」分頁查看。")
        _results(st, done["reps"], K("done_pick"))
        if done["skipped"]:
            st.markdown("**預覽時就排除、沒有寫入的檔**")
            _table(st, [{"檔案": n, "原因": w} for n, w in done["skipped"]])


def _conflicts(st, reps, cross, key):
    """列出同批比對結果；衝突的檔預設不匯入，逐檔勾選才納入。回傳勾選的檔序。"""
    same = [p for p in cross["pairs"] if p["same"]]
    if same:
        st.markdown(f"**同批重複（值相同）**：{sum(p['same'] for p in same)} 筆，只會寫入一次")
        _table(st, [{"檔 A": f"{p['a'] + 1}. {reps[p['a']]['source_file']}", "檔 B": f"{p['b'] + 1}. {reps[p['b']]['source_file']}", "相同筆數": p["same"]} for p in same])
    if not cross["conflict"]:
        return set()
    bad = [(p, c) for p in cross["pairs"] for c in p["conflicts"]]
    st.warning(f"同一批裡有 {len(cross['conflict'])} 個檔互相衝突：同一市場、代號、日期的值不同（{len(bad)} 筆）。這些檔預設都不匯入。")
    _table(st, [{"市場": c["market"], "代號": c["symbol"], "日期": c["date"], "欄位": VALUE_ZH[k],
                 "檔 A 的值": f"{c['a_values'][k] or '空白'}（第 {p['a'] + 1} 檔）", "檔 B 的值": f"{c['b_values'][k] or '空白'}（第 {p['b'] + 1} 檔）"}
                for p, c in bad for k in c["fields"]])
    st.caption("確認哪一個檔正確後再勾選；不勾就不匯入。工具不會替你判斷哪個值是對的。")
    return {i for i in sorted(cross["conflict"]) if st.checkbox(f"改為匯入第 {i + 1} 檔", key=f"{key}_{i}", help="與第 " + "、".join(str(j + 1) for j in sorted(cross["conflict"][i])) + " 檔衝突")}


def _plan(st, plan, reps, K):
    if not plan["rows"]:
        return
    with st.expander(f"按下匯入會處理的 {len(plan['rows'])} 列（{len(plan['files'])} 檔）"):
        i = st.selectbox("看哪一檔", plan["files"], format_func=lambda n: f"{n + 1}. {reps[n]['source_file']}", key=K("plan_pick"))
        _table(st, [r for r in plan["rows"] if r["檔案序"] == i + 1])
        st.download_button("下載完整清單（CSV）", plan_csv(plan["rows"]), "R56_匯入計畫.csv", "text/csv", key=K("plan_csv"))


def _store_tab(st, store, key):
    area = st.radio("資料區", list(AREAS), horizontal=True, key=f"{key}_area")
    label = AREAS[area]
    if label == M.SYNTHETIC:
        st.warning(TEST_BANNER)
    try:
        rows, log = stored_rows(store, label), M.manifest(os.path.join(store, M.CLASS_DIR[label]))
    except (ValueError, KeyError, OSError) as e:
        st.error("匯入庫讀取失敗，為避免誤用不顯示內容。")
        st.text(f"{type(e).__name__}：{e}")
        return
    if not log:
        st.info("這一區還沒有匯入紀錄。")
        return
    by = {}
    for r in rows:
        by.setdefault((r["market"], r["symbol"]), []).append(r)
    st.markdown(f"**目前庫內**：{len(by)} 檔、{len(rows)} 列")
    summary = []
    for (m, s), v in by.items():
        chk = [x["mirror_check"].split(":")[0] for x in v]
        summary.append({"市場": m, "代號": s, "日期範圍": f"{v[0]['date']}～{v[-1]['date']}", "列數": len(v),
                        "來源標籤": "、".join(f"{k}（{sum(x['source_label'] == k for x in v)} 列）" for k in sorted({x["source_label"] for x in v})),
                        "鏡像相同": chk.count("same"), "鏡像不同": chk.count("diff"), "鏡像無此列": chk.count("no_mirror_row"), "未比對": chk.count("")})
    if by:
        _table(st, summary)
        diffs = stored_mirror_diffs(rows)
        st.markdown(f"**官方與鏡像價差明細**：{len(diffs)} 項")
        if diffs:
            _table(st, diffs)
        pick = st.selectbox("收盤價走勢", list(by), format_func=lambda k: f"{k[0]} {k[1]}", key=f"{key}_chart")
        import altair as alt
        import pandas as pd
        px = pd.DataFrame([(x["date"], float(x["official_close"])) for x in by[pick] if x["official_close"]], columns=["日期", "收盤價"])
        px["日期"] = pd.to_datetime(px["日期"])
        st.altair_chart(alt.Chart(px, height=260).mark_line().encode(x=alt.X("日期:T", axis=alt.Axis(format="%Y-%m-%d", labelAngle=-30)), y="收盤價:Q",
                                                                     tooltip=[alt.Tooltip("日期:T", format="%Y-%m-%d"), "收盤價:Q"]), width="stretch")
        st.caption(("編造的測試數字，不是股價。" if label == M.SYNTHETIC else "只畫匯入庫裡的原始收盤價，未做除權息或分割還原，不補缺日。"))
    st.markdown(f"**匯入紀錄**：{len(log)} 次（新到舊）")
    log = log[::-1]
    _table(st, [{"時間（UTC）": m["imported_at"], "檔案": m["source_file"], "結果": M.ZH[m["status"]], "接受": m["accepted"], "拒收": m["rejected"],
                 "新增": m["added"], "來源標籤": m["source_label"], "SHA256 前 12 碼": m["sha256"][:12],
                 "整檔問題": "；".join(x["detail"] for x in m["fatal"]) or "—"} for m in log])
    i = st.selectbox("查看紀錄的來源證據", range(len(log)), format_func=lambda n: f"{log[n]['imported_at']} {log[n]['source_file']}", key=f"{key}_log")
    try:
        with open(os.path.join(store, M.CLASS_DIR[label], "reports", log[i]["import_id"] + ".json"), encoding="utf-8") as f:
            _detail(st, dict({"mirror_sources": {}, "mirror_differences": []}, **json.load(f)))
    except (OSError, ValueError):
        _table(st, evidence_rows(log[i]))
        st.caption("完整報告檔不在庫內，只顯示紀錄列。")


def _tpex_import(st, store, can_write, key):
    """上傳 → 選年度／表別 → 預覽 → 確認匯入。"""
    K = lambda s: f"{key}_tx_{s}"        # noqa: E731
    ss = st.session_state
    st.markdown("**匯入年度表**")
    a, b, c = st.columns(3)
    table = a.selectbox("表別", list(TPEX_TABLES), key=K("table"))
    year = b.selectbox("年度", list(A.r49.YEARS), key=K("year"))
    label = TPEX_SOURCES[c.selectbox("這份檔案的來源", list(TPEX_SOURCES), key=K("source"))]
    item_key = f"{TPEX_TABLES[table]}_{year}"
    item = A.ITEMS[item_key]
    st.caption(f"需要的查詢區間：{item['range_start']}～{item['range_end']}。[官方頁面]({item['page_url']})。檔案要保留網站原本的標題與起訖列。")
    src = ""
    if label == M.SYNTHETIC:
        st.warning("測試假檔只進測試區，不計入官方 24 份。")
    else:
        src = st.text_input("你下載這份表的網址（只記錄，不會連線）", key=K("page"), placeholder=f"https://www.{M.HOSTS['TPEx']}/…")
    up = st.file_uploader("年度表檔案（一次一份）", type=["csv", "xlsx"], key=K("file"))
    f = (up.name, up.getvalue()) if up else None
    fp = tpex_fingerprint(f, item_key, label, src, store)
    if st.button("① 預覽年度表（不寫入）", key=K("preview"), disabled=f is None):
        ss.pop(K("done"), None)
        ss[K("pre")] = {"fp": fp, "rep": run_tpex(f, item_key, label, src, store, True), "file": f}
    pre = ss.get(K("pre"))
    if pre and pre["fp"] != fp:
        st.info("檔案、年度或表別和預覽時不同，請重新預覽。")
        pre = None
    if pre:
        r = pre["rep"]
        ok = r["result"] == "valid"
        (st.success if ok else st.error if r["result"] in ("rejected", "usage_error", "would_overwrite") else st.info)(f"{item_key}：{TPEX_ZH[r['result']]}，{r['rows']} 筆事件")
        if r["error"]:
            st.text(r["error"])
        _table(st, [{"檔案": r["source_file"], "表別": table, "年度": year, "SHA256": r["sha256"] or "—", "來源標籤": label}])
        if ok:
            st.markdown("**讀到的事件**")
            _table(st, tpex_event_rows(r["events"])) if r["events"] else st.caption("這一年 0 筆。")
        if st.button(f"② 匯入 {item_key}", key=K("import"), type="primary", disabled=not ok or not can_write) and ok and can_write:
            ss[K("done")] = run_tpex(pre["file"], item_key, label, src, store, False)
            ss.pop(K("pre"))
            st.rerun(scope=ss.get(f"{key}_scope", "app"))
    done = ss.get(K("done"))
    if done:
        good = done["result"] == "imported"
        (st.success if good else st.error)(f"{done['key']}：{TPEX_ZH[done['result']]}，{done['rows']} 筆。" + ("下一步請在下方逐列核對。" if good else ""))
        if done["error"]:
            st.text(done["error"])


def _tpex_review(st, store, can_write, key):
    """核對：看過留存的事件後填姓名與說明，才改成「已核對」。規則在既有的 review()。"""
    K = lambda s: f"{key}_tx_{s}"        # noqa: E731
    have = [(lab, r) for lab in TPEX_SOURCES.values() for r in A.status_rows(store, lab) if r["status"] in ("已匯入", "已核對")]
    st.markdown("**核對已匯入的年度表**")
    if ss_msg := st.session_state.pop(K("msg"), None):
        st.success(ss_msg)
    if not have:
        st.caption("還沒有可核對的年度表。")
        return
    names = {f"{'測試區' if lab == M.SYNTHETIC else '官方區'}｜{r['key']}｜{r['status']}": (lab, r) for lab, r in have}
    lab, r = names[st.selectbox("選一份", list(names), key=K("which"))]
    if lab == M.SYNTHETIC:
        st.warning("這是測試假檔，核對它不會改變官方計數。")
    _table(st, [{"檔案": r["source_file"], "筆數": r["rows"], "審查": r["review_status"], "SHA256": r["sha256"], "留存原檔": r["original_kept"]}])
    ev = [e for e in A.event_rows(store, lab) if e["key"] == r["key"]]
    if ev:
        _table(st, tpex_event_rows(ev))
    a, b = st.columns(2)
    who = a.text_input("核對者", key=K("reviewer"))
    note = b.text_input("核對說明（看了什麼、和什麼比）", key=K("note"))
    ok = can_write and bool(who.strip()) and bool(note.strip())
    if st.button("③ 標為已核對", key=K("review"), disabled=not ok) and ok:
        try:
            A.review(store, r["key"], lab, who, note)
        except (M.UsageError, ValueError, OSError) as e:
            st.error("核對沒有完成，狀態不變。")
            st.text(str(e))
        else:
            st.session_state[K("msg")] = f"{r['key']} 已標為已核對。"
            st.rerun(scope=st.session_state.get(f"{key}_scope", "app"))


def _tpex_tab(st, store, can_write, key):
    p = A.official_progress(store)
    st.markdown(f"**上櫃公司行動官方檔**：已匯入 {p['已匯入'] + p['已核對']}／24（其中已核對 {p['已核對']}）、待人工檔案 {p['待人工檔案']}、解析失敗 {p['解析失敗']}")
    st.caption("測試假檔不計入。匯入後不會自動進回測。")
    _tpex_import(st, store, can_write, key)
    _tpex_review(st, store, can_write, key)
    st.markdown("**官方 24 份狀態**")
    _table(st, [{"檔案代碼": r["key"], "類別": r["event_type"], "需要的區間": f"{r['range_start']}～{r['range_end']}", "狀態": r["status"],
                 "筆數": r["rows"] or "—", "審查": r["review_status"], "SHA256 前 12 碼": r["sha256"][:12] or "—", "官方頁面": r["page_url"], "錯誤": r["error"] or "—"}
                for r in A.status_rows(store, M.OFFICIAL)])
    syn = [r for r in A.status_rows(store, M.SYNTHETIC) if r["status"] != "待人工檔案"]
    if syn:
        st.markdown(f"**測試區年度表**：{len(syn)} 份（假檔，不計入官方）")
        _table(st, [{"檔案代碼": r["key"], "狀態": r["status"], "筆數": r["rows"] or "—", "審查": r["review_status"], "錯誤": r["error"] or "—"} for r in syn])
    un = unknown_rows()
    st.markdown(f"**未知（unknown）清單**：{len(un)} 項")
    st.caption("沒有官方證據的值一律維持 unknown，不用 0 或收盤價代替。清單取自 R53 交付。" if os.path.isfile(UNKNOWN_CSV) else "公開版不含完整清單，以下只列固定項目。")
    _table(st, [{"代號": r["symbol"], "日期": r["date"], "市場": r["market"], "項目": r["item"], "值": r["value"], "原因": r["reason"],
                 "在主池": "是" if r["in_main_pool"] == "1" else "否"} for r in un])


def render(st, can_write=True, store=None, key="ri55", scope="app"):
    """can_write=False 時只能預覽。scope 給主介面的 st.fragment 用，只重跑本面板。"""
    store = store or default_store()
    st.session_state[f"{key}_scope"] = scope
    st.caption("匯入的資料只進研究匯入庫，不會改正式策略、回測輸入或資料庫。先預覽，按下「匯入」才會寫檔。")
    st.text(f"研究匯入庫：{os.path.realpath(store)}")
    if not can_write:
        st.info("唯讀帳號可以查看，不能匯入或核對。")
    t1, t2, t3 = st.tabs(["匯入檔案", "已匯入資料", "上櫃公司行動與未知項"])
    with t1:
        _import_tab(st, store, can_write, key)
    with t2:
        _store_tab(st, store, key)
    with t3:
        _tpex_tab(st, store, can_write, key)
