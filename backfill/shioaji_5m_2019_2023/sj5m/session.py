"""一次「按下執行」的工作（給 Colab 用）：續抓 → 發佈抓完的股票 → 寫當次稽核。

home（雲端硬碟）：raw/ 分片、5m/ 成品、reports/<時間>/ 稽核、state/ 進度檔。
local（暫存機）：SQLite 進度帳在本機操作，定期整檔複製回 home（直接在雲端硬碟上跑 SQLite 容易壞）。
分片與成品只新建、不覆寫。
"""
import csv
import gzip
import hashlib
import io
import json
import pathlib
import shutil
import time

from .audit import COLS, KNOWN_GAPS, SOURCE, _load, _write
from .fetcher import Fetcher, taipei_now
from .ledger import Ledger, windows
from .synth import GRID, synthesize


def _publish(rows, raw, out, sid, multiplier):
    bars = {}
    for r in rows:
        for b in synthesize(_load(raw, r), multiplier)[0]:
            bars[b["datetime_tw"]] = {"stock_id": sid, **b, "source": SOURCE, "fetched_at": r["fetched_at"]}
    buf = io.StringIO()
    w = csv.DictWriter(buf, COLS, lineterminator="\n")
    w.writeheader()
    w.writerows(bars[k] for k in sorted(bars))
    blob = gzip.compress(buf.getvalue().encode("utf-8"), mtime=0)
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / f"{sid}.tmp"
    tmp.write_bytes(blob)
    tmp.replace(out / f"{sid}.csv.gz")
    (out / f"{sid}.csv.gz.sha256").write_text(f"{hashlib.sha256(blob).hexdigest()}  {sid}.csv.gz\n")


def _days(path):
    counts = {}
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            day = r["datetime_tw"][:10]
            counts[day] = counts.get(day, 0) + 1
    return counts


def _audit(home, universe, new_ids, summary, stamp):
    """每次只稽核「這次新完成」的股票，寫進新的時間資料夾。交易日曆＝歷次已完成股票有資料日的聯集。"""
    cal_path = home / "state" / "calendar.txt"
    cal = set(cal_path.read_text().split()) if cal_path.exists() else set()
    counts = {sid: _days(home / "5m" / f"{sid}.csv.gz") for sid in new_ids}
    for c in counts.values():
        cal.update(c)
    cal_path.write_text("\n".join(sorted(cal)))
    cov, miss = [], []
    for u in universe:
        sid = u["stock_id"]
        if sid not in counts:
            continue
        run = None
        for day in sorted(cal):
            if not u["first_date"] <= day <= u["last_date"]:
                continue
            n = counts[sid].get(day, 0)
            reason = "" if n else ("known_gap_no_source_bars" if any(a <= day <= b for a, b in KNOWN_GAPS)
                                   else "source_no_bars")
            cov.append({"stock_id": sid, "market": u["market"], "date": day, "bars": n,
                        "grid_bars": len(GRID), "status": reason or "has_data"})
            if reason and run and run["reason"] == reason:
                run["end"], run["trading_days"] = day, run["trading_days"] + 1
            else:
                run = {"stock_id": sid, "start": day, "end": day, "trading_days": 1, "reason": reason} if reason else None
                if run:
                    miss.append(run)
    rep = home / "reports" / stamp
    _write(rep / "symbol_day_coverage.csv", ["stock_id", "market", "date", "bars", "grid_bars", "status"], cov)
    _write(rep / "missing_periods.csv", ["stock_id", "start", "end", "trading_days", "reason"], miss)
    summary.update(audited_stocks=len(new_ids), audited_symbol_days=len(cov),
                   audited_symbol_days_with_data=sum(1 for c in cov if c["bars"]))
    (rep / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in sorted(rep.iterdir())]
    lines += [(home / "5m" / f"{sid}.csv.gz.sha256").read_text().strip().replace("  ", "  ../../5m/")
              for sid in sorted(new_ids)]
    (rep / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_session(api, universe, home, local, contract_of, multiplier, sleep=time.sleep, now=taipei_now,
                reserve_bytes=200_000_000, budget_bytes=300_000_000, secrets=(), log=print, on_checkpoint=None):
    home, local = pathlib.Path(home), pathlib.Path(local)
    state, raw = home / "state", home / "raw"
    for d in (state, raw, local):
        d.mkdir(parents=True, exist_ok=True)
    db, backup = local / "ledger.sqlite", state / "ledger.sqlite"
    if backup.exists():
        shutil.copyfile(backup, db)
    book = Ledger(db)
    order = sorted(universe, key=lambda u: (u["stock_id"] != "2330", u["stock_id"]))  # 2330 先抓，交易日曆最完整
    for u in order:
        book.add(u["stock_id"], u["market"], windows(u["first_date"], u["last_date"]))
    saved = [0]

    def checkpoint():
        saved[0] += 1
        if saved[0] % 50 == 0:
            shutil.copyfile(db, backup)
            log(f"進度：{book.counts()}")
            if on_checkpoint:
                on_checkpoint()

    f = Fetcher(api, book, raw, contract_of, sleep=sleep, now=now, secrets=secrets, log=log,
                reserve_bytes=reserve_bytes, budget_bytes=budget_bytes, max_quota_waits=0,
                stop_in_market_hours=True, on_saved=checkpoint)
    try:
        f.run()
    finally:
        shutil.copyfile(db, backup)
    by_stock = {}
    for r in book.all():
        by_stock.setdefault(r["stock_id"], []).append(r)
    done = [sid for sid, rows in by_stock.items() if all(r["status"] == "done" for r in rows)]
    audited_path = state / "audited.txt"
    audited = set(audited_path.read_text().split()) if audited_path.exists() else set()
    for sid in done:
        if not (home / "5m" / f"{sid}.csv.gz.sha256").exists():
            _publish(by_stock[sid], raw, home / "5m", sid, multiplier)
    new_ids = sorted(set(done) - audited, key=lambda s: (s != "2330", s))
    summary = {"stopped": f.stopped, "stocks_total": len(by_stock), "stocks_done": len(done),
               "tasks_left": len(book.todo()), "task_status": book.counts()}
    if f.stopped != "market_hours":
        _audit(home, universe, new_ids, summary, now().strftime("%Y%m%d_%H%M%S"))
        audited_path.write_text("\n".join(sorted(audited | set(new_ids))))
    book.close()
    return summary
