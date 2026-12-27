#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76】真瀏覽器驗收（合成資料候選版）：桌面 1440 與手機 390 寬度、管理者與唯讀、主要分頁、缺漏與來源失敗情境。
    python r76_ui_acceptance.py 輸出目錄        需要 playwright 與 chromium（GitHub Actions 內執行）。任何一項失敗即非零結束。
手機寬度是瀏覽器模擬，不代表實機驗收。"""
import json
import os
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

import start_candidate as SC

NAVS = ("盤中作戰", "策略回測", "情報覆盤", "ETF月配", "早盤情報")
CASES = (("gap", "admin"), ("gap", "viewer"), ("fail", "viewer"), ("empty", "admin"))
SIZES = {"desktop": {"width": 1440, "height": 900}, "mobile": {"width": 390, "height": 844}}


def wait_up(url):
    for _ in range(120):
        try:
            urllib.request.urlopen(url + "/_stcore/health", timeout=2)
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError("候選版沒有啟動")


def idle(page):
    """等 Streamlit 這一輪執行完。"""
    page.wait_for_timeout(1500)
    page.wait_for_function("""() => !document.querySelector('[data-testid="stStatusWidget"]') &&
        !document.querySelector('[data-stale="true"]')""", timeout=240000)
    page.wait_for_timeout(1500)


def main(out):
    os.makedirs(out, exist_ok=True)
    results = []

    def check(where, name, ok, info=""):
        results.append({"情境": where, "檢查": name, "通過": bool(ok), "說明": "" if ok else str(info)[:300]})
        print(("PASS " if ok else "FAIL ") + f"[{where}] {name}" + ("" if ok else f" -> {str(info)[:200]}"), flush=True)

    build = SC.build_id()
    port = 8600
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for scenario, role in CASES:
            port += 1
            p, pins, root, _ = SC.launch(scenario, port, False, build)
            url = f"http://127.0.0.1:{port}"
            try:
                wait_up(url)
                for size, view in SIZES.items():
                    where = f"{scenario}-{role}-{size}"
                    page = browser.new_page(viewport=view)
                    try:
                        page.goto(url)
                        page.locator("input[type=password]").fill(pins[role], timeout=240000)
                        page.keyboard.press("Enter")
                        idle(page)
                        page.get_by_role("button", name="登入作戰室").click()
                        page.locator("[data-testid=candidate-banner]").wait_for(timeout=240000)
                        idle(page)
                        check(where, "版本與合成資料標示", build[:12] in page.locator("[data-testid=candidate-banner]").inner_text())
                        for nav in NAVS:
                            label = page.locator("[data-testid=stRadio] label", has_text=nav).first
                            off = lambda: (label.bounding_box() or {"x": -1})["x"] < 0      # noqa: B023,E731  手機寬度：選單收在畫面外的側欄
                            if off():
                                page.locator("[data-testid=stExpandSidebarButton]").first.click()
                                page.wait_for_function("() => document.querySelector('[data-testid=stSidebar]').getBoundingClientRect().x >= 0", timeout=30000)
                                page.wait_for_timeout(500)
                                check(where, f"{nav} 側欄可展開", not off())
                            label.click()
                            idle(page)
                            if size == "mobile" and not off():
                                page.locator("[data-testid=stSidebarHeader]").hover()
                                page.locator("[data-testid=stSidebarCollapseButton] button").first.click()
                                page.wait_for_timeout(800)
                            body = page.locator("body").inner_text()
                            check(where, f"{nav} 無例外", not page.locator("[data-testid=stException]").count(), body[:200])
                            if role == "viewer":
                                check(where, f"{nav} 看不到私人資料", "合成私人" not in body and "我的持倉" not in body)
                            over = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                            check(where, f"{nav} 沒有整頁橫向捲動", over <= 1, f"超出 {over}px")
                            # Streamlit 內層容器捲動：先把視窗拉高才拍得到整頁
                            height = page.evaluate("Math.min(6000, Math.max(...[...document.querySelectorAll('*')].map(e => e.scrollHeight)))")
                            page.set_viewport_size({"width": view["width"], "height": max(view["height"], height)})
                            page.wait_for_timeout(800)
                            page.screenshot(path=os.path.join(out, f"{where}-{NAVS.index(nav) + 1}.png"))
                            page.set_viewport_size(view)
                    except Exception as e:  # noqa: BLE001
                        check(where, "操作流程完成", False, f"{type(e).__name__}: {e}")
                        page.screenshot(path=os.path.join(out, f"{where}-error.png"))
                    finally:
                        page.close()
            finally:
                SC.stop(p, root)
        browser.close()
    bad = [r for r in results if not r["通過"]]
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as f:
        json.dump({"版本": build, "資料性質": "合成資料", "檢查數": len(results), "失敗": len(bad), "明細": results}, f, ensure_ascii=False, indent=1)
    print(f"檢查 {len(results)} 項、失敗 {len(bad)}")
    return 1 if bad or not results else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "candidate_out"))
