# -*- coding: utf-8 -*-
"""【R44】圖表標記示範（人工合成K線，僅示範標記外觀，非真實行情）。
python3 granville_chart_demo.py <輸出資料夾>   → granville_demo.html（可互動 hover）＋ granville_demo.png（若有 kaleido）
圖表邏輯與 dashangdao.render_kline_chart 相同：訊號用完整歷史計算，再取畫面內日期畫標記。"""
import os
import sys

import plotly.graph_objects as go

import granville as G
from test_granville import U, D, mk


def build():
    df = mk(U + [118] * 6 + [132, 134, 136, 138, 136, 134, 132, 130, 128] + [100, 100, 118, 119, 120])
    full = df
    n_show = 60
    view = full.tail(n_show).copy()
    view["MA60"] = full["Close"].rolling(60).mean().tail(n_show)
    view.index = view.index.strftime("%Y-%m-%d")
    sigs = G.detect_signals(full, start=full.index[-n_show].strftime("%Y-%m-%d"))
    fig = go.Figure(go.Candlestick(x=view.index, open=view.Open, high=view.High, low=view.Low, close=view.Close,
                                   increasing_line_color="#ff4d4d", decreasing_line_color="#00c853", name="K線"))
    fig.add_trace(go.Scatter(x=view.index, y=view["MA60"], line=dict(color="#e84393", width=1.4), name="MA60"))
    for tr in G.marker_traces(go, sigs, list(view.index), view):
        fig.add_trace(tr)
    fig.update_layout(template="plotly_dark", height=620, xaxis_rangeslider_visible=False, xaxis_type="category",
                      title="葛蘭碧訊號示範（人工合成K線，非真實行情）")
    return fig, sigs


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(out, exist_ok=True)
    fig, sigs = build()
    fig.write_html(os.path.join(out, "granville_demo.html"), include_plotlyjs=True)
    try:
        fig.write_image(os.path.join(out, "granville_demo.png"), width=1300, height=650)
        print("png ok")
    except Exception as e:
        print("png skipped:", type(e).__name__)
    print("signals:", [(s["date"], s["code"]) for s in sigs])
