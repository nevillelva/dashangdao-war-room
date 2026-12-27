#!/usr/bin/env python3
"""R78 synthetic interactive acceptance. Fixed viewport, one page admin→viewer.

python r78_ui_acceptance.py r78_ui_out [--browser /path/to/real/chromium]
No deployment, no production credentials. A successful run is browser emulation,
not phone hardware acceptance or evidence of a persistent hosted entry point.
"""
import argparse
import json
import os
import re
import time
import urllib.request

from playwright.sync_api import sync_playwright
import start_candidate as SC


VIEWPORTS = {'desktop': {'width': 1440, 'height': 900},
             'mobile': {'width': 390, 'height': 844}}


def ready(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(90):
        try:
            with opener.open(url + '/_stcore/health', timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError('candidate health check did not succeed')


def idle(page):
    page.wait_for_timeout(1500)
    page.wait_for_function('''() => !document.querySelector('[data-testid="stStatusWidget"]') &&
      !document.querySelector('[data-stale="true"]')''', timeout=240000)
    page.wait_for_timeout(500)


def sidebar(page):
    side = page.locator('[data-testid=stSidebar]')
    if (side.bounding_box() or {'x': -1})['x'] < 0:
        page.locator('[data-testid=stExpandSidebarButton]').first.click()
        page.wait_for_function("() => document.querySelector('[data-testid=stSidebar]').getBoundingClientRect().x >= 0")
    return side


def nav(page, name, mobile):
    sidebar(page).locator('[data-testid=stRadio] label', has_text=name).first.click()
    idle(page)
    if mobile:
        sidebar(page).locator('[data-testid=stSidebarHeader]').hover()
        page.locator('[data-testid=stSidebarCollapseButton] button').first.click()
        page.wait_for_timeout(800)


def login(page, pin):
    page.locator('input[type=password]').fill(pin, timeout=240000)
    page.keyboard.press('Enter')
    idle(page)
    page.get_by_role('button', name='登入作戰室').click()
    page.locator('[data-testid=stSidebar]').wait_for(state='attached', timeout=240000)
    idle(page)


def main(out, executable=None):
    os.makedirs(out, exist_ok=True)
    report = {'build': SC.build_id(), 'data': 'synthetic',
              'phone_hardware_verified': False, 'hosted_entry_verified': False,
              'checks': [], 'errors': []}
    def check(label, ok):
        report['checks'].append({'name': label, 'passed': bool(ok)})
        if not ok:
            raise AssertionError(label)
    def capture(page, label, viewport):
        check(label + ': fixed viewport', page.viewport_size == viewport)
        check(label + ': no exception', page.locator('[data-testid=stException]').count() == 0)
        check(label + ': page overflow', page.evaluate('document.documentElement.scrollWidth-window.innerWidth') <= 1)
        # Capture the actual viewport, never inflate height to simulate a phone.
        page.screenshot(path=os.path.join(out, label + '.png'), full_page=False)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(**({'executable_path': executable} if executable else {}))
            try:
                # Preserve gap/fail at both sizes; add normal+strict on desktop.
                for scenario, strict in (('gap', False), ('fail', False), ('normal', True)):
                    p, pins, root, _ = SC.launch(scenario, 8678, strict=strict, build=report['build'])
                    try:
                        url = 'http://127.0.0.1:8678'
                        ready(url)
                        sizes = VIEWPORTS.items() if scenario != 'normal' else [('desktop', VIEWPORTS['desktop'])]
                        for size, viewport in sizes:
                            page = browser.new_page(viewport=viewport)
                            label = scenario + ('-strict' if strict else '') + '-' + size
                            try:
                                page.goto(url)
                                login(page, pins['admin'])
                                # Keep this page and context throughout the role transition.
                                for role in ('admin', 'viewer'):
                                    prefix = label + '-' + role
                                    nav(page, '盤中作戰', size == 'mobile')
                                    banner = page.locator('[data-testid=candidate-banner]').inner_text()
                                    check(prefix + ': version banner', report['build'] in banner)
                                    check(prefix + ': strict switch reflected', ('本益比候選策略：開啟' in banner) == strict)
                                    if scenario in ('gap', 'normal'):
                                        page.locator('.st-key-qo_card_pick [role=combobox]').click()
                                        page.get_by_role('option', name=re.compile('2317')).click()
                                        idle(page)
                                        page.get_by_role('button', name=re.compile('查看.*2317.*完整戰卡')).click()
                                        idle(page)
                                        check(prefix + ': card PE quality', '官方本益比無法判定' in page.locator('body').inner_text())
                                    capture(page, prefix + '-card', viewport)
                                    nav(page, '情報覆盤', size == 'mobile')
                                    page.get_by_role('button', name=re.compile('開始篩選')).click()
                                    idle(page)
                                    body = page.locator('body').inner_text()
                                    if scenario in ('gap', 'normal'):
                                        check(prefix + ': financial metadata', all(s in body for s in ('資料來源：FinMind', '抓取日', '同步落後')))
                                        check(prefix + ': financial table rendered', page.locator('[data-testid=stDataFrame]').count() > 0)
                                    else:
                                        check(prefix + ': financial failure distinguished', '財報資料讀取失敗' in body and '沒有符合篩選條件的股票' not in body)
                                    capture(page, prefix + '-finance', viewport)
                                    nav(page, 'ETF月配', size == 'mobile')
                                    status = page.locator('[data-testid=stExpander]', has_text='ETF 資料狀態').first
                                    details = status.locator('details')
                                    if not details.evaluate('e => e.open'):
                                        status.locator('summary').click()
                                    text = status.inner_text()
                                    if scenario in ('gap', 'normal'):
                                        check(prefix + ': ETF status', all(s in text for s in ('缺價 1 檔（0056）', '待確認', '00679B')))
                                    else:
                                        check(prefix + ': ETF QC failure', '查證資料讀取失敗' in text)
                                    page.get_by_role('tab', name=re.compile('組合歷史回測')).click()
                                    if scenario in ('gap', 'normal'):
                                        pending = page.locator('[data-testid=stExpander]', has_text='資料待確認（暫不開放選用）').first
                                        pending.locator('summary').click()
                                        check(prefix + ': QC explanation', '所以先不算進報酬' in pending.inner_text())
                                        page.locator('.st-key-etf_bt_codes [role=combobox]').click()
                                        check(prefix + ': pending ETF excluded from options', not page.get_by_role('option', name=re.compile('00679B')).count())
                                        page.keyboard.press('Escape')
                                    else:
                                        check(prefix + ': QC failure blocks backtest', '組合回測先不開放' in page.locator('body').inner_text())
                                    capture(page, prefix + '-etf', viewport)
                                    if role == 'admin':
                                        sidebar(page).get_by_role('button', name=re.compile('登出')).click()
                                        idle(page)
                                        check(prefix + ': logout login wall', page.locator('input[type=password]').is_visible())
                                        login(page, pins['viewer'])
                                    else:
                                        check(prefix + ': private ETF tabs hidden', not page.get_by_role('tab', name=re.compile('我的持倉|買賣紀錄')).count())
                                        for dest in ('盤中作戰', '策略回測', '情報覆盤', 'ETF月配', '早盤情報'):
                                            nav(page, dest, size == 'mobile')
                                            body = page.locator('body').inner_text()
                                            check(prefix + ': no admin residue ' + dest, '合成私人' not in body and '我的持倉' not in body)
                            except Exception as exc:
                                report['errors'].append(label + ': ' + str(exc))
                                page.screenshot(path=os.path.join(out, label + '-failure.png'))
                            finally:
                                page.close()
                    finally:
                        SC.stop(p, root)
            finally:
                browser.close()
    except Exception as exc:
        report['errors'].append(str(exc))
    finally:
        with open(os.path.join(out, 'results.json'), 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({'checks': len(report['checks']), 'errors': report['errors']}, ensure_ascii=False))
    return int(bool(report['errors']) or not report['checks'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', nargs='?', default='r78_ui_out')
    parser.add_argument('--browser', help='existing Chromium executable; never installs locally')
    args = parser.parse_args()
    raise SystemExit(main(args.out, args.browser))
