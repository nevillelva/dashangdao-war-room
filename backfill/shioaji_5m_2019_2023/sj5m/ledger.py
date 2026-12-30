"""斷點續傳進度帳（SQLite）。狀態：pending / done / failed / quota_exceeded。"""
import datetime as dt
import sqlite3

# 回補區間上限：2023-05-23 起由 Fugle 接手，任何情況都不抓
LAST_DAY = "2023-05-22"
FIRST_DAY = "2019-01-02"
MAX_DAYS = 30  # 永豐官方：單次查詢不得超過 30 天


def windows(start, end):
    """切成不超過 30 天的連續查詢區間。"""
    s, e = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    if e > dt.date.fromisoformat(LAST_DAY) or s < dt.date.fromisoformat(FIRST_DAY):
        raise ValueError(f"區間必須落在 {FIRST_DAY}～{LAST_DAY}")
    out = []
    while s <= e:
        b = min(e, s + dt.timedelta(days=MAX_DAYS - 1))
        out.append((s.isoformat(), b.isoformat()))
        s = b + dt.timedelta(days=1)
    return out


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS task(
            stock_id TEXT, market TEXT, start TEXT, end TEXT, status TEXT DEFAULT 'pending',
            rows INTEGER, shard TEXT, sha256 TEXT, fetched_at TEXT, error TEXT,
            PRIMARY KEY(stock_id, start, end))""")
        self.db.commit()

    def add(self, stock_id, market, wins):
        self.db.executemany("INSERT OR IGNORE INTO task(stock_id,market,start,end) VALUES(?,?,?,?)",
                            [(stock_id, market, a, b) for a, b in wins])
        self.db.commit()

    def all(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM task ORDER BY stock_id,start")]

    def todo(self):
        # 有失敗段落的股票整檔排最後（才不會一直卡住其他股票）；2330 先抓，交易日曆最完整
        rows = self.all()
        bad = {r["stock_id"] for r in rows if r["status"] == "failed"}
        return sorted((r for r in rows if r["status"] != "done"),
                      key=lambda r: (r["stock_id"] in bad, r["stock_id"] != "2330", r["stock_id"], r["start"]))

    def mark(self, row, status, **fields):
        fields["status"] = status
        fields.setdefault("error", None)
        sets = ",".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE task SET {sets} WHERE stock_id=? AND start=? AND end=?",
                        [*fields.values(), row["stock_id"], row["start"], row["end"]])
        self.db.commit()

    def counts(self):
        return {r[0]: r[1] for r in self.db.execute("SELECT status,COUNT(*) FROM task GROUP BY status")}

    def close(self):
        self.db.close()
