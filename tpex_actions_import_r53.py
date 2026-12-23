# -*- coding: utf-8 -*-
"""【R53】櫃買公司行動「人工下載檔」匯入器與 24 份逐份狀態（除權息、減資、變更面額 × 2019–2026）。不連網。

用法：
  python tpex_actions_import_r53.py import 檔案 --key exDailyQ_2024 --store <庫> --label official_manual_download --source-page <櫃買頁網址>
  python tpex_actions_import_r53.py review --key exDailyQ_2024 --store <庫> --label ... --reviewer 姓名 --note 說明
  python tpex_actions_import_r53.py status --store <庫> --out <輸出目錄> [--ledger r50_data/actions/capital_events.csv]
狀態：待人工檔案 → 已匯入 → 已核對；檔案不合格為「解析失敗」。結束碼：0 成功、3 拒收、4 用法錯誤。
沿用 R49/R50/R51 的欄名對映、整年起訖檢查與 24 份清單；缺的值一律寫 unknown，不推定。
匯入只進 <store>/<official|synthetic_test>/tpex_actions/，不會改 r49_data，也不會自動進回測。
"""
import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import tempfile
from contextlib import nullcontext

import corp_actions as ca
import official_import_r53 as M
import restore_r49 as r49
import restore_r50 as r50
import table_reader_r53 as T
import tpex_intake_r51 as r51

ITEMS = {e["file"]: e for e in r51.expected_files()}
STATES = ("已匯入", "待人工檔案", "解析失敗", "已核對")
STATUS_FIELDS = ("key table event_type year range_start range_end page_url status symbol effective_date source_file sha256 raw_values "
                 "normalized_values rows review_status is_official original_kept error").split()
EVENT_FIELDS = ("key symbol event_type effective_date source_file sha256 raw_values normalized_values unknown_fields review_status "
                "is_official").split()
UNKNOWN_FIELDS = "symbol date market item value reason in_main_pool source".split()
DATE_HEAD = {"exDailyQ": "除權息日期", "revivt": "恢復買賣日期", "pvChgRslt": "恢復買賣日期"}
UNKNOWN_FIXED = [{"symbol": "6289", "date": "2022-09-26", "market": "TWSE", "item": "下市結算價", "value": "unknown",
                  "reason": "最後交易 2022-09-23；沒有官方結算價證據，不以最後收盤價或 0 代替", "in_main_pool": "1",
                  "source": "r50_data/results/unexitable.csv"}]


def _root(store, label):
    if label not in (M.OFFICIAL, M.SYNTHETIC):          # 沒有封存的櫃買公司行動檔，不開放封存標籤
        raise M.UsageError(f"來源標籤只能是 {M.OFFICIAL}、{M.SYNTHETIC}")
    if M.FORBIDDEN_STORE & set(os.path.realpath(store).split(os.sep)):
        raise M.UsageError("匯入庫不可放在既有研究資料夾內")
    return os.path.join(store, M.CLASS_DIR[label], "tpex_actions")


def _blank(key, label):
    e = ITEMS[key]
    return {"key": key, "table": e["table"], "event_type": e["label"], "year": str(e["year"]), "range_start": e["range_start"],
            "range_end": e["range_end"], "page_url": e["page_url"], "status": "待人工檔案", "symbol": "unknown", "effective_date": "unknown",
            "source_file": "", "sha256": "", "raw_values": "unknown", "normalized_values": "unknown", "rows": "", "review_status": "未審查",
            "is_official": str(label == M.OFFICIAL), "original_kept": "", "error": ""}


def status_rows(store, label):
    have = {r["key"]: r for r in M.read_csv(os.path.join(_root(store, label), "status.csv"))}
    return [have.get(k) or _blank(k, label) for k in ITEMS]


def event_rows(store, label):
    return M.read_csv(os.path.join(_root(store, label), "events.csv"))


def official_progress(store):
    s = [r["status"] for r in status_rows(store, M.OFFICIAL)]
    return {k: s.count(k) for k in STATES}


def _roc_text(c):
    m = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", c)
    return f"{int(m[1]) - 1911}/{m[2]}/{m[3]}" if m else c


def _parse(rows, item):
    """回傳事件列；任何疑點丟 ValueError。檢查沿用 r50.check_file（整年起訖、欄名、年度）。"""
    rows = [[_roc_text(M.nfkc(c)) for c in r] for r in rows]
    s = io.StringIO()
    csv.writer(s).writerows(rows)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, item["file"] + ".csv")
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(s.getvalue())
        fields, data = r49._read_table_file(p)
        head = [re.sub(r"\s", "", x) for x in fields]
        if DATE_HEAD[item["table"]] not in head:
            raise ValueError(f"表頭沒有「{DATE_HEAD[item['table']]}」，不是{item['label']}表")
        hi = rows.index(fields)
        title = " ".join(c for r in rows[:hi] for c in r)
        for word, tables in (("減資", ("revivt",)), ("面額", ("pvChgRslt",)), ("除權", ("exDailyQ",)), ("除息", ("exDailyQ",))):
            if word in title and item["table"] not in tables:
                raise ValueError(f"標題含「{word}」，與指定的{item['label']}表不符")
        body = [r for r in rows[hi + 1:] if sum(bool(c) for c in r) >= 5]
        if len(body) != len(data):
            raise ValueError(f"{len(body) - len(data)} 列的代號無法辨識，不默默略過")
        try:
            r50.check_file(p, item["table"], item["year"])
        except ValueError as e:
            raise ValueError(str(e).replace(p, item["file"]))
        got = r49.parse_table(fields, data, item["file"], item["table"]) if data else []
    seen, out = set(), []
    for raw, g in zip(data, got):
        date_cell = raw[head.index(DATE_HEAD[item["table"]])]
        if M.parse_date(date_cell) != g["ex_date"]:
            raise ValueError(f"日期不合法：{date_cell}")
        if (g["symbol"], g["ex_date"]) in seen:
            raise ValueError(f"重複列：{g['symbol']}@{g['ex_date']}")
        seen.add((g["symbol"], g["ex_date"]))
        rawd = dict(zip(head, raw))
        unknown = [n for n, k in (("前收盤價", "prev_close"), ("參考價", "ref_price")) if g[k] is None]
        if g["kind"] == "減資":
            unknown += ["減資換股率", "每股退還股款"]
        elif "權" in g["kind"]:
            if g["shares"] is None:
                unknown.append("無償配股率")
            cash = [ca._num(v) for h, v in rawd.items() if h.startswith("現金增資")]
            if not cash or any(cash):
                unknown.append("現增權利價值")
        norm = {"prev_close": g["prev_close"], "ref_price": g["ref_price"], "share_factor": g["shares"]}
        norm = {k: "unknown" if v is None else round(v, 10) for k, v in norm.items()}
        out.append({"symbol": g["symbol"], "event_type": g["kind"], "effective_date": g["ex_date"],
                    "raw_values": json.dumps(rawd, ensure_ascii=False), "normalized_values": json.dumps(norm, ensure_ascii=False),
                    "unknown_fields": ";".join(unknown)})
    return out


def _save(root, rows, events, log):
    M.write_atomic(os.path.join(root, "events.csv"), M.csv_data(events, EVENT_FIELDS))
    M.write_atomic(os.path.join(root, "status.csv"), M.csv_data(rows, STATUS_FIELDS))
    _log(root, log)


def _log(root, log):
    with open(os.path.join(root, "manifest.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False) + "\n")


def _now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def import_file(path, store, key, label, source_page=None, allow_replace=False, replace_reason="", dry_run=False):
    """dry_run：同一套檢查與解析，但不建目錄、不寫檔、不留紀錄；合格時 result 為 valid，並附 events。"""
    if key not in ITEMS:
        raise M.UsageError(f"key 必須是 24 份清單之一，例如 {next(iter(ITEMS))}")
    root = _root(store, label)
    if allow_replace and not replace_reason.strip():
        raise M.UsageError("--allow-replace 必須同時寫 --replace-reason")
    if not os.path.isfile(path):
        raise M.UsageError(f"找不到檔案：{path}")
    if os.path.getsize(path) > T.MAX_BYTES:
        raise M.UsageError("檔案超過 50 MB")
    with open(path, "rb") as f:
        body = f.read()
    sha, name = M.sha256_bytes(body), os.path.basename(path)
    out = {"key": key, "result": "", "status": "", "exit_code": 3, "rows": 0, "source_file": name, "sha256": sha, "label": label,
           "source_page": source_page or "", "at": _now(), "error": "", "original_kept": "", "replaced_sha256": "", "replace_reason": ""}
    with nullcontext() if dry_run else M.locked(root):
        rows = status_rows(store, label)
        cur = next(r for r in rows if r["key"] == key)
        done = cur["status"] in ("已匯入", "已核對")
        if done and cur["sha256"] == sha:
            return dict(out, result="already_imported", status=cur["status"], exit_code=0, rows=int(cur["rows"]))
        got = None
        try:
            tables = T.read_tables(body)
            M.check_source(tables, name, "TPEx", label, source_page)
        except (T.ReadError, M.Fatal) as e:
            fail = f"{getattr(e, 'code', 'unreadable')}：{e}"
            labelled_wrong = isinstance(e, M.Fatal)
        else:
            labelled_wrong, fail = False, ""
            try:
                if len(tables) > 1:
                    tables = {k: v for k, v in tables.items() if any(any(c.strip() for c in r) for r in v)}
                if len(tables) != 1:
                    raise ValueError(f"需要剛好一張有內容的工作表，現有 {list(tables)}")
                got = _parse(next(iter(tables.values())), ITEMS[key])
            except (ValueError, KeyError, IndexError) as e:
                fail = str(e)
        if dry_run:
            res = "rejected" if got is None else "would_overwrite" if done and not allow_replace else "valid"
            return dict(out, result=res, status=cur["status"], exit_code=0 if res == "valid" else 3, rows=len(got or []), events=got or [],
                        error=fail or (f"已有不同內容的檔案 {cur['sha256'][:16]}，不會覆寫" if res == "would_overwrite" else ""))
        keep = os.path.join("originals" if got is not None else "rejected_originals", f"{sha[:16]}_{M.safe_name(name)}")
        if not labelled_wrong:
            M.write_atomic(os.path.join(root, keep), body)
            out["original_kept"] = keep
        if got is None:
            out.update(result="rejected", status=cur["status"] if labelled_wrong else "解析失敗", error=fail)
            if not done and not labelled_wrong:         # 已有合格檔時，壞檔只記錄，不影響原狀態
                cur.update(status="解析失敗", source_file=name, sha256=sha, original_kept=keep, error=fail)
                _save(root, rows, event_rows(store, label), out)
            else:
                _log(root, out)
            return out
        if done and not allow_replace:
            out.update(result="would_overwrite", status=cur["status"], error=f"已有不同內容的檔案 {cur['sha256'][:16]}，未覆寫")
            _log(root, out)
            return out
        if done:
            out.update(replaced_sha256=cur["sha256"], replace_reason=replace_reason)
        base = {"key": key, "source_file": name, "sha256": sha, "review_status": "未審查", "is_official": str(label == M.OFFICIAL)}
        events = [e for e in event_rows(store, label) if e["key"] != key] + [dict(e, **base) for e in got]
        events.sort(key=lambda e: (e["key"], e["effective_date"], e["symbol"]))
        dates, syms = sorted(e["effective_date"] for e in got), sorted({e["symbol"] for e in got})
        cur.update(status="已匯入", symbol=";".join(syms) or "（該年 0 筆）", effective_date=f"{dates[0]}～{dates[-1]}" if dates else "（該年 0 筆）",
                   source_file=name, sha256=sha, raw_values="見 events.csv", normalized_values="見 events.csv", rows=str(len(got)),
                   review_status="未審查", original_kept=keep, error="")
        out.update(result="imported", status="已匯入", exit_code=0, rows=len(got))
        _save(root, rows, events, out)
    return out


def review(store, key, label, reviewer, note):
    """人工核對後改成「已核對」；先確認留存原檔的雜湊沒變。"""
    if not reviewer.strip() or not note.strip():
        raise M.UsageError("核對必須填審查者與說明")
    root = _root(store, label)
    cur = next((r for r in status_rows(store, label) if r["key"] == key), None)
    if cur is None or cur["status"] not in ("已匯入", "已核對"):
        raise M.UsageError("只有已匯入的檔案可以核對")
    with M.locked(root):
        with open(os.path.join(root, cur["original_kept"]), "rb") as f:
            if M.sha256_bytes(f.read()) != cur["sha256"]:
                raise ValueError("留存原檔與匯入時雜湊不同，不可標已核對")
        mark = f"已核對：{reviewer}：{note}（{_now()}）"
        rows, events = status_rows(store, label), event_rows(store, label)
        for r in rows:
            if r["key"] == key:
                r.update(status="已核對", review_status=mark)
        for e in events:
            if e["key"] == key:
                e["review_status"] = mark
        _save(root, rows, events, {"key": key, "result": "reviewed", "reviewer": reviewer, "note": note, "at": _now(), "sha256": cur["sha256"]})


def unknown_items(ledger=None):
    if ledger and not os.path.isfile(ledger):
        raise M.UsageError(f"找不到公司行動帳本：{ledger}")
    out = list(UNKNOWN_FIXED)
    for r in M.read_csv(ledger) if ledger else []:
        kind = {"reduction": "減資細節", "rights": "現增權利價值與細節"}.get(r["event_type"])
        if kind and r["missing"] and (r["event_type"] == "rights" or r["evidence"] == "unknown"):
            out.append({"symbol": r["symbol"], "date": r["ex_date"], "market": r["market"], "item": kind, "value": "unknown",
                        "reason": "缺：" + r["missing"], "in_main_pool": r["in_main_pool"], "source": "r50_data/actions/capital_events.csv"})
    return out


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="櫃買公司行動人工匯入器（不連網）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("import", "review", "status"):
        p = sub.add_parser(c)
        p.add_argument("--store", required=True)
        if c != "status":
            p.add_argument("--key", required=True)
            p.add_argument("--label", required=True)
        if c == "import":
            p.add_argument("file")
            p.add_argument("--source-page")
            p.add_argument("--allow-replace", action="store_true")
            p.add_argument("--replace-reason", default="")
        elif c == "review":
            p.add_argument("--reviewer", required=True)
            p.add_argument("--note", required=True)
        else:
            p.add_argument("--out")
            p.add_argument("--ledger")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 4 if e.code else 0
    try:
        if a.cmd == "import":
            r = import_file(a.file, a.store, a.key, a.label, a.source_page, a.allow_replace, a.replace_reason)
            print(f"{r['key']}：{r['result']}，狀態 {r['status']}，{r['rows']} 筆，SHA256 {r['sha256']}" + (f"\n原因：{r['error']}" if r["error"] else ""))
            return r["exit_code"]
        if a.cmd == "review":
            review(a.store, a.key, a.label, a.reviewer, a.note)
            print(f"{a.key}：已核對")
            return 0
        n = official_progress(a.store)
        print(f"官方：已匯入 {n['已匯入'] + n['已核對']}／24（其中已核對 {n['已核對']}）、待人工檔案 {n['待人工檔案']}、解析失敗 {n['解析失敗']}")
        syn = [r for r in status_rows(a.store, M.SYNTHETIC) if r["status"] != "待人工檔案"]
        print(f"測試區（SYNTHETIC，不計入官方）：{len(syn)} 份")
        if a.out:
            os.makedirs(a.out, exist_ok=True)
            for fn, rows, fields in (("R53_tpex_24_status.csv", status_rows(a.store, M.OFFICIAL), STATUS_FIELDS),
                                     ("R53_tpex_unknown_items.csv", unknown_items(a.ledger), UNKNOWN_FIELDS)):
                M.write_atomic(os.path.join(a.out, fn), b"\xef\xbb\xbf" + M.csv_data(rows, fields))
        return 0
    except M.UsageError as e:
        print(f"用法錯誤：{e}", file=sys.stderr)
        return 4
    except ValueError as e:
        print(f"拒絕：{e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
