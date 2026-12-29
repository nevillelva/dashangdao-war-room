"""由原始分片合成 5 分K，並輸出覆蓋表、缺漏區段與 SHA256SUMS。所有數字都由實際檔案算出。"""
import csv
import gzip
import hashlib
import json
import pathlib

from .synth import synthesize, GRID

SOURCE = "shioaji_1m_to_5m_股"
COLS = ["stock_id", "datetime_tw", "open", "high", "low", "close", "volume", "source", "fetched_at"]
# 規格列出的已知缺口（僅在永豐也沒資料時標註，不據此丟棄資料）
KNOWN_GAPS = [("2019-02-20", "2019-02-22"), ("2019-05-16", "2019-05-16"), ("2022-03-01", "2022-03-10")]


def _write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, header, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def _load(raw_dir, row):
    blob = (raw_dir / row["shard"]).read_bytes()
    if hashlib.sha256(blob).hexdigest() != row["sha256"]:
        raise ValueError(f"分片雜湊不符：{row['shard']}")
    return json.loads(gzip.decompress(blob))


def build(ledger, raw_dir, out_dir, universe, calendar, volume_multiplier):
    raw_dir, out = pathlib.Path(raw_dir), pathlib.Path(out_dir)
    tasks = {}
    for r in ledger.all():
        tasks.setdefault(r["stock_id"], []).append(r)
    have, odd_rows, total = {}, [], 0
    for sid, rows in sorted(tasks.items()):
        bars = {}
        for r in rows:
            if r["status"] != "done":
                continue
            got, odd = synthesize(_load(raw_dir, r), volume_multiplier)
            odd_rows += [{"stock_id": sid, "datetime_tw": t} for t in odd]
            for b in got:
                bars[b["datetime_tw"]] = {"stock_id": sid, **b, "source": SOURCE, "fetched_at": r["fetched_at"]}
        if bars:
            _write(out / "5m" / f"{sid}.csv", COLS, [bars[k] for k in sorted(bars)])
            total += len(bars)
        for k in bars:
            day = have.setdefault((sid, k[:10]), 0)
            have[(sid, k[:10])] = day + 1

    cov, miss, expected, with_data = [], [], 0, 0
    for u in sorted(universe, key=lambda x: x["stock_id"]):
        sid, run = u["stock_id"], None
        for day in calendar:
            if not u["first_date"] <= day <= u["last_date"]:
                continue
            expected += 1
            n = have.get((sid, day), 0)
            with_data += n > 0
            reason = ""
            if n == 0:
                task = next((r for r in tasks.get(sid, []) if r["start"] <= day <= r["end"]), None)
                if task is None:
                    reason = "not_planned"
                elif task["status"] != "done":
                    reason = {"failed": "fetch_failed"}.get(task["status"], task["status"])
                elif any(a <= day <= b for a, b in KNOWN_GAPS):
                    reason = "known_gap_no_source_bars"
                else:
                    reason = "source_no_bars"
            cov.append({"stock_id": sid, "market": u["market"], "date": day, "bars": n,
                        "grid_bars": len(GRID), "status": "has_data" if n else reason})
            if reason and run and run["reason"] == reason:
                run["end"], run["trading_days"] = day, run["trading_days"] + 1
            else:
                run = {"stock_id": sid, "start": day, "end": day, "trading_days": 1, "reason": reason} if reason else None
                if run:
                    miss.append(run)
    _write(out / "symbol_day_coverage.csv", ["stock_id", "market", "date", "bars", "grid_bars", "status"], cov)
    _write(out / "missing_periods.csv", ["stock_id", "start", "end", "trading_days", "reason"], miss)
    _write(out / "off_grid_minutes.csv", ["stock_id", "datetime_tw"], odd_rows)
    summary = {"expected_symbol_days": expected, "symbol_days_with_data": with_data,
               "rows_5m": total, "off_grid_minutes": len(odd_rows), "task_status": ledger.counts(),
               "calendar_days": len(calendar), "volume_multiplier": volume_multiplier}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    sums = []
    for p in sorted(out.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS.txt":
            sums.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(out).as_posix()}")
    (out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
    return summary
