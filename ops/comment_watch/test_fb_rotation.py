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
        self.state=dict(mode="ai",scope=rot.fingerprint(self.pages),cursor=0,phase="active",blocked_at=10,next=999,last_write=0,
            jobs={p:dict(kind='owned_pages',status='ready',due=0) for p in self.pages})
        g.atomic(rot.SCOPE,dict(business=BM,pages=list(self.pages),digest=self.state['scope'],rotation=list(rot.ROTATION)))
        stack.enter_context(patch.object(s,'inventory',return_value=(self.pages,0)))
        self.gs=rot.Sessions()
        self.gs.actors=set(TARGETS)
        for k in ('1','8','58','379','76','177'):self.gs[k]=Mock()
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
    def test_new_grants_only_one_and_248(self):
        for p,a in zip(self.pages,['1','248']*3):
            self.assertTrue(self.process(p))
            self.assertEqual(self.sent[-1],(p,TARGETS[a].member))
            self.assertEqual(self.have[self.sent[-1]],['ANALYZE','MODERATE'])
            self.assertEqual(fb.grant(p)[0],a)
            self.check.assert_called_with(self.gs[TARGETS[a].info],p,("9999",))
            self.assertFalse(self.process(p))
        self.assertEqual(len(self.sent),6)
        self.assertEqual(len({member for _,member in self.sent}),2)
        self.assertEqual(rot.summary(self.state)['operators'],['1','248'])
        self.assertNotIn('885',TARGETS)
    def test_first_batch_and_limits(self):
        self.state['rounds']=0
        self.assertEqual(len(s.order(self.state,999)),2)
        self.state['rounds']=1
        self.assertEqual(len(s.order(self.state,999)),len(self.pages))
    def test_change_rotation_and_run_initial_pair(self):
        self.state.update(rounds=0,completed_probe=21)
        self.state['jobs']['1006'].update(status='granted',operator='913')
        s.save(self.state)
        g.atomic(rot.SCOPE,dict(g.read(rot.SCOPE),rotation=['913','1','9','913','1','73']))
        prior=dict(page='1006',system_user=g.USER,business=BM,confirmed=True,at=18,
                   observed=['MODERATE'],verified_at=20,probe={'read_ok':True},recovery_probe=True)
        g.atomic(g.RECEIPTS/'1006.json',prior)
        g.atomic(s.MARKER,dict(reason='graph_400_368_1390008',at=22))
        with self.assertRaises(g.Failure):rot.start_pair(s,'1006')
        s.MARKER.unlink()
        now=[4900]
        def sleep(n):now[0]+=n
        from contextlib import nullcontext
        with patch.object(g,'ts',side_effect=lambda:now[0]),patch.object(s.time,'sleep',side_effect=sleep), \
                patch.object(g,'lock',side_effect=nullcontext),patch.object(rot,'connect',return_value=self.gs), \
                patch.object(s,'source',return_value=self.db):
            rot.start_pair(s,'1006')
            s.tick()
            s.tick()
        self.assertEqual(self.sent,[('1000',TARGETS['248'].member),('1001',TARGETS['1'].member)])
        self.assertGreaterEqual(s.previous('1001')['at']-s.previous('1000')['at'],60)
        self.assertEqual(s.previous('1006'),prior)
        self.assertEqual(g.read(s.PUBLIC)['by_operator'],{'913':1,'1':1,'248':1})
        self.assertEqual(g.read(s.STATE)['scope'],self.state['scope'])
        self.assertGreaterEqual(g.read(s.STATE)['next'],4900+s.INTERVAL)
    def test_unconfirmed_first_grant_ends_pair(self):
        from contextlib import nullcontext
        self.state.update(rounds=0,completed_probe=21)
        s.save(self.state)
        self.assign.side_effect=g.Failure('transport_ReadTimeout')
        with patch.object(g,'lock',side_effect=nullcontext),patch.object(rot,'connect',return_value=self.gs), \
                patch.object(s,'source',return_value=self.db):s.tick()
        self.assign.assert_called_once()
        self.assertEqual(g.read(s.STATE)['jobs']['1000']['status'],'pending')
    def test_legacy_913_and_9_receipts_are_read_only(self):
        for p,a in [('1000','913'),('1001','9')]:
            t=TARGETS[a]
            r=dict(page=p,business=BM,system_user=t.member,operator=a,graph_user=t.graph,at=1,
                   result='accepted',desired=['MODERATE'],confirmed=True)
            g.atomic(g.RECEIPTS/(p+'.json'),r)
            self.have[(p,t.member)]=['MODERATE']
            self.assertFalse(self.process(p))
            self.assertEqual(fb.grant(p)[0],a)
        self.assign.assert_not_called()
    def test_no_assignment_if_publication_or_tasks_change(self):
        with patch.object(s,'inventory',return_value=({},0)):
            with self.assertRaisesRegex(g.Failure,'scope_changed'):self.process('1000')
        with patch.object(g,'pair',side_effect=[[],['ANALYZE']]):
            with self.assertRaisesRegex(g.Failure,'tasks_changed'):self.process('1000')
        self.assign.assert_not_called()
    def test_original_unknown_keeps_member_and_never_resends(self):
        self.state['cursor']=1
        self.assign.side_effect=g.Failure('transport_ReadTimeout')
        self.assertTrue(self.process("1000"))
        self.assertIsNone(fb.grant("1000"))
        self.have[("1000",TARGETS['248'].member)]=['ANALYZE','MODERATE']
        self.assertFalse(self.process("1000"))
        self.assertEqual(fb.grant("1000")[0],'248')
        self.assign.assert_called_once()
    def test_explicit_page_selection_by_required_scope(self):
        token=self.gs['8']
        t=TARGETS['9']
        token.c.headers={'Authorization':'Bearer unit-test'}
        selected=dict(user_id=t.graph,is_valid=True,granular_scopes=[
            dict(scope='business_management',target_ids=['9000']),
            dict(scope='pages_show_list',target_ids=['1000','1001','1003']),
            dict(scope='pages_read_engagement',target_ids=['1001','1002','1003']),
            dict(scope='pages_read_user_content',target_ids=['1001','1002']),
            dict(scope='pages_manage_engagement')])
        token.api.side_effect=[dict(id=t.graph),
            dict(data=[dict(permission=k,status='granted') for k in rot.REQUIRED]),
            dict(data=[dict(id=t.member,business=dict(id=BM))]),dict(data=selected)]
        self.assertEqual(rot.check_member(token,'9'),{'1001'})
        token.api.assert_called_with('debug_token',input_token='unit-test')
        with self.assertRaises(g.Failure):rot.selected_pages(selected,TARGETS['1'].graph)
        with self.assertRaises(g.Failure):rot.selected_pages(dict(selected,granular_scopes=None),t.graph)
        selected['granular_scopes']=[dict(scope='pages_read_user_content')]
        self.assertIsNone(rot.selected_pages(selected,t.graph))
        selected['granular_scopes'][0]['target_ids']=[]
        self.assertEqual(rot.selected_pages(selected,t.graph),set())
    def test_skip_only_unselected_recipients_and_recheck_after_consent(self):
        self.gs.selections={'248':{'1001'}}
        self.state['cursor']=1
        self.assertTrue(self.process('1000'))
        self.assertEqual(fb.grant('1000')[0],'1')
        self.state['cursor']=1
        self.assertTrue(self.process('1001'))
        self.assertEqual(fb.grant('1001')[0],'248')
        self.gs.actors={'9','73','248'}
        self.assertFalse(self.process('1002'))
        self.assertEqual(self.state['jobs']['1002']['status'],'retry')
        self.gs.selections['248'].add('1002')
        self.assertTrue(self.process('1002'))
        self.assertEqual(fb.grant('1002')[0],'248')
        self.assertEqual(self.assign.call_count,3)
    def test_accepted_assignment_without_page_scope_stays_bound_until_read(self):
        self.state['cursor']=1
        self.check.side_effect=g.Failure('graph_400_100_0')
        with self.assertRaises(g.Failure):self.process('1000')
        self.gs.selections['248']=set()
        self.assertFalse(self.process('1000'))
        self.assertEqual(s.previous('1000')['probe']['error'],'page_not_selected')
        self.assertEqual(self.state['jobs']['1000']['status'],'pending')
        self.assertIsNone(fb.grant('1000'))
        self.check.assert_called_once()
        self.gs.selections['248']={'1000'}
        self.check.side_effect=None
        self.assertFalse(self.process('1000'))
        self.assertEqual(fb.grant('1000')[0],'248')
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
        self.assertEqual(choose(1,TARGETS,{(TARGETS["248"].graph,"1000")},"1000")[0],"1")
        self.state['phase']='cooldown';self.state['cursor']=1
        self.assign.side_effect=g.Failure("graph_400_368_1390008")
        self.assertTrue(self.process("1000"))
        self.assertTrue(s.MARKER.exists())
        self.assertEqual(self.assign.call_args.args[-1],TARGETS["248"].member)
        self.assertEqual(self.state['phase'],'cooldown')
        self.assertIsNone(fb.grant("1000"))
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
