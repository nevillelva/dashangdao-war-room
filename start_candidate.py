# -*- coding: utf-8 -*-
"""【R57】候選版單一入口。

  python start_candidate.py results              開研究結果頁（本機研究；需 pandas、numpy（requirements.txt 內含））
  python start_candidate.py import               匯入頁（本機研究；需 requirements_import_ui.txt）
  python start_candidate.py main                 主介面（本機替身；需 requirements.txt）
  python start_candidate.py main --existing      用本機既有設定開主介面（正式設定待驗；會連到設定檔裡的資料庫）
"""
import argparse
import os
import subprocess
import sys
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))


def plan(argv):
    ap = argparse.ArgumentParser(description="戰情室候選版入口")
    ap.add_argument("what", choices=("results", "import", "main"))
    ap.add_argument("--existing", action="store_true", help="只用於 main：使用本機既有設定")
    ap.add_argument("--port", type=int, default=8600)
    a = ap.parse_args(argv)
    if a.existing and a.what != "main":
        ap.error("--existing 只能搭配 main")
    if a.what == "results":
        frozen = os.path.join(HERE, "..", "research_frozen")
        out = os.path.abspath(os.path.join(HERE, "..", "RESULTS.html"))
        return {"label": "【本機研究】研究結果頁", "out": out,
                "cmd": [sys.executable, os.path.join(HERE, "build_candidate_r57.py"), "--frozen", frozen, "--out", out]}
    if a.what == "import":
        return {"label": "【本機研究】匯入頁（資料不進正式回測）",
                "cmd": [sys.executable, "-m", "streamlit", "run", os.path.join(HERE, "research_import_app_r55.py"),
                        "--server.address", "127.0.0.1", "--server.port", str(a.port), "--server.maxUploadSize", "50",
                        "--browser.gatherUsageStats", "false"]}
    mode = "existing" if a.existing else "standin"
    label = "【正式設定待驗】用本機既有設定" if a.existing else "【本機替身】不是正式環境，不算上線驗收"
    return {"label": label, "cmd": [sys.executable, os.path.join(HERE, "start_main_local.py"), "--mode", mode, "--port", str(a.port)]}


def main(argv=None):
    p = plan(sys.argv[1:] if argv is None else argv)
    print(p["label"], flush=True)
    code = subprocess.call(p["cmd"], cwd=HERE)
    if code == 0 and "out" in p:
        print(f"用瀏覽器開啟：{p['out']}")
        webbrowser.open("file://" + p["out"])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
