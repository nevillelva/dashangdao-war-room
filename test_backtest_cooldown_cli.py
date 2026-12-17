"""PR #24 CLI 級測試：backtest_revenue.py／backtest_oldscore.py 的 --cooldown-mode {off,td20,formal}。
以子程序實際執行 CLI（--synthetic --no-upload --json-out 暫存檔），離線、不連網、不連資料庫。
環境變數 CLI_EVIDENCE_LOG 若設定，會把每條命令的 argv、exit code、stdout、stderr、秒數附加寫入該 jsonl 檔。
任何失敗以 exit 1 結束。"""
import json, os, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = ("backtest_revenue.py", "backtest_oldscore.py")
TIME_KEYS = {"ts", "elapsed_s", "total_elapsed_s"}
ENV = dict(os.environ, BT_NULL_REPS="40", BT_BOOT="40", PYTHONHASHSEED="0")
for k in ("SUPABASE_URL", "SUPABASE_KEY", "FINMIND_TOKEN", "GITHUB_RUN_ID"):
    ENV.pop(k, None)
FAILS = []; N = [0]


def check(name, cond, detail=""):
    N[0] += 1
    if not cond:
        FAILS.append(f"{name} {detail}")


def strip(o):
    if isinstance(o, dict):
        return {k: strip(v) for k, v in o.items() if k not in TIME_KEYS}
    if isinstance(o, list):
        return [strip(x) for x in o]
    return o


def run(script, *flags):
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "out.json")
        argv = [sys.executable, os.path.join(HERE, script), "--synthetic", "--no-upload", *flags, "--json-out", out]
        t = time.time()
        p = subprocess.run(argv, cwd=HERE, env=ENV, capture_output=True, text=True, timeout=900)
        secs = round(time.time() - t, 2)
        js = None
        if os.path.exists(out):
            try:
                js = json.load(open(out, encoding="utf-8"))
            except Exception:  # noqa: BLE001
                js = None
    log = os.environ.get("CLI_EVIDENCE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"script": script, "flags": list(flags), "exit": p.returncode, "secs": secs, "python": sys.version.split()[0],
                                "stdout": p.stdout[-3000:], "stderr": p.stderr[-3000:]}, ensure_ascii=False) + "\n")
    return p, js


for s in SCRIPTS:
    p, js = run(s)                                      # 不帶參數＝off
    check(f"{s}/default-exit0", p.returncode == 0, p.stderr[-300:])
    check(f"{s}/default-no-cooldown-field", js is not None and "cooldown" not in js)
    p0, j0 = run(s, "--cooldown-mode", "off")
    check(f"{s}/off-exit0", p0.returncode == 0, p0.stderr[-300:])
    check(f"{s}/off-no-cooldown-field", j0 is not None and "cooldown" not in j0)
    check(f"{s}/off-equals-default", js is not None and j0 is not None and strip(js) == strip(j0))
    pf, jf = run(s, "--cooldown-mode", "formal")
    check(f"{s}/formal-exit0", pf.returncode == 0, pf.stderr[-300:])
    check(f"{s}/formal-mode", jf is not None and (jf.get("cooldown") or {}).get("mode") == "formal", str((jf or {}).get("cooldown")))
    pt, jt = run(s, "--cooldown-mode", "td20")
    check(f"{s}/td20-exit0", pt.returncode == 0, pt.stderr[-300:])
    check(f"{s}/td20-mode", jt is not None and (jt.get("cooldown") or {}).get("mode") == "td20", str((jt or {}).get("cooldown")))
    pb, jb = run(s, "--cooldown-mode", "bogus")
    check(f"{s}/invalid-rejected", pb.returncode != 0 and jb is None and "invalid choice" in pb.stderr, f"exit={pb.returncode} err={pb.stderr[-200:]}")
    pe, je = run(s, "--cooldown-mode")                 # 缺值
    check(f"{s}/missing-value-rejected", pe.returncode != 0 and je is None)
    pu, ju = run(s, "--cooldown-mode", "FORMAL")        # 大小寫不容忍
    check(f"{s}/case-sensitive-rejected", pu.returncode != 0 and ju is None)
    if jf is not None and js is not None:               # 開啟只會改變冷卻相關結果；off 與 formal 不是同一份
        check(f"{s}/formal-differs-from-off", strip(jf) != strip(js))
print(f"斷言 {N[0]}；失敗 {len(FAILS)}")
for f in FAILS:
    print("FAIL", f)
sys.exit(1 if FAILS else 0)
