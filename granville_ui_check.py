# -*- coding: utf-8 -*-
"""【R45】用 Streamlit AppTest 執行「dashangdao.py 裡真正的 render_kline_chart 原始碼」（以 ast 抽出該函式，不 import 整支主程式以免觸發網路），
餵入真實日K（DatetimeIndex，yfinance 風格欄位），攔截 st.plotly_chart 取得實際 figure，輸出 HTML 與標記摘要。
python3 granville_ui_check.py <日K csv> <代號> <輸出資料夾>"""
import ast
import json
import os
import sys

import pandas as pd
from streamlit.testing.v1 import AppTest

HERE = os.path.dirname(os.path.abspath(__file__))


def extract(names, path=os.path.join(HERE, "dashangdao.py")):
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src)
    parts = [ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(parts) == len(names), (names, len(parts))
    return "\n\n".join(parts)


def main(csv, sym, out):
    os.makedirs(out, exist_ok=True)
    d = pd.read_csv(csv, parse_dates=["date"]).set_index("date")
    d = d.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
    d.index = pd.DatetimeIndex(d.index)     # 與 get_real_stock_data_yfinance 一致：DatetimeIndex（非字串）
    d.to_pickle(os.path.join(out, "_hist.pkl"))
    code = extract(["render_kline_chart"])
    script = f'''
import sys; sys.path.insert(0, {HERE!r})
import pandas as pd, streamlit as st
from dashangdao_helpers import calc_rsi
TW_STOCK_NAMES = {{}}
{code}
_cap = {{}}
_orig = st.plotly_chart
def _fake(fig, *a, **k):
    _cap["fig"] = fig
st.plotly_chart = _fake
hist = pd.read_pickle({os.path.join(out, "_hist.pkl")!r})
render_kline_chart({sym!r}, hist)
fig = _cap["fig"]
fig.write_html({os.path.join(out, "kline_" + sym + ".html")!r}, include_plotlyjs=True)
import json
rows = []
for t in fig.data:
    if "葛蘭碧" in (t.name or ""):
        for x, y, tx, h in zip(t.x, t.y, t.text, t.hovertext):
            rows.append({{"trace": t.name, "date": x, "y": round(float(y), 2), "codes": tx, "hover": h}})
with open({os.path.join(out, "markers_" + sym + ".json")!r}, "w", encoding="utf-8") as _fh:
    json.dump({{"index_type": str(type(hist.index).__name__), "n_traces": len(fig.data), "markers": rows}},
              _fh, ensure_ascii=False, indent=1)
'''
    at = AppTest.from_string(script, default_timeout=120).run()
    info = {"exceptions": [str(e.value) for e in at.exception], "checkboxes": [c.label for c in at.checkbox],
            "captions": [c.value for c in at.caption]}
    print(json.dumps(info, ensure_ascii=False, indent=1))
    return info


if __name__ == "__main__":
    main(*sys.argv[1:4])
