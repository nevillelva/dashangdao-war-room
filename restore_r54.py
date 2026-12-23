# -*- coding: utf-8 -*-
"""【R54】一條命令還原並執行示範。只用 Python 標準庫、bash；git 模式另需 git。

完整包模式（不需 git、不需網路）：python3 code/restore_r54.py --work <空目錄>
git 模式（從基準 commit 套補丁）：  python3 code/restore_r54.py --work <空目錄> --repo <本機 repo 或網址>
順序：套件雜湊 → 基準 commit 與補丁（git 模式）→ 程式與套件逐檔相同 → 本機依賴 → 休市日曆 → 示範。
任何一項不符就停止，不執行示範。結束碼：0 全部通過、1 不符或示範失敗、4 用法錯誤。不改動來源 repo，不 commit、不推送。
需要 Python 3.10 以上。
"""
import sys

if __name__ == "__main__" and not (sys.flags.isolated or getattr(sys.flags, "safe_path", False)):
    del sys.path[0]          # 核對雜湊之前，不讓套件目錄內的同名檔（例如 json.py）蓋過標準庫

import argparse
import ast
import csv
import hashlib
import json
import os
import shutil
import subprocess

ENTRY = ["official_import_r53", "tpex_actions_import_r53", "make_synthetic_fixtures_r53", "build_demo_page_r54"]
CALENDAR = "data/twse_calendar_2019_2026.csv"
YEARS = {str(y) for y in range(2019, 2027)}


class Stop(Exception):
    pass


def say(ok, name, detail=""):
    print(("符合  " if ok else "不符合 ") + name + (f"：{detail}" if detail else ""), flush=True)
    if not ok:
        raise Stop(name)


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def files_under(d):
    return sorted(os.path.relpath(os.path.join(r, f), d).replace(os.sep, "/") for r, dirs, fs in os.walk(d) for f in fs
                  if "__pycache__" not in r.split(os.sep))


def check_package(pkg):
    p = os.path.join(pkg, "SHA256SUMS")
    say(os.path.isfile(p), "套件有 SHA256SUMS")
    with open(p, encoding="utf-8") as f:
        want = {n: h for h, n in (x.rstrip("\n").split("  ", 1) for x in f if x.strip())}
    bad = [n for n, h in want.items() if not os.path.isfile(os.path.join(pkg, n)) or sha(os.path.join(pkg, n)) != h]
    bad += [n + "（不在清單）" for n in files_under(pkg) if n not in want and n != "SHA256SUMS"]
    say(not bad, "套件雜湊", "、".join(bad[:10]) or f"{len(want)} 檔全部相符")


def git(*a, cwd=None):
    r = subprocess.run(["git", "-c", "core.autocrlf=false", *a], cwd=cwd, capture_output=True, text=True, errors="replace")
    return r.returncode, r.stdout.strip(), r.stderr.strip()[-300:]


def from_git(pkg, repo, code):
    with open(os.path.join(pkg, "BASE.json"), encoding="utf-8") as f:
        base = json.load(f)
    rc, _, err = git("clone", "-q", "--no-checkout", repo, code)
    say(rc == 0, "複製 repo 到工作目錄", err)
    rc, _, err = git("checkout", "-q", "--detach", base["commit"], cwd=code)
    _, head, _ = git("rev-parse", "HEAD", cwd=code)
    say(rc == 0 and head == base["commit"], "基準 commit", err if rc else head)
    for p in base["patches"]:
        full = os.path.join(pkg, p)
        rc, _, err = git("apply", "--check", full, cwd=code)
        if rc == 0:
            rc, _, err = git("apply", full, cwd=code)
        say(rc == 0, f"套用補丁 {p}", err or sha(full))


def same_code(pkg, code):
    src = os.path.join(pkg, "code")
    bad = [n for n in files_under(src) if not os.path.isfile(os.path.join(code, n)) or sha(os.path.join(code, n)) != sha(os.path.join(src, n))]
    say(not bad, "還原後程式與套件逐檔相同", "、".join(bad[:10]) or f"{len(files_under(src))} 檔")


def check_dependencies(code):
    seen, missing, todo = set(), set(), list(ENTRY)
    while todo:
        m = todo.pop()
        if m in seen or m in missing:
            continue
        p = os.path.join(code, m + ".py")
        if not os.path.isfile(p):
            missing.add(m)
            continue
        seen.add(m)
        with open(p, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for n in ast.walk(tree):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and n.module and not n.level else []
            for x in {x.split(".")[0] for x in names} - sys.stdlib_module_names:
                todo.append(x)
    say(not missing, "本機依賴齊全", "缺 " + "、".join(sorted(missing)) if missing else "、".join(sorted(seen)))
    r = subprocess.run([sys.executable, "-B", "-c", "import " + ", ".join(ENTRY)], cwd=code, capture_output=True, text=True, errors="replace")
    say(r.returncode == 0, "模組可以載入", r.stderr.strip()[-300:])


def check_calendar(code):
    p = os.path.join(code, CALENDAR)
    say(os.path.isfile(p), "休市日曆存在", CALENDAR)
    with open(p, encoding="utf-8", newline="") as f:
        years = {r["date"][:4] for r in csv.DictReader(f) if r["kind"] == "market_closed"}
    say(YEARS <= years, "休市日曆涵蓋 2019–2026", sha(p))


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="R54 還原並執行示範")
    ap.add_argument("--work", required=True, help="空的工作目錄")
    ap.add_argument("--repo", help="給了就從基準 commit 套補丁還原；不給就用套件內的程式")
    ap.add_argument("--package", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        a = ap.parse_args(argv)
    except SystemExit as x:
        return 4 if x.code else 0
    work, code = os.path.abspath(a.work), os.path.join(os.path.abspath(a.work), "code")
    if os.path.exists(work) and (not os.path.isdir(work) or os.listdir(work)):
        print(f"用法錯誤：{a.work} 不是空目錄", file=sys.stderr)
        return 4
    try:
        check_package(a.package)
        os.makedirs(work, exist_ok=True)
        if a.repo:
            from_git(a.package, os.path.abspath(a.repo) if os.path.isdir(a.repo) else a.repo, code)
        else:
            shutil.copytree(os.path.join(a.package, "code"), code, ignore=shutil.ignore_patterns("__pycache__"))
        same_code(a.package, code)
        check_dependencies(code)
        check_calendar(code)
        rc = subprocess.run(["bash", os.path.join(code, "run_r53_demo.sh")],
                            env=dict(os.environ, PY=sys.executable, OUT=os.path.join(work, "demo"), PYTHONDONTWRITEBYTECODE="1")).returncode
        say(rc == 0, "示範", f"結束碼 {rc}")
    except (Stop, OSError, ValueError, KeyError) as x:
        if not isinstance(x, Stop):
            print(f"不符合 {type(x).__name__}：{x}")
        print("還原結果：失敗")
        return 1
    print("還原結果：通過")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
