import copy
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

import check_admin_grants_1224 as c
import grant_913 as g
import grant_rotation as rot
import schedule_913 as q


class AdminGrant(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        receipts = tmp/'receipts'
        receipts.mkdir()
        stack.enter_context(patch.object(g,'RECEIPTS',receipts))
        stack.enter_context(patch.multiple(q,STATE=tmp/'state',AUDIT=tmp/'log',
                            MARKER=tmp/'marker',PUBLIC=tmp/'pub',PAUSE=tmp/'pause'))
        q.AUDIT.touch()
        stack.enter_context(patch.object(rot,'SCOPE',tmp/'scope'))
        stack.enter_context(patch.object(g,'ts',return_value=c.BLOCKED_AT+8000))
        stack.enter_context(patch.object(c,'backup'))
        stack.enter_context(patch.object(c.time,'sleep'))
        self.ids=('2345',)
        stack.enter_context(patch.object(c,'live_ids',return_value=self.ids))
        self.before=stack.enter_context(patch.object(g,'pair',return_value=[]))
        self.send=stack.enter_context(patch.object(g,'assign',side_effect=self.assign))
        self.read=stack.enter_context(patch.object(g,'comments',
                          return_value={'posts':1,'comments':0,'read_ok':True}))
        self.gs=rot.Sessions()
        self.gs.readers=('172','76')
        for writer,key,p in c.PLAN.values():self.gs[key]=Mock()
        for t in c.TARGETS.values():self.gs[t.info]=Mock()
        self.pages=sorted(v[2] for v in c.PLAN.values())
        self.mark=dict(at=c.BLOCKED_AT,reason='graph_400_368_1390008',after=q.COLD)
        self.s=dict(phase='cooldown',mode='ai',team=list(c.PLAN),blocked_at=c.BLOCKED_AT,
                    next=c.BLOCKED_AT+180000,last_write=c.BLOCKED_AT-4,reason=self.mark['reason'],
                    scope=rot.fingerprint(self.pages),holds={'1':dict(self.mark,page='1001',next=100)},
                    ad_scope=dict(digest=rot.fingerprint([]),shared=self.pages,extra=[]),
                    jobs={p:dict(status='ready',kind='owned_pages',due=0) for p in self.pages})
        self.s['team']=list(q.team.MEMBERS)
        g.atomic(rot.SCOPE,dict(rotation=self.s['team'],digest=self.s['scope'],
                               business=g.BM,pages=self.pages))
        g.atomic(q.MARKER,self.mark)
        q.save(self.s)

    def assign(self,client,page,tasks,member):
        prior=q.previous(page)
        self.assertEqual('intent',prior['result'])
        self.assertEqual('pending',g.read(q.STATE)['jobs'][page]['status'])
        self.assertEqual(['MODERATE'],tasks)
        self.assertEqual(c.TARGETS[prior['operator']].member,member)
        self.assertIs(self.gs[c.PLAN[prior['operator']][1]],client)
        self.before.return_value=tasks
        return True

    def one(self,actor='913'):
        c.submit(self.s,self.gs,actor,self.ids,'no_page_token','writerid')

    def test_each_recipient_one_separate_writer_no_release(self):
        original=copy.deepcopy(self.s)
        self.assertEqual(3,len(set(r[0] for r in c.PLAN.values())))
        for idx,actor in enumerate(c.PLAN):
            self.before.return_value=[]
            with patch.object(g,'ts',return_value=c.BLOCKED_AT+8000+idx*65):
                self.one(actor)
                p=c.PLAN[actor][2]
                self.assertTrue(q.verified(q.previous(p)))
                self.assertEqual('granted',self.s['jobs'][p]['status'])
                self.before.return_value=[]
                with self.assertRaises(g.Failure):self.one(actor)
        self.assertEqual(3,self.send.call_count)
        for k in ('phase','holds','next','blocked_at','reason'):
            self.assertEqual(original[k],self.s[k])
        self.assertEqual(self.mark,g.read(q.MARKER))

    def test_no_retry_after_transport_or_unconfirmed_result(self):
        self.send.side_effect=g.Failure('transport_Timeout')
        self.one()
        self.assertEqual('pending',self.s['jobs'][c.PLAN['913'][2]]['status'])
        with self.assertRaises(g.Failure):self.one()
        self.assertEqual(1,self.send.call_count)

    def test_held_or_previously_attempted_page(self):
        p=c.PLAN['1'][2]
        self.s['holds']['1']['page']=p
        with self.assertRaises(g.Failure):c.check_scope(self.s,'1',g.ts())
        self.s['holds']['1']['page']='1001'
        q.log('intent',page=p)
        with self.assertRaises(g.Failure):c.check_scope(self.s,'1',g.ts())
        self.before.return_value=['ADVERTISE']
        with self.assertRaises(g.Failure):self.one('248')
        self.send.assert_not_called()

    def test_limit_preserves_all_other_jobs_and_stops_more_writes(self):
        self.send.side_effect=g.Failure(self.mark['reason'])
        self.one()
        self.assertEqual(g.ts(),g.read(q.MARKER)['at'])
        with self.assertRaises(g.Failure):self.one('1')
        self.assertEqual(1,self.send.call_count)
        self.assertEqual('ready',self.s['jobs'][c.PLAN['1'][2]]['status'])

    def test_no_read_success_without_real_comment_probe(self):
        self.read.side_effect=g.Failure('graph_400_10_0')
        with self.assertRaises(g.Failure):self.one()
        self.assertFalse(q.verified(q.previous(c.PLAN['913'][2])))
        self.assertEqual('pending',self.s['jobs'][c.PLAN['913'][2]]['status'])
        self.before.return_value=[]
        with self.assertRaises(g.Failure):self.one()
        self.assertEqual(1,self.send.call_count)

    def test_spacing(self):
        self.one()
        self.before.return_value=[]
        with self.assertRaisesRegex(g.Failure,'spacing'):self.one('1')
        self.assertEqual(1,self.send.call_count)


if __name__=='__main__':unittest.main()
