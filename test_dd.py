import unittest,io,json
from unittest.mock import patch
import dd
from types import SimpleNamespace

def sp(tid,sid,pid,custom=None):
 return {'id':sid,'attributes':{'trace_id':tid,'span_id':sid,'parent_id':pid,'custom':custom or {}}}

class Tests(unittest.TestCase):
 def test_ancestor(self):
  child=sp('abc','3','2',{'http':{'response':'{"ok":true}'}})
  parent=sp('abc','1','0',{'http':{'method':'GET'}})
  middle=sp('abc','2','1')
  args=SimpleNamespace(child='@http.method:POST',parent='@http.method:GET', relation='ancestor',strategy='child-first',site='eu',cache_dir='.ddog-cache',cache_ttl=0,checkpoint=None,resume=False,scan_limit=200,trace_limit=100,max_traces=20,limit=100,include_unknown=False,json='-',csv=None,verbose=False,last='24h',max_requests=80,retry_429=False,auto_page=True)
  queries=[]
  def fake(kind,q,args,**kw):
   queries.append(q)
   return [child] if len(queries)==1 else [parent,middle,child]
  with patch.object(dd,'search',side_effect=fake),patch('sys.stdout',new_callable=io.StringIO) as output:
   dd.correlate(args)
   result=json.loads(output.getvalue())
  self.assertEqual(result[0]['relation'],'confirmed')
  self.assertEqual(len(result[0]['parents']),1)
  self.assertEqual(queries[1],'trace_id:abc')
 def test_duration(self):
  self.assertEqual(dd.parse_duration('2h').total_seconds(),7200)
 def test_missing(self):
  c=sp('abc','3','2');p=sp('abc','1','0')
  args=SimpleNamespace(child='@http.method:POST',parent='@http.method:GET', relation='ancestor',strategy='child-first',site='eu',cache_dir='.ddog-cache',cache_ttl=0,checkpoint=None,resume=False,scan_limit=200,trace_limit=100,max_traces=20,limit=100,include_unknown=True,json='-',csv=None,verbose=False,last='24h',max_requests=80,retry_429=False,auto_page=False)
  with patch.object(dd,'search',side_effect=[[c],[c,p]]),patch('sys.stdout',new_callable=io.StringIO) as out:
   dd.correlate(args)
  self.assertEqual(json.loads(out.getvalue())[0]['relation'],'unknown')
if __name__=='__main__':unittest.main()
