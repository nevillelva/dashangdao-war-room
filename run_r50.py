# -*- coding: utf-8 -*-
"""【R50】一鍵重跑（只讀本機檔案，不連網、不連資料庫、不下單）。

  python3 run_r50.py --data r48_data --r49 r49_data --r47 r47 --out r50_data [--protocol R50_PROTOCOL.md] [--compare 另一份 r50_data]

步驟：檢查輸入 → restore（R49 還原重建到 <out>/work/r49，再跑 restore_r50 稽核）→ R49 基準（回測＋配對）
      → R50 主回測 → R50 研究回測 → R49/R50 比較（含於前兩步輸出）→ HTML → 測試 → run_manifest.json。
--r49 只讀「明示的獨立輸入」（下列 HAND 與官方表、配對協議），其還原價與結果一律重算，不沿用。
缺任何輸入即結束並列出缺少檔案，不默默改用其他來源。"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HAND = ("actions/mirror_events_source.json", "actions/jump_research.csv", "actions/jumps.csv",
        "actions/citations_2330.csv")
DATA_FILES = ("actions/corporate_actions.csv", "universe/actions_extra.csv", "universe/unexplained_jumps.csv",
              "universe/coverage.csv", "universe/crosscheck.csv", "raw/TAIEX.csv", "adjusted/2330.csv",
              "adjusted/0050.csv")
OFFICIAL = [f"official/twse_actions/{t}_{y}.json" for t in ("TWT49U", "TWTAUU", "TWTB8U") for y in range(2019, 2027)]
TESTS = ("test_r50_data.py", "test_r50_engine.py", "test_r50_research.py", "test_r50_results_ui.py",  # R50
         "test_r49_engine.py", "test_r49_integration.py", "test_r49_paired.py", "test_r49_restore_compare.py",  # 回歸
         "test_r49_results_ui.py", "test_restore_r49.py", "test_r48_backtest.py", "test_corp_actions.py",
         "test_granville.py", "test_granville_bt.py", "test_granville_bt_sens.py", "test_granville_results_ui.py")
RESULTS = ("results/*.csv", "results/*.json", "actions/*.csv", "actions/*.json", "report/R50_report.html")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_sha(path):
    """比對用雜湊：JSON/HTML 內的絕對路徑只保留檔名（換目錄重跑時路徑必然不同）。"""
    with open(path, "rb") as fh:
        raw = fh.read()
    if path.endswith((".json", ".html")):
        raw = re.sub(rb'"/[^"\n]*/([^"/\n]*)"', rb'"\1"', raw)
    return hashlib.sha256(raw).hexdigest()


def check_inputs(data, r49, r47):
    need = [os.path.join(data, p) for p in DATA_FILES] + [os.path.join(r49, p) for p in HAND + tuple(OFFICIAL)] \
        + [os.path.join(r49, "results", "PAIRED_PROTOCOL.md"), os.path.join(r47, "listed.json")]
    missing = [p for p in need if not os.path.isfile(p)]
    if missing:
        raise SystemExit("缺少必要輸入，停止（不以其他來源替代）：\n  " + "\n  ".join(missing))
    return need


def manifest_inputs(data, r49, r47):
    listed = check_inputs(data, r49, r47)
    roots = {"data": data, "r49": r49, "r47": r47}

    def rel(p):
        for k, v in roots.items():
            if os.path.abspath(p).startswith(os.path.abspath(v) + os.sep):
                return k + "/" + os.path.relpath(p, v)
        return p
    out = {rel(p): sha(p) for p in listed}
    raws = sorted(glob.glob(os.path.join(data, "raw", "*.csv")))
    out["data/raw/*.csv (合併雜湊)"] = hashlib.sha256("".join(os.path.basename(p) + sha(p) for p in raws).encode()).hexdigest()
    out["data/raw/*.csv (檔數)"] = str(len(raws))
    return out


def outputs(root):
    return {os.path.relpath(p, root): norm_sha(p) for pat in RESULTS for p in sorted(glob.glob(os.path.join(root, pat)))}


def step(name, args, log, env=None):
    print(f"== {name}", flush=True)
    path = os.path.join(log, name + ".log")
    with open(path, "w", encoding="utf-8") as fh:
        rc = subprocess.run([sys.executable] + args, cwd=HERE, env=env, stdout=fh, stderr=subprocess.STDOUT).returncode
    if rc:
        with open(path, encoding="utf-8", errors="replace") as fh:
            print(fh.read()[-3000:])
        raise SystemExit(f"步驟 {name} 失敗（結束碼 {rc}），紀錄：{path}")


def prepare_work(r49, work):
    """只複製明示的獨立輸入；jumps.csv 另存參考，重算後比對。"""
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(os.path.join(r49, "official"), os.path.join(work, "official"), ignore=shutil.ignore_patterns("*.7z"))
    for p in HAND + ("results/PAIRED_PROTOCOL.md",):
        if p != "actions/jumps.csv":
            os.makedirs(os.path.dirname(os.path.join(work, p)), exist_ok=True)
            shutil.copyfile(os.path.join(r49, p), os.path.join(work, p))


def same_as_given(r49, work):
    """重建的 R49 還原／結果與 --r49 既有檔逐位比較（僅回報，既有檔不存在者略過）。"""
    out = {}
    for pat in ("adjusted/*.csv", "actions/jumps.csv", "actions/coverage.csv", "actions/events.csv",
                "results/trades.csv", "results/paired_events.csv"):
        files = glob.glob(os.path.join(r49, pat))
        if files:
            bad = [os.path.relpath(p, r49) for p in files
                   if not os.path.isfile(os.path.join(work, os.path.relpath(p, r49)))
                   or sha(p) != sha(os.path.join(work, os.path.relpath(p, r49)))]
            out[pat] = {"files": len(files), "different": len(bad), "examples": sorted(bad)[:5]}
    return out


def place_evidence(data, out, evidence):
    """沒有鏡像目錄時，restore_r50 需要已保存的鏡像子集：列為明示輸入並複製到 out。回傳雜湊或 None。"""
    if os.path.isdir(os.path.join(data, "universe", "cache", "TWSE-daily", "data")):
        return None
    if not evidence or not os.path.isfile(evidence):
        raise SystemExit(f"缺少必要輸入，停止：mirror_evidence_a.json（{evidence}；用 --evidence 指定）")
    target = os.path.join(out, "actions", "mirror_evidence_a.json")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.abspath(evidence) != os.path.abspath(target):
        shutil.copyfile(evidence, target)
    return sha(target)


def run(data, r49, r47, out, compare=None, skip_tests=False, protocol=None, evidence=None):
    data, r49, r47, out = map(os.path.abspath, (data, r49, r47, out))
    inputs = manifest_inputs(data, r49, r47)
    target = os.path.join(out, "R50_PROTOCOL.md")
    protocol = os.path.abspath(protocol or target)
    if not os.path.isfile(protocol):
        raise SystemExit(f"缺少必要輸入，停止：研究協議 {protocol}（用 --protocol 指定）")
    os.makedirs(out, exist_ok=True)
    if protocol != target:
        shutil.copyfile(protocol, target)
    inputs["protocol/R50_PROTOCOL.md"] = sha(target)
    got = place_evidence(data, out, evidence or os.path.join(os.path.dirname(protocol), "actions", "mirror_evidence_a.json"))
    if got:
        inputs["actions/mirror_evidence_a.json"] = got
    work, log = os.path.join(out, "work", "r49"), os.path.join(out, "work", "logs")
    if os.path.abspath(work) == r49:
        raise SystemExit("--out 與 --r49 衝突")
    prepare_work(r49, work)
    os.makedirs(log, exist_ok=True)
    res = os.path.join(out, "results")
    env = dict(os.environ, R48_DATA=data, R49_DATA=work, R50_DATA=out, R50_OUT=res, R47_DIR=r47, PYTHONHASHSEED="0")
    step("1_restore_r49", ["restore_r49.py", "--data", data, "--out", work,
                           "--mirror", os.path.join(work, "no_mirror")], log, env)
    step("2_restore_r50", ["restore_r50.py", "--data", data, "--r49", work, "--out", out, "--r47", r47], log, env)
    step("3_r49_engine", ["r49_engine.py", "--data", data, "--r49", work], log, env)
    step("4_r49_paired", ["r49_paired.py", "--data", data, "--r49", work], log, env)
    step("5_r50_engine", ["r50_engine.py", "--data", data, "--r49", work, "--r50", out, "--out", res], log, env)
    step("6_r50_research", ["r50_research.py", "--data", data, "--r49", work, "--r50", out, "--out", res,
                            "--baseline", os.path.join(work, "results", "paired_events.csv")], log, env)
    step("7_report", ["build_report_r50.py", "--data", out, "--r49", work], log, env)
    tests = "略過"
    if not skip_tests:
        step("8_tests", ["-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", *TESTS], log, env)
        with open(os.path.join(log, "8_tests.log"), encoding="utf-8") as fh:
            tests = fh.read().strip().splitlines()[-1]
    man = {"inputs_sha256": inputs, "r49_rebuild_vs_given": same_as_given(r49, work), "tests": tests,
           "outputs_sha256_normalized": outputs(out),
           "code_sha256": {f: sha(os.path.join(HERE, f)) for f in sorted(
               ["run_r50.py", "build_report_r50.py", "r50_results_ui.py", "r50_engine.py", "r50_ledger.py",
                "r50_research.py", "restore_r50.py", "restore_r49.py", "r49_engine.py", "r49_paired.py"])}}
    if compare:
        ref = outputs(os.path.abspath(compare))
        mine = man["outputs_sha256_normalized"]
        man["compare"] = {"reference": os.path.abspath(compare), "n_compared": len(set(ref) & set(mine)),
                          "different": sorted(k for k in set(ref) & set(mine) if ref[k] != mine[k]),
                          "only_reference": sorted(set(ref) - set(mine)), "only_this_run": sorted(set(mine) - set(ref))}
    with open(os.path.join(out, "run_manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(man, fh, ensure_ascii=False, indent=1)
    return man


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for flag, env, rel in (("--data", "R48_DATA", "r48_data"), ("--r49", "R49_DATA", "r49_data"),
                           ("--r47", "R47_DIR", "r47"), ("--out", "R50_DATA", "r50_data")):
        ap.add_argument(flag, default=os.environ.get(env, os.path.join(HERE, "..", rel)))
    ap.add_argument("--compare")
    ap.add_argument("--protocol", help="R50_PROTOCOL.md（預設 <out>/R50_PROTOCOL.md）")
    ap.add_argument("--evidence", help="mirror_evidence_a.json（預設 <protocol 目錄>/actions/）")
    ap.add_argument("--skip-tests", action="store_true")
    a = ap.parse_args()
    m = run(a.data, a.r49, a.r47, a.out, a.compare, a.skip_tests, a.protocol, a.evidence)
    print(json.dumps({k: m[k] for k in ("r49_rebuild_vs_given", "tests", "compare") if k in m}, ensure_ascii=False, indent=1))
