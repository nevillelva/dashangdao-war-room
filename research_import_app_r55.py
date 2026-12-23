# -*- coding: utf-8 -*-
"""【R55】研究資料匯入頁的獨立入口：不需要登入、Supabase 或戰情室其他套件。
啟動：python -m streamlit run research_import_app_r55.py --server.address 127.0.0.1"""
import streamlit as st

import research_import_ui_r55 as UI

st.set_page_config(page_title="戰情室｜研究資料匯入", page_icon="📥", layout="wide")
st.title("研究資料匯入")
UI.render(st)
