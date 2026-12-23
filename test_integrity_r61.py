from pathlib import Path
from datetime import date,timedelta
from types import SimpleNamespace
import ast
import numpy as np,pandas as pd
import bt_lab,stoploss_gate_bt as gate
def test_integrity():
    assert gate.simulate_trade([100],[101],[90],[100],0,.12,.10)[2]=='stop_loss'
    for h,w in [(110,'tp'),(109.99,'hold')]:
        d={k:np.array([[v,v]]) for k,v in [('open',100),('low',99),('high',h),('close',100)]}
        a=bt_lab.simulate_one(d,0,0,100,dict(type='tpsl',tp=.10,sl=.10,n=1),SimpleNamespace(max_hold=1,entry_at='next_open'))
        assert (a[2]=='tp')==(w=='tp'),a
    scope=dict(pd=pd,np=np,date=date,timedelta=timedelta)
    for n in ast.parse(Path(__file__).with_name('warroom_core.py').read_text()).body:
        if getattr(n,'name',None) in ('fetch_latest_real_eps','_mops_quarter_dates','fetch_mops_history_df','_lookup_point_in_time_ttm_eps'):
            exec(compile(ast.Module(body=[n],type_ignores=[]),'core','exec'),scope)
    assert scope['_mops_quarter_dates'](112,4)[1]==date(2024,3,31)
    class Stub:
        def __getattr__(self,k):return lambda *a,**kw:self
        data=[dict(year_roc=112,season=4,quarter_end_date='2023-12-31',eps=3,disclosure_date_est=x) for x in ('2024-02-14','2024-04-18',None)]
    d=scope['fetch_mops_history_df']('x',Stub())
    assert list(d.disclosure_date_est[:2])==[pd.Timestamp('2024-03-31'),pd.Timestamp('2024-04-18')] and pd.isna(d.disclosure_date_est.iloc[2])
    assert scope['_lookup_point_in_time_ttm_eps'](d,pd.Timestamp('2024-03-01'))==(None,0)
    assert scope['fetch_latest_real_eps']('x',Stub(),'2024-03-01') is None
    assert scope['fetch_latest_real_eps']('x',Stub(),'2024-04-01')['ttm_eps']==3
if __name__ == '__main__':
    test_integrity()
    print("PASS price thresholds and Q4 estimates")

def test_period_guard():
    import contextlib,io
    fields={'公司代號':'1234','年度':'115','季別':'03','營業收入':'123','資產總計':'789'}
    rows=[fields,dict(fields,年度='2026',公司代號='1235'),
          dict(fields,季別='2',公司代號='1236'),dict(fields,年度='114',公司代號='1237'),
          dict(fields,季別='',公司代號='1238'),dict(fields,年度=None,公司代號='1239')]
    response=SimpleNamespace(status_code=200,json=lambda:rows)
    scope=dict(_SESSION=SimpleNamespace(get=lambda *a,**kw:response),safe_float=float)
    names=['_mops_matches_period','fetch_mops_financial_batch','fetch_mops_balance_sheet_batch']
    for n in ast.parse(Path(__file__).with_name('warroom_core.py').read_text()).body:
        if getattr(n,'name',None) in names:
            exec(compile(ast.Module(body=[n],type_ignores=[]),'core','exec'),scope)
    for name in names[1:]:
        with contextlib.redirect_stdout(io.StringIO()):
            got=scope[name](year_roc=115,season=3)
        assert set(got)=={'1234','1235'},got
    scheduler=ast.parse(Path(__file__).with_name('system_scheduler.py').read_text())
    stage=next(n for n in scheduler.body if getattr(n,'name',None)=='stage_mops_financial_scan')
    calls=[n for n in ast.walk(stage) if isinstance(n,ast.Call) and getattr(n.func,'id',None) in names]
    assert len(calls)==2 and all({'year_roc','season'} <= {kw.arg for kw in c.keywords} for c in calls)

if __name__=='__main__':
    test_period_guard()
    print('PASS income and balance sheet period matching')
