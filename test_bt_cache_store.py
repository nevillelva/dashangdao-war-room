"""bt_cache_store 離線測試：用記憶體假 Storage 模擬 push／pull，不連網、不需金鑰。"""
import io
import os
import pickle
import sys
import tarfile
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bt_cache_store as bcs  # noqa: E402


class FakeStorage:
    def __init__(self):
        self.objects = {}
        self.bucket_created = False
        self.fail_put_paths = set()
        self.fail_put_suffixes = set()      # R36：分片路徑改為 generation 後，以尾碼指定要失敗的分片

    def ensure_bucket(self):
        self.bucket_created = True

    def put(self, path, data):
        if path in self.fail_put_paths or any(path.endswith(x) for x in self.fail_put_suffixes):
            raise bcs.StoreError(f"上傳 {path} 失敗 HTTP 500")
        self.objects[path] = bytes(data)

    def get(self, path):
        return self.objects.get(path)


def _write(path, payload, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(payload)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


class BtCacheStoreTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = self._td.name
        self.src = os.path.join(self.base, "btcache")
        self.store = FakeStorage()

    def tearDown(self):
        self._td.cleanup()

    def _sample_tree(self):
        _write(os.path.join(self.src, "daily_adj", "2330_5.pkl"), pickle.dumps({"a": 1}))
        _write(os.path.join(self.src, "fm_inst", "2330_5.pkl"), pickle.dumps([1, 2, 3]))
        _write(os.path.join(self.src, "fm_inst", "junk.pkl.tmp"), b"partial")  # 應被略過

    def test_round_trip_restores_files_and_skips_tmp(self):
        self._sample_tree()
        res = bcs.push(self.src, self.store)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["files"], 2)
        self.assertTrue(self.store.bucket_created)
        self.assertIn("btcache/manifest.json", self.store.objects)

        dst = os.path.join(self.base, "restored", "btcache")  # 同名目錄才會對到同一個 prefix
        out = bcs.pull(dst, self.store)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["written"], 2)
        with open(os.path.join(dst, "daily_adj", "2330_5.pkl"), "rb") as f:
            self.assertEqual(pickle.load(f), {"a": 1})
        self.assertFalse(os.path.exists(os.path.join(dst, "fm_inst", "junk.pkl.tmp")))

    def test_pull_without_manifest_is_noop(self):
        dst = os.path.join(self.base, "empty", "btcache")
        self.assertEqual(bcs.pull(dst, self.store), {"status": "no_backup"})
        self.assertFalse(os.path.exists(dst))

    def test_merge_keeps_newer_local_file(self):
        old_t = time.time() - 3600
        _write(os.path.join(self.src, "x.pkl"), b"OLD", mtime=old_t)
        bcs.push(self.src, self.store)
        dst = os.path.join(self.base, "dst", "btcache")
        _write(os.path.join(dst, "x.pkl"), b"NEWER-LOCAL", mtime=time.time())
        _write(os.path.join(dst, "y.pkl"), b"LOCAL-ONLY", mtime=time.time())
        stats = bcs.pull(dst, self.store)
        self.assertEqual(stats["kept_local"], 1)
        with open(os.path.join(dst, "x.pkl"), "rb") as f:
            self.assertEqual(f.read(), b"NEWER-LOCAL")
        with open(os.path.join(dst, "y.pkl"), "rb") as f:
            self.assertEqual(f.read(), b"LOCAL-ONLY")

    def test_checksum_mismatch_writes_nothing(self):
        _write(os.path.join(self.src, "a.pkl"), b"data")
        bcs.push(self.src, self.store)
        part0 = [k for k in self.store.objects if k.endswith("part-000.tar.gz")]
        self.assertEqual(len(part0), 1)
        self.store.objects[part0[0]] = b"corrupted"
        dst = os.path.join(self.base, "dst", "btcache")
        with self.assertRaises(bcs.StoreError):
            bcs.pull(dst, self.store)
        self.assertFalse(os.path.exists(os.path.join(dst, "a.pkl")))

    def test_multi_part_split_and_reassemble(self):
        _write(os.path.join(self.src, "big.bin"), os.urandom(3 * 1024 * 1024))
        old = bcs.PART_BYTES
        try:
            bcs.PART_BYTES = 1024 * 1024          # 強制切成多片
            res = bcs.push(self.src, self.store)
        finally:
            bcs.PART_BYTES = old
        self.assertGreaterEqual(res["parts"], 3)
        dst = os.path.join(self.base, "dst", "btcache")
        self.assertEqual(bcs.pull(dst, self.store)["written"], 1)
        with open(os.path.join(self.src, "big.bin"), "rb") as a, open(os.path.join(dst, "big.bin"), "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_unsafe_archive_member_is_rejected(self):
        arc = os.path.join(self.base, "evil.tar.gz")
        with tarfile.open(arc, "w:gz") as tf:
            info = tarfile.TarInfo("../escape.pkl")
            info.size = 3
            tf.addfile(info, io.BytesIO(b"bad"))
        dst = os.path.join(self.base, "dst", "btcache")
        with self.assertRaises(bcs.StoreError):
            bcs.unpack_merge(arc, dst)
        self.assertFalse(os.path.exists(os.path.join(self.base, "escape.pkl")))

    def test_push_failure_raises_and_manifest_not_written(self):
        _write(os.path.join(self.src, "a.pkl"), b"data")
        self.store.fail_put_suffixes.add("part-000.tar.gz")
        with self.assertRaises(bcs.StoreError):
            bcs.push(self.src, self.store)
        self.assertNotIn("btcache/manifest.json", self.store.objects)

    def test_empty_dir_is_not_pushed(self):
        os.makedirs(self.src)
        self.assertEqual(bcs.push(self.src, self.store)["status"], "nothing_to_backup")
        self.assertEqual(self.store.objects, {})

    def test_missing_config_names_only(self):
        keys = ["SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_STORAGE_KEY"]
        saved = {k: os.environ.pop(k, None) for k in keys}
        try:
            with self.assertRaises(bcs.StoreError) as cm:
                bcs.storage_from_env()
            msg = str(cm.exception)
            self.assertIn("SUPABASE_URL", msg)
            self.assertNotIn("=", msg)
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_main_never_raises_on_missing_config(self):
        keys = ["SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_STORAGE_KEY"]
        saved = {k: os.environ.pop(k, None) for k in keys}
        try:
            self.assertEqual(bcs.main(["push", self.src]), 0)
            self.assertEqual(bcs.main(["pull", self.src]), 0)
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_ensure_bucket_treats_duplicate_400_as_exists(self):
        """Supabase 對已存在的 bucket 回 HTTP 400 + statusCode 409；其他 400 / 5xx 仍要丟錯。"""
        class R:
            def __init__(self, code, body):
                self.status_code, self._b = code, body
            def json(self):
                if self._b is None:
                    raise ValueError("no json")
                return self._b

        class S:
            def __init__(self, resp):
                self.resp = resp
            def post(self, *a, **k):
                return self.resp

        def mk(resp):
            return bcs.SupabaseStorage("https://x.supabase.co", "k", "b", session=S(resp))

        mk(R(200, {})).ensure_bucket()
        mk(R(409, {})).ensure_bucket()
        mk(R(400, {"statusCode": "409", "error": "Duplicate", "message": "The resource already exists"})).ensure_bucket()
        for bad in (R(400, {"statusCode": "400", "error": "Bad Request"}), R(400, None), R(500, {}), R(401, {})):
            with self.assertRaises(bcs.StoreError):
                mk(bad).ensure_bucket()

class StrictModeTest(unittest.TestCase):
    """R34 M3：opt-in `--strict`。預設（legacy）模式維持「失敗也 exit 0」；strict 模式任何失敗皆非零。"""

    SECRET = "SECRET-VALUE-DO-NOT-LOG-123"

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.src = os.path.join(self._td.name, "hist_out")
        _write(os.path.join(self.src, "a.bin"), b"data")
        self._orig = bcs.storage_from_env

    def tearDown(self):
        bcs.storage_from_env = self._orig
        self._td.cleanup()

    def _run(self, argv, store=None, raise_exc=None):
        def fake_env(session=None):
            if raise_exc is not None:
                raise raise_exc
            return store
        bcs.storage_from_env = fake_env
        buf = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(buf):
            rc = bcs.main(argv)
        return rc, buf.getvalue()

    def _http_store(self, status):
        class R:
            def __init__(self, c): self.status_code = c
            def json(self): return {}
        class S:
            def post(self, *a, **k): return R(status)
        return bcs.SupabaseStorage("https://x.supabase.co", self.SECRET, "b", session=S())

    def test_strict_http_500_nonzero(self):
        rc, out = self._run(["push", self.src, "--strict"], store=self._http_store(500))
        self.assertNotEqual(rc, 0)
        self.assertIn("500", out)

    def test_strict_exception_nonzero_and_no_secret(self):
        rc, out = self._run(["push", self.src, "--strict"], raise_exc=RuntimeError(self.SECRET))
        self.assertNotEqual(rc, 0)
        self.assertNotIn(self.SECRET, out)
        self.assertIn("RuntimeError", out)

    def test_strict_missing_config_nonzero(self):
        rc, out = self._run(["push", self.src, "--strict"], raise_exc=bcs.StoreError("缺少 SUPABASE_URL（只印名稱）"))
        self.assertNotEqual(rc, 0)

    def test_strict_not_ok_status_nonzero(self):
        empty = os.path.join(self._td.name, "empty_dir")
        os.makedirs(empty)
        rc, out = self._run(["push", empty, "--strict"], store=FakeStorage())
        self.assertNotEqual(rc, 0)
        self.assertIn("nothing_to_backup", out)

    def test_strict_missing_dir_nonzero(self):
        rc, out = self._run(["push", os.path.join(self._td.name, "nope"), "--strict"], store=FakeStorage())
        self.assertNotEqual(rc, 0)

    def test_strict_success_zero(self):
        st = FakeStorage()
        rc, out = self._run(["push", self.src, "--strict"], store=st)
        self.assertEqual(rc, 0)
        self.assertIn("hist_out/manifest.json", st.objects)

    def test_strict_flag_position_independent(self):
        st = FakeStorage()
        rc, _ = self._run(["--strict", "push", self.src], store=st)
        self.assertEqual(rc, 0)
        rc, _ = self._run(["--strict", "push", self.src], store=self._http_store(500))
        self.assertNotEqual(rc, 0)

    def test_legacy_default_unchanged_all_failures_exit_zero(self):
        rc, _ = self._run(["push", self.src], store=self._http_store(500))
        self.assertEqual(rc, 0)
        rc, _ = self._run(["push", self.src], raise_exc=RuntimeError("x"))
        self.assertEqual(rc, 0)
        empty = os.path.join(self._td.name, "e2")
        os.makedirs(empty)
        rc, _ = self._run(["push", empty], store=FakeStorage())
        self.assertEqual(rc, 0)
        rc, _ = self._run(["pull", self.src], raise_exc=RuntimeError("x"))
        self.assertEqual(rc, 0)

    def test_bad_usage_still_2(self):
        rc, _ = self._run(["--strict"], store=FakeStorage())
        self.assertEqual(rc, 2)
        rc, _ = self._run(["bogus"], store=FakeStorage())
        self.assertEqual(rc, 2)

    def test_strict_pull_failure_nonzero_and_pull_ok_zero(self):
        rc, _ = self._run(["pull", self.src, "--strict"], raise_exc=RuntimeError("x"))
        self.assertNotEqual(rc, 0)
        st = FakeStorage()
        bcs.push(self.src, st)
        rc, _ = self._run(["pull", os.path.join(self._td.name, "hist_out"), "--strict"], store=st)
        self.assertEqual(rc, 0)

# ======================================================================== R36：備份提交原子性（generation）
import contextlib
import hashlib
import json as _json
import re as _re
import threading


class HookStorage(FakeStorage):
    """可注入失敗／暫停的記憶體 Storage；記錄每次 put 的順序。"""

    def __init__(self):
        super().__init__()
        self.hook = None          # hook(path, data) 可丟例外或阻塞
        self.put_log = []

    def put(self, path, data):
        self.put_log.append(path)
        if self.hook is not None:
            self.hook(path, data)
        super().put(path, data)


def _tree_snapshot(root):
    snap = {}
    for dirpath, _d, files in os.walk(root):
        for n in files:
            fp = os.path.join(dirpath, n)
            st = os.stat(fp)
            with open(fp, "rb") as f:
                snap[os.path.relpath(fp, root)] = (hashlib.sha256(f.read()).hexdigest(), st.st_size, st.st_mtime_ns)
    return snap


def _read_tree(root):
    out = {}
    for dirpath, _d, files in os.walk(root):
        for n in files:
            fp = os.path.join(dirpath, n)
            with open(fp, "rb") as f:
                out[os.path.relpath(fp, root)] = f.read()
    return out


class AtomicBackupTest(unittest.TestCase):
    SECRET = "FAKE-SECRET-R36-DO-NOT-LOG"

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = self._td.name
        self.src = os.path.join(self.base, "a", "hist_out")
        self.store = HookStorage()
        self._old_part = bcs.PART_BYTES
        bcs.PART_BYTES = 256 * 1024                      # 強制多分片
        self._orig_env = bcs.storage_from_env

    def tearDown(self):
        bcs.PART_BYTES = self._old_part
        bcs.storage_from_env = self._orig_env
        self._td.cleanup()

    def _fill(self, root, seed):
        _write(os.path.join(root, "prices", "1101.bin"), hashlib.sha256(seed).digest() * 20000)   # 640KB 可壓縮
        _write(os.path.join(root, "rand.bin"), os.urandom(900 * 1024))                        # 不可壓縮 → ≥3 片
        _write(os.path.join(root, "manifest.json"), seed)

    def _manifest(self, store=None):
        return (store or self.store).objects["hist_out/manifest.json"]

    def _pull(self, name="restored", store=None):
        dst = os.path.join(self.base, name, "hist_out")
        bcs.pull(dst, store or self.store)
        return _read_tree(dst)

    def _run_main(self, argv, store=None, raise_exc=None):
        def fake_env(session=None):
            if raise_exc is not None:
                raise raise_exc
            return store or self.store
        bcs.storage_from_env = fake_env
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = bcs.main(argv)
        return rc, buf.getvalue()

    def _fail_part1_once_armed(self, armed):
        def hook(path, data):
            if armed["on"] and path.endswith("part-001.tar.gz"):
                raise bcs.StoreError(f"上傳 part-001 失敗 HTTP 500")
        self.store.hook = hook

    # 1–7 ------------------------------------------------------------------
    def test_failed_second_push_keeps_previous_backup_intact(self):
        self._fill(self.src, b"first")
        first_tree = _read_tree(self.src)
        self.assertEqual(bcs.push(self.src, self.store)["status"], "ok")
        self.assertGreaterEqual(bcs.push.__code__.co_argcount, 2)
        m1 = self._manifest()
        self.assertEqual(self._pull("r1"), first_tree)                        # 1 第一次 pull 逐位元一致
        self._fill(self.src, b"second")                                          # 2 修改來源
        armed = {"on": True}
        self._fail_part1_once_armed(armed)                                       # 3 第二次 part-001 HTTP 500
        rc, out = self._run_main(["push", self.src, "--strict"])
        self.assertNotEqual(rc, 0)                                               # 4 strict 非零
        self.assertEqual(self._manifest(), m1)                                   # 5 根 manifest bytes 不變
        self.assertEqual(self._pull("r2"), first_tree)                           # 6 仍還原第一次內容
        armed["on"] = False
        second_tree = _read_tree(self.src)
        rc, _ = self._run_main(["push", self.src, "--strict"])
        self.assertEqual(rc, 0)
        self.assertEqual(self._pull("r3"), second_tree)                          # 7 第二次成功後還原第二次內容

    def test_generations_do_not_share_part_paths_and_old_parts_untouched(self):
        self._fill(self.src, b"one")
        bcs.push(self.src, self.store)
        parts1 = {k: v for k, v in self.store.objects.items() if "part-" in k}
        self.assertGreaterEqual(len(parts1), 3)
        self._fill(self.src, b"two")
        bcs.push(self.src, self.store)
        parts_all = {k: v for k, v in self.store.objects.items() if "part-" in k}
        new_keys = set(parts_all) - set(parts1)
        self.assertEqual(len(new_keys), len(parts_all) - len(parts1))
        self.assertGreaterEqual(len(new_keys), 3)                                 # 8 新舊 generation 分片路徑不重疊
        for k, v in parts1.items():
            self.assertEqual(parts_all.get(k), v)                                # 舊分片存在且未被覆寫

    def test_manifest_written_last_and_has_required_fields(self):
        self._fill(self.src, b"fields")
        bcs.push(self.src, self.store)
        self.assertEqual(self.store.put_log[-1], "hist_out/manifest.json")
        self.assertEqual(self.store.put_log.count("hist_out/manifest.json"), 1)
        m = _json.loads(self._manifest())
        for k in ("version", "parts", "bytes", "sha256", "files", "saved_utc"):
            self.assertIn(k, m)
        self.assertTrue("generation" in m or "part_prefix" in m)
        gen = m.get("generation") or m["part_prefix"]
        self.assertIn(m["sha256"], gen)                                           # generation = 完整 archive SHA256
        self.assertEqual(m["version"], 2)
        for i in range(m["parts"]):
            self.assertIn(f"hist_out/generations/{m['sha256']}/part-{i:03d}.tar.gz", self.store.objects)

    def test_manifest_update_failure_keeps_previous_backup(self):
        self._fill(self.src, b"mf1")
        t1 = _read_tree(self.src)
        bcs.push(self.src, self.store)
        m1 = self._manifest()
        self._fill(self.src, b"mf2")
        def hook(path, data):
            if path == "hist_out/manifest.json":
                raise bcs.StoreError("上傳 manifest 失敗 HTTP 500")
        self.store.hook = hook
        rc, _ = self._run_main(["push", self.src, "--strict"])
        self.assertNotEqual(rc, 0)
        self.assertEqual(self._manifest(), m1)
        self.assertEqual(self._pull("r"), t1)

    def test_every_part_failure_position_keeps_previous_backup(self):
        self._fill(self.src, b"p1")
        t1 = _read_tree(self.src)
        bcs.push(self.src, self.store)
        m1 = self._manifest()
        self._fill(self.src, b"p2")
        for idx in range(3):
            def hook(path, data, idx=idx):
                if path.endswith(f"part-{idx:03d}.tar.gz"):
                    raise RuntimeError("boom")
            self.store.hook = hook
            rc, _ = self._run_main(["push", self.src, "--strict"])
            self.assertNotEqual(rc, 0, f"part-{idx}")
            self.assertEqual(self._manifest(), m1)
            self.assertEqual(self._pull(f"r{idx}"), t1, f"part-{idx}")

    # 9 v1 相容 ---------------------------------------------------------------
    def _make_v1_backup(self, store, prefix="hist_out"):
        """以舊版（v1）格式手工建立備份：固定分片路徑＋v1 manifest。"""
        arc = os.path.join(self.base, "v1.tar.gz")
        n = bcs.pack(self.src, arc)
        with open(arc, "rb") as _f:
            data = _f.read()
        parts = 0
        for off in range(0, len(data), bcs.PART_BYTES):
            store.objects[f"{prefix}/part-{parts:03d}.tar.gz"] = data[off:off + bcs.PART_BYTES]
            parts += 1
        man = {"version": 1, "parts": parts, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "files": n, "saved_utc": "2026-12-01T00:00:00+00:00"}
        store.objects[f"{prefix}/manifest.json"] = _json.dumps(man).encode()
        return man

    def test_v1_manifest_still_readable(self):
        self._fill(self.src, b"legacy-v1")
        t = _read_tree(self.src)
        man = self._make_v1_backup(self.store)
        self.assertGreaterEqual(man["parts"], 3)
        self.assertEqual(self._pull("v1r"), t)

    def test_failed_v2_push_over_v1_backup_keeps_v1_pullable(self):
        self._fill(self.src, b"legacy-v1b")
        t = _read_tree(self.src)
        self._make_v1_backup(self.store)
        v1_objs = dict(self.store.objects)
        self._fill(self.src, b"new-v2")
        def hook(path, data):
            if path.endswith("part-001.tar.gz"):
                raise bcs.StoreError("HTTP 500")
        self.store.hook = hook
        rc, _ = self._run_main(["push", self.src, "--strict"])
        self.assertNotEqual(rc, 0)
        for k, v in v1_objs.items():
            self.assertEqual(self.store.objects[k], v, k)                         # v1 固定路徑物件完全未動
        self.assertEqual(self._pull("v1still"), t)
        self.store.hook = None
        t2 = _read_tree(self.src)
        self.assertEqual(self._run_main(["push", self.src, "--strict"])[0], 0)
        self.assertEqual(self._pull("v2ok"), t2)

    def test_unknown_manifest_version_rejected(self):
        self._fill(self.src, b"x")
        bcs.push(self.src, self.store)
        m = _json.loads(self._manifest()); m["version"] = 99
        self.store.objects["hist_out/manifest.json"] = _json.dumps(m).encode()
        with self.assertRaises(bcs.StoreError):
            bcs.pull(os.path.join(self.base, "u", "hist_out"), self.store)

    def test_v2_manifest_with_unsafe_generation_rejected(self):
        self._fill(self.src, b"x")
        bcs.push(self.src, self.store)
        m = _json.loads(self._manifest()); m["generation"] = "../../evil"; m["part_prefix"] = "hist_out/generations/../../evil"
        self.store.objects["hist_out/manifest.json"] = _json.dumps(m).encode()
        with self.assertRaises(bcs.StoreError):
            bcs.pull(os.path.join(self.base, "u2", "hist_out"), self.store)

    # 10 strict 語意／11 legacy／12 日誌 -----------------------------------------
    def test_r34_strict_semantics_preserved(self):
        empty = os.path.join(self.base, "e", "hist_out"); os.makedirs(empty)
        self.assertNotEqual(self._run_main(["push", empty, "--strict"])[0], 0)
        self._fill(self.src, b"s")
        self.assertNotEqual(self._run_main(["push", self.src, "--strict"], raise_exc=bcs.StoreError("缺少 SUPABASE_URL（只印名稱）"))[0], 0)
        self.assertNotEqual(self._run_main(["push", self.src, "--strict"], raise_exc=RuntimeError("x"))[0], 0)
        def hook(path, data): raise bcs.StoreError("HTTP 500")
        self.store.hook = hook
        self.assertNotEqual(self._run_main(["push", self.src, "--strict"])[0], 0)
        self.store.hook = None
        self.assertEqual(self._run_main(["push", self.src, "--strict"])[0], 0)

    def test_legacy_mode_unchanged_on_failure(self):
        self._fill(self.src, b"l1")
        bcs.push(self.src, self.store)
        m1 = self._manifest()
        self._fill(self.src, b"l2")
        def hook(path, data):
            if path.endswith("part-001.tar.gz"): raise bcs.StoreError("HTTP 500")
        self.store.hook = hook
        rc, out = self._run_main(["push", self.src])
        self.assertEqual(rc, 0)                                                   # legacy：失敗也 exit 0
        self.assertIn("未完成", out)
        self.assertEqual(self._manifest(), m1)
        empty = os.path.join(self.base, "e2", "hist_out"); os.makedirs(empty)
        self.assertEqual(self._run_main(["push", empty])[0], 0)

    def test_logs_never_contain_secret_or_authorization(self):
        self._fill(self.src, b"log")
        class R:
            def __init__(s, c): s.status_code = c
            def json(s): return {}
        calls = {"n": 0}
        class S:
            def post(s, url, headers=None, data=None, timeout=None):
                calls["n"] += 1
                return R(200 if calls["n"] < 3 else 500)                           # bucket、第一片成功，之後 500
        def fake_env(session=None):
            return bcs.SupabaseStorage("https://x.supabase.co", self.SECRET, "b", session=S())
        bcs.storage_from_env = fake_env
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = bcs.main(["push", self.src, "--strict"])
        self.assertNotEqual(rc, 0)
        self.assertNotIn(self.SECRET, buf.getvalue())
        self.assertNotIn("Authorization", buf.getvalue())
        self.assertNotIn("Bearer", buf.getvalue())

    # 14 交錯／15 輸入不變 ---------------------------------------------------------
    def test_interleaved_pushes_never_mix_generations(self):
        src_a = os.path.join(self.base, "pa", "hist_out"); src_b = os.path.join(self.base, "pb", "hist_out")
        self._fill(src_a, b"A"); self._fill(src_b, b"B")
        ta, tb = _read_tree(src_a), _read_tree(src_b)
        paused, resume = threading.Event(), threading.Event()
        state = {"armed": True, "a_thread": None}
        def hook(path, data):
            if state["armed"] and threading.current_thread() is state["a_thread"] and path.endswith("part-001.tar.gz"):
                state["armed"] = False
                paused.set()
                resume.wait(30)                                                    # A 在第 2 片前暫停
        self.store.hook = hook
        errs = []
        def run_a():
            try: bcs.push(src_a, self.store)
            except Exception as e: errs.append(e)
        th = threading.Thread(target=run_a); state["a_thread"] = th; th.start()
        self.assertTrue(paused.wait(30))
        bcs.push(src_b, self.store)                                                # B 在 A 暫停時完整提交
        resume.set(); th.join(60)
        self.assertEqual(errs, [])
        got = self._pull("inter")
        self.assertIn(got, (ta, tb))                                               # 只能是完整的 A 或完整的 B（不得混合分片）
        m = _json.loads(self._manifest())
        for i in range(m["parts"]):                                                # manifest 指向的 generation 分片全數存在
            self.assertIn(f"hist_out/generations/{m['sha256']}/part-{i:03d}.tar.gz", self.store.objects)

    def test_input_dir_not_modified_by_push_success_or_failure(self):
        self._fill(self.src, b"in")
        before = _tree_snapshot(self.src)
        bcs.push(self.src, self.store)
        self.assertEqual(_tree_snapshot(self.src), before)
        def hook(path, data):
            if path.endswith("part-001.tar.gz"): raise bcs.StoreError("HTTP 500")
        self.store.hook = hook
        self._run_main(["push", self.src, "--strict"])
        self.assertEqual(_tree_snapshot(self.src), before)


if __name__ == "__main__":
    unittest.main()
