"""Fetch existing-provider history into private research rows. Never modifies portfolio or source tables."""
import base64,datetime,hashlib,json,os,time,zlib
import requests

def main():
    url=os.environ['SUPABASE_URL'].rstrip('/')+'/rest/v1/bt_dataset'
    key=os.environ['SUPABASE_KEY']; token=os.environ.get('FINMIND_TOKEN','').split(',')[0].strip()
    if not token:raise SystemExit('FINMIND_TOKEN missing')
    sb=requests.Session();sb.headers.update({'apikey':key,'Authorization':'Bearer '+key,'Content-Type':'application/json'})
    r=sb.get(url,params={'set_name':'eq.r62_backfill_control','part':'eq.0','select':'meta'},timeout=60);r.raise_for_status()
    ctrl=r.json()[0]['meta'];symbols=ctrl['symbols'];start,end=ctrl['start'],ctrl['end']
    if ctrl.get('completed_set'):
        r=sb.get(url,params={'set_name':'eq.'+ctrl['completed_set'],'meta->>format':'eq.r62_manifest','select':'meta'},timeout=60)
        r.raise_for_status()
        manifests=[x['meta'] for x in r.json()]
        if any(m.get('state')=='complete' and m.get('done')==2*len(symbols) and m.get('start')==start and m.get('end')==end for m in manifests):
            print('Verified completed research generation; no provider requests needed')
            return 0
        raise RuntimeError('Completed-set reference failed validation')
    dataset_name='r62_history_'+os.environ.get('GITHUB_RUN_ID','local')
    part=0;done=0;failed=0
    def save(meta,payload):
        nonlocal part
        result=sb.post(url,json={'set_name':dataset_name,'part':part,'meta':meta,'payload':payload},timeout=60)
        if not result.ok:raise RuntimeError('private write failed HTTP '+str(result.status_code))
        part+=1
    def finish(state):
        save({'format':'r62_manifest','state':state,'done':done,'failed':failed,'required':2*len(symbols),'start':start,'end':end},'')
        print('history requests',done,'failed',failed,'required',2*len(symbols),'state',state)
    for sym in symbols:
        for kind in ['TaiwanStockMonthRevenue','TaiwanStockInstitutionalInvestorsBuySell']:
            try:
                r=requests.get('https://api.finmindtrade.com/api/v4/data',params={'dataset':kind,'data_id':sym,'start_date':start,'end_date':end,'token':token},timeout=70)
                if r.status_code!=200:
                    failed+=1;finish('provider_http_'+str(r.status_code));return 2
                data=r.json()
                if data.get('status')!=200 or not data.get('data'):
                    failed+=1;finish('provider_empty_or_error');return 2
                rows=data['data']
                if any(str(x.get('stock_id',''))!=sym or not start<=str(x.get('date',''))<=end for x in rows):
                    failed+=1;finish('invalid_provider_rows');return 2
                raw=json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode()
                packed=base64.b64encode(zlib.compress(raw)).decode()
                meta={'format':'json-zlib-base64','dataset':kind,'symbol':sym,'rows':len(rows),'start':start,'end':end,'sha256':hashlib.sha256(raw).hexdigest(),'retrieved_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'chunks':(len(packed)+399999)//400000}
                for i in range(0,len(packed),400000):save(dict(meta,chunk=i//400000),packed[i:i+400000])
                done+=1;time.sleep(.3)
            except requests.RequestException:
                failed+=1;finish('transport_error');return 2
    finish('complete');return 0
if __name__=='__main__':raise SystemExit(main())
