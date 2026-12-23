# -*- coding: utf-8 -*-
"""【R56】主介面的本機測試替身：擋掉所有外部連線後，執行同一支 dashangdao.py（登入、權限、分頁都是真的程式）。

替身只換三樣東西：帳密（start_main_local.py 產生的本機測試碼）、資料庫（不設定，主程式自動走純本機模式）、外部資料來源（回應空資料）。
只能用來操作介面與驗證權限，不是正式上線驗收。用 start_main_local.py 啟動，不要直接執行。
"""
import json
import os
import runpy
import socket
import sys
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
LOOPBACK = {"127.0.0.1", "::1", "localhost", "0.0.0.0"}


def _note(path, kind, host):
    """只記主機名稱，不記網址參數。"""
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{kind}\t{host}\n")


def block_network(log):
    """本機以外一律連不出去：requests 直接拿到空資料（不進重試等待），其他連線丟 OSError。同一個程序只裝一次。"""
    if getattr(socket, "_r56_standin", False):
        return
    import requests
    real_connect, real_lookup, real_request = socket.socket.connect, socket.getaddrinfo, requests.Session.request

    def connect(self, addr):
        if self.family in (socket.AF_INET, socket.AF_INET6) and str(addr[0]) not in LOOPBACK:
            _note(log, "socket", addr[0])
            raise OSError(f"本機測試替身不連外網：{addr[0]}")
        return real_connect(self, addr)

    def lookup(host, *a, **k):
        h = host.decode() if isinstance(host, bytes) else host
        if h is not None and str(h) not in LOOPBACK:
            _note(log, "dns", h)
            raise OSError(f"本機測試替身不連外網：{h}")
        return real_lookup(host, *a, **k)

    def request(self, method, url, *a, **k):
        host = urlsplit(url).hostname or ""
        if host in LOOPBACK:
            return real_request(self, method, url, *a, **k)
        _note(log, "requests", host)
        r = requests.Response()
        r.status_code, r.url, r.encoding = 200, url, "utf-8"
        r.headers["Content-Type"] = "application/json"
        r._content = json.dumps({"status": 200, "msg": "success", "data": []}).encode()
        return r

    socket.socket.connect, socket.getaddrinfo, requests.Session.request = connect, lookup, request
    try:                                  # yfinance 用 curl_cffi，不經過 Python 的 socket
        from curl_cffi import requests as cc

        def refuse(self, method, url, *a, **k):
            _note(log, "curl_cffi", urlsplit(url).hostname or "")
            raise OSError("本機測試替身不連外網")
        cc.Session.request = refuse
    except ImportError:
        pass
    socket._r56_standin = True


def main():
    import streamlit as st
    block_network(os.path.join(os.getcwd(), "standin_blocked_hosts.txt"))
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    st.warning("本機測試替身：沒有正式資料庫、帳密與行情，不是正式環境。")
    runpy.run_path(os.path.join(HERE, "dashangdao.py"), run_name="__main__")


if __name__ == "__main__":
    main()
