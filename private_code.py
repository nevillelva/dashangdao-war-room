# -*- coding: utf-8 -*-
"""私有模組載入器：程式本體不在公開 repo，存在私有表 ui_selftest_reports（RLS、無公開政策）的一列。

  · 內容＝{檔名: 原始碼} 的 gzip+base64；sha256 釘在本檔 PIN，不符就拒絕執行（改私有程式必須連同公開 commit 改 PIN）。
  · 只收白名單檔名，解到暫存目錄並放在 sys.path 最後，不能蓋掉 repo 內的模組。
  · 公開日誌只印通過／失敗數，不印私有原始碼、traceback 或測試輸出。

用法（私有檔在本機）：python private_code.py pack 目錄 輸出.sql   → 產生上傳用 SQL 並印出 sha256
Actions 內：          python private_code.py test ｜ python private_code.py seed
"""
import base64
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile

PIN = "c5f7f13fcb8edcbc18999c2102968354a52f1cbc285ca1b3944282f1f71607b1"
TABLE, PREFIX = "ui_selftest_reports", "private_code:"
ALLOWED = ("paper_signals.py", "paper_inputs.py", "test_paper_signals.py", "test_paper_inputs.py")
KEEP_CREATED_AT = "2126-01-01T00:00:00+00:00"     # main 的 45 天清理只看 created_at


class PrivateCodeError(RuntimeError):
    pass


def pack(files):
    """{檔名: 原始碼} → (sha256, 要寫入私有表的列)。同內容結果固定。"""
    bad = sorted(set(files) - set(ALLOWED))
    if bad or not files:
        raise PrivateCodeError(f"檔名不在白名單：{bad}")
    raw = json.dumps(files, sort_keys=True, ensure_ascii=False).encode()
    digest = hashlib.sha256(raw).hexdigest()
    blob = base64.b64encode(gzip.compress(raw, 9, mtime=0)).decode()
    return digest, {"run_id": "private_code", "summary": PREFIX + digest, "report": {"gz_b64": blob}, "created_at": KEEP_CREATED_AT}


def load(sb, digest):
    """回讀、驗雜湊、解到暫存目錄並加入 sys.path；回傳目錄。"""
    if not digest:
        raise PrivateCodeError("尚未釘選私有程式雜湊（private_code.PIN）")
    rows = sb.table(TABLE).select("report").eq("summary", PREFIX + digest).limit(1).execute().data
    if not rows:
        raise PrivateCodeError("找不到私有程式列")
    raw = gzip.decompress(base64.b64decode(rows[0]["report"]["gz_b64"]))
    if hashlib.sha256(raw).hexdigest() != digest:
        raise PrivateCodeError("私有程式雜湊不符，拒絕執行")
    files = json.loads(raw)
    if set(files) - set(ALLOWED):
        raise PrivateCodeError("檔名不在白名單")
    path = tempfile.mkdtemp(prefix="private_code_")
    for name, src in files.items():
        with open(os.path.join(path, name), "w", encoding="utf-8") as f:
            f.write(src)
    sys.path.append(path)
    return path


def _sql(row):
    j = json.dumps(row["report"]).replace("'", "''")
    return (f"insert into public.{TABLE} (run_id, summary, report, created_at)\n"
            f"select '{row['run_id']}', '{row['summary']}', '{j}'::jsonb, '{row['created_at']}'\n"
            f"where not exists (select 1 from public.{TABLE} where summary = '{row['summary']}')\non conflict do nothing;\n")


def main(argv):
    if argv[:1] == ["pack"] and len(argv) == 3:
        files = {}
        for n in ALLOWED:
            p = os.path.join(argv[1], n)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    files[n] = f.read()
        digest, row = pack(files)
        with open(argv[2], "w", encoding="utf-8") as f:
            f.write(_sql(row))
        print(digest)
        return 0
    if argv not in (["test"], ["seed"]):
        print("用法：private_code.py pack 目錄 輸出.sql ｜ test ｜ seed")
        return 2
    try:
        from supabase import create_client
        path = load(create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"]), PIN)
        if argv == ["seed"]:
            import paper_inputs
            sys.argv = ["paper_inputs.py", "seed"]
            return paper_inputs.main()
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": os.pathsep.join([os.getcwd(), path])}   # 測試不給任何密鑰
        tests = sorted(n for n in os.listdir(path) if n.startswith("test_"))
        failed = sum(subprocess.run([sys.executable, os.path.join(path, n)], env=env, capture_output=True, timeout=900).returncode != 0 for n in tests)
        print(f"私有測試 {len(tests)} 檔、失敗 {failed}")
        return 1 if failed or not tests else 0
    except Exception as e:  # noqa: BLE001
        print(f"私有程式執行失敗：{type(e).__name__}" + (f" {e}" if isinstance(e, PrivateCodeError) else ""))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
