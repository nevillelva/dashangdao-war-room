# -*- coding: utf-8 -*-
"""回歸測試：BT_DRY_RUN=1 時，寫入類呼叫（update/insert）之後接的篩選鏈（.eq 等）不得崩潰。
真實 supabase 的 update() 回傳的 builder 不含 .eq（僅 select builder 有），乾跑包裝器必須吞掉鏈式呼叫。
A10 真實資料乾跑（run 48268985128）曾因此在 stage_bt_nightly 的 update(upd).eq(...) 崩潰。"""
import os
import pandas as pd
import test_bt_nightly as T

FAILS = []


class _Builder:
    """模擬 supabase SyncRequestBuilder：只有 execute，沒有 eq。"""
    def __init__(self, rows):
        self._rows = rows

    def execute(self):
        return type("R", (), {"data": self._rows})()


class TableBuilder:
    """模擬 supabase client.table(name)：沒有 eq／filter 方法，只有 select 才給篩選 builder。"""
    def __init__(self, db, name):
        self._db, self._name = db, name

    def select(self, *a, **k):
        return T.FakeQuery(self._db, self._name).select(*a, **k)

    def insert(self, rows):
        return _Builder([])

    def update(self, d):
        return _Builder([])

    def upsert(self, *a, **k):
        return _Builder([])

    def delete(self):
        return _Builder([])


class StrictSB(T.FakeSB):
    def table(self, name):
        return TableBuilder(self.db, name)


S = pd.Timestamp("2026-10-02")
full = T.build_world(S)
T.UNIVERSE[:] = sorted(full)
T.CONFIG.clear(); T.TG.clear(); T.RUNLOG.clear()
T.CONFIG["bt_strategy_config"] = '{"max_new_per_day": 10, "k_slots": 20, "sector_gate": "off", "regime_gate": "off"}'
T.CONFIG["sector_map_v1"] = '{"map": {}}'
os.environ["BT_DRY_RUN"] = "1"
sb = StrictSB()
# 先有一筆 pending，讓 stage 會走到 update 分支（r["id"] 路徑）
sb.db["system_portfolio"] = [{"id": 1, "symbol": "1101", "status": "pending", "trade_type": "swing_bt",
                              "entry_date": "2026-09-30", "strategy_tag": "chuan_e_ma60_40"}]
T.CUR[0] = T.datetime(S.year, S.month, S.day, 22, 30, tzinfo=T.TZ)
T.PRICES.clear(); T.PRICES.update({s: d[d.index <= S] for s, d in full.items()})
try:
    T.stage_bt_nightly(sb, name_map={s: f"測試{s}" for s in full})
    print("ok   乾跑 update().eq() 鏈式呼叫不崩潰")
except AttributeError as e:
    FAILS.append(str(e)); print("FAIL 乾跑鏈式呼叫崩潰：", e)
finally:
    os.environ.pop("BT_DRY_RUN", None)
print("寫入資料表列數（應不變）:", sb.db["system_portfolio"][0]["status"])
raise SystemExit(1 if FAILS else 0)
