"""除權息/分割還原器(R48)。

還原方向:最新價不動,事件日之前的價格乘上累積係數(台股常稱「前復權」;
R48 指令稱「後復權/向前累乘」,報酬率與方向無關)。原始欄位一律保留。

單一事件日係數 = 參考價 / 事件前一成交日收盤
  參考價 = (前收 - 現金股利) / (1 + 股票股利股數比) / 分割倍數;現增(rights)必須提供 ref_price。
adj_volume = volume × 之後事件的 分割倍數 × (1+股票股利股數比);現金股利不影響股數。

缺資料不推估:無完整性宣告(coverage)、區間外、事件未查證或缺值、有除權息記號但無事件,
受影響列標 adj_status=unavailable 且還原欄留空。不新增任何 K 線(停牌不補)。

CLI: python3 corp_actions.py RAW.csv ACTIONS.csv COVERAGE.csv OUT.csv
  COVERAGE.csv: symbol,start,end,basis(該期間公司行動已查全才可列)
"""
import csv
import sys

PRICE = ("open", "high", "low", "close")
OUT_EXTRA = ["adj_open", "adj_high", "adj_low", "adj_close", "adj_factor", "adj_status", "event", "adj_volume"]


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def _fmt(x):
    return f"{x:.8f}".rstrip("0").rstrip(".")


def _event_factor(acts, prev_close):
    """回傳 (價格係數, 股數倍數);資料不足回 None。"""
    if any(a.get("status") != "verified" for a in acts):
        return None
    cash, stock, split, rights_ref = 0.0, 0.0, 1.0, None
    for a in acts:
        t = a.get("type")
        if t == "rights":
            rights_ref = _num(a.get("ref_price"))
            if not rights_ref or rights_ref <= 0:
                return None
            continue
        v = _num(a.get("cash") if t == "cash_div" else a.get("ratio"))
        if v is None or v <= 0:
            return None
        if t == "cash_div":
            cash += v
        elif t == "stock_div":
            stock += v
        elif t == "split":
            split *= v
        else:
            return None
    shares = (1 + stock) * split
    if rights_ref is not None:  # 官方參考價已含同日所有權值
        return rights_ref / prev_close, shares
    if cash >= prev_close:
        return None
    return (prev_close - cash) / shares / prev_close, shares


def adjust(rows, actions, coverage, marks=()):
    """rows: 單一股票 raw dict;actions: 公司行動 dict;coverage: (start,end) 或 None;
    marks: 交易所除權息記號日期。回傳新 list,不改動輸入。"""
    rows = sorted(rows, key=lambda r: r["date"])
    symbols = {r["symbol"] for r in rows}
    if len(symbols) > 1:
        raise ValueError("一次只能還原單一股票")
    if len({r["date"] for r in rows}) != len(rows):
        raise ValueError("日期重複")
    by_date = {}
    for a in actions:
        if a["symbol"] in symbols:
            by_date.setdefault(a["ex_date"], []).append(a)
    for d in marks:
        by_date.setdefault(d, [])

    end = coverage[1] if coverage else ""
    out = [None] * len(rows)
    factor, shares, ok = 1.0, 1.0, True
    pending = sorted(d for d in by_date if rows and rows[0]["date"] < d <= min(end, rows[-1]["date"]))
    labels = {}
    for d in by_date:
        first = next((r["date"] for r in rows if r["date"] >= d), None)
        if first:
            labels.setdefault(first, []).extend(sorted(a["type"] for a in by_date[d]) or ["unknown_mark"])

    for i in range(len(rows) - 1, -1, -1):
        r = rows[i]
        while pending and pending[-1] > r["date"]:
            d = pending.pop()
            prev = next((_num(x["close"]) for x in reversed(rows[: i + 1]) if _num(x["close"])), None)
            res = _event_factor(by_date[d], prev) if by_date[d] and prev else None
            if res is None:
                ok = False
            else:
                factor *= res[0]
                shares *= res[1]
        good = ok and bool(coverage) and coverage[0] <= r["date"] <= end
        n = dict(r)
        for k in PRICE:
            v = _num(r[k])
            n["adj_" + k] = _fmt(v * factor) if good and v is not None else ""
        vol = _num(r.get("volume", ""))
        n["adj_volume"] = _fmt(vol * shares) if good and vol is not None else ""
        n["adj_factor"] = _fmt(factor) if good else ""
        n["adj_status"] = "ok" if good else "unavailable"
        n["event"] = "+".join(labels.get(r["date"], []))
        out[i] = n
    return out


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fields):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def adjust_file(raw_path, actions, coverage_rows, out_path, marks=()):
    rows = read_csv(raw_path)
    sym = rows[0]["symbol"]
    cov = next(((c["start"], c["end"]) for c in coverage_rows if c["symbol"] == sym), None)
    out = adjust(rows, actions, cov, marks)
    write_csv(out_path, out, list(rows[0]) + OUT_EXTRA)
    return out


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    adjust_file(sys.argv[1], read_csv(sys.argv[2]), read_csv(sys.argv[3]), sys.argv[4])
