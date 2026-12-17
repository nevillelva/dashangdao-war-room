"""P1-5 歷史重播分類與隨機對照產生器（研究用純函式；不連資料庫、不連網、不修改輸入）。

classify_trade(actual, replay)：把一筆正式模擬倉紀錄與重播結果比對，分成
  MATCH／SIGNAL_DIFF／PRICE_DIFF／EXIT_DIFF／NOT_REPRODUCIBLE／NO_DATA。
  判定順序（先到先得）：NO_DATA（必要欄位缺或價格資料不足）→ NOT_REPRODUCIBLE（程式版本或資料版本未確認為 True，不得判 MATCH）
  → SIGNAL_DIFF（重播沒有這筆訊號）→ PRICE_DIFF（進場日或進場價不同）→ EXIT_DIFF（出場日、原因或淨報酬不同）→ MATCH。
  不得用這些結果調整任何策略參數（A0）。
random_signals：A0 第 7 節「隨機 1」——同訊號日、同母體、同檔數隨機選股；每次模擬用
  numpy PCG64(SeedSequence([base_seed, sim_index]))，母體先排序，結果與輸入順序無關。
"""
import math

import numpy as np

REQUIRED = ("symbol", "signal_date", "entry_date", "entry_price", "exit_date", "net_ret")
CLASSES = ("MATCH", "SIGNAL_DIFF", "PRICE_DIFF", "EXIT_DIFF", "NOT_REPRODUCIBLE", "NO_DATA")


def _num(v):
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) else float(v)


def _res(cls, why=""):
    return {"class": cls, "why": why}


def classify_trade(actual, replay, price_tol=0.005, ret_tol=0.002, replay_has_data=True):
    if not isinstance(actual, dict):
        return _res("NO_DATA", "紀錄不是 dict")
    for k in REQUIRED:
        v = actual.get(k)
        if v is None or (k in ("entry_price", "net_ret") and _num(v) is None) or (k == "symbol" and not v):
            return _res("NO_DATA", f"缺 {k}")
    if not replay_has_data:
        return _res("NO_DATA", "重播期間價格資料不足")
    for k in ("code_version_ok", "data_version_ok"):
        if actual.get(k) is not True:
            return _res("NOT_REPRODUCIBLE", f"{k} 未確認")
    if not isinstance(replay, dict):
        return _res("SIGNAL_DIFF", "重播沒有產生這筆訊號")
    if str(replay.get("entry_date"))[:10] != str(actual["entry_date"])[:10]:
        return _res("PRICE_DIFF", "進場日不同")
    rp = _num(replay.get("entry_price"))
    if rp is None or abs(rp / float(actual["entry_price"]) - 1) > price_tol:
        return _res("PRICE_DIFF", "進場價不同")
    if str(replay.get("exit_date"))[:10] != str(actual["exit_date"])[:10]:
        return _res("EXIT_DIFF", "出場日不同")
    if actual.get("reason") is not None and replay.get("reason") != actual.get("reason"):
        return _res("EXIT_DIFF", "出場原因不同")
    rn = _num(replay.get("net_ret"))
    if rn is None or abs(rn - float(actual["net_ret"])) > ret_tol:
        return _res("EXIT_DIFF", "淨報酬不同")
    return _res("MATCH")


def summarize_classes(rows):
    if rows is None or isinstance(rows, (str, bytes, dict)):
        raise TypeError("rows 必須是清單")
    counts = {k: 0 for k in CLASSES}
    for r in rows:
        counts[r["class"]] += 1
    n = sum(counts.values())
    comparable = counts["MATCH"] + counts["SIGNAL_DIFF"] + counts["PRICE_DIFF"] + counts["EXIT_DIFF"]
    return {"n": n, "counts": counts, "comparable": comparable,
            "match_rate_of_comparable": None if comparable == 0 else counts["MATCH"] / comparable}


def _int(v, lo):
    return isinstance(v, (int, np.integer)) and not isinstance(v, (bool, np.bool_)) and v >= lo


def random_signals(day_counts, universe_by_day, sim_index, base_seed, rule="random_control"):
    if not _int(sim_index, 0) or not _int(base_seed, 0):
        raise ValueError("sim_index／base_seed 必須是 ≥0 的整數")
    rng = np.random.Generator(np.random.PCG64(np.random.SeedSequence([int(base_seed), int(sim_index)])))
    out = []
    for day in sorted(day_counts):
        n = day_counts[day]
        if not _int(n, 0):
            raise ValueError("每日檔數必須是 ≥0 的整數")
        uni = sorted(set(universe_by_day.get(day) or []))
        k = min(n, len(uni))
        if k == 0:
            continue
        for i in sorted(rng.choice(len(uni), size=k, replace=False).tolist()):
            out.append({"symbol": uni[i], "signal_date": day, "rule": rule})
    return out
