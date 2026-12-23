from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch,Mock
import json
import sqlite3
import unittest
import engine
import ads_source
import ads_worker
import ads_grants as a
import grant_913 as g
import grant_rotation as rot
import schedule_913 as s
import facebook
import test_ads


class Grants(test_ads.Fixture):
    def setUp(self):
        super().setUp()
        stack=ExitStack()
        self.addCleanup(stack.close)
        folder=engine.BASE.parent
        sql=engine.BASE/'fb/events.sqlite3'
        (folder/'fb').mkdir()
        with sqlite3.connect(str(folder/'fb/events.sqlite3')) as db:
            db.execute('create table accounts(id text,status text)')
            db.execute("insert into accounts values('76543','ok')")
        db.close()
        self.put(self.rows)
        ads_source.map_rows(self.db,self.db.execute('select * from ads').fetchall(),self.story(),'')
        self.page='45678'
        self.pid=self.page+'_67890'
        for p in [self.page,'76543','22222','44444']:
            self.db.execute("insert into accounts(id,status) values(?,?)",(p,'missing_pages_read_user_content'))
            self.db.execute('insert or ignore into posts(post,page,through,ok,priority) values(?,?,?,?,?)',
                            (p+'_67890',p,ads_source.day(),0,1))
        receipts=folder/'receipts'
        receipts.mkdir()
        stack.enter_context(patch.object(engine,'BASE',folder))
        stack.enter_context(patch.object(a,'LEDGER',sql))
        stack.enter_context(patch.multiple(s,STATE=folder/'state',PUBLIC=folder/'public',AUDIT=folder/'audit',
                            MARKER=folder/'marker',PAUSE=folder/'pause'))
        stack.enter_context(patch.object(g,'RECEIPTS',receipts))
        stack.enter_context(patch.object(facebook,'RECEIPTS',receipts))
        stack.enter_context(patch.object(rot,'SCOPE',folder/'scope'))
        stack.enter_context(patch.object(s.time,'sleep'))
        scope=['22222']
        self.state=dict(mode='ai',phase='active',next=0,rounds=1,cursor=0,blocked_at=0,completed_probe=0,
                        last_write=0,scope=rot.fingerprint(scope),
                        jobs={'22222':dict(kind='owned_pages',status='ready',due=0)})
        g.atomic(rot.SCOPE,dict(business=g.BM,rotation=list(rot.ROTATION),digest=self.state['scope'],pages=scope))
        self.gs=rot.Sessions()
        self.gs.actors=set(rot.ROTATION)
        self.gs['1']=Mock()
        self.gs['1'].pages.return_value=[dict(id=self.page)]
        self.gs['177']=Mock()
        self.src=Mock()
        self.sent=[]
        def assign(admin,p,tasks,member):
            self.assertEqual(s.previous(p)['result'],'intent')
            self.assertEqual(tasks,['ANALYZE','MODERATE'])
            self.sent.append((p,member))
            return True
        self.assign=stack.enter_context(patch.object(g,'assign',side_effect=assign))
        def tasks(gs,p,m):return ['ANALYZE','MODERATE'] if self.sent else ['ANALYZE']
        stack.enter_context(patch.object(g,'pair',side_effect=tasks))

    def job(self):
        return s.process(self.state,self.gs,self.src,{},set(),self.page,True)

    def test_snapshot_preserves_ai_scope_and_real_ad_check(self):
        self.assertEqual(a.enroll(self.state,s.previous),(1,1))
        self.assertEqual(set(self.state['jobs']),{self.page,'22222'})
        self.assertEqual(g.read(rot.SCOPE)['pages'],['22222'])
        self.assertEqual(a.status(self.state)['counts'],{'ready':2})
        a.report(self.state)
        self.assertTrue(self.db.execute("select 1 from health where name='grants'").fetchone())
        with patch.object(g,'Graph') as graph,patch.object(g,'page_token',return_value='unit'):
            graph.return_value.api.side_effect=[dict(id=self.page),{'id':self.pid,'from':{'id':self.page},
                       'is_published':False},dict(data=[])]
            self.assertTrue(self.job())
            self.assertFalse(self.job())
            self.assertEqual(graph.return_value.api.call_args.args[0],self.pid+'/comments')
        self.assertEqual(self.sent,[(self.page,rot.TARGETS['1'].member)])
        self.assertTrue(facebook.grant(self.page))
        self.assertEqual(s.previous(self.page)['probe']['scope'],'fb_ads')

    def test_changed_rights_or_story_never_grant(self):
        a.enroll(self.state,s.previous)
        self.db.execute('update posts set ok=? where page=?',(g.ts(),self.page))
        self.assertFalse(self.job())
        self.assertEqual(self.state['jobs'][self.page]['status'],'resolved')
        self.db.execute('update posts set ok=0')
        self.db.execute("update ads set error='missing_story'")
        self.assertFalse(self.job())
        self.assertEqual(self.state['jobs'][self.page]['error'],'no_active_ad_story')
        self.assign.assert_not_called()
        self.state['ad_scope']['extra'].append('54321')
        with self.assertRaises(g.Failure):rot.validate_scope(self.state)

    def test_cooldown_original_page_and_pending_ad_receipt(self):
        a.enroll(self.state,s.previous)
        self.state.update(phase='cooldown',next=g.ts()+86400)
        self.state['jobs']['22222'].update(error='graph_400_368_1390008',due=g.ts()+5)
        self.assertEqual(s.order(self.state,g.ts()+10)[0][0],'22222')
        s.save(self.state)
        with patch.object(rot,'connect') as connect:s.tick()
        connect.assert_not_called()
        self.state['phase']='active'
        self.assign.side_effect=g.Failure('transport_ReadTimeout')
        self.assertTrue(self.job())
        self.assertFalse(self.job())
        self.assertEqual(self.assign.call_count,1)
        self.assertEqual(self.state['jobs'][self.page]['status'],'pending')
        self.assertIsNone(facebook.grant(self.page))

    def test_outside_or_wrong_page(self):
        a.enroll(self.state,s.previous,lambda _:'')
        self.assertEqual(self.state['jobs'][self.page]['status'],'outside')
        with patch.object(g,'Graph') as graph,patch.object(g,'page_token',return_value='unit'):
            graph.return_value.api.side_effect=[dict(id=self.page),{'id':self.pid,'from':{'id':'99999'},'is_published':True}]
            with self.assertRaisesRegex(g.Failure,'no_readable_ad_post'):
                a.comments(self.gs['1'],self.page,(self.pid,))
            self.assertEqual(graph.return_value.api.call_count,2)

    def test_single_bad_story_does_not_reject_page(self):
        w=object.__new__(ads_worker.AdPage)
        w.account=self.page
        w.pos={}
        def api(path,fields,ids=''):
            def obj(i):return {'id':i,'from':{'id':self.page},'comments':{'data':[]}}
            if 'denied' in (ids or path):raise engine.Fault('http_400:10')
            if path:return obj(path)
            return {i:obj(i) for i in ids.split(',')}
        w.api=Mock(side_effect=api)
        self.assertEqual(set(w.many(['ok1','denied','ok2','ok3'],'fields')),{'ok1','ok2','ok3'})
        w.content_denied=True
        w.api.reset_mock()
        with self.assertRaises(engine.Fault):w.many(['ok1','denied'],'fields')
        self.assertEqual(w.api.call_count,1)
