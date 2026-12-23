# -*- coding: utf-8 -*-
"""【R56】主介面端到端操作：用 start_main_local.py 啟動本機替身 → 真瀏覽器登入 dashangdao.py → 管理者匯入、唯讀不可寫。

用法：python e2e_main_interface_r56.py --out <空的輸出目錄>
全部是 SYNTHETIC 假檔，沒有真實行情。需要 selenium、Pillow 與 WebKitGTK（webkit2gtk-driver、xvfb）。任何一步不符，結束碼為 1。
"""
import argparse
import glob
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from selenium import webdriver
from selenium.common.exceptions import ElementNotInteractableException, StaleElementReferenceException
from selenium.webdriver.common.by import By

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M
import tpex_actions_import_r53 as A
from e2e_research_import_r55 import Page, step, steps, tree

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL = "研究資料匯入（官方檔"


def month(mm, close="100.00", days=("02", "03")):
    rows = [[f"113/{mm}/{d}", "1,000", "100,000", "100.00", "105.00", "99.00", close, "0.00", "1", ""] for d in days]
    return F.csv_bytes(F.twse_month(rows, title=f"113年{mm}月 9999 測試股份           各日成交資訊"))


def fixtures(d):
    files = {"SYNTHETIC_same_A.csv": month("01", days=("02", "03", "04")), "SYNTHETIC_same_B.csv": month("01", days=("03", "04", "05")),
             "SYNTHETIC_diff_A.csv": month("02"), "SYNTHETIC_diff_B.csv": month("02", "101.00"), "SYNTHETIC_other.csv": month("03", days=("04", "05")),
             "SYNTHETIC_late_A.csv": month("04"), "SYNTHETIC_late_B.csv": month("05"), "SYNTHETIC_race.csv": month("04", "102.00"),
             "SYNTHETIC_ex_2024.csv": F.csv_bytes(F.tpex_exright()), "SYNTHETIC_ex_2023.csv": F.csv_bytes(F.tpex_exright(year=112))}
    for n, b in files.items():
        with open(os.path.join(d, n), "wb") as f:
            f.write(b)
    return lambda *names: [os.path.join(d, n) for n in names]


class MainPage(Page):
    """主介面比獨立頁多很多元件，重繪時元素會換掉；元素過期代表還沒按到，重新找一次再按。"""

    def again(self, act):
        for n in range(5):
            try:
                return act()
            except (StaleElementReferenceException, ElementNotInteractableException):
                if n == 4:
                    raise
                self.settle()

    def click(self, label):
        self.again(lambda: Page.click(self, label))

    def choose(self, label, option):
        self.press(f"//*[@data-testid='stSelectbox'][.//*[text()='{label}']]//*[@data-baseweb='select']/div")
        time.sleep(.8)
        self.press(f"//li[@role='option'][contains(.,'{option}')]")
        self.settle()

    def press(self, xpath):
        self.again(lambda: self.js(self.d.find_element(By.XPATH, xpath)))


def login(p, url, code):
    p.d.get(url)
    ok = p.wait("總指揮官身分驗證", 90)
    p.fill("請輸入指揮密碼", code)
    p.click("登入作戰室")
    return ok


def open_panel(p):
    end = time.time() + 90
    while time.time() < end and not p.d.find_elements(By.XPATH, "//label[contains(.,'策略回測')]"):
        time.sleep(.3)
    p.settle()
    p.press("//label[contains(.,'策略回測')]")
    p.settle()
    p.press(f"//*[@data-testid='stCheckbox']//label[contains(.,'{PANEL}')]")
    return p.wait("要匯入的檔案", 90)


def fresh(p):
    """清掉面板的上一輪狀態：關掉再打開分頁不夠，改重新載入並登入。"""
    login(p, p.url, p.code)
    assert open_panel(p)
    p.choose("來源方式", "測試假檔")


def prices(store):
    return {(r["date"], r["official_close"]) for r in M.read_csv(os.path.join(store, "synthetic_test", "prices", "TWSE_9999.csv"))}


def line(p, word):
    return next((x for x in p.text().splitlines() if word in x), "")


def admin(p, store, fx):
    step("錯的登入碼進不去", login(p, p.url, "wrong") and p.wait("密碼錯誤") and not p.d.find_elements(By.XPATH, "//label[contains(.,'策略回測')]"))
    login(p, p.url, p.code)
    step("管理者登入主介面並打開匯入面板", open_panel(p) and "本機測試替身" in p.text() and "作戰室 正式版" in p.text(), "策略回測 → 研究資料匯入")
    p.shot("01_主介面_管理者面板", f"//*[contains(text(),'{PANEL}')]")

    # 案例一：同鍵同值
    p.choose("來源方式", "測試假檔")
    p.upload("要匯入的檔案", fx("SYNTHETIC_same_A.csv", "SYNTHETIC_same_B.csv"))
    p.click("預覽驗證")
    p.wait("預覽結果")
    t = p.text()
    step("案例一（同值）預覽", "同批重複（值相同）：2 筆" in t and "可匯入 2 檔、6 列（新增 4、不變 2）；不匯入 0 檔" in t, line(p, "可匯入"))
    step("案例一預覽沒有寫入", tree(store) == {}, f"匯入庫檔案 {len(tree(store))} 個")
    p.shot("02_案例一_同值預覽", "//*[contains(text(),'預覽結果')]")
    p.click("② 匯入這 2 個檔案")
    ok = p.wait("整批匯入完成")
    step("案例一匯入", ok and len(prices(store)) == 4, line(p, "整批匯入完成"))

    # 案例二：同鍵異值
    before = tree(store)
    fresh(p)
    p.upload("要匯入的檔案", fx("SYNTHETIC_diff_A.csv", "SYNTHETIC_diff_B.csv", "SYNTHETIC_other.csv"))
    p.click("預覽驗證")
    p.wait("預覽結果")
    t = p.text()
    step("案例二（異值）預覽標出兩個衝突檔", "有 2 個檔互相衝突" in t and "100（第 1 檔）" in t and "101（第 2 檔）" in t, line(p, "互相衝突"))
    step("衝突檔預設不匯入", "可匯入 1 檔、2 列（新增 2、不變 0）；不匯入 2 檔" in t and t.count("同批衝突，預設不匯入") == 2, line(p, "可匯入"))
    step("案例二預覽沒有改動匯入庫", tree(store) == before)
    p.shot("03_案例二_衝突預覽", "//*[contains(text(),'預覽結果')]")
    p.click("改為匯入第 1 檔")
    p.wait("可匯入 2 檔")
    p.click("改為匯入第 2 檔")
    step("兩個衝突檔都勾選會被擋", p.wait("只能選一個") and not p.button("② 匯入這").is_enabled(), line(p, "只能選一個"))
    p.click("改為匯入第 1 檔")
    p.wait("不匯入 1 檔")
    p.settle()
    p.click("按下匯入會處理的 4 列")
    p.settle()
    step("列出將寫入的檔與列", "2024/02".replace("/", "-") + "-02" in p.text() and "新增" in p.text(), line(p, "按下匯入會處理的"))
    p.shot("04_案例二_選第二檔與寫入清單", "//*[contains(text(),'確認哪一個檔正確')]")
    p.click("② 匯入這 2 個檔案")
    ok = p.wait("部分匯入")
    got = prices(store)
    step("只寫入選的檔，並明示部分匯入", ok and ("2024-02-02", "101") in got and ("2024-02-02", "100") not in got and len(got) == 8 and "同批衝突，未選擇匯入" in p.text(), line(p, "部分匯入"))
    p.shot("05_案例二_匯入結果", "//*[contains(text(),'匯入結果')]")

    # 預覽後庫內被改動：一檔成功、一檔失敗
    fresh(p)
    p.upload("要匯入的檔案", fx("SYNTHETIC_late_A.csv", "SYNTHETIC_late_B.csv"))
    p.click("預覽驗證")
    p.wait("可匯入 2 檔")
    M.import_file(fx("SYNTHETIC_race.csv")[0], store, "TWSE", M.SYNTHETIC)
    p.click("② 匯入這 2 個檔案")
    ok = p.wait("部分成功")
    got = prices(store)
    step("部分成功不會說成整批成功", ok and "已寫入 1 檔" in p.text() and "沒有寫入 1 檔" in p.text() and ("2024-04-02", "102") in got and ("2024-05-02", "100") in got, line(p, "部分成功"))
    p.shot("06_部分成功", "//*[contains(text(),'匯入結果')]")

    # 上櫃公司行動
    fresh(p)
    p.tab("上櫃公司行動")
    p.wait("匯入年度表")
    p.choose("這份檔案的來源", "測試假檔")
    p.choose("年度", "2024")
    before = tree(store)
    p.upload("年度表檔案", fx("SYNTHETIC_ex_2023.csv"))
    p.click("預覽年度表")
    step("年度不符會拒收", p.wait("exDailyQ_2024：拒收") and not p.button("② 匯入 exDailyQ_2024").is_enabled() and "未涵蓋" in p.text(), line(p, "未涵蓋"))
    p.d.find_element(By.XPATH, "//*[@data-testid='stFileUploader'][.//*[contains(text(),'年度表檔案')]]//*[@data-testid='stFileUploaderDeleteBtn']//button").click()
    p.settle()
    p.upload("年度表檔案", fx("SYNTHETIC_ex_2024.csv"))
    p.wait("請重新預覽")
    p.click("預覽年度表")
    ok = p.wait("exDailyQ_2024：驗證通過（未寫入），1 筆事件")
    step("年度表預覽列出事件且不寫入", ok and "2024-07-15" in p.text() and tree(store) == before, line(p, "驗證通過（未寫入）"))
    p.shot("07_上櫃_預覽", "//*[text()='匯入年度表']")
    p.click("② 匯入 exDailyQ_2024")
    ok = p.wait("exDailyQ_2024：已匯入，1 筆")
    step("年度表匯入測試區", ok and len(A.event_rows(store, M.SYNTHETIC)) == 1 and A.event_rows(store, M.SYNTHETIC)[0]["review_status"] == "未審查")
    p.fill("核對者", "測試審查者")
    p.fill("核對說明（看了什麼、和什麼比）", "假檔逐列看過")
    p.click("③ 標為已核對")
    ok = p.wait("已標為已核對")
    row = {r["key"]: r for r in A.status_rows(store, M.SYNTHETIC)}["exDailyQ_2024"]
    step("核對完成", ok and row["status"] == "已核對", row["review_status"][:20])
    step("官方計數維持 0／24", "已匯入 0／24" in p.text() and not os.path.exists(os.path.join(store, "official")), line(p, "0／24"))
    p.shot("08_上櫃_核對後", "//*[contains(text(),'核對已匯入的年度表')]")
    p.choose("這份檔案的來源", "官網人工下載")
    p.fill("你下載這份表的網址（只記錄，不會連線）", "https://www.tpex.org.tw/zh-tw/announce/market/ex/cal.html")
    p.click("預覽年度表")
    step("假檔不能標成官方年度表", p.wait("synthetic_labelled_official") and not os.path.exists(os.path.join(store, "official")))


def viewer(p, store, fx):
    before = tree(store)
    login(p, p.url, p.code)
    step("唯讀帳號登入同一個主介面", open_panel(p), "策略回測 → 研究資料匯入")
    box = "//*[@data-testid='stFileUploader'][.//*[contains(text(),'要匯入的檔案')]]"
    off = not p.d.find_element(By.XPATH, box + "//button").is_enabled()
    try:                                  # 不只看按鈕停用，還硬塞一個檔案
        p.d.find_element(By.XPATH, box + "//input[@type='file']").send_keys(fx("SYNTHETIC_other.csv")[0])
        tried = "硬塞檔案後仍沒有讀到"
    except Exception as e:
        tried = f"瀏覽器拒絕塞檔（{type(e).__name__}）"
    p.settle()
    time.sleep(1)
    step("唯讀不能選檔也不能預覽", off and not p.button("預覽驗證").is_enabled() and "請先選檔案" in p.text() and "SYNTHETIC_other.csv" not in p.text(), tried)
    p.shot("09_唯讀_匯入停用", f"//*[contains(text(),'{PANEL}')]")
    step("唯讀沒有可按的匯入鈕", not [b for b in p.d.find_elements(By.XPATH, "//button[contains(.,'② 匯入')]") if b.is_enabled()])
    p.tab("已匯入資料")
    p.click("測試區")
    step("唯讀可以查看已匯入資料", p.wait("TWSE") and "9999" in p.text())
    p.tab("上櫃公司行動")
    p.wait("核對已匯入的年度表")
    p.fill("核對者", "唯讀")
    p.fill("核對說明（看了什麼、和什麼比）", "唯讀嘗試")
    step("唯讀填了核對資料也不能核對", not p.button("③ 標為已核對").is_enabled() and "唯讀帳號可以查看，不能匯入或核對" in p.text())
    p.shot("10_唯讀_核對停用", "//*[contains(text(),'核對已匯入的年度表')]")
    step("唯讀操作前後匯入庫逐檔相同", tree(store) == before, f"{len(before)} 個檔")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=os.path.abspath)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    if os.listdir(a.out):
        raise SystemExit("輸出目錄必須是空的")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    repo = {k: v for k, v in tree(HERE).items() if "__pycache__" not in k}
    with tempfile.TemporaryDirectory() as tmp:
        run, fxd = os.path.join(tmp, "run"), os.path.join(tmp, "fx")
        os.makedirs(fxd)
        store, fx = os.path.join(run, "research_import_store"), fixtures(fxd)
        log = os.path.join(tmp, "server.txt")
        srv = subprocess.Popen([sys.executable, "start_main_local.py", "--mode", "standin", "--port", str(port), "--dir", run], cwd=HERE,
                               stdout=open(log, "w"), stderr=subprocess.STDOUT, start_new_session=True)
        xv = subprocess.Popen(["Xvfb", ":79", "-screen", "0", "1400x1500x24"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.environ["DISPLAY"] = ":79"
        d = None
        try:
            for _ in range(100):
                if srv.poll() is not None:
                    raise RuntimeError("主介面沒有啟動，見 server_log.txt")
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=2)
                    break
                except OSError:
                    time.sleep(.3)
            head = open(log, encoding="utf-8").read()
            codes = dict(re.findall(r"(管理者|唯讀)登入碼：(\S+)", head))
            o = webdriver.WebKitGTKOptions()
            o.binary_location = glob.glob("/usr/lib/*/webkit2gtk-4.1/MiniBrowser")[0]
            o.add_argument("--automation")
            for role, run_role in (("管理者", admin), ("唯讀", viewer)):       # 各用一個全新的瀏覽器
                d = webdriver.WebKitGTK(options=o, service=webdriver.WebKitGTKService("/usr/bin/WebKitWebDriver"))
                d.set_window_size(1360, 1440)
                p = MainPage(d, a.out)
                p.url, p.code = f"http://127.0.0.1:{port}", codes[role]
                run_role(p, store, fx)
                d.quit()
                d = None
        except Exception as e:
            step("操作中斷", False, f"{type(e).__name__}: {str(e)[:500]}")
            if d:
                d.save_screenshot(os.path.join(a.out, "99_中斷畫面.png"))
        finally:
            if d:
                d.quit()
            os.killpg(srv.pid, signal.SIGTERM)
            srv.wait()
            xv.terminate()
            xv.wait()
        text = open(log, encoding="utf-8").read()
        for c in re.findall(r"登入碼：(\S+)", text):
            text = text.replace(c, "（隨機測試碼）")
        with open(os.path.join(a.out, "server_log.txt"), "w", encoding="utf-8") as f:
            f.write(text)
        step("伺服器紀錄沒有例外", "Traceback" not in text)
        p = os.path.join(run, "standin_blocked_hosts.txt")
        hosts = sorted({x.split("\t")[1] for x in open(p, encoding="utf-8").read().splitlines()}) if os.path.isfile(p) else []
        with open(os.path.join(a.out, "blocked_hosts.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(hosts) + "\n")
        step("主介面想連的外部網站都被替身擋下", hosts, f"{len(hosts)} 個主機，見 blocked_hosts.txt")
    step("程式目錄在操作前後逐檔相同", {k: v for k, v in tree(HERE).items() if "__pycache__" not in k} == repo)
    bad = [s for s in steps if not s["ok"]]
    with open(os.path.join(a.out, "e2e_result.json"), "w", encoding="utf-8") as f:
        json.dump({"steps": len(steps), "failed": len(bad), "detail": steps}, f, ensure_ascii=False, indent=1)
    print(f"共 {len(steps)} 步，不符 {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
