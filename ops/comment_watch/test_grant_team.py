from unittest.mock import Mock,patch
import unittest
from contextlib import ExitStack
import tempfile
from pathlib import Path
import grant_913 as g
import grant_rotation as rot
import grant_team as team
import schedule_913 as s
from fb_targets import TARGETS
import facebook


class Team(unittest.TestCase):
    def setUp(self):
        st=ExitStack()
        self.addCleanup(st.close)
        tmp=Path(st.enter_context(tempfile.TemporaryDirectory()))
        receipts=tmp/'receipts'
        receipts.mkdir()
        st.enter_context(patch.multiple(g,ROOT=tmp,RECEIPTS=receipts))
        st.enter_context(patch.multiple(s,STATE=tmp/'state',PUBLIC=tmp/'pub',MARKER=tmp/'marker',
                                        PAUSE=tmp/'pause',AUDIT=tmp/'audit'))
        st.enter_context(patch.object(rot,'SCOPE',tmp/'scope'))
        st.enter_context(patch.object(facebook,'RECEIPTS',receipts))
        st.enter_context(patch.object(s.time,'sleep'))
        self.now=10000
        st.enter_context(patch.object(g,'ts',side_effect=lambda:self.now))
        self.live={str(i):('1111',) for i in range(1000,1009)}
        st.enter_context(patch.object(s,'inventory',return_value=(self.live,0)))
        st.enter_context(patch.object(g,'comments',return_value={'posts':1,'comments':0,'read_ok':True}))
        self.queue=dict(mode='ai',team=list(team.MEMBERS),cursor=0,phase='active',next=1,rounds=20,
                        last_write=0,blocked_at=0,scope=rot.fingerprint(self.live),holds={},
                        jobs={p:dict(kind='owned_pages',status='ready',due=0) for p in self.live})
        g.atomic(rot.SCOPE,dict(rotation=self.queue['team'],digest=self.queue['scope'],
                                business=g.BM,pages=list(self.live)))
        self.assigned={}
        self.writes=[]
        self.gs=rot.Sessions()
        self.gs.writers={'1','248'}
        self.gs.actors=set(team.MEMBERS)
        self.gs.readers=('177','76')
        for k in ['1','177','379','76']:
            self.gs[k]=Mock()
            self.gs[k].pages.return_value=[dict(id='page')]
            self.gs[k].tasks.side_effect=lambda p,m:self.assigned.get((p,m),[])
        self.db=Mock()
        self.db.execute.return_value.fetchone.return_value=('missing_pages_read_user_content','{"scope":"ai"}')
        self.assign=st.enter_context(patch.object(g,'assign',side_effect=self.post))

    def post(self,client,page,desired,member):
        writer=next(a for a in team.MEMBERS if self.gs[TARGETS[a].info] is client)
        operator=next(a for a in team.MEMBERS if TARGETS[a].member==member)
        self.assertEqual(desired,['MODERATE'])
        self.assertEqual(s.previous(page)['result'],'intent')
        self.writes.append((writer,operator))
        self.assigned[page,member]=desired
        return True

    def run_one(self,p,disabled=()):
        self.now+=70
        return s.process(self.queue,self.gs,self.db,self.live,set(disabled),p,True)

    def test_turns_preserve_receipts(self):
        for p in list(self.live)[:6]:
            self.assertTrue(self.run_one(p))
            self.assertTrue(facebook.grant(p))
            self.assertFalse(self.run_one(p))
        self.assertEqual(self.writes,[('1','1'),('248','248'),('248','913')]*2)
        self.assertEqual(rot.summary(self.queue)['by_operator'],{'1':2,'248':2,'913':2})

    def test_hold_follows_actor_and_original_page_only(self):
        self.queue['holds']['1']=dict(page='1000',reason='graph_400_368_1390008',next=10500)
        t=TARGETS['1']
        g.atomic(g.RECEIPTS/'1000.json',dict(business=g.BM,system_user=t.member,writer='1',operator='1',
                graph_user=t.graph,page='1000',result='graph_400_368_1390008',desired=['MODERATE']))
        self.assertFalse(self.run_one('1000'))
        for p in ('1001','1002'):self.assertTrue(self.run_one(p))
        self.assertEqual(self.writes,[('248','248'),('248','913')])
        self.now=11000
        self.assertTrue(self.run_one('1003'))
        self.assertNotIn(('1','1'),self.writes)
        self.assertTrue(self.run_one('1000'))
        self.assertEqual(self.writes[-1],('1','1'))
        self.assertFalse(self.queue['holds'])

    def test_disabled_scoped_and_existing(self):
        self.gs.selections={'1':set()}
        self.assertTrue(self.run_one('1000',[(TARGETS['913'].graph,'1000')]))
        self.assertEqual(self.writes,[('248','248')])
        self.gs.writers=set()
        self.assertFalse(self.run_one('1001'))
        self.assertEqual(self.queue['jobs']['1001']['status'],'retry')
        self.gs.writers={'248'}
        self.assigned['1002',TARGETS['248'].member]=['MODERATE']
        self.assertFalse(self.run_one('1002'))
        self.assertEqual(len(self.writes),1)
        self.assertEqual(facebook.grant('1002')[0],'248')
        self.assertFalse(self.run_one('1003',[(TARGETS['248'].graph,'1003')]))

    def test_confirmed_permission_denial_selects_next_only_after_readback(self):
        self.assign.side_effect=g.Failure('graph_400_200_0')
        self.assertTrue(self.run_one('1000'))
        self.assertTrue(s.previous('1000')['access_refused'])
        self.assertEqual(self.queue['jobs']['1000']['status'],'retry')
        self.now+=1800
        self.assign.side_effect=self.post
        self.assertTrue(self.run_one('1000'))
        self.assertEqual(self.writes,[('248','248')])
        self.assertEqual(self.assign.call_count,2)

    def test_unknown_never_reassigned(self):
        self.assign.side_effect=g.Failure('transport_ReadTimeout')
        self.assertTrue(self.run_one('1000'))
        self.now+=86400
        self.assertFalse(self.run_one('1000'))
        self.assertEqual(self.assign.call_count,1)
        self.assertEqual(s.previous('1000')['operator'],'1')

    def test_new_rate_limit_is_not_permission_denial(self):
        self.assign.side_effect=g.Failure('graph_400_368_1390008')
        self.assertTrue(self.run_one('1000'))
        self.assertTrue(s.MARKER.exists())
        self.assertEqual(self.queue['phase'],'cooldown')
        self.assertFalse(s.previous('1000').get('access_refused'))
        with self.assertRaises(g.Failure):self.run_one('1001')
        self.assertEqual(self.assign.call_count,1)

    def test_permissions_readers_fail_closed(self):
        self.gs['76'].tasks.side_effect=lambda p,m:['OTHER']
        with self.assertRaisesRegex(g.Failure,'disagreement'):self.run_one('1000')
        self.assign.assert_not_called()

    def test_recovery_page_is_prioritized_only_at_deadline(self):
        self.queue['holds']['1']=dict(page='1008',next=10500)
        self.queue['jobs']['1008']['due']=10500
        self.queue['team_intro']=True
        self.assertEqual(s.order(self.queue,10200),[('1000',True),('1001',True)])
        self.assertEqual(s.order(self.queue,10500)[0],('1008',True))
