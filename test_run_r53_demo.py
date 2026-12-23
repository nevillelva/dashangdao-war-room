# -*- coding: utf-8 -*-
"""【R54】示範腳本不得假成功：每步比對預期結束碼，任何一步不符，整體結束碼必須非 0。"""
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
NEED = ("corp_actions.py restore_r49.py restore_r50.py tpex_intake_r51.py table_reader_r53.py official_import_r53.py "
        "tpex_actions_import_r53.py make_synthetic_fixtures_r53.py build_demo_page_r54.py run_r53_demo.sh").split()
PAGE = "R54_DEMO_RESULT.html"


@pytest.fixture
def code(tmp_path):
    d = tmp_path / "code"
    (d / "data").mkdir(parents=True)
    for n in NEED:
        if os.path.isfile(os.path.join(HERE, n)):
            shutil.copy(os.path.join(HERE, n), d / n)
    shutil.copy(os.path.join(HERE, "data", "twse_calendar_2019_2026.csv"), d / "data")
    return d


def demo(code, cwd=None, out=None, py=sys.executable):
    env = dict(os.environ, PY=py, OUT=out or str(code.parent / "out"), PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run(["bash", str(code / "run_r53_demo.sh")], env=env, cwd=cwd or str(code.parent), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def test_normal_run_exits_zero_and_shows_expected_and_actual_codes(code):
    rc, out = demo(code)
    assert rc == 0, out
    assert "[exit 0，預期 0：符合]" in out and "[exit 3，預期 3：符合]" in out and "[exit 2，預期 2：符合]" in out
    assert "不符合 0" in out and "示範結果：通過" in out
    assert (code.parent / "out" / PAGE).is_file()


def test_missing_module_fails_whole_demo(code):
    (code / "corp_actions.py").unlink()
    rc, out = demo(code)
    assert rc != 0 and "ModuleNotFoundError" in out and "[exit 1，預期 0：不符合]" in out and "示範結果：失敗" in out


def test_missing_importer_is_not_mistaken_for_expected_partial_reject(code):
    """python 找不到腳本時也是 exit 2，與「部分列拒收」同碼，不能當成符合預期。"""
    (code / "official_import_r53.py").unlink()
    rc, out = demo(code)
    assert rc != 0 and "預期 2：符合" not in out


def test_reject_step_that_succeeds_is_a_failure(code):
    p = code / "official_import_r53.py"
    s = p.read_text(encoding="utf-8")
    assert "synthetic_labelled_official\", \"檔案含" in s
    p.write_text(s.replace('if __name__ == "__main__":\n    raise SystemExit(main())', 'if __name__ == "__main__":\n    main()'), encoding="utf-8")
    rc, out = demo(code)
    assert rc != 0 and "[exit 0，預期 3：不符合]" in out


def test_one_failed_command_is_counted_and_later_steps_still_run(code):
    (code / "tpex_actions_import_r53.py").write_text("import sys\nsys.exit(7)\n", encoding="utf-8")
    rc, out = demo(code)
    assert rc != 0 and "[exit 7，預期 0：不符合]" in out and "== 9" in out


def test_fixture_generator_failure_stops_demo(code):
    (code / "make_synthetic_fixtures_r53.py").unlink()
    rc, out = demo(code)
    assert rc != 0 and "示範結果：通過" not in out


def test_missing_calendar_fails(code):
    (code / "data" / "twse_calendar_2019_2026.csv").unlink()
    rc, out = demo(code)
    assert rc != 0 and "示範結果：通過" not in out


def test_missing_interpreter_fails(code):
    assert demo(code, py="/no/such/python")[0] != 0


def test_existing_output_is_refused(code):
    (code.parent / "out" / "store").mkdir(parents=True)
    assert demo(code)[0] != 0


def test_relative_out_is_relative_to_callers_directory(code, tmp_path):
    w = tmp_path / "caller"
    w.mkdir()
    rc, out = demo(code, cwd=str(w), out="rel_out")
    assert rc == 0, out
    assert (w / "rel_out" / PAGE).is_file() and not (code / "rel_out").exists()
