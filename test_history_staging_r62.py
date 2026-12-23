"""Exercise private staging with offline fake transport."""
import os,sys,types
from unittest.mock import patch
try:import requests
except ModuleNotFoundError:sys.path.append('/usr/lib/python3/dist-packages');import requests
import backfill_research_history_r62 as b

def test_paths():
    env=dict(SUPABASE_URL='https://example.invalid',SUPABASE_KEY='fake',FINMIND_TOKEN='fake',GITHUB_RUN_ID='offline')
    for bad,expected in [(False,0),(True,2)]:
        written=[]
        class Session:
            def __init__(self):self.headers={}
            def get(self,*a,**k):return types.SimpleNamespace(raise_for_status=lambda:None,json=lambda:[{'meta':{'symbols':['1234'],'start':'2018-01-01','end':'2026-04-30'}}])
            def post(self,*a,**k):written.append(k['json']);return types.SimpleNamespace(ok=True)
        response=types.SimpleNamespace(status_code=200,json=lambda:{'status':200,'data':[dict(stock_id='1234',date='2027-01-01' if bad else '2024-01-01',value=1)]})
        with patch.dict(os.environ,env),patch.object(b.requests,'Session',Session),patch.object(b.requests,'get',return_value=response),patch.object(b.time,'sleep'):
            assert b.main()==expected
        assert written[-1]['meta']['state']==('invalid_provider_rows' if bad else 'complete')
        assert all(x['set_name']=='r62_history_offline' for x in written)
        assert len(written)==(1 if bad else 3)
if __name__=='__main__':test_paths();print('PASS staging and future-row rejection')
