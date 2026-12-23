# -*- coding: utf-8 -*-
"""【R56】本機測試替身：同一個主介面 dashangdao.py，真的登入；沒有正式帳密、資料庫與外網。"""
import json
import os
import subprocess
import sys
import tomllib

import pytest

import start_main_local as L

HERE = os.path.dirname(os.path.abspath(__file__))
needs_main = pytest.mark.skipif(not os.path.isfile(os.path.join(HERE, "dashangdao.py")), reason="需要完整主程式")


def test_standin_settings_hold_only_random_local_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPABASE_KEY", "do-not-pass")
    monkeypatch.setenv("FINMIND_TOKEN", "do-not-pass")
    a, b = L.prepare(str(tmp_path / "a"), 8601), L.prepare(str(tmp_path / "b"), 8601)
    with open(tmp_path / "a" / "standin_secrets.toml", "rb") as f:
        sec = tomllib.load(f)
    assert set(sec) == {"radar_secrets"} and set(sec["radar_secrets"]) == {"commander_pin", "viewer_pin"}
    assert len({a["admin"], a["viewer"], b["admin"], b["viewer"]}) == 4
    assert "do-not-pass" not in json.dumps(a["env"]) and not {"SUPABASE_KEY", "FINMIND_TOKEN"} & set(a["env"])
    assert "127.0.0.1" in a["cmd"] and a["cmd"][4].endswith("main_standin_r56.py") and a["env"]["RESEARCH_IMPORT_STORE"].startswith(str(tmp_path / "a"))


def test_mode_uses_existing_settings_only_when_present(tmp_path):
    assert L.pick_mode("auto", [str(tmp_path / "none.toml")]) == "standin"
    p = tmp_path / "secrets.toml"
    p.write_text("x", encoding="utf-8")
    assert L.pick_mode("auto", [str(p)]) == "existing" and L.pick_mode("standin", [str(p)]) == "standin"
    with pytest.raises(SystemExit):
        L.pick_mode("existing", [str(tmp_path / "none.toml")])


NET = """
import socket, sys
import main_standin_r56 as S
S.block_network(sys.argv[1])
import requests
r = requests.get("https://api.finmindtrade.com/api/v4/data?token=SECRET", timeout=3)
assert r.status_code == 200 and r.json()["data"] == []
for bad in (("203.0.113.9", 443), ("example.com", 80)):
    try:
        socket.create_connection(bad, timeout=2)
    except OSError as e:
        assert "替身" in str(e), e
    else:
        raise SystemExit("外網沒有擋住")
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
socket.create_connection(s.getsockname(), timeout=2).close()
log = open(sys.argv[1], encoding="utf-8").read()
assert "api.finmindtrade.com" in log and "SECRET" not in log
print("OK")
"""


def test_network_is_blocked_and_only_hosts_are_logged(tmp_path):
    r = subprocess.run([sys.executable, "-c", NET, str(tmp_path / "hosts.txt")], cwd=HERE, capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "OK", r.stderr[-1500:]


PROBE = """
import json, os, sys
from streamlit.testing.v1 import AppTest
main, code = sys.argv[1:3]
at = AppTest.from_file(main, default_timeout=100)
at.secrets["radar_secrets"] = {"commander_pin": "LOCAL-A", "viewer_pin": "LOCAL-V"}
at.run()
at.text_input(key="login_pin_input").set_value(code)
[b for b in at.button if "登入" in b.label][0].click().run()
at.radio(key="main_nav_section").set_value("📊 策略回測").run()
at.toggle(key="lz_r55import").set_value(True).run()
b = {x.key: x.disabled for x in at.button if x.key and x.key.startswith("ri55")}
print("RESULT " + json.dumps({"role": at.session_state["user_role"], "exceptions": [e.value for e in at.exception], "buttons": b,
      "panel_errors": [e.value for e in at.error if "研究資料匯入" in e.value], "store": os.path.exists(os.environ["RESEARCH_IMPORT_STORE"])}))
"""


@needs_main
@pytest.mark.parametrize("code,role", [("LOCAL-A", "admin"), ("LOCAL-V", "viewer")])
def test_real_main_interface_login_reaches_import_panel(tmp_path, code, role):
    p = L.prepare(str(tmp_path / "run"), 8601)
    r = subprocess.run([sys.executable, "-c", PROBE, os.path.join(HERE, "main_standin_r56.py"), code], cwd=p["dir"], env=dict(p["env"], PYTHONPATH=HERE),
                       capture_output=True, text=True, timeout=280)
    line = [x for x in r.stdout.splitlines() if x.startswith("RESULT ")]
    assert line, r.stdout[-800:] + r.stderr[-2000:]
    got = json.loads(line[0][7:])
    assert got["role"] == role and got["exceptions"] == [] and got["panel_errors"] == [] and "ri55_preview" in got["buttons"] and not got["store"]


def test_start_command_really_serves(tmp_path):
    """啟動指令的參數有錯時，伺服器起不來；只看 prepare() 的內容查不出來。"""
    import socket
    import time
    import urllib.request
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    p = L.prepare(str(tmp_path / "run"), port)
    srv = subprocess.Popen(p["cmd"], cwd=p["dir"], env=p["env"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(60):
            try:
                assert urllib.request.urlopen(p["url"] + "/_stcore/health", timeout=2).status == 200
                return
            except OSError:
                assert srv.poll() is None, srv.stdout.read()
                time.sleep(.3)
        raise AssertionError("沒有啟動")
    finally:
        srv.terminate()
        srv.wait()
