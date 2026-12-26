"""PE diagnostics and regression against the pre-diagnostics strategy outputs."""
import ast
import json
from pathlib import Path
import unittest
import pandas as pd

# Reference outputs captured from published 592c75b; works in shallow CI checkouts.
REFERENCE_OUTPUTS=[{'landmine': True, 'percentile': None, 'pe': 50.0, 'eps': 2.0, 'score_delta': -12}, {'landmine': True, 'percentile': None, 'pe': 50.0, 'eps': 2.0, 'score_delta': -12}, {'landmine': True, 'percentile': None, 'pe': 50.0, 'eps': 2.0, 'score_delta': -12}, {'landmine': False, 'percentile': None, 'pe': None, 'eps': None, 'score_delta': 0}, {'landmine': True, 'percentile': 98.6, 'pe': 69.0, 'eps': 1.45, 'score_delta': -20}]
def functions(source):
    ns={"PE_LANDMINE":30.0,"fetch_pe_history":lambda *a,**k:None}
    tree=ast.parse(source)
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ("compute_landmine_flag","compute_pe_percentile_score")]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"<core-functions>","exec"),ns)
    return ns["compute_landmine_flag"]
class QualityTests(unittest.TestCase):
    def setUp(self):
        self.current=functions(Path("warroom_core.py").read_text())
    def quality(self,rows):
        df=pd.DataFrame(rows)
        before=df.copy(deep=True)
        result=self.current("synthetic",100,-1,-1,pe_hist_df=df)
        pd.testing.assert_frame_equal(df,before)
        json.dumps(result["pe_quality"],allow_nan=False)
        return result["pe_quality"]
    def test_latest_missing_ignores_input_order(self):
        rows=[{"trade_date":"2026-12-24","PER":None},{"trade_date":"2026-12-23","PER":50}]
        for rs in (rows,list(reversed(rows))):
            q=self.quality(rs)
            self.assertEqual(q["status"],"missing")
            self.assertEqual(q["latest_row_date"],"2026-12-24")
            self.assertIsNone(q["latest_per"])
    def test_non_positive_is_not_inferred_loss(self):
        for v in (0,-1):
            q=self.quality([{"date":"2026-12-24","PER":v}])
            self.assertEqual(q["status"],"non_positive")
            self.assertFalse(q["loss_confirmed"])
    def test_valid(self):
        q=self.quality([{"date":"2026-12-24","PER":25}])
        self.assertEqual(q["status"],"usable")
        self.assertEqual(q["latest_per"],25)
    def test_unknown_time(self):
        self.assertEqual(self.quality([{"PER":25}])["status"],"unknown_date")
    def test_bad_value(self):
        self.assertEqual(self.quality([{"date":"2026-12-24","PER":"oops"}])["status"],"invalid")
    def test_conflicting_latest_rows(self):
        self.assertEqual(self.quality([{"date":"2026-12-24","PER":10},{"date":"2026-12-24","PER":40}])["status"],"ambiguous")
    def test_empty(self):
        self.assertEqual(self.current("synthetic",100,-1,-1)["pe_quality"]["status"],"missing")
    def test_real_module_returns_diagnostic(self):
        import warroom_core as W
        df=pd.DataFrame({"trade_date":["2026-12-24"],"PER":[25]})
        r=W.compute_landmine_flag("synthetic",100,-1,-1,pe_hist_df=df)
        self.assertEqual(r["pe_quality"]["status"],"usable")
        self.assertEqual(r["pe_quality"]["latest_row_date"],"2026-12-24")
    def test_existing_strategy_outputs_unchanged(self):
        for index,vals in enumerate(([10,20,50],[50,None],[50,0],[-1,-2],list(range(1,70)))):
            df=pd.DataFrame({"trade_date":pd.date_range("2026-01-01",periods=len(vals)).strftime("%Y-%m-%d"),"PER":vals})
            old=REFERENCE_OUTPUTS[index]
            new=self.current("synthetic",100,-1,-1,pe_hist_df=df)
            for key in ("landmine","percentile","pe","eps","score_delta"):
                self.assertEqual(new[key],old[key],(vals,key))
if __name__=="__main__":unittest.main()
