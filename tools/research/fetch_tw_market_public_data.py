#!/usr/bin/env python3
"""R40 research-only：台股公開資料蒐集工具（TWSE / TPEX，A/B 類）。

* 只做研究用 staging 輸出，不連 Supabase / Storage / 券商 / 交易服務。
* 只用標準函式庫（urllib），低頻率、有 timeout、有限次重試與退避。
* 403/407 → SOURCE_BLOCKED（不重試、不繞過）；429/5xx/timeout → HTTP_ERROR；
  空回應/欄位改名/驗證不過 → DATA_INVALID。任何一項皆非零退出。
* 先寫臨時檔、驗證後以 os.replace 原子發布；失敗不覆蓋既有有效檔。
* 每個來源保存 URL、參數、擷取時間、HTTP status、回應 SHA-256、授權頁、欄位映射版本。
* 「目前快照」永遠 is_pit=false；PIT 完整性預設 false；缺 flag_date 時研究資格 BLOCKED。

Exit code：0 OK / 2 SOURCE_BLOCKED / 3 DATA_INVALID(含空資料、來源未識別) /
           4 HTTP_ERROR / 5 PUBLISH_LOCKED / 64 USAGE
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

MAPPING_VERSION = "r40-map-1"
TZ_TAIPEI = dt.timezone(dt.timedelta(hours=8))
USER_AGENT = "war-room-research/R40 (public-data; low-frequency; research-only)"
LICENSE_URL = "https://data.gov.tw/license"

EXIT = {"OK": 0, "SOURCE_BLOCKED": 2, "DATA_INVALID": 3, "HTTP_ERROR": 4,
        "PUBLISH_LOCKED": 5, "USAGE": 64}
_PRIORITY = ["SOURCE_BLOCKED", "HTTP_ERROR", "DATA_INVALID", "PUBLISH_LOCKED"]


# ───────────────────────── 例外 ─────────────────────────
class SourceError(Exception):
    def __init__(self, kind, msg, status=None, url=None):
        super().__init__(msg)
        self.kind, self.status, self.url = kind, status, url


class DataInvalid(Exception):
    pass


class PublishLocked(Exception):
    pass


# ───────────────────────── 日期 / 時區 ─────────────────────────
def parse_date(s) -> dt.date:
    """接受 YYYYMMDD、YYYY-MM-DD、YYYY/MM/DD、民國 115/12/18、1151218。其餘一律 ValueError。"""
    if isinstance(s, dt.date):
        return s
    t = str(s).strip().replace("－", "-")
    if re.fullmatch(r"\d{8}", t):
        y, m, d = int(t[:4]), int(t[4:6]), int(t[6:])
    elif re.fullmatch(r"\d{7}", t):
        y, m, d = int(t[:3]) + 1911, int(t[3:5]), int(t[5:])
    else:
        mt = re.fullmatch(r"(\d{2,4})[-/.](\d{1,2})[-/.](\d{1,2})", t)
        if not mt:
            raise ValueError(f"unparseable date: {s!r}")
        y, m, d = int(mt.group(1)), int(mt.group(2)), int(mt.group(3))
        if len(mt.group(1)) <= 3:
            y += 1911
    return dt.date(y, m, d)


def roc_str(d: dt.date, with_day=True) -> str:
    return f"{d.year - 1911}/{d.month:02d}/{d.day:02d}" if with_day else f"{d.year - 1911}/{d.month:02d}"


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp(t: dt.datetime) -> Dict[str, str]:
    return {"utc": t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "taipei": t.astimezone(TZ_TAIPEI).strftime("%Y-%m-%dT%H:%M:%S+08:00")}


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ───────────────────────── 數值 ─────────────────────────
_NULLS = {"", "--", "---", "----", "X", "-", "N/A", "null", "None"}


def to_num(v):
    """None 代表缺值；nan/inf 原樣保留讓品質檢查抓出。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace(",", "")
    if t in _NULLS:
        return None
    try:
        return float(t)
    except ValueError:
        raise DataInvalid(f"non-numeric value: {v!r}")


# ───────────────────────── 原子檔案 / 發布鎖 ─────────────────────────
def atomic_write(path: str, data: bytes) -> None:
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class PublishLock:
    """O_CREAT|O_EXCL 跨程序鎖；已存在就拒絕，不刪除、不覆寫。"""

    def __init__(self, out_dir: str, name: str):
        self.path = os.path.join(out_dir, f".publish_{name}.lock")
        self.fd = None

    def acquire(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        try:
            self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            raise PublishLocked(f"publish lock held: {self.path}")
        os.write(self.fd, json.dumps({"pid": os.getpid(), "utc": stamp(now_utc())["utc"]}).encode())
        return self

    def release(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *a):
        self.release()


# ───────────────────────── HTTP ─────────────────────────
def _is_loopback(url: str) -> bool:
    h = urllib.parse.urlparse(url).hostname or ""
    return h in ("127.0.0.1", "localhost", "::1")


def http_get(url: str, timeout: float) -> Tuple[int, Dict[str, str], bytes]:
    handlers = [urllib.request.ProxyHandler({})] if _is_loopback(url) else []
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,*/*"})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read() or b""
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise SourceError("TIMEOUT", f"timeout: {reason}", url=url)
        txt = str(reason)
        if "403" in txt or "407" in txt:  # proxy CONNECT 被政策拒絕
            raise SourceError("BLOCKED", f"network policy refused: {txt[:300]}", status=403, url=url)
        raise SourceError("NETWORK", f"network error: {txt[:300]}", url=url)
    except (socket.timeout, TimeoutError) as e:
        raise SourceError("TIMEOUT", f"timeout: {e}", url=url)
    except OSError as e:
        raise SourceError("NETWORK", f"os error: {str(e)[:300]}", url=url)


class Fetcher:
    def __init__(self, out_dir, timeout=20.0, retries=3, backoff=1.0, sleep=time.sleep,
                 url_rewrite: Optional[Callable[[str], str]] = None, getter=http_get, clock=now_utc):
        self.out_dir, self.timeout, self.retries, self.backoff = out_dir, timeout, retries, backoff
        self.sleep, self.url_rewrite, self.getter, self.clock = sleep, url_rewrite, getter, clock
        self.requests = 0

    def _log(self, rec):
        os.makedirs(os.path.join(self.out_dir, "evidence"), exist_ok=True)
        with open(os.path.join(self.out_dir, "evidence", "attempts.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def get(self, source_id: str, key: str, url: str, params: dict):
        """回傳 (status, body, fetched_at)。失敗拋 SourceError / DataInvalid。"""
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        real = self.url_rewrite(full) if self.url_rewrite else full
        last = None
        for attempt in range(self.retries + 1):
            t = self.clock()
            self.requests += 1
            rec = {"source": source_id, "key": key, "url": full, "params": params,
                   "attempt": attempt, "fetched_at": stamp(t)}
            try:
                status, _hdr, body = self.getter(real, self.timeout)
            except SourceError as e:
                rec.update(status=e.status, error_kind=e.kind, error=str(e)[:500])
                self._log(rec)
                if e.kind == "BLOCKED":
                    raise
                last = e
            else:
                rec.update(status=status, bytes=len(body), sha256=sha256_bytes(body))
                self._log(rec)
                if status in (403, 407):
                    raise SourceError("BLOCKED", f"HTTP {status}", status=status, url=full)
                if status == 429 or status >= 500:
                    last = SourceError("HTTP", f"HTTP {status}", status=status, url=full)
                elif status != 200:
                    raise SourceError("HTTP", f"HTTP {status}", status=status, url=full)
                else:
                    if not body.strip():
                        raise DataInvalid("EMPTY_RESPONSE")
                    return status, body, t
            if attempt < self.retries:
                self.sleep(self.backoff * (2 ** attempt))
        raise SourceError(last.kind if last else "HTTP", str(last), status=getattr(last, "status", None), url=full)


# ───────────────────────── 欄位映射 / 解析 ─────────────────────────
def _load_json(body: bytes):
    try:
        return json.loads(body.decode("utf-8-sig"))
    except Exception as e:
        raise DataInvalid(f"not JSON: {e}")


def _tables(j) -> List[dict]:
    if isinstance(j, dict) and isinstance(j.get("tables"), list):
        return [t for t in j["tables"] if isinstance(t, dict) and "fields" in t]
    if isinstance(j, dict) and "fields" in j and "data" in j:
        return [j]
    raise DataInvalid("no table with fields (format changed?)")


def _index_map(fields: List[str], mapping: Dict[str, List[str]], required: Iterable[str]):
    clean = [re.sub(r"\s+|<[^>]+>", "", str(f)) for f in fields]
    idx, missing = {}, []
    for canon, aliases in mapping.items():
        pos = next((clean.index(a) for a in aliases if a in clean), None)
        if pos is None:
            if canon in required:
                missing.append(canon)
        else:
            idx[canon] = pos
    return idx, missing


def _pick_table(tables, mapping, required):
    best_missing = None
    for t in tables:
        idx, missing = _index_map(t["fields"], mapping, required)
        if not missing:
            return t, idx
        best_missing = missing if best_missing is None or len(missing) < len(best_missing) else best_missing
    raise DataInvalid(f"missing required fields: {best_missing}")


def _is_nodata(j) -> bool:
    stat = str(j.get("stat", "")) if isinstance(j, dict) else ""
    return bool(stat) and stat.upper() != "OK" and ("沒有符合" in stat or "查無" in stat or "no data" in stat.lower())


DAILY_MAP = {
    "TWSE": {"symbol": ["證券代號"], "name": ["證券名稱"], "volume_shares": ["成交股數"], "trades": ["成交筆數"],
             "value_twd": ["成交金額"], "open": ["開盤價"], "high": ["最高價"], "low": ["最低價"], "close": ["收盤價"]},
    "TPEX": {"symbol": ["代號"], "name": ["名稱"], "volume_shares": ["成交股數"], "trades": ["成交筆數"],
             "value_twd": ["成交金額(元)", "成交金額"], "open": ["開盤"], "high": ["最高"], "low": ["最低"], "close": ["收盤"]},
}
DAILY_REQ = ["symbol", "volume_shares", "value_twd", "open", "high", "low", "close"]
INDEX_MAP = {
    "TWSE": {"date": ["日期"], "open": ["開盤指數"], "high": ["最高指數"], "low": ["最低指數"], "close": ["收盤指數"]},
    "TPEX": {"date": ["日期"], "open": ["開市", "開盤"], "high": ["最高"], "low": ["最低"], "close": ["收市", "收盤"]},
}
INDEX_REQ = ["date", "open", "high", "low", "close"]


def parse_daily(market: str):
    def _p(body: bytes, key: str):
        j = _load_json(body)
        if _is_nodata(j):
            return "NO_DATA", []
        if not isinstance(j, dict):
            raise DataInvalid("unexpected JSON root")
        stat = str(j.get("stat", "OK"))
        if stat.upper() != "OK":
            raise DataInvalid(f"stat={stat[:80]}")
        echo = j.get("date")
        if echo and parse_date(echo).isoformat() != key:
            raise DataInvalid(f"date echo mismatch: {echo} != {key}")
        tables = _tables(j)
        if all(not t.get("data") for t in tables):
            return "NO_DATA", []
        t, idx = _pick_table([t for t in tables if t.get("data")], DAILY_MAP[market], DAILY_REQ)
        rows = []
        for r in t["data"]:
            g = lambda c: (r[idx[c]] if c in idx and idx[c] < len(r) else None)
            sym = str(g("symbol") or "").strip()
            if not sym:
                raise DataInvalid("blank symbol")
            rows.append({"market": market, "date": key, "symbol": sym, "name": str(g("name") or "").strip(),
                         "volume_shares": to_num(g("volume_shares")), "trades": to_num(g("trades")),
                         "value_twd": to_num(g("value_twd")), "open": to_num(g("open")), "high": to_num(g("high")),
                         "low": to_num(g("low")), "close": to_num(g("close"))})
        return "DATA", rows
    return _p


def parse_index(market: str):
    def _p(body: bytes, key: str):  # key = YYYY-MM
        j = _load_json(body)
        if _is_nodata(j):
            return "NO_DATA", []
        stat = str(j.get("stat", "OK")) if isinstance(j, dict) else "OK"
        if stat.upper() != "OK":
            raise DataInvalid(f"stat={stat[:80]}")
        t, idx = _pick_table(_tables(j), INDEX_MAP[market], INDEX_REQ)
        rows = []
        for r in t.get("data") or []:
            d = parse_date(r[idx["date"]])
            if d.strftime("%Y-%m") != key:
                raise DataInvalid(f"row date {d} outside month {key}")
            rows.append({"market": market, "date": d.isoformat(), **{c: to_num(r[idx[c]]) for c in ("open", "high", "low", "close")}})
        return ("DATA", rows) if rows else ("NO_DATA", [])
    return _p


SNAP_MAP = {"symbol": ["公司代號", "SecuritiesCompanyCode", "Code"], "name": ["公司簡稱", "公司名稱", "CompanyName", "Name"],
            "industry": ["產業別", "SecuritiesIndustryCode", "Industry"],
            "listed_date": ["上市日期", "上櫃日期", "掛牌日期", "DateOfListing"], "snapshot_date": ["出表日期", "Date"]}


def _pick(rec: dict, aliases):
    for a in aliases:
        if a in rec:
            return rec[a]
    return None


def parse_snapshot(market: str):
    def _p(body: bytes, key: str):
        j = _load_json(body)
        if not isinstance(j, list) or not j:
            raise DataInvalid("snapshot must be a non-empty JSON list")
        rows = []
        for rec in j:
            if not isinstance(rec, dict):
                raise DataInvalid("snapshot row not object")
            sym, name = _pick(rec, SNAP_MAP["symbol"]), _pick(rec, SNAP_MAP["name"])
            if sym is None or name is None:
                raise DataInvalid("snapshot missing symbol/name field (format changed?)")
            ld = _pick(rec, SNAP_MAP["listed_date"])
            sd = _pick(rec, SNAP_MAP["snapshot_date"])
            rows.append({"market": market, "symbol": str(sym).strip(), "name": str(name).strip(),
                         "industry": str(_pick(rec, SNAP_MAP["industry"]) or "").strip(),
                         "listed_date": parse_date(ld).isoformat() if ld not in (None, "") else "",
                         "snapshot_date": parse_date(sd).isoformat() if sd not in (None, "") else "",
                         "is_pit": "false"})
        return "DATA", rows
    return _p


_PERIOD = re.compile(r"(\d{7}|\d{2,3}/\d{1,2}/\d{1,2})\s*[~～－-]\s*(\d{7}|\d{2,3}/\d{1,2}/\d{1,2})")
DISP_MAP = {"announcement_date": ["公布日期", "Date", "ReleaseDate"], "symbol": ["證券代號", "SecuritiesCompanyCode", "Code", "代號"],
            "name": ["證券名稱", "CompanyName", "Name", "名稱"], "period": ["處置起迄時間", "DispositionPeriod", "處置期間"],
            "no": ["編號", "Number"]}
DELIST_MAP = {"symbol": ["公司代號", "Code", "代號"], "name": ["公司名稱", "公司簡稱", "Name"],
              "effective_from": ["終止上市日期", "終止上櫃日期", "DelistingDate"], "announcement_date": ["公告日期", "Date"]}


def parse_event_list(kind: str, market: str):
    def _p(body: bytes, key: str):
        j = _load_json(body)
        if not isinstance(j, list):
            raise DataInvalid("event source must be JSON list")
        if not j:
            return "NO_DATA", []
        rows = []
        for rec in j:
            if kind == "disposition":
                sym, ann, per = (_pick(rec, DISP_MAP[k]) for k in ("symbol", "announcement_date", "period"))
                if sym is None or per is None:
                    raise DataInvalid("disposition missing symbol/period field (format changed?)")
                m = _PERIOD.search(str(per))
                rows.append({"symbol": str(sym).strip(), "market": market, "event_type": "DISPOSITION",
                             "effective_from": parse_date(m.group(1)).isoformat() if m else "",
                             "effective_to": parse_date(m.group(2)).isoformat() if m else "",
                             "announcement_date": parse_date(ann).isoformat() if ann not in (None, "") else "",
                             "source_record_id": f"{str(sym).strip()}|{ann}|{per}"})
            else:  # delisting
                sym, ef = _pick(rec, DELIST_MAP["symbol"]), _pick(rec, DELIST_MAP["effective_from"])
                if sym is None:
                    raise DataInvalid("delisting missing symbol field (format changed?)")
                ann = _pick(rec, DELIST_MAP["announcement_date"])
                rows.append({"symbol": str(sym).strip(), "market": market, "event_type": "DELISTED",
                             "effective_from": parse_date(ef).isoformat() if ef not in (None, "") else "",
                             "effective_to": "",
                             "announcement_date": parse_date(ann).isoformat() if ann not in (None, "") else "",
                             "source_record_id": f"{str(sym).strip()}|{ef}"})
        return "DATA", rows
    return _p


# ───────────────────────── 來源註冊 ─────────────────────────
@dataclass
class Source:
    id: str
    market: str
    group: str                 # staging 檔名前綴
    kind: str                  # daily | monthly | snapshot | events
    url: Optional[str]         # None = 來源尚未識別（不猜）
    params_fn: Callable[[str], dict]
    parser: Optional[Callable]
    endpoint_verified_live: bool = False
    note: str = ""
    license_url: str = LICENSE_URL


def _d_twse(k): return {"date": k.replace("-", ""), "type": "ALLBUT0999", "response": "json"}
def _d_tpex(k): return {"l": "zh-tw", "d": roc_str(parse_date(k)), "o": "json"}
def _i_twse(k): return {"date": k.replace("-", "") + "01", "response": "json"}
def _i_tpex(k): return {"l": "zh-tw", "d": roc_str(parse_date(k + "-01"), with_day=False), "o": "json"}
_none = lambda k: {}

SOURCES: Dict[str, Source] = {s.id: s for s in [
    Source("twse_daily", "TWSE", "daily_twse", "daily", "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX", _d_twse, parse_daily("TWSE")),
    Source("tpex_daily", "TPEX", "daily_tpex", "daily", "https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php", _d_tpex, parse_daily("TPEX")),
    Source("twse_index", "TWSE", "market_twse", "monthly", "https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST", _i_twse, parse_index("TWSE")),
    Source("tpex_index", "TPEX", "market_tpex", "monthly", "https://www.tpex.org.tw/web/stock/aftertrading/index_summary/summary_result.php", _i_tpex, parse_index("TPEX")),
    Source("twse_listed_current", "TWSE", "listed_current", "snapshot", "https://openapi.twse.com.tw/v1/opendata/t187ap03_L", _none, parse_snapshot("TWSE")),
    Source("tpex_otc_current", "TPEX", "otc_current", "snapshot", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O", _none, parse_snapshot("TPEX")),
    Source("twse_disposition", "TWSE", "disposition_events", "events", "https://openapi.twse.com.tw/v1/announcement/punish", _none, parse_event_list("disposition", "TWSE"),
           note="OpenAPI 僅提供近期公告（非完整歷史）"),
    Source("tpex_disposition", "TPEX", "disposition_events", "events", "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information", _none, parse_event_list("disposition", "TPEX"),
           note="OpenAPI 僅提供近期公告（非完整歷史）"),
    Source("twse_delisting", "TWSE", "delisting_events", "events", "https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml", _none, parse_event_list("delisting", "TWSE")),
    Source("tpex_delisting", "TPEX", "delisting_events", "events", None, _none, None, note="TPEX 終止上櫃端點尚未識別，不猜測"),
    Source("twse_altered_trading", "TWSE", "altered_trading_events", "events", None, _none, None, note="變更交易端點尚未識別，不猜測"),
    Source("tpex_altered_trading", "TPEX", "altered_trading_events", "events", None, _none, None, note="變更交易端點尚未識別，不猜測"),
]}

STAGING_NAMES = {"daily_twse": "daily_twse_staging.csv", "daily_tpex": "daily_tpex_staging.csv",
                 "market_twse": "market_twse_staging.csv", "market_tpex": "market_tpex_staging.csv",
                 "listed_current": "listed_current_staging.csv", "otc_current": "otc_current_staging.csv",
                 "disposition_events": "disposition_events_staging.csv", "delisting_events": "delisting_events_staging.csv",
                 "altered_trading_events": "altered_trading_events_staging.csv"}
COLUMNS = {
    "daily": ["market", "date", "symbol", "name", "volume_shares", "trades", "value_twd", "open", "high", "low", "close", "source_sha256"],
    "monthly": ["market", "date", "open", "high", "low", "close", "source_sha256"],
    "snapshot": ["market", "symbol", "name", "industry", "listed_date", "snapshot_date", "is_pit", "fetched_at", "source_sha256"],
    "events": ["symbol", "market", "event_type", "effective_from", "effective_to", "announcement_date", "source_url",
               "source_record_id", "fetched_at", "source_sha256", "flag_date_missing"],
}


# ───────────────────────── 鍵展開 ─────────────────────────
def keys_for(src: Source, start: dt.date, end: dt.date, today: Optional[dt.date] = None) -> List[str]:
    if end < start:
        raise ValueError("end < start")
    if src.kind == "daily":
        out, d = [], start
        while d <= end:
            if d.weekday() < 5:
                out.append(d.isoformat())
            d += dt.timedelta(days=1)
        return out
    if src.kind == "monthly":
        out, y, m = [], start.year, start.month
        while (y, m) <= (end.year, end.month):
            out.append(f"{y:04d}-{m:02d}")
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out
    return [(today or now_utc().astimezone(TZ_TAIPEI).date()).isoformat()]  # snapshot/events：只代表「抓取當日」


# ───────────────────────── 原始證據儲存 / resume ─────────────────────────
def _raw_paths(out_dir, sid, key):
    base = os.path.join(out_dir, "raw", sid, key)
    return base + ".raw", base + ".meta.json"


def load_valid_raw(out_dir, src: Source, key):
    """只在 meta.validated 且 SHA-256 與內容一致時才視為可 resume；否則回傳 None（重抓）。"""
    rp, mp = _raw_paths(out_dir, src.id, key)
    try:
        with open(mp, encoding="utf-8") as fm:
            meta = json.load(fm)
        with open(rp, "rb") as fr:
            body = fr.read()
    except (OSError, ValueError):
        return None
    if not meta.get("validated") or meta.get("sha256") != sha256_bytes(body) or meta.get("mapping_version") != MAPPING_VERSION:
        return None
    return meta, body


@dataclass
class SourceRun:
    source: str
    status: str = "OK"            # OK | SOURCE_BLOCKED | HTTP_ERROR | DATA_INVALID | SOURCE_NOT_IDENTIFIED
    keys_total: int = 0
    keys_data: List[str] = field(default_factory=list)
    keys_no_data: List[str] = field(default_factory=list)
    keys_resumed: List[str] = field(default_factory=list)
    keys_failed: List[str] = field(default_factory=list)
    keys_not_attempted: List[str] = field(default_factory=list)
    error: str = ""
    endpoint: Optional[str] = None


def run_source(src: Source, keys: List[str], f: Fetcher, out_dir: str) -> SourceRun:
    r = SourceRun(src.id, keys_total=len(keys), endpoint=src.url)
    if src.url is None or src.parser is None:
        r.status, r.error, r.keys_not_attempted = "SOURCE_NOT_IDENTIFIED", src.note, list(keys)
        return r
    for i, key in enumerate(keys):
        cached = load_valid_raw(out_dir, src, key)
        if cached:
            (r.keys_data if cached[0]["outcome"] == "DATA" else r.keys_no_data).append(key)
            r.keys_resumed.append(key)
            continue
        params = src.params_fn(key)
        body = None
        try:
            status, body, t = f.get(src.id, key, src.url, params)
            outcome, rows = src.parser(body, key)
        except SourceError as e:
            r.status = "SOURCE_BLOCKED" if e.kind == "BLOCKED" else "HTTP_ERROR"
            r.error, r.keys_failed = f"{e.kind}: {e}"[:500], [key]
            r.keys_not_attempted = keys[i + 1:]
            return r
        except (DataInvalid, ValueError) as e:
            r.status, r.error, r.keys_failed = "DATA_INVALID", f"{e}"[:500], [key]
            r.keys_not_attempted = keys[i + 1:]
            try:  # 被退回的原始回應只放 evidence/rejected，不進 raw/，不能被 resume 誤用
                if body:
                    atomic_write(os.path.join(out_dir, "evidence", "rejected", f"{src.id}_{key}.raw"), body)
            except Exception:
                pass
            return r
        rp, mp = _raw_paths(out_dir, src.id, key)
        atomic_write(rp, body)
        full_url = src.url + ("?" + urllib.parse.urlencode(params) if params else "")
        meta = {"source_id": src.id, "market": src.market, "url": src.url, "full_url": full_url, "params": params,
                "fetched_at": stamp(t), "http_status": status, "sha256": sha256_bytes(body), "bytes": len(body),
                "license_url": src.license_url, "mapping_version": MAPPING_VERSION, "outcome": outcome,
                "validated": True, "endpoint_verified_live": src.endpoint_verified_live}
        atomic_write(mp, json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
        (r.keys_data if outcome == "DATA" else r.keys_no_data).append(key)
    return r


# ───────────────────────── 品質統計 / 驗證 ─────────────────────────
def weekdays(start: dt.date, end: dt.date) -> List[str]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def _bad(x):
    return x is not None and (math.isnan(x) or math.isinf(x))


def quality_stats(rows: List[dict], kind: str, requested: Tuple[str, str], no_data_days: List[str]) -> dict:
    keyf = (lambda r: (r["market"], r["symbol"], r["date"])) if kind == "daily" else (lambda r: (r["market"], r["date"]))
    seen, dup_same, dup_conflict = {}, 0, 0
    for r in rows:
        k = keyf(r)
        if k in seen:
            if {a: b for a, b in seen[k].items() if a != "source_sha256"} == {a: b for a, b in r.items() if a != "source_sha256"}:
                dup_same += 1
            else:
                dup_conflict += 1
        else:
            seen[k] = r
    price_cols = ["open", "high", "low", "close"]
    num_cols = price_cols + (["volume_shares", "trades", "value_twd"] if kind == "daily" else [])
    nulls = nan_inf = nonpos = ohlc_bad = neg = null_with_vol = zero_rows = 0
    vol_by_date: Dict[str, float] = {}
    for r in seen.values():
        for c in num_cols:
            v = r.get(c)
            nulls += v is None
            nan_inf += _bad(v)
        for c in price_cols:
            v = r.get(c)
            nonpos += (v is not None and not _bad(v) and v <= 0)
        for c in ("volume_shares", "trades", "value_twd"):
            v = r.get(c) if kind == "daily" else None
            neg += (v is not None and not _bad(v) and v < 0)
        o, h, l, c_ = (r.get(x) for x in price_cols)
        if None not in (o, h, l, c_) and not any(_bad(x) for x in (o, h, l, c_)):
            if h < max(o, l, c_) or l > min(o, h, c_):
                ohlc_bad += 1
        if kind == "daily":
            vol = r.get("volume_shares")
            if None in (o, h, l, c_) and (vol or 0) > 0:
                null_with_vol += 1
            vol_by_date[r["date"]] = vol_by_date.get(r["date"], 0) + (vol if vol and not _bad(vol) else 0)
            zero_rows += (vol == 0)
    dates = sorted({r["date"] for r in seen.values()})
    start, end = parse_date(requested[0]), parse_date(requested[1])
    expected = set(weekdays(start, end)) if kind == "daily" else None
    missing = sorted(expected - set(dates) - set(no_data_days)) if expected is not None else []
    return {"rows": len(seen), "rows_raw": len(rows), "date_min": dates[0] if dates else None, "date_max": dates[-1] if dates else None,
            "dates": len(dates), "symbols": len({r["symbol"] for r in seen.values()}) if kind == "daily" else None,
            "duplicate_keys_identical": dup_same, "duplicate_keys_conflict": dup_conflict, "null_values": nulls,
            "nan_inf": nan_inf, "nonpositive_prices": nonpos, "negative_volume_or_value": neg, "ohlc_inconsistent": ohlc_bad,
            "null_price_with_volume": null_with_vol, "zero_volume_rows": zero_rows,
            "zero_volume_days": sum(1 for v in vol_by_date.values() if v == 0) if kind == "daily" else None,
            "no_data_days_confirmed": len(no_data_days), "missing_weekdays_unexplained": len(missing) if expected is not None else None,
            "missing_weekday_sample": missing[:10]}


HARD_FAIL = ("duplicate_keys_conflict", "nan_inf", "nonpositive_prices", "negative_volume_or_value", "ohlc_inconsistent", "null_price_with_volume")


def hard_failures(st: dict) -> List[str]:
    out = [k for k in HARD_FAIL if st.get(k)]
    if st["rows"] == 0:
        out.append("rows==0")
    return out


def to_csv_bytes(rows: List[dict], cols: List[str]) -> bytes:
    import io
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in cols})
    return buf.getvalue().encode("utf-8")


def publish_csv(out_dir: str, name: str, rows: List[dict], cols: List[str], meta: dict) -> dict:
    """鎖 → 臨時檔 → os.replace。rows 為空或 meta 已標失敗時不應呼叫；此處再做最後防線。"""
    if not rows:
        raise DataInvalid("refuse to publish empty CSV")
    data = to_csv_bytes(rows, cols)
    path = os.path.join(out_dir, "staging", name)
    with PublishLock(out_dir, name):
        atomic_write(path, data)
        meta = dict(meta, file=name, sha256=sha256_bytes(data), bytes=len(data))
        atomic_write(path + ".meta.json", json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    return meta


# ───────────────────────── B 類跨表驗證 ─────────────────────────
def validate_events(disposition: List[dict], delisting: List[dict], snapshots: List[dict], coverage: dict) -> dict:
    """coverage：{'delisting_full_history': bool, 'disposition_full_history': bool, 'universe_pit_history': bool}"""
    missing_flag = [r for r in disposition + delisting if not r.get("effective_from")]
    ann_no_eff = [r for r in disposition if r.get("announcement_date") and not (r.get("effective_from") and r.get("effective_to"))]
    by_sd: Dict[Tuple[str, str, str], set] = {}
    for r in disposition + delisting:
        by_sd.setdefault((r["market"], r["symbol"], r.get("effective_from", "")), set()).add(r["event_type"])
    conflicts = [k for k, v in by_sd.items() if len(v) > 1 and k[2]]
    disp_conflict = {}
    for r in disposition:
        disp_conflict.setdefault((r["market"], r["symbol"], r.get("effective_from")), set()).add(r.get("effective_to"))
    disp_conflict = [k for k, v in disp_conflict.items() if len(v) > 1]
    names: Dict[str, set] = {}
    for r in snapshots:
        names.setdefault(r["symbol"], set()).add((r["market"], r["name"]))
    symbol_reuse = sorted(s for s, v in names.items() if len({n for _, n in v}) > 1)
    market_switch = sorted(s for s, v in names.items() if len({m for m, _ in v}) > 1)
    delisted_still_listed = sorted({r["symbol"] for r in delisting} & set(names))
    reasons = []
    for key, why in (("delisting_full_history", "下市資料非完整歷史"), ("disposition_full_history", "處置資料非完整歷史"),
                     ("universe_pit_history", "無逐日 point-in-time 上市／上櫃母體")):
        if not coverage.get(key):
            reasons.append(why)
    if missing_flag:
        reasons.append(f"{len(missing_flag)} 筆事件缺 flag_date/effective_from")
    pit_complete = not reasons
    return {"pit_complete": pit_complete, "pit_incomplete_reasons": reasons,
            "research_eligibility": "BLOCKED" if (missing_flag or not pit_complete) else "UNBLOCKED_BY_THIS_CHECK_ONLY",
            "events_missing_effective_from": len(missing_flag), "announcement_without_full_effective_range": len(ann_no_eff),
            "conflicting_event_types_same_symbol_date": len(conflicts), "disposition_conflicting_effective_to": len(disp_conflict),
            "symbol_reuse_candidates": symbol_reuse[:50], "market_switch_candidates": market_switch[:50],
            "delisted_symbols_present_in_current_snapshot": delisted_still_listed[:50],
            "current_snapshot_is_pit": False}


# ───────────────────────── 主流程 ─────────────────────────
def build_group(group: str, srcs: List[Source], runs: Dict[str, SourceRun], out_dir: str, start, end, allow_partial: bool) -> dict:
    """彙整同一 staging 檔的來源；任何來源不完整→預設不發布（不覆蓋既有檔）。"""
    rep = {"group": group, "file": STAGING_NAMES[group], "published": False, "complete": False, "sources": {}}
    rows: List[dict] = []
    no_data_days: List[str] = []
    all_ok = True
    kind = srcs[0].kind
    for s in srcs:
        r = runs[s.id]
        rep["sources"][s.id] = {"status": r.status, "keys_total": r.keys_total, "keys_data": len(r.keys_data),
                                "keys_no_data": len(r.keys_no_data), "keys_resumed": len(r.keys_resumed),
                                "keys_failed": r.keys_failed, "keys_not_attempted": len(r.keys_not_attempted),
                                "error": r.error, "endpoint": s.url, "note": s.note,
                                "endpoint_verified_live": s.endpoint_verified_live}
        if r.status != "OK" or r.keys_failed or r.keys_not_attempted:
            all_ok = False
        no_data_days += r.keys_no_data
        for key in r.keys_data:
            meta, body = load_valid_raw(out_dir, s, key)
            _o, parsed = s.parser(body, key)
            for row in parsed:
                row["source_sha256"] = meta["sha256"]
                if kind in ("snapshot", "events"):
                    row["fetched_at"] = meta["fetched_at"]["taipei"]
                if kind == "events":
                    row["source_url"] = meta["full_url"]
                    row["flag_date_missing"] = "true" if not row.get("effective_from") else "false"
                rows.append(row)
    rep["rows_seen"] = len(rows)
    rep["_rows"] = rows
    if kind in ("daily", "monthly"):
        st = quality_stats(rows, "daily" if kind == "daily" else "monthly", (start.isoformat(), end.isoformat()), no_data_days)
        rep["quality"] = st
        bad = hard_failures(st)
        if kind == "daily" and st["missing_weekdays_unexplained"]:
            all_ok = False
    else:
        bad = [] if rows else ["rows==0"]
        rep["quality"] = {"rows": len(rows)}
    rep["hard_failures"] = bad
    if bad or not rows or (not all_ok and not allow_partial):
        rep["not_published_reason"] = bad or ("no rows" if not rows else "incomplete coverage (use --allow-partial to publish with complete=false)")
        return rep
    meta = {"group": group, "requested_range": [start.isoformat(), end.isoformat()], "complete": all_ok,
            "mapping_version": MAPPING_VERSION, "sources": rep["sources"], "quality": rep["quality"],
            "synthetic": False, "is_pit": False if kind in ("snapshot",) else None}
    try:
        pub = publish_csv(out_dir, STAGING_NAMES[group], rows, COLUMNS[kind], meta)
    except PublishLocked as e:
        rep["not_published_reason"], rep["publish_locked"] = str(e), True
        return rep
    rep.update(published=True, complete=all_ok, sha256=pub["sha256"], bytes=pub["bytes"])
    return rep


def run_all(out_dir: str, start: dt.date, end: dt.date, source_ids: List[str], fetcher: Fetcher, allow_partial=False,
            today: Optional[dt.date] = None) -> Tuple[int, dict]:
    os.makedirs(out_dir, exist_ok=True)
    runs: Dict[str, SourceRun] = {}
    for sid in source_ids:
        src = SOURCES[sid]
        runs[sid] = run_source(src, keys_for(src, start, end, today), fetcher, out_dir)
    groups: Dict[str, List[Source]] = {}
    for sid in source_ids:
        groups.setdefault(SOURCES[sid].group, []).append(SOURCES[sid])
    reps = {g: build_group(g, ss, runs, out_dir, start, end, allow_partial) for g, ss in groups.items()}
    b = {}
    if {"disposition_events", "delisting_events"} & set(reps):
        snaps = [r for g in ("listed_current", "otc_current") if g in reps and "_rows" in reps[g] for r in reps[g]["_rows"]]
        b = validate_events(reps.get("disposition_events", {}).get("_rows", []), reps.get("delisting_events", {}).get("_rows", []), snaps,
                            {"delisting_full_history": False, "disposition_full_history": False, "universe_pit_history": False})
    for r in reps.values():
        r.pop("_rows", None)
    statuses = [r.status for r in runs.values()]
    codes = []
    if "SOURCE_BLOCKED" in statuses:
        codes.append("SOURCE_BLOCKED")
    if "HTTP_ERROR" in statuses:
        codes.append("HTTP_ERROR")
    if any(s in ("DATA_INVALID", "SOURCE_NOT_IDENTIFIED") for s in statuses) or any(not r["published"] and not r.get("publish_locked") for r in reps.values()):
        codes.append("DATA_INVALID")
    if any(r.get("publish_locked") for r in reps.values()):
        codes.append("PUBLISH_LOCKED")
    code_name = next((c for c in _PRIORITY if c in codes), "OK")
    report = {"tool": "fetch_tw_market_public_data", "mapping_version": MAPPING_VERSION, "requested_range": [start.isoformat(), end.isoformat()],
              "run_at": stamp(fetcher.clock()), "exit_name": code_name, "exit_code": EXIT[code_name],
              "http_requests_made": fetcher.requests, "source_runs": {k: v.__dict__ for k, v in runs.items()}, "groups": reps,
              "pit_validation": b or None,
              "overall_research_verdict": "BLOCKED", "overall_verdict_note": "A/B 類公開資料不論取得多少，都不解除漲停當沖研究整體 BLOCKED；未讀取任何 final holdout。"}
    atomic_write(os.path.join(out_dir, "DATA_QUALITY_REPORT_R40.json"), json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8"))
    return EXIT[code_name], report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--sources", default="all", help="all 或逗號分隔 id：" + ",".join(SOURCES))
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--backoff", type=float, default=1.0)
    ap.add_argument("--allow-partial", action="store_true")
    a = ap.parse_args(argv)
    try:
        start, end = parse_date(a.start), parse_date(a.end)
        if end < start:
            raise ValueError("end < start")
        ids = list(SOURCES) if a.sources == "all" else a.sources.split(",")
        bad = [i for i in ids if i not in SOURCES]
        if bad:
            raise ValueError(f"unknown source: {bad}")
    except ValueError as e:
        print(f"USAGE: {e}", file=sys.stderr)
        return EXIT["USAGE"]
    f = Fetcher(a.out, timeout=a.timeout, retries=a.retries, backoff=a.backoff)
    code, rep = run_all(a.out, start, end, ids, f, allow_partial=a.allow_partial)
    print(f"R40 fetch: {rep['exit_name']} (exit {code}); requests={rep['http_requests_made']}; "
          + "; ".join(f"{g}:{'PUBLISHED' if r['published'] else 'NOT_PUBLISHED'}" for g, r in rep["groups"].items()))
    return code


if __name__ == "__main__":
    sys.exit(main())
