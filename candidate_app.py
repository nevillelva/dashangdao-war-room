"""【R76】候選版外殼：裝好隔離環境與版本標示，再執行 dashangdao.py。只由 start_candidate.py 啟動。"""
import os
import runpy
import sys

if not os.environ.get("WARROOM_CANDIDATE_BUILD"):
    raise SystemExit("請用 start_candidate.py 啟動；這個外殼只能在隔離副本內執行。")

import candidate_db

if "_warroom_candidate_ready" not in sys.modules:      # 每個程序只裝一次，重新整理畫面不重灌資料
    candidate_db.install(os.environ["WARROOM_CANDIDATE_SCENARIO"])
    sys.modules["_warroom_candidate_ready"] = candidate_db

import streamlit as st

_s = os.environ["WARROOM_CANDIDATE_SCENARIO"]
st.markdown("<div data-testid='candidate-banner' style='background:#5a3d10; color:#ffe9b0; border:1px solid #ffcc66; border-radius:6px; padding:8px 12px;"
            " font-size:13px; line-height:1.5; margin-bottom:8px; overflow-wrap:anywhere;'>"
            f"<b>R76 候選版｜合成資料</b>　版本 {os.environ['WARROOM_CANDIDATE_BUILD']}｜情境：{candidate_db.SCENARIOS[_s]}<br>"
            "行情、財報、持倉與績效全部是捏造的；未連正式資料庫，操作只留在記憶體，關閉即消失。"
            + ("｜本益比候選策略：開啟" if os.environ.get("WARROOM_PE_STRICT") == "1" else "") + "</div>", unsafe_allow_html=True)
runpy.run_path("dashangdao.py", run_name="__main__")
