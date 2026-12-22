# -*- coding: utf-8 -*-
"""【R44】葛蘭碧訊號查詢面板（Streamlit）。只讀價格，不下單、不寫資料庫。"""
import granville as G


def render_granville_scan(st, symbols, fetch_hist, names=None):
    """symbols：代號清單；fetch_hist(symbol)→日K DataFrame（Open/High/Low/Close/Volume）。"""
    names = names or {}
    with st.expander("📐 葛蘭碧八法則訊號查詢（B1～B4 買／S1～S4 賣，日線 MA60）"):
        st.caption("B1 突破上揚季線｜B2 假跌破後收復上揚季線｜B3 回測上揚季線支撐｜B4 負乖離過大反彈｜"
                   "S1 跌破下彎季線｜S2 假突破後跌回下彎季線下｜S3 反彈遇下彎季線壓力｜S4 正乖離過大。"
                   "只用訊號日（含）以前的資料；資料不足會列在「資料不足」清單，不會補造。")
        nm = G.names()
        pick = st.multiselect("訊號", list(G.CODES), default=["B4"], format_func=lambda c: f"{c} {nm[c]}",
                              key="gv_scan_codes")
        look = st.slider("回看最近幾根日K（1＝只看最新一根）", 1, 60, 5, key="gv_scan_look")
        b4 = st.number_input("B4 負乖離門檻（%）", value=float(G.GRANVILLE_CFG["b4_dev_pct"]), step=1.0, key="gv_b4")
        s4 = st.number_input("S4 正乖離門檻（%）", value=float(G.GRANVILLE_CFG["s4_dev_pct"]), step=1.0, key="gv_s4")
        if pick:
            st.caption("條件：" + "；".join(f"{c}：{G.rule_text(c, G.cfg_with(b4_dev_pct=b4, s4_dev_pct=s4))}" for c in pick))
        if st.button("掃描", key="gv_scan_go") and pick:
            frames = {}
            for s in symbols:
                try:
                    frames[s] = fetch_hist(s)
                except Exception:
                    frames[s] = None
            cfg = G.cfg_with(b4_dev_pct=b4, s4_dev_pct=s4)
            r = G.scan_universe(frames, codes=pick, cfg=cfg, lookback_days=None if look <= 1 else look)
            rows = r["rows"]
            st.write(f"掃描 {len(frames)} 檔，命中 {len(rows)} 筆；資料不足 {len(r['missing'])} 檔")
            if rows:
                import pandas as pd
                df = pd.DataFrame(rows)
                df["名稱"] = df["symbol"].map(lambda x: names.get(x, ""))
                st.dataframe(df[["symbol", "名稱", "date", "code", "name", "close", "ma60", "ma60_slope_pct", "dev_pct", "condition"]]
                             .rename(columns={"symbol": "代號", "date": "訊號日", "code": "代碼", "name": "規則",
                                              "close": "收盤", "ma60": "MA60", "ma60_slope_pct": "MA60斜率%",
                                              "dev_pct": "乖離%", "condition": "觸發條件"}),
                             hide_index=True, width="stretch")
            if r["missing"]:
                st.caption("資料不足：" + "；".join(f"{m['symbol']}" for m in r["missing"]))
        # 【R50】研究收尾：R49 vs R50 差異（唯讀；讀不到就顯示「尚無實測資料」）
        try:
            import r50_results_ui as R50
            R50.render_r50(st)
        except Exception as e:
            st.caption(f"R50 研究收尾暫時無法載入：{type(e).__name__}")
        # 【R48】候選研究：實測回測結果（唯讀，不影響正式策略與風控；讀不到就顯示「尚無實測資料」）
        try:
            import granville_results_ui as GR
            GR.render_granville_results(st)
        except Exception as e:
            st.caption(f"葛蘭碧回測結果暫時無法載入：{type(e).__name__}")
        # 【R49】R48 vs R49 研究比較（唯讀；讀不到就顯示「尚無實測資料」）
        try:
            import r49_results_ui as R49
            R49.render_r49(st)
        except Exception as e:
            st.caption(f"R49 研究比較暫時無法載入：{type(e).__name__}")
