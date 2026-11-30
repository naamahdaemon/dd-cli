import io,json,tempfile,unittest
from unittest.mock import patch
from types import SimpleNamespace
import dd

def sp(t,s,p,custom=None):
 return {'id':s,'attributes':{'trace_id':t,'span_id':s,'parent_id':p,'custom':custom or {},'service':'proxy','env':'sandbox'}}
class Tests(unittest.TestCase):
 def test_predicate(self):
  q=dd.local_predicate('service:proxy @partner.code:*demo* env:sandbox -@http.status_code:200')
  self.assertTrue(q(sp('t','1','0',{'partner':{'code':'demo-code'}})))
  self.assertFalse(q(sp('t','1','0',{'partner':{'code':'demo-code'},'http':{'status_code':'200'}})))
 def test_relation(self):
  args=SimpleNamespace(parent='service:proxy @partner.code:*',child='@http.method:POST',strategy='parent-first',relation='ancestor',trace_limit=200,auto_page=False,include_unknown=False)
  parent=sp('t','1','0',{'partner':{'code':'abc'}})
  mid=sp('t','2','1')
  child=sp('t','3','2',{'http':{'method':'POST'}})
  res=dd._correlate_trace('t',[parent],[parent,mid,child],args)
  self.assertEqual(len(res),1)
  self.assertEqual(res[0]['parents'][0]['id'],'1')
 def test_checkpoint_resume(self):
  with tempfile.TemporaryDirectory() as d:
   args=SimpleNamespace(parent='service:proxy @partner.code:*',child='@http.method:POST',strategy='parent-first',relation='ancestor',last='24h',scan_limit=20,trace_limit=50,max_traces=1,max_requests=10,limit=100,page_size=100,auto_page=False,retry_429=False,include_unknown=False,json='-',csv=None,verbose=False,site='eu',cache_dir=d+'/cache',cache_ttl=3600,checkpoint=d+'/state.json',resume=False)
   parents=[sp('t1','1','0',{'partner':{'code':'x'}}),sp('t2','4','0',{'partner':{'code':'y'}})]
   def fake(kind,query,ar,**kw):
    if query==args.parent:return parents
    t=query.split(':')[1]
    return [parents[0],sp('t1','2','1',{'http':{'method':'POST'}})] if t=='t1' else [parents[1],sp('t2','5','4',{'http':{'method':'POST'}})]
   with patch.object(dd,'search',side_effect=fake),patch('sys.stdout',new_callable=io.StringIO) as out:
    status=dd.correlate(args)
    self.assertEqual(status,2)
    self.assertEqual(len(json.loads(out.getvalue())),1)
   args.resume=True
   with patch.object(dd,'search',side_effect=fake) as search,patch('sys.stdout',new_callable=io.StringIO) as out:
    status=dd.correlate(args)
    self.assertEqual(status,0)
    self.assertEqual(len(json.loads(out.getvalue())),2)
    self.assertEqual(search.call_count,1)
if __name__=='__main__':unittest.main()
