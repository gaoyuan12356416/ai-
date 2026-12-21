import json,tempfile,unittest
from contextlib import ExitStack,nullcontext
from pathlib import Path
from unittest.mock import patch,Mock
import schedule_913 as s
import grant_913 as g
import facebook as fb

class Scheduled(unittest.TestCase):
    def setUp(self):
        self.ctx=ExitStack()
        self.addCleanup(self.ctx.close)
        root=Path(self.ctx.enter_context(tempfile.TemporaryDirectory()))
        receipts=root/'receipts';receipts.mkdir()
        self.ctx.enter_context(patch.multiple(g,ROOT=root,RECEIPTS=receipts))
        self.ctx.enter_context(patch.multiple(s,STATE=root/'schedule.json',PUBLIC=root/'grant913.json',
            PAUSE=root/'pause',PLAN=root/'plan.json',MARKER=root/'restriction.json',AUDIT=root/'audit.jsonl'))
        self.ctx.enter_context(patch.object(fb,'RECEIPTS',receipts))
        self.now=1797845671
        self.go=1798018500
        self.ctx.enter_context(patch.object(g,'ts',side_effect=lambda:self.now))
        self.ctx.enter_context(patch.object(s.time,'sleep',side_effect=self.advance))
        self.ids=[str(i) for i in range(1000,1031)]
        self.allowed=set(self.ids)
        self.ctx.enter_context(patch.object(g,'scope',return_value=self.allowed))
        self.ctx.enter_context(patch.object(s,'inventory',return_value=(dict.fromkeys(self.ids),0)))
        self.ctx.enter_context(patch.object(g,'lock',side_effect=nullcontext))
        self.ctx.enter_context(patch.object(s,'source',return_value=Mock()))
        self.current=self.ctx.enter_context(patch.object(g,'current',return_value=True))
        self.gs={x:Mock() for x in ['1','76','379']}
        self.connect=self.ctx.enter_context(patch.object(g,'connections',return_value=self.gs))
        self.gs['1'].pages.side_effect=lambda edge,p:[dict(id=p)] if p!='1030' else []
        self.sent=[]
        self.actual={}
        self.pair=self.ctx.enter_context(patch.object(g,'pair',side_effect=lambda gs,p:self.actual.get(p,[])))
        self.assign=self.ctx.enter_context(patch.object(g,'assign',side_effect=self.post))
        self.comments=self.ctx.enter_context(patch.object(g,'comments',return_value=dict(read_ok=True,posts=20,comments=4)))
        g.atomic(s.MARKER,dict(at=self.now,reason='graph_400_368_1390008'))
        g.atomic(s.PLAN,dict(business=g.BM,system_user=g.USER,assets=dict.fromkeys(self.ids[:-1],'owned_pages'),outside=['1030']))
        self.receipt('1000','accepted',True)
        self.receipt('1001','graph_400_368_1390008')
        self.receipt('1002','not_submitted')
    def advance(self,dt):self.now+=dt
    def receipt(self,p,result,done=False):
        g.atomic(g.RECEIPTS/(p+'.json'),dict(page=p,business=g.BM,system_user=g.USER,desired=['MODERATE'],
            observed=['MODERATE'] if done else [],confirmed=done,verified_at=self.now,at=self.now,
            result=result,probe={'read_ok':done}))
    def post(self,admin,page,tasks):
        self.assertIs(admin,self.gs['1'])
        self.assertEqual(s.previous(page)['result'],'intent')
        self.sent.append((page,self.now))
        self.actual[page]=tasks
        return True
    def test_wait_pilot_batch_and_cadence(self):
        s.tick()
        self.assertEqual(g.read(s.PUBLIC)['counts'],dict(granted=1,ready=29,outside=1))
        self.assertEqual(g.read(s.PUBLIC)['next'],self.go)
        self.now=self.go-1;s.tick()
        self.connect.assert_not_called()
        self.now=self.go;s.tick()
        self.assertEqual(self.sent,[('1001',self.go)])
        self.assertTrue(fb.granted_at('1001'))
        self.assertFalse(s.MARKER.exists())
        self.assertEqual(g.read(s.PUBLIC)['phase'],'active')
        self.assertEqual(g.read(s.PUBLIC)['next'],self.go+1800)
        s.tick()
        self.assertEqual(len(self.sent),1)
        self.now=self.go+1800;s.tick()
        self.assertEqual(len(self.sent),11)
        self.assertEqual(self.sent[1][0],'1002')
        self.assertTrue(all(b[1]-a[1]>=60 for a,b in zip(self.sent,self.sent[1:])))
        self.assertEqual(len(set(p for p,t in self.sent)),11)
        self.assertEqual(g.read(s.PUBLIC)['counts']['outside'],1)
        self.assertTrue(all(p in self.allowed and p!='1030' for p,t in self.sent))
    def test_block_stops_immediately_and_retry_after(self):
        self.now=self.go;s.tick()
        self.now+=1800
        e=g.Failure('graph_400_368_1390008');e.retry_after=240000
        self.assign.side_effect=e
        s.tick()
        self.assertEqual(self.assign.call_count,2)
        q=g.read(s.STATE)
        self.assertEqual(q['phase'],'cooldown')
        self.assertGreaterEqual(q['next'],self.now+240000)
        self.now+=86400;s.tick()
        self.assertEqual(self.assign.call_count,2)
        self.now=q['next'];self.assign.side_effect=self.post;s.tick()
        self.assertEqual(self.assign.call_count,3)
        self.assertEqual(g.read(s.STATE)['phase'],'active')
    def test_readback_failure_cannot_release_pilot(self):
        self.now=self.go
        self.comments.side_effect=g.Failure('transport_ReadTimeout')
        s.tick()
        self.assertFalse(fb.granted_at('1001'))
        self.assertTrue(s.MARKER.exists())
        self.assertEqual(g.read(s.PUBLIC)['phase'],'cooldown')
        self.comments.side_effect=None
        self.now=g.read(s.STATE)['next'];s.tick()
        self.assertEqual(len(self.sent),1)
        self.assertTrue(fb.granted_at('1001'))
        self.assertFalse(s.MARKER.exists())
    def test_uncertain_never_resubmitted(self):
        self.now=self.go
        self.assign.side_effect=g.Failure('transport_ReadTimeout')
        s.tick();self.assertEqual(self.assign.call_count,1)
        self.assertTrue(s.MARKER.exists())
        self.assertEqual(g.read(s.STATE)['jobs']['1001']['status'],'pending')
        self.now=g.read(s.STATE)['next'];self.assign.side_effect=self.post;s.tick()
        self.assertEqual(self.sent[0][0],'1002')
        self.assertEqual(g.read(s.STATE)['jobs']['1001']['status'],'pending')
        self.actual['1001']=['MODERATE']
        self.now+=25000;s.tick()
        self.assertTrue(fb.granted_at('1001'))
        self.assertNotIn('1001',[p for p,t in self.sent])
    def test_existing_tasks_preserved_and_existing_grant_not_proof_of_lift(self):
        self.now=self.go
        self.actual.update({'1001':['MODERATE'],'1002':['ANALYZE']})
        s.tick()
        self.assertTrue(fb.granted_at('1001'))
        self.assertEqual([x[0] for x in self.sent],['1002'])
        self.assertEqual(self.actual['1002'],['ANALYZE','MODERATE'])
    def test_admin_pause_and_disabled_operator(self):
        self.now=self.go;s.PAUSE.touch();s.tick()
        self.connect.assert_not_called()
        s.PAUSE.unlink()
        self.connect.side_effect=lambda disabled:disabled.add('1001') or self.gs
        s.tick()
        self.assertEqual(self.sent[0][0],'1002')
        self.assertEqual(g.read(s.STATE)['jobs']['1001']['status'],'revoked')
    def test_returning_asset_only_when_visible(self):
        self.now=self.go
        for p in self.ids[:-1]:self.receipt(p,'accepted',True)
        s.tick()
        self.assign.assert_not_called()
        self.gs['1'].pages.side_effect=lambda edge,p:[dict(id=p)]
        self.now+=DAY_PLUS;s.tick()
        self.assign.assert_not_called()
        self.now=g.read(s.STATE)['next'];s.tick()
        self.assertEqual([x[0] for x in self.sent],['1030'])
    def test_renewed_restriction_no_requests(self):
        s.tick()
        self.now=self.go
        g.atomic(s.MARKER,dict(at=self.now-5,reason='graph_400_368_1390008'))
        s.tick()
        self.assertGreater(g.read(s.STATE)['next'],self.now+86400)
        self.connect.assert_not_called()
    def test_operator_does_not_grant_after_visibility_disappears(self):
        self.now=self.go
        self.gs['1'].pages.side_effect=lambda edge,p:[] if p=='1001' else [dict(id=p)]
        s.tick()
        self.assertEqual(self.sent[0][0],'1002')
        self.assertEqual(g.read(s.STATE)['jobs']['1001']['status'],'outside')
    def test_credential_failure_and_transient_read_do_not_write(self):
        self.now=self.go;self.connect.side_effect=g.Failure('target_scopes')
        s.tick()
        self.assign.assert_not_called()
        self.assertGreaterEqual(g.read(s.STATE)['next'],self.go+6*3600)
        self.now=g.read(s.STATE)['next'];self.connect.side_effect=None
        self.pair.side_effect=g.Failure('graph_400_368_1390008')
        s.tick()
        self.assign.assert_not_called()
        self.assertGreaterEqual(g.read(s.STATE)['next'],self.now+2*86400)
    def test_completed_queue_and_drift(self):
        for p in self.ids:self.receipt(p,'accepted',True)
        self.now=self.go;s.tick()
        self.assertEqual(g.read(s.PUBLIC)['phase'],'complete')
        self.connect.assert_not_called()
        self.allowed.add('2000')
        with self.assertRaisesRegex(g.Failure,'frozen_scope_changed'):s.tick()
    def test_rejected_request_does_not_unlock(self):
        self.now=self.go
        self.assign.side_effect=g.Failure('graph_400_10_0')
        s.tick()
        self.assertEqual(self.assign.call_count,1)
        self.assertTrue(s.MARKER.exists())
        self.assertEqual(g.read(s.PUBLIC)['phase'],'cooldown')

DAY_PLUS=86400+1800
