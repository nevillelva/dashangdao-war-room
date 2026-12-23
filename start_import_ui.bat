@echo off
rem R55 research import page. Windows start script. NOT TESTED on Windows yet.
cd /d "%~dp0"
if not exist .venv\.ready (
  py -3 -m venv .venv || goto :fail
  .venv\Scripts\python -m pip install -r requirements_import_ui.txt || goto :fail
  echo ok> .venv\.ready
)
.venv\Scripts\python -m streamlit run research_import_app_r55.py --server.address 127.0.0.1 --server.maxUploadSize 50 --browser.gatherUsageStats false
goto :eof
:fail
echo Setup failed. Python 3.11 or newer is required.
pause
exit /b 1
