import unittest, tempfile, json
from pathlib import Path
from unittest.mock import patch,Mock
from contextlib import ExitStack
import requests
import facebook as fb
import grant_913 as g
import schedule_913 as s
import grant_rotation as rot
from fb_targets import TARGETS, BM, choose
from compare_grant import Comparison,ORIGINAL
import engine

class Rotation(unittest.TestCase):
    def setUp(self):
        stack=ExitStack();self.addCleanup(stack.close)
        root=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        receipt=root/'receipts';receipt.mkdir()
        stack.enter_context(patch.multiple(g,ROOT=root,RECEIPTS=receipt))
        stack.enter_context(patch.multiple(s,STATE=root/'schedule.json',PUBLIC=root/'public.json',
            PAUSE=root/'pause',MARKER=root/'marker',AUDIT=root/'audit'))
        stack.enter_context(patch.object(rot,'SCOPE',root/'scope'))
        stack.enter_context(patch.object(fb,'RECEIPTS',receipt))
        stack.enter_context(patch.object(s.time,'sleep',return_value=None))
        self.pages={str(i):("9999",) for i in range(1000,1007)}
        self.state=dict(mode="ai",scope='x',cursor=0,phase="active",blocked_at=10,next=999,last_write=0,
            jobs={p:dict(kind='owned_pages',status='ready',due=0) for p in self.pages})
        self.gs=rot.Sessions()
        self.gs.actors=set(TARGETS)
        for k in ('1','8','58','379','76'):self.gs[k]=Mock()
        self.gs['1'].pages.side_effect=lambda *a: [dict(id=a[-1])]
        self.db=Mock()
        self.db.execute.return_value.fetchone.return_value=('missing_pages_read_user_content','{"scope":"ai"}')
        self.have={}
        self.sent=[]
        self.real_comments=g.comments
        self.check=stack.enter_context(patch.object(g,'comments',return_value=dict(posts=1,comments=2,read_ok=True)))
        stack.enter_context(patch.object(g,'pair',side_effect=lambda gs,p,m:self.have.get((p,m),['ANALYZE'])))
        self.assign=stack.enter_context(patch.object(g,'assign',side_effect=self.post))
    def post(self,admin,page,tasks,member):
        self.assertIs(admin,self.gs['1'])
        self.assertEqual(s.previous(page)['result'],'intent')
        self.sent.append((page,member))
        self.have[(page,member)]=tasks
        return True
    def process(self,p,disabled=()):
        self.state['last_write']=0
        return s.process(self.state,self.gs,self.db,self.pages,disabled,p,True)
    def test_three_members_and_aliases_and_receipts(self):
        for p,a in zip(self.pages,['913','1','9','913','1','73']):
            self.assertTrue(self.process(p))
            self.assertEqual(self.sent[-1],(p,TARGETS[a].member))
            self.assertEqual(self.have[self.sent[-1]],['ANALYZE','MODERATE'])
            self.assertEqual(fb.grant(p)[0],a)
            self.check.assert_called_with(self.gs[TARGETS[a].info],p,("9999",))
            self.assertFalse(self.process(p))
        self.assertEqual(len(self.sent),6)
        self.assertEqual(len({member for _,member in self.sent}),3)
        self.assertFalse(set(TARGETS)&{'248','885'})
    def test_original_unknown_keeps_member_and_never_resends(self):
        self.state['cursor']=2
        self.assign.side_effect=g.Failure('transport_ReadTimeout')
        self.assertTrue(self.process("1000"))
        self.assertIsNone(fb.grant("1000"))
        self.have[("1000",TARGETS['9'].member)]=['ANALYZE','MODERATE']
        self.assertFalse(self.process("1000"))
        self.assertEqual(fb.grant("1000")[0],'9')
        self.assign.assert_called_once()
    def test_no_grant_for_non_ai_or_restored_access(self):
        self.pages.pop("1001")
        self.assertFalse(self.process("1001"))
        self.db.execute.return_value.fetchone.return_value=('ok','{"scope":"ai"}')
        self.assertFalse(self.process("1002"))
        self.db.execute.return_value.fetchone.return_value=('no_page_authorization','{}')
        self.assertFalse(self.process("1003"))
        self.assign.assert_not_called()
    def test_exclusion_and_shared_cooldown(self):
        self.assertEqual(choose(2,TARGETS,{(TARGETS["9"].graph,"1000")},"1000")[0],"913")
        self.state['phase']='cooldown';self.state['cursor']=2
        self.assign.side_effect=g.Failure("graph_400_368_1390008")
        self.assertTrue(self.process("1000"))
        self.assertTrue(s.MARKER.exists())
        self.assertEqual(self.assign.call_args.args[-1],TARGETS["913"].member)
        self.assertEqual(self.state['phase'],'cooldown')
        self.assertIsNone(fb.grant("1000"))
    def test_single_requested_comparison_never_releases_batch(self):
        self.state.update(phase='cooldown',blocked_at=ORIGINAL,next=ORIGINAL+175000)
        g.atomic(s.MARKER,dict(at=ORIGINAL,reason='graph_400_368_1390008'))
        def submit(actor,page):
            return s.process(self.state,self.gs,self.db,self.pages,set(),page,True,
                             comparison=Comparison(actor,page,['ANALYZE']))
        with patch.object(g,'ts',return_value=ORIGINAL+80000):
            with self.assertRaises(g.Failure):submit('1','1002')
            self.assertTrue(submit('9','1000'))
            with self.assertRaises(g.Failure):submit('1','1002')
            self.assertEqual(self.state['phase'],'cooldown')
            self.assertFalse(s.previous('1000')['recovery_probe'])
        with patch.object(g,'ts',return_value=ORIGINAL+80200):
            with self.assertRaises(g.Failure):submit('9','1001')
            self.assertTrue(submit('1','1002'))
        self.assertEqual(self.sent,[('1000',TARGETS['9'].member),('1002',TARGETS['1'].member)])
        self.assertEqual(self.state['cursor'],0)
        self.assertTrue(s.MARKER.exists())
    def test_new_limit_cancels_comparison(self):
        self.state.update(phase='cooldown',blocked_at=ORIGINAL,next=ORIGINAL+175000)
        trial=Comparison('9','1000',['ANALYZE'])
        with patch.object(g,'ts',return_value=ORIGINAL+80000):
            g.atomic(s.MARKER,dict(at=ORIGINAL,reason='graph_400_368_1390008',after=100000))
            with self.assertRaises(g.Failure):trial.check(self.state,'1000',['ANALYZE'])
            g.atomic(s.MARKER,dict(at=ORIGINAL,reason='graph_400_368_1390008'))
            self.assign.side_effect=g.Failure('graph_400_368_1390008')
            s.process(self.state,self.gs,self.db,self.pages,set(),'1000',True,comparison=trial)
            self.assertEqual(self.state['blocked_at'],ORIGINAL+80000)
            with self.assertRaises(g.Failure):Comparison('1','1001',[]).check(self.state,'1001',[])
            self.assign.assert_called_once()
    def test_bm_confirmation_does_not_depend_on_other_recipients_page_token(self):
        self.state.update(phase='cooldown',blocked_at=ORIGINAL,next=ORIGINAL+175000)
        g.atomic(s.MARKER,dict(at=ORIGINAL,reason='graph_400_368_1390008'))
        self.check.side_effect=g.Failure('graph_400_100_0')
        with patch.object(g,'ts',return_value=ORIGINAL+80000):
            with self.assertRaisesRegex(g.Failure,'graph_400_100_0'):
                s.process(self.state,self.gs,self.db,self.pages,set(),'1000',True,
                          comparison=Comparison('9','1000',['ANALYZE']))
        with patch.object(g,'ts',return_value=ORIGINAL+80200):
            r=s.previous('1000')
            self.assertFalse(s.verified(r))
            self.assertEqual(self.state['jobs']['1000']['status'],'pending')
            second=Comparison('1','1001',[])
            second.check(self.state,'1001',[])
            for edit in (dict(result='unknown'),dict(confirmed=False),dict(revoked=True),
                         dict(observed=['ANALYZE'])):
                g.atomic(g.RECEIPTS/'1000.json',dict(r,**edit))
                with self.assertRaisesRegex(g.Failure,'first_not_verified'):
                    second.check(self.state,'1001',[])
            self.assign.assert_called_once()
    def test_sealed_ai_scope_and_migration(self):
        old=dict(self.state,scope=g.SNAPSHOT)
        with patch.object(g,'scope',return_value=set(self.pages)):
            snap,new=rot.enroll(old,{"1000":("9999",),"2000":("9998",),"3000":("9998",)},
                 {"1000":"ok","2000":"no_page_authorization","3000":"ok"},
                 lambda p:None,4000)
        g.atomic(rot.SCOPE,snap)
        self.assertEqual(rot.validate_scope(new),{"2000"})
        new['jobs']['3000']={}
        with self.assertRaises(g.Failure):rot.validate_scope(new)
    def test_probe_needs_an_actual_receipt_post(self):
        with patch.object(g,'Graph') as graph,patch.object(g,'page_token',return_value='test'):
            client=graph.return_value
            client.api.side_effect=[{'id':'1000'},g.Failure('graph_400_100_33'),
                dict(id='9999',published=True,post_id='1111',**{'from':{'id':'1000'}}),
                dict(id='1000_1111',is_published=True),
                {'data':[]}]
            self.assertTrue(self.real_comments(Mock(),'1000',('8888','9999'))['read_ok'])
            self.assertEqual(client.api.call_args.args[0],'1000_1111/comments')
            self.assertTrue(all('ids' not in c.kwargs for c in client.api.call_args_list))
            with self.assertRaises(g.Failure):self.real_comments(Mock(),'1000',())
    def test_operator_to_page_only_and_rescan_once(self):
        m=object.__new__(fb.Facebook)
        m.account='1001';m.client=requests.Session();self.addCleanup(m.client.close)
        actor=TARGETS['9']
        m.pos={};m.start=100;m.config=dict(start=100);m.info=None;m.err="";m.checked=4
        def creds(p):
            c=fb.Credentials();c.actor='9';c.delegate='user';c.verified_at=500
            return c
        def api(path,**kw):
            if path=='me':
                return {'id':actor.graph if m.client.headers['Authorization']=='Bearer user' else m.account}
            return {'id':m.account,'access_token':'scoped'}
        m.api=api
        m.posts=Mock(return_value={'data':[{'id':'1001_9988'}],'offset':40})
        m.video_ids=('9999',)
        c=engine.Comment('cid',75,'bad.org','1001_9988')
        with patch.object(fb,'credentials',side_effect=creds):
            m.login();self.assertTrue(m.in_window(c))
            self.assertEqual(m.client.headers['Authorization'],'Bearer scoped')
            m.scan();self.assertEqual(m.pos['rescan_posts'],1)
            self.assertEqual(m.pos['rescan_at'],500)
            m.start=100;m.login()
            self.assertFalse(m.in_window(c))
            self.assertIn('.since(99)',m.fields)
