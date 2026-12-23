# -*- coding: utf-8 -*-
"""【R55】匯入頁的瀏覽器端到端操作：啟動獨立頁 → 真的選檔、按預覽、按匯入 → 逐步核對畫面與磁碟。不連外網。

用法：python e2e_research_import_r55.py --r47 <R47 套件的 raw 目錄> --mirror <含 0050.csv、2330.csv 的鏡像目錄> --out <空的輸出目錄>
需要 selenium 與 WebKitGTK（Ubuntu 套件 webkit2gtk-driver、xvfb）。任何一步不符，結束碼為 1。
真檔部分只在輸出留下檔名、雜湊、列數與截圖；匯入庫放暫存目錄，結束即刪，不留價格。
"""
import argparse
import glob
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

from PIL import Image
from selenium import webdriver
from selenium.webdriver.common.by import By

import make_synthetic_fixtures_r53 as F
import official_import_r53 as M

HERE = os.path.dirname(os.path.abspath(__file__))
WHERE = "R47_validation_package.zip!/raw/manifest.json"
EVIL = "SYNTHETIC_<img src=x onerror=document.title='HACKED'>.csv"
steps = []


def step(name, ok, detail=""):
    steps.append({"step": len(steps) + 1, "name": name, "ok": bool(ok), "detail": str(detail)})
    print(f"{'符合' if ok else '不符'} {len(steps):02d} {name}：{detail}", flush=True)


def tree(root):
    return {os.path.relpath(p, root): hashlib.sha256(open(p, "rb").read()).hexdigest()
            for p in glob.glob(os.path.join(root, "**"), recursive=True) if os.path.isfile(p)}


class Page:
    def __init__(self, d, out):
        self.d, self.out = d, out

    def text(self):
        return self.d.execute_script("return document.querySelector('[data-testid=stMain]').innerText")

    def wait(self, want, sec=60):
        """等到畫面出現 want 且 Streamlit 停止執行。"""
        end = time.time() + sec
        while time.time() < end:
            try:
                if want in self.text() and not self.d.find_elements(By.CSS_SELECTOR, "[data-testid=stStatusWidget]"):
                    return True
            except Exception:           # 重繪中的短暫錯誤
                pass
            time.sleep(.3)
        return False

    def settle(self):
        time.sleep(.6)
        end = time.time() + 60
        while time.time() < end and self.d.find_elements(By.CSS_SELECTOR, "[data-testid=stStatusWidget]"):
            time.sleep(.2)

    def js(self, el):
        self.d.execute_script("arguments[0].scrollIntoView({block:'center'})", el)
        time.sleep(.2)
        el.click()

    def choose(self, label, option):
        box = self.d.find_element(By.XPATH, f"//*[@data-testid='stSelectbox'][.//*[text()='{label}']]")
        self.js(box.find_element(By.CSS_SELECTOR, "[data-baseweb=select] > div"))
        time.sleep(.5)
        self.js(self.d.find_element(By.XPATH, f"//li[@role='option'][contains(.,'{option}')]"))
        self.settle()

    def fill(self, label, value):
        el = self.d.find_element(By.CSS_SELECTOR, f"input[aria-label='{label}']")
        el.clear()
        el.send_keys(value + "\ue007")
        self.settle()

    def upload(self, label, paths):
        self.d.find_element(By.XPATH, f"//*[@data-testid='stFileUploader'][.//*[contains(text(),'{label}')]]//input[@type='file']").send_keys("\n".join(paths))
        self.settle()

    def button(self, label):
        return self.d.find_element(By.XPATH, f"(//button|//summary|//label)[contains(.,'{label}')]")

    def click(self, label):
        end = time.time() + 60
        while time.time() < end and not self.button(label).is_enabled():      # 多檔上傳會連續重繪
            time.sleep(.3)
        self.settle()
        self.js(self.button(label))

    def tab(self, label):
        self.js(self.d.find_element(By.XPATH, f"//button[@role='tab'][contains(.,'{label}')]"))
        self.settle()

    def shot(self, name, at=None, until=None):
        """until：從這個元素開始往下的畫面裁掉（真檔的價格列不留在截圖裡）。"""
        if at:
            self.d.execute_script("arguments[0].scrollIntoView({block:'start'})", self.d.find_element(By.XPATH, at))
        else:
            self.d.execute_script("document.querySelector('[data-testid=stMain]').scrollTo(0,0)")
        time.sleep(.5)
        path = os.path.join(self.out, name + ".png")
        self.d.save_screenshot(path)
        if until:
            y = self.d.execute_script("return arguments[0].getBoundingClientRect().top", self.d.find_element(By.XPATH, until))
            with Image.open(path) as im:
                im.crop((0, 0, im.width, max(1, int(y)))).save(path)

    def reload(self, url):
        self.d.get(url)
        assert self.wait("要匯入的檔案")


def scenario(p, url, a, store, fx):
    raw = sorted(glob.glob(os.path.join(a.r47, "raw", "0050_*.json")) + glob.glob(os.path.join(a.r47, "raw", "2330_*.json")))
    man = os.path.join(a.r47, "manifest.json")
    step("R47 真檔數量", len(raw) == 176, f"{len(raw)} 檔")

    # A. 真檔：封存回應
    p.choose("來源方式", "官方封存回應")
    step("沒有檔案時不能預覽", not p.button("預覽驗證").is_enabled())
    p.upload("原 manifest.json", [man])
    p.fill("原 manifest 放在哪裡", WHERE)
    p.upload("要匯入的檔案", raw)
    p.click("選填：代號")
    time.sleep(.5)
    p.upload("鏡像檔", [os.path.join(a.mirror, s + ".csv") for s in ("0050", "2330")])
    p.click("預覽驗證")
    ok = p.wait("預覽結果（尚未寫入）", 180)
    t = p.text()
    step("真檔預覽", ok and "可匯入 176 檔、3547 列（新增 3547、不變 0）；不匯入 0 檔" in t, next((x for x in t.splitlines() if "可匯入" in x), t[-200:]))
    step("預覽沒有寫入任何檔案", tree(store) == {}, f"匯入庫檔案 {len(tree(store))} 個")
    step("預覽顯示來源證據", all(x in t for x in (M.ARCHIVED, WHERE, "2026-12-20T14:26:50.255922+00:00", "exchangeReport/STOCK_DAY")))
    p.shot("01_真檔預覽結果", "//*[contains(text(),'預覽結果')]")
    p.shot("02_真檔來源證據", "//*[text()='查看單檔細節']", "//*[text()='讀到的前幾列']")
    p.click("② 匯入這 176 個檔案")
    ok = p.wait("整批匯入完成：已寫入 176 檔", 240)
    step("真檔匯入", ok, next((x for x in p.text().splitlines() if "已寫入 " in x), ""))
    rows = M.load_official(store)
    log = M.manifest(os.path.join(store, "official"))
    step("磁碟上的來源標籤", {r["source_label"] for r in rows} == {M.ARCHIVED} and {m["source_label"] for m in log} == {M.ARCHIVED}, f"{len(rows)} 列、{len(log)} 筆紀錄")
    step("匯入庫沒有人工下載字樣", not any(M.OFFICIAL.encode() in open(os.path.join(store, k), "rb").read() for k in tree(store)))
    chk = [r["mirror_check"].split(":")[0] for r in rows]
    p.tab("已匯入資料")
    p.wait("官方與鏡像價差明細")
    t = p.text()
    step("已匯入資料頁", "2 檔、3547 列" in t and "2019-01-02～2026-04-30" in t, f"鏡像相同 {chk.count('same')}、不同 {chk.count('diff')}、無此列 {chk.count('no_mirror_row')}")
    time.sleep(1.5)
    p.shot("03_已匯入資料")
    real = [{"file": m["source_file"], "sha256": m["sha256"], "accepted": m["accepted"], "rejected": m["rejected"], "date_range": "~".join(m["date_range"]),
             "source_label": m["source_label"], "source_url": m["provenance"]["source_url"], "fetched_at": m["provenance"]["fetched_at"],
             "manifest_sha256": m["provenance"]["manifest_sha256"]} for m in log]

    # B. 同檔再匯一次、錯標人工下載
    before = tree(store)
    p.reload(url)
    p.fill("你下載檔案的那一頁網址（只記錄，不會連線）", "https://www.twse.com.tw/zh/trading/historical/stock-day.html")
    p.upload("要匯入的檔案", raw[:1])
    p.click("預覽驗證")
    p.wait("預覽結果")
    step("已匯入過的檔不重寫", "同一檔已匯入過" in p.text() and not p.button("② 匯入這 0").is_enabled())
    other = os.path.join(fx, "0050_201901_copy.json")          # 內容多一個換行，雜湊不同，才會走到標籤檢查
    with open(raw[0], "rb") as f, open(other, "wb") as g:
        g.write(f.read() + b"\n")
    p.reload(url)
    p.fill("你下載檔案的那一頁網址（只記錄，不會連線）", "https://www.twse.com.tw/zh/trading/historical/stock-day.html")
    p.upload("要匯入的檔案", [other])
    p.click("預覽驗證")
    p.wait("預覽結果")
    step("封存 JSON 選成人工下載會被拒收", "json_labelled_manual" in p.text() and not p.button("② 匯入這 0").is_enabled())
    p.shot("04_JSON標成人工下載被拒", "//*[contains(text(),'預覽結果')]")
    step("以上操作沒有改動匯入庫", tree(store) == before)

    # C. SYNTHETIC：匯入、衝突、拒收、隔離
    off = tree(os.path.join(store, "official"))
    p.reload(url)
    p.choose("來源方式", "測試假檔")
    step("測試資料有明顯標示", "不是市場價格" in p.text())
    p.upload("要匯入的檔案", [os.path.join(fx, "SYNTHETIC_TWSE_month_9999_11301.csv")])
    p.click("選填：代號")
    time.sleep(.5)
    p.upload("鏡像檔", [os.path.join(fx, "mirror", "9999.csv")])
    p.click("預覽驗證")
    p.wait("預覽結果")
    step("官方與鏡像不同會列出兩邊的值", "相同 2 列、不同 1 列、鏡像沒有 1 列" in p.text() and "100.7" in p.text())
    p.click("② 匯入這 1 個檔案")
    step("假檔匯入測試區", p.wait("整批匯入完成：已寫入 1 檔") and len(M.read_csv(os.path.join(store, "synthetic_test", "prices", "TWSE_9999.csv"))) == 4)
    price = open(os.path.join(store, "synthetic_test", "prices", "TWSE_9999.csv"), "rb").read()

    p.reload(url)
    p.choose("來源方式", "測試假檔")
    p.upload("要匯入的檔案", [os.path.join(fx, n) for n in ("SYNTHETIC_TWSE_conflict_9999_11301.csv", "SYNTHETIC_TWSE_bad_rows.csv", "SYNTHETIC_TWSE_wrong_column.csv")]
             + [os.path.join(fx, "hostile", EVIL)])
    p.click("預覽驗證")
    p.wait("預覽結果")
    t = p.text()
    step("衝突檔整檔拒收並列出庫內值與新值", "與庫內既有值衝突 1 列" in t and "would_overwrite" in t)
    p.shot("05_假檔衝突拒收", "//*[contains(text(),'預覽結果')]")
    step("惡意檔名只當文字顯示", "<img src=x" in t and not p.d.find_elements(By.CSS_SELECTOR, "[data-testid=stMain] img") and p.d.title != "HACKED", p.d.title)
    p.choose("查看單檔細節", "SYNTHETIC_TWSE_bad_rows")
    t = p.text()
    step("逐列拒收原因", all(x in t for x in ("拒收 4 列", "duplicate_identical", "bad_date", "suspicious_ohlc", "bad_number")), "4 種原因都列出")
    p.shot("06_假檔逐列拒收", "//*[text()='查看單檔細節']")
    p.choose("市場", "上櫃")
    step("預覽後改選項要重新預覽", p.wait("請重新按「預覽驗證」") and not p.d.find_elements(By.XPATH, "//button[contains(.,'② 匯入這')]"))
    step("衝突與拒收沒有改動既有價格", open(os.path.join(store, "synthetic_test", "prices", "TWSE_9999.csv"), "rb").read() == price)

    p.reload(url)
    p.choose("來源方式", "測試假檔")
    p.choose("市場", "上櫃")
    p.upload("要匯入的檔案", [os.path.join(fx, "SYNTHETIC_TPEx_month_9998_11301.xlsx")])
    p.click("預覽驗證")
    p.wait("預覽結果")
    p.click("② 匯入這 1 個檔案")
    step("XLSX 匯入測試區", p.wait("整批匯入完成：已寫入 1 檔") and os.path.isfile(os.path.join(store, "synthetic_test", "prices", "TPEx_9998.csv")))

    p.reload(url)
    p.choose("來源方式", "官網人工下載")
    p.fill("你下載檔案的那一頁網址（只記錄，不會連線）", "https://www.twse.com.tw/")
    p.upload("要匯入的檔案", [os.path.join(fx, "SYNTHETIC_TWSE_bad_rows.csv")])
    p.click("預覽驗證")
    p.wait("預覽結果")
    step("假檔不能標成官方", "synthetic_labelled_official" in p.text())
    step("官方區在假檔操作前後逐檔相同", tree(os.path.join(store, "official")) == off, f"{len(off)} 個檔")
    p.tab("已匯入資料")
    p.click("測試區")
    p.wait("9999")
    p.settle()
    time.sleep(1.5)
    step("測試區頁面標示測試資料", "測試資料：以下是編造的假檔" in p.text())
    p.shot("07_測試區")
    p.tab("上櫃公司行動")
    p.wait("未知（unknown）清單")
    t = p.text()
    step("上櫃 24 份與未知清單", "已匯入 0／24" in t and "82 項" in t and "下市結算價" in t)
    p.shot("08_上櫃狀態與未知清單")
    return real


def main():
    ap = argparse.ArgumentParser()
    for k in ("--r47", "--mirror", "--out"):
        ap.add_argument(k, required=True, type=os.path.abspath)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    if os.listdir(a.out):
        raise SystemExit("輸出目錄必須是空的")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory() as tmp:
        store, fx = os.path.join(tmp, "store"), os.path.join(tmp, "fx")
        F.write_all(fx)
        os.makedirs(os.path.join(fx, "mirror"))
        os.makedirs(os.path.join(fx, "hostile"))
        with open(os.path.join(fx, "mirror", "9999.csv"), "w", encoding="utf-8") as f:
            f.write("date,market,open,high,low,close,volume,value,source\n2024-01-02,TWSE,100,101.5,99,100.7,1234000,123400000,SYNTHETIC mirror\n"
                    "2024-01-03,TWSE,100.5,102,100,101,2000500,202050500,SYNTHETIC mirror\n2024-01-04,TWSE,,,,,0,0,SYNTHETIC mirror\n")
        with open(os.path.join(fx, "hostile", EVIL), "wb") as f:
            f.write(F.csv_bytes([["SYNTHETIC"], ["<script>document.title='HACKED'</script>"]]))
        url = f"http://127.0.0.1:{port}"
        srv = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "research_import_app_r55.py", "--server.address", "127.0.0.1", "--server.port", str(port),
                                "--server.headless", "true", "--browser.gatherUsageStats", "false", "--server.maxUploadSize", "50"], cwd=HERE, env=dict(os.environ, RESEARCH_IMPORT_STORE=store),
                               stdout=open(os.path.join(a.out, "server_log.txt"), "w"), stderr=subprocess.STDOUT)
        xv = subprocess.Popen(["Xvfb", ":78", "-screen", "0", "1280x1500x24"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.environ["DISPLAY"] = ":78"
        d, real, err = None, [], ""
        try:
            time.sleep(4)
            o = webdriver.WebKitGTKOptions()
            o.binary_location = glob.glob("/usr/lib/*/webkit2gtk-4.1/MiniBrowser")[0]
            o.add_argument("--automation")
            d = webdriver.WebKitGTK(options=o, service=webdriver.WebKitGTKService("/usr/bin/WebKitWebDriver"))
            d.set_window_size(1240, 1440)
            p = Page(d, a.out)
            p.reload(url)
            real = scenario(p, url, a, store, fx)
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:500]}"
            step("操作中斷", False, err)
            if d:
                d.save_screenshot(os.path.join(a.out, "99_中斷畫面.png"))
        finally:
            if d:
                d.quit()
            for x in (srv, xv):
                x.terminate()
                x.wait()
    log = open(os.path.join(a.out, "server_log.txt"), encoding="utf-8").read()
    step("伺服器紀錄沒有例外", "Traceback" not in log)
    bad = [s for s in steps if not s["ok"]]
    with open(os.path.join(a.out, "e2e_result.json"), "w", encoding="utf-8") as f:
        json.dump({"steps": len(steps), "failed": len(bad), "detail": steps}, f, ensure_ascii=False, indent=1)
    if real:
        M.write_atomic(os.path.join(a.out, "real_files.csv"), b"\xef\xbb\xbf" + M.csv_data(real, list(real[0])))
    print(f"共 {len(steps)} 步，不符 {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
