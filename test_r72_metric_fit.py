"""R72-C 瀏覽器實測：每日檢討頂端指標在 1440／390 寬都不得被刪節號截斷（合成資料、假資料庫）。
需 playwright＋Chrome／chromium；CI 單元測試依檔內 playwright 字樣自動略過，請手動跑：python test_r72_metric_fit.py"""
import os, socket, subprocess, sys, tempfile, time
import requests
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
APP = """
import json, sys
sys.path.insert(0, %r)
import streamlit as st
import paper_daily as pd_
r = {"說明": "合成", "大盤": {"漲跌%%": -12.34}, "美股（當日開盤前）": None, "缺漏": [], "交易": [], "次日掛單": [],
     "當日彙總": {"平倉筆數": 128, "勝": 67, "負": 61, "扣成本損益": -1234567, "續抱": 112},
     "近90日": [], "暫停試算": [], "集中度試算": [], "日期": "2026-12-23"}
class Q:
    def __getattr__(self, n): return lambda *a, **k: self
    def execute(self): return type("R", (), {"data": [{"config_value": json.dumps(r), "report": r, "content": r, "result": r}]})
st.session_state["user_role"] = "admin"
pd_.render(Q(), st)
""" % HERE


def main():
    d = tempfile.mkdtemp(prefix="r72fit_")
    app = os.path.join(d, "app.py")
    open(app, "w", encoding="utf-8").write(APP)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    srv = subprocess.Popen([sys.executable, "-m", "streamlit", "run", app, "--server.port", str(port), "--server.headless", "true",
                            "--browser.gatherUsageStats", "false"], cwd=d, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    bad = []
    try:
        for _ in range(60):
            try:
                requests.get(f"http://127.0.0.1:{port}/_stcore/health", timeout=1, proxies={"http": None}).raise_for_status(); break
            except Exception:  # noqa: BLE001
                time.sleep(1)
        with sync_playwright() as p:
            chrome = "/usr/bin/google-chrome"
            b = p.chromium.launch(**({"executable_path": chrome, "args": ["--no-sandbox"]} if os.path.exists(chrome) else {}))
            for w, h in ((1440, 900), (390, 844)):
                pg = b.new_page(viewport={"width": w, "height": h})
                pg.goto(f"http://127.0.0.1:{port}"); pg.locator("[data-testid=stMetric]").nth(3).wait_for(timeout=60000); pg.wait_for_timeout(1500)
                cut = pg.evaluate("""()=>[...document.querySelectorAll('[data-testid=stMetric]')].filter(m=>[...m.querySelectorAll('*')]
                    .some(e=>e.scrollWidth>e.clientWidth+1&&getComputedStyle(e).textOverflow=='ellipsis')).map(m=>m.innerText.replace(/\\n/g,' '))""")
                print(f"{'PASS' if not cut else 'FAIL'} 寬 {w} 指標截斷 {len(cut)} 個 {cut}")
                bad += cut
                pg.close()
            b.close()
    finally:
        srv.terminate(); srv.wait(timeout=20)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
