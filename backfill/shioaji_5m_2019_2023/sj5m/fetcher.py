"""抓取迴圈：配額保護、盤中避讓、指數退避、原始分片 SHA256。只呼叫查詢 API。

重要：永豐流量超額時 kbars 回「空值」而不是錯誤，所以空回應一定要再查 usage() 才能記為完成。
"""
import datetime as dt
import gzip
import hashlib
import json
import pathlib
import time
from zoneinfo import ZoneInfo

FIELDS = ("ts", "Open", "High", "Low", "Close", "Volume", "Amount")


def taipei_now():
    return dt.datetime.now(ZoneInfo("Asia/Taipei")).replace(tzinfo=None)


def in_market_hours(t):
    """平日 08:30～14:00 不抓：正式線即時行情共用同一帳號的連線與流量。"""
    return t.weekday() < 5 and dt.time(8, 30) <= t.time() < dt.time(14, 0)


def to_dict(kbars):
    if isinstance(kbars, dict):
        return {k: list(kbars.get(k, [])) for k in FIELDS}
    return {k: list(getattr(kbars, k)) for k in FIELDS}


def scrub(text, secrets):
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text[:300]


class Fetcher:
    def __init__(self, api, ledger, raw_dir, contract_of, sleep=time.sleep, now=taipei_now,
                 reserve_bytes=150_000_000, budget_bytes=None, max_retries=5,
                 max_quota_waits=200, quota_wait_s=1800, min_interval_s=0.3, secrets=(), log=print, max_consecutive_failures=20,
                 stop_in_market_hours=False, on_saved=None):
        self.api, self.ledger, self.raw = api, ledger, pathlib.Path(raw_dir)
        self.contract_of, self.sleep, self.now, self.log = contract_of, sleep, now, log
        self.reserve, self.budget = reserve_bytes, budget_bytes
        self.max_retries, self.max_quota_waits = max_retries, max_quota_waits
        self.quota_wait_s, self.min_interval, self.secrets = quota_wait_s, min_interval_s, secrets
        self.spent, self.spent_day = 0, None
        self.stop_in_market, self.on_saved, self.stopped = stop_in_market_hours, on_saved, None
        self.max_consecutive, self.consecutive = max_consecutive_failures, 0

    def _quota_day(self):
        return (self.now() - dt.timedelta(hours=8)).date()  # 流量 08:00 重置

    def _blocked(self):
        if self._quota_day() != self.spent_day:
            self.spent_day, self.spent = self._quota_day(), 0
        if self.budget is not None and self.spent >= self.budget:
            return True
        return self.api.usage().remaining_bytes <= self.reserve

    def _wait_until_clear(self, row):
        """等到非盤中且有流量。回 False 表示放棄（本列記 quota_exceeded，下次續抓）。"""
        waits = 0
        while True:
            if in_market_hours(self.now()):
                if self.stop_in_market:
                    self.stopped = "market_hours"
                    return False
                t = self.now()
                self.sleep((t.replace(hour=14, minute=0, second=0, microsecond=0) - t).total_seconds())
                continue
            if not self._blocked():
                return True
            if waits >= self.max_quota_waits:
                self.ledger.mark(row, "quota_exceeded")
                self.stopped = "quota"
                return False
            waits += 1
            self.log(f"流量達保留門檻，休眠 {self.quota_wait_s} 秒後再查")
            self.sleep(self.quota_wait_s)

    def _adopt(self, row):
        """分片已在（例如進度檔遺失）就直接認列，不重抓、不覆寫。壞檔才重抓。"""
        name = f"{row['stock_id']}/{row['start']}_{row['end']}.json.gz"
        path = self.raw / name
        if not path.exists():
            return False
        try:
            blob = path.read_bytes()
            data = json.loads(gzip.decompress(blob))
        except (OSError, ValueError, EOFError):
            return False
        self.ledger.mark(row, "done", rows=len(data["ts"]), shard=name, sha256=hashlib.sha256(blob).hexdigest(),
                         fetched_at=data.get("fetched_at", ""))
        return True

    def _one(self, row):
        if self._adopt(row):
            return True
        attempt = 0
        while True:
            if not self._wait_until_clear(row):
                return False
            try:
                before = self.api.usage().bytes
                data = to_dict(self.api.kbars(self.contract_of(row["stock_id"], row["market"]),
                                              start=row["start"], end=row["end"], timeout=60000))
                used = self.api.usage()
                self.spent += max(0, used.bytes - before)
                if not data["ts"] and used.remaining_bytes <= 0:
                    self.ledger.mark(row, "quota_exceeded")
                    continue  # 回到等待；空值不代表沒資料
                self._save(row, data)
                self.consecutive = 0
                return True
            except Exception as ex:  # noqa: BLE001
                attempt += 1
                msg = scrub(f"{type(ex).__name__}: {ex}", self.secrets)
                if attempt >= self.max_retries:
                    self.ledger.mark(row, "failed", error=msg)
                    self.consecutive += 1
                    if self.consecutive >= self.max_consecutive:
                        self.log("連續失敗過多（可能連線失效），停止；重跑即可續抓")
                        self.stopped = "errors"
                        return False
                    return True
                self.sleep(2 ** attempt)

    def _save(self, row, data):
        name = f"{row['stock_id']}/{row['start']}_{row['end']}.json.gz"
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        fetched = self.now().strftime("%Y-%m-%d %H:%M:%S")
        blob = gzip.compress(json.dumps({**data, "fetched_at": fetched}).encode(), mtime=0)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        tmp.replace(path)
        self.ledger.mark(row, "done", rows=len(data["ts"]), shard=name,
                         sha256=hashlib.sha256(blob).hexdigest(),
                         fetched_at=fetched)

    def run(self):
        for row in self.ledger.todo():
            if not self._one(row):
                break
            if self.on_saved:
                self.on_saved()
            self.sleep(self.min_interval)
        return self.ledger.counts()
