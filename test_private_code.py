#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私有程式載入器（合成模組）：雜湊釘選、檔名白名單、回讀一致。直接執行：python3 test_private_code.py"""
import os
import sys

import private_code as P
import test_paper_daily as T

SRC = {"paper_signals.py": "VALUE = 41\n", "paper_inputs.py": "import paper_signals\nVALUE = paper_signals.VALUE + 1\n"}


def raises(fn):
    try:
        fn()
    except P.PrivateCodeError as e:
        return str(e)
    raise AssertionError("應該拒絕")


def store(files=SRC):
    digest, row = P.pack(files)
    return digest, T.DB({"ui_selftest_reports": [dict(row, id=1)]})


def test_roundtrip_is_deterministic_and_imports():
    digest, db = store()
    assert P.pack(dict(reversed(list(SRC.items()))))[0] == digest
    path = P.load(db, digest)
    try:
        import paper_inputs
        assert paper_inputs.VALUE == 42 and os.path.dirname(paper_inputs.__file__) == path and sys.path[-1] == path
    finally:
        sys.path.remove(path)
        for m in ("paper_inputs", "paper_signals"):
            sys.modules.pop(m, None)
    assert not db.writes


def test_missing_tampered_and_unpinned_are_refused():
    digest, db = store()
    assert "找不到" in raises(lambda: P.load(db, "0" * 64))
    assert "釘選" in raises(lambda: P.load(db, ""))
    other = P.pack({"paper_signals.py": "VALUE = 0\n"})[1]
    db.src["ui_selftest_reports"][0]["report"] = other["report"]
    assert "雜湊" in raises(lambda: P.load(db, digest))


def test_only_allowlisted_file_names():
    assert "檔名" in raises(lambda: P.pack({"../x.py": "1"}))
    assert "檔名" in raises(lambda: P.pack({"paper_daily.py": "1"}))


def test_bundle_row_survives_main_retention():
    assert P.pack(SRC)[1]["created_at"].startswith("21")


if __name__ == "__main__":
    fs = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in fs:
        f()
        print(f.__name__, "OK")
    print(f"✅ {len(fs)} 組通過")
    sys.exit(0)
