#!/usr/bin/env bash
# 【R55】啟動研究資料匯入頁（macOS／Linux）。第一次會在 .venv 安裝 requirements_import_ui.txt；只在本機開放。
set -eu
cd "$(dirname "$0")"
if [ ! -f .venv/.ready ]; then
  "${PYTHON:-python3}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "需要 Python 3.11 以上")'
  "${PYTHON:-python3}" -m venv .venv
  .venv/bin/python -m pip install -r requirements_import_ui.txt
  touch .venv/.ready
fi
exec .venv/bin/python -m streamlit run research_import_app_r55.py --server.address 127.0.0.1 --server.maxUploadSize 50 --browser.gatherUsageStats false "$@"
