from mops_eps_basis import ttm_from_rows

def row(y,q,e):return dict(year_roc=y-1911,season=q,eps=e)
def test_basis():
    assert ttm_from_rows([row(2023,k,k) for k in range(1,5)])['ttm_eps']==10
    a=[row(2024,3,20),row(2024,4,40),row(2025,3,30)]
    assert ttm_from_rows(a)['ttm_eps']==50
    assert ttm_from_rows(a)['latest_single_eps'] is None
    assert ttm_from_rows(a+[row(2025,2,18)])['latest_single_eps']==12
    assert ttm_from_rows(a[:2])['ttm_eps']==40
    assert ttm_from_rows([row(2025,3,30)]) is None
    assert ttm_from_rows(a+[row(2025,3,31)]) is None
    transition=[row(2023,k,k) for k in range(1,5)]+[row(2024,2,7)]
    assert ttm_from_rows(transition)['ttm_eps']==14
    assert ttm_from_rows([row(2024,4,-1)])['ttm_eps']==-1
if __name__=='__main__':test_basis();print('PASS single-quarter, YTD, transition, missing and loss cases')
