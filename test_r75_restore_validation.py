"""Archive corruption, identity, schema and version checks; no live services."""
import copy
import gzip
import hashlib
import json
import unittest
import paper_forward as F
import test_paper_forward as T
from fake_supabase_for_tests import FakeStorage

class RestoreValidation(unittest.TestCase):
    def setUp(self):
        db=T.fresh()
        T.step(db,T.D[0],activation=T.D[0])
        self.report=T.P.load_report(db,T.D[0])
        self.store=FakeStorage()
    def store_report(self,report,day=None):
        raw=json.dumps(report,ensure_ascii=False,sort_keys=True).encode()
        path=f"paper_daily/{day or T.D[0]}/{hashlib.sha256(raw).hexdigest()}.json.gz"
        self.store.objects[path]=gzip.compress(raw)
        return path
    def reject(self,report,day=None):
        path=self.store_report(report,day)
        with self.assertRaises((RuntimeError,ValueError)):
            F.restore(self.store,path)
    def test_valid(self):
        path=F.archive(self.store,self.report)["path"]
        self.assertEqual(F.restore(self.store,path),self.report)
    def test_path_date_must_match(self):
        self.reject(self.report,"2026-12-22")
    def test_invalid_date(self):
        r=copy.deepcopy(self.report);r["日期"]="2026-02-30"
        self.reject(r,"2026-02-30")
    def test_payload_must_be_object(self):
        self.reject([])
    def test_preview_rejected(self):
        self.reject({**self.report,"預覽":True})
    def test_daily_version_rejected(self):
        self.reject({**self.report,"版本":999})
    def test_forward_version_locks(self):
        for key in ("版本","口徑鎖","訊號來源"):
            with self.subTest(key=key):
                r=copy.deepcopy(self.report);r["前瞻"][key]="other"
                self.reject(r)
    def test_missing_account_rejected(self):
        r=copy.deepcopy(self.report);del r["前瞻"]["帳"]["base"]
        self.reject(r)
    def test_account_schema_rejected(self):
        r=copy.deepcopy(self.report);r["前瞻"]["帳"]["base"]["schema"]=999
        self.reject(r)
    def test_non_finite_json_rejected(self):
        self.reject({**self.report,"bad":float("nan")})
    def test_account_config_rejected(self):
        r=copy.deepcopy(self.report);r["前瞻"]["帳"]["base"]["config"]={}
        self.reject(r)
    def test_account_future_date_rejected(self):
        r=copy.deepcopy(self.report);r["前瞻"]["帳"]["base"]["state"]["last"]="2026-12-22"
        self.reject(r)
    def test_path_is_checked_before_fetch(self):
        class NoRead:
            def get(self,path):raise AssertionError("invalid path must not be fetched")
        with self.assertRaises((RuntimeError,ValueError)):
            F.restore(NoRead(),"unrelated/object.json.gz")
if __name__=="__main__":unittest.main()
