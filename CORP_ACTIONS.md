# R48 行情還原定義

- 程式: `corp_actions.py`(通用還原器)、`build_r48_prices.py`(2330/0050/TAIEX 重建)。
- 方向: 最新價不變,事件日之前價格向前累乘係數(台股常稱「前復權」;指令稱「後復權」,兩者報酬率相同,僅基準點不同)。
- 係數: 現金股利 (前收-股利)/前收;股票股利 1/(1+股數比);分割 1/倍數(0050 為 0.25);現增需官方參考價。
- `adj_close` 為**含息總報酬近似**: 除息日日報酬 = C_t/(C_(t-1)-D),即股利於除息日按參考價再投入;
  與 (C_t+D)/C_(t-1) 略有差異。未扣股利所得稅、二代健保、再投入成本與零股限制;參考價未依升降單位進位。
- `adj_volume`: 僅按分割倍數與股票股利調整股數;現金股利不調整。`value`(成交金額)不調整。
- `adj_status=unavailable`: 未宣告事件查全區間、事件未查證或缺值、有除權息記號但無事件;還原欄留空,不推估。
- 停牌不補 K 線。前收取事件日前最後一個有收盤價的列。
- TAIEX 為價格指數(不含息),只能作價格基準;不可與 `adj_close`(總報酬)混比超額報酬。
- 日曆: `data/twse_calendar_2019_2026.csv`,`market_closed` 137 日、`symbol_halt` 5 日(0050 分割)。
  來源等級依 `evidence_type` 欄,其中部分為間接推定;與實際行情日期逐日核對一致。
- 擴充股票: 需在 actions 提供事件並在 coverage.csv 宣告查全區間,否則一律 unavailable。
  `python3 corp_actions.py RAW.csv ACTIONS.csv COVERAGE.csv OUT.csv`
  (CLI 不讀漲跌記號;要用記號防呆請呼叫 `adjust(..., marks=...)`。)
