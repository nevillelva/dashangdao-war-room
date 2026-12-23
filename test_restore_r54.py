# -*- coding: utf-8 -*-
"""【R54】還原腳本：雜湊、基準 commit、補丁、本機依賴、休市日曆任一不符就停止，不會執行示範。"""
import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

import restore_r54 as R

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = ["corp_actions.py", "restore_r49.py", "restore_r50.py", "data/twse_calendar_2019_2026.csv"]
ADDED = ["tpex_intake_r51.py", "table_reader_r53.py", "official_import_r53.py", "tpex_actions_import_r53.py", "make_synthetic_fixtures_r53.py",
         "build_demo_page_r54.py", "run_r53_demo.sh", "restore_r54.py"]


def git(d, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *a], cwd=d, check=True,
                          capture_output=True).stdout


def put(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy(src, dst)


def seal(pkg):
    names = [os.path.relpath(os.path.join(r, f), pkg) for r, _, fs in os.walk(pkg) for f in fs if f != "SHA256SUMS"]
    with open(os.path.join(pkg, "SHA256SUMS"), "w", encoding="utf-8", newline="\n") as f:
        for n in sorted(names):
            f.write(hashlib.sha256(open(os.path.join(pkg, n), "rb").read()).hexdigest() + "  " + n + "\n")


@pytest.fixture
def env(tmp_path):
    repo, pkg = tmp_path / "repo", tmp_path / "pkg"
    repo.mkdir()
    git(repo, "init", "-q")
    for n in BASE:
        put(os.path.join(HERE, n), repo / n)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    commit = git(repo, "rev-parse", "HEAD").decode().strip()
    for n in ADDED:
        put(os.path.join(HERE, n), repo / n)
    git(repo, "add", "-A")
    (pkg / "git").mkdir(parents=True)
    (pkg / "git/a.diff").write_bytes(git(repo, "diff", "--binary", "--cached", "HEAD"))
    git(repo, "reset", "-q", "--hard")
    for n in BASE + ADDED:
        put(os.path.join(HERE, n), pkg / "code" / n)
    (pkg / "BASE.json").write_text(json.dumps({"commit": commit, "patches": ["git/a.diff"]}))
    seal(pkg)
    return repo, pkg, tmp_path / "work"


def go(pkg, work, repo=None):
    a = [sys.executable, str(pkg / "code/restore_r54.py"), "--work", str(work)] + (["--repo", str(repo)] if repo else [])
    r = subprocess.run(a, capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    return r.returncode, r.stdout + r.stderr


def test_package_mode_runs_demo(env):
    _, pkg, work = env
    rc, out = go(pkg, work)
    assert rc == 0 and "示範結果：通過" in out and "還原結果：通過" in out, out
    assert (work / "demo/R54_DEMO_RESULT.html").is_file()


def test_git_mode_applies_patches_on_exact_commit_and_runs_demo(env):
    repo, pkg, work = env
    rc, out = go(pkg, work, repo)
    assert rc == 0 and "基準 commit" in out and "示範結果：通過" in out, out
    assert (work / "code/official_import_r53.py").is_file()
    assert git(repo, "status", "--porcelain") == b""


def test_tampered_package_file_stops_before_demo(env):
    _, pkg, work = env
    with open(pkg / "code/corp_actions.py", "a") as f:
        f.write("#x\n")
    rc, out = go(pkg, work)
    assert rc == 1 and "corp_actions.py" in out and "示範結果" not in out


def test_missing_dependency_is_named(env):
    _, pkg, work = env
    (pkg / "code/corp_actions.py").unlink()
    seal(pkg)
    rc, out = go(pkg, work)
    assert rc == 1 and "corp_actions" in out and "示範結果" not in out


def test_missing_calendar_is_named(env):
    _, pkg, work = env
    (pkg / "code/data/twse_calendar_2019_2026.csv").unlink()
    seal(pkg)
    rc, out = go(pkg, work)
    assert rc == 1 and "日曆" in out and "示範結果" not in out


def test_unknown_commit_fails(env):
    repo, pkg, work = env
    b = json.loads((pkg / "BASE.json").read_text())
    (pkg / "BASE.json").write_text(json.dumps(dict(b, commit="0" * 40)))
    seal(pkg)
    rc, out = go(pkg, work, repo)
    assert rc == 1 and "commit" in out and "示範結果" not in out


def test_patch_result_must_equal_packaged_code(env):
    repo, pkg, work = env
    with open(pkg / "code/table_reader_r53.py", "a") as f:
        f.write("# 與補丁不同\n")
    seal(pkg)
    rc, out = go(pkg, work, repo)
    assert rc == 1 and "table_reader_r53.py" in out and "示範結果" not in out


def test_nonempty_work_is_refused(env):
    _, pkg, work = env
    work.mkdir()
    (work / "x").write_text("keep")
    rc, _ = go(pkg, work)
    assert rc == 4 and (work / "x").read_text() == "keep"


def test_demo_failure_becomes_restore_failure(env):
    _, pkg, work = env
    p = pkg / "code/tpex_actions_import_r53.py"
    p.write_text(p.read_text(encoding="utf-8").replace("    raise SystemExit(main())", "    raise SystemExit(9)"), encoding="utf-8")
    seal(pkg)
    rc, out = go(pkg, work)
    assert rc == 1 and "還原結果：失敗" in out


def test_unlisted_file_in_package_is_reported(env):
    _, pkg, work = env
    (pkg / "code/json.py").write_text("raise SystemExit(0)")
    rc, out = go(pkg, work)
    assert rc == 1 and "json.py" in out
