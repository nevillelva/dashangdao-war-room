#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【R76-C】隔離候選版整站實跑（AppTest，合成資料、斷網、暫存副本）：兩種角色走主要操作路徑，三種資料情境的提示要分得開。
python3 test_r76_ui_app.py［情境 角色］；不帶參數時逐一另開程序，互不影響快取。真瀏覽器驗收另見 r76_ui_acceptance.py。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CASES = (("gap", "viewer"), ("gap", "admin"), ("fail", "viewer"), ("empty", "admin"))


def run_case(scenario, role):
    sys.path.insert(0, HERE)
    import start_candidate as SC
    root = tempfile.mkdtemp(prefix="r76app_")
    work = os.path.join(root, "app")
    pins = SC.prepare(HERE, work)
    env = SC.child_env(os.environ, work, scenario, "測試", False)
    os.environ.clear()
    os.environ.update(env)
    os.chdir(work)
    sys.path[:] = [work] + [p for p in sys.path if os.path.abspath(p or ".") != HERE]
    from google.protobuf.json_format import MessageToDict
    from streamlit.testing.v1 import AppTest
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + f"[{scenario}/{role}] {name}" + ("" if ok else f" -> {str(info)[:300]}"), flush=True)
        if not ok:
            fails.append(name)

    def screen():
        out = []

        def walk(n):
            pr = getattr(n, "proto", None)
            if hasattr(pr, "DESCRIPTOR"):
                out.append(json.dumps(MessageToDict(pr), ensure_ascii=False))
            for c in (getattr(n, "children", None) or {}).values():
                walk(c)
        walk(at._tree)
        for d in at.dataframe:
            out.append(d.value.to_csv())
        return "\n".join(out)

    at = AppTest.from_file("candidate_app.py", default_timeout=600).run()
    at.text_input(key="login_pin_input").set_value("不對的碼")
    login = lambda: next(b for b in at.button if "登入作戰室" in b.label).click()   # noqa: E731
    login()
    at.run()
    check("錯的登入碼進不去", not [r for r in at.radio if r.key == "main_nav_section"])
    at.text_input(key="login_pin_input").set_value(pins[role])
    login()
    at.run()
    pages = {}
    for nav in list(at.radio(key="main_nav_section").options):
        at.radio(key="main_nav_section").set_value(nav)
        at.run()
        if nav.endswith("情報覆盤"):
            at.button(key="fh_screener_btn").click()
            at.run()
        pages[nav[2:]] = screen()
        check(f"{nav} 無例外", not at.exception, [e.value for e in at.exception])
    every = "\n".join(pages.values())
    war, fin, etf = pages["盤中作戰"], pages["情報覆盤"], pages["ETF月配"]
    check("版本與合成資料標示", "R76 候選版｜合成資料" in every)
    if role == "viewer":
        check("唯讀看不到私人標籤、持倉、內部內容", "合成私人" not in every and "我的持倉" not in every, every[max(0, every.find("合成私人") - 80):][:200])
    else:
        check("管理者看得到候選策略開關狀態", "本益比候選策略" in war)
    if scenario == "gap":
        import importlib.util
        if importlib.util.find_spec("data_status"):
            check("法人整批缺：明示停止訊號", "不產生訊號" in war and "缺法人 10" in war)
        else:
            check("沒有資料狀態模組：顯示未知", "資料狀態未知" in war)
        check("本益比整體品質", "實際對應交易日" in war and "整列未同步 1" in war)
        check("ETF：缺價／同步／QC", "缺價 1 檔（0056）" in etf and "已同步" in etf and "待確認" in etf)
        check("財報：季度／抓取日／狀態／來源", all(x in fin for x in ("資料季度", "抓取日", "同步落後", "無季度資料", "FinMind", "本益比資料日")))
        at.radio(key="main_nav_section").set_value("🔴 盤中作戰")
        at.run()
        opts = at.selectbox(key="qo_card_pick").options
        check("公開觀察清單可用", {"2330", "2317", "2303", "2454", "2412", "5871"} <= {o.split()[0] for o in opts}, opts)
        for code, want in (("2317", "不是正值"), ("5871", "空白"), ("2454", "互相衝突"), ("2330", None)):
            at.selectbox(key="qo_card_pick").select(next(o for o in at.selectbox(key="qo_card_pick").options if o.startswith(code)))
            at.run()
            picked = at.selectbox(key="qo_card_pick").value
            check(f"{code} 選了不會被清掉", str(picked).startswith(code), picked)
            if not str(picked).startswith(code):
                continue
            at.button(key="qo_load_full_card_btn").click()
            at.run()
            card = "\n".join(m.value for m in at.markdown if "官方本益比無法判定" in m.value or "PE <strong" in m.value)
            check(f"{code} 戰卡本益比品質", ("官方本益比無法判定" in card and want in card) if want else (card and "官方本益比無法判定" not in card), card[:200])
            if want:
                check(f"{code} 地雷不顯示成安全", "地雷無法判定" in card or "依較早本益比" in card, card[:200])
    if scenario == "fail":
        check("行情／本益比來源失敗", "資料狀態" in war and "上市本益比讀取失敗" in war)
        check("清單讀取失敗不說沒有資料", "讀取失敗，目前顯示預設清單" in war)
        check("財報來源失敗不說沒有符合", "財報資料讀取失敗" in fin and "沒有符合篩選條件的股票" not in fin)
        check("ETF 同步與 QC 失敗", "同步狀態讀取失敗" in etf and "查證資料讀取失敗" in etf)
    if scenario == "empty":
        check("沒有紀錄與失敗分開", "上市本益比沒有紀錄" in war and "讀取失敗" not in war)
        check("清單沒有存過資料", "雲端沒有存過資料" in war)
        check("財報沒有掃描紀錄", "目前沒有任何掃描紀錄" in fin)
        check("ETF 沒有同步紀錄", "沒有同步紀錄" in etf)
    shutil.rmtree(root, ignore_errors=True)
    sys.stdout.flush()
    os._exit(1 if fails else 0)          # 背景執行緒不等


def main():
    bad = 0
    for s, r in CASES:
        p = subprocess.run([sys.executable, os.path.abspath(__file__), s, r], capture_output=True, text=True, timeout=500)
        print("\n".join(x for x in p.stdout.splitlines() if x.startswith(("PASS", "FAIL"))))
        if p.returncode:
            bad += 1
            print(f"FAIL {s}/{r} 結束碼 {p.returncode}\n" + (p.stdout + p.stderr)[-2500:])
    print("全部通過" if not bad else f"失敗 {bad} 組")
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run_case(*sys.argv[1:])
    sys.exit(main())
