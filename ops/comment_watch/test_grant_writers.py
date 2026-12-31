import sqlite3
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

import ads_grants as ads
import grant_913 as g
import grant_writers as w
import schedule_913 as q
import test_grant_team as old
from fb_targets import TARGETS


class Writers(unittest.TestCase):
    def setUp(self):
        old.Team.setUp(self)
        self.queue.update(issuers=list(w.ORDER),writer_holds={},writer_errors={},writer_cursor=0,completed_probe=0,
                          former_writers={},write_times=[])
        self.gs.writers=set(w.ORDER)
        self.gs.graphs={a:'id'+a for a in w.RECORD}
        for key in w.RECORD.values():
            self.gs[key]=Mock()
            self.gs[key].pages.return_value=[dict(id='matched')]
            self.gs[key].tasks.side_effect=lambda p,m:self.assigned.get((p,m),[])
        self.failures={}
        self.rescans=[]
        self.db.close=Mock()
        self.db.execute.return_value.fetchone.return_value=('missing_pages_read_user_content','{"scope":"ai"}')

    def post(self,client,page,desired,member):
        a=next(a for a in w.ORDER if self.gs[w.RECORD[a]] is client)
        recipient=next(a for a in q.team.MEMBERS if TARGETS[a].member==member)
        self.assertEqual(q.previous(page)['writer'],a)
        self.assertEqual(q.previous(page)['result'],'intent')
        self.assertIn('MODERATE',desired)
        self.writes.append((a,recipient,page))
        if a in self.failures:
            exc=g.Failure(self.failures.pop(a))
            exc.origin=a
            raise exc
        self.assigned[page,member]=desired
        return True

    def run_one(self,p,disabled=()):
        return old.Team.run_one(self,p,disabled)

    def tick(self,connect_error=None):
        q.save(self.queue)
        def advance(seconds):self.now+=seconds
        with patch.object(g,'lock'),patch.object(w,'connect',return_value=self.gs,side_effect=connect_error),patch.object(q,'source',return_value=self.db), \
             patch.object(q.time,'sleep',side_effect=advance),patch.object(ads,'queue_rescan',
             side_effect=lambda p,log:self.rescans.append(p)):
            q.tick()
        self.queue=g.read(q.STATE)

    def test_three_previous_calls_and_seven_unique_admins(self):
        self.queue.update(write_times=[self.now-800,self.now-700,self.now-600],writer_cursor=3)
        self.tick()
        self.assertEqual([x[0] for x in self.writes],list(w.ORDER[3:]+w.ORDER[:3]))
        self.assertEqual([x[1] for x in self.writes],['1','248','913','1','248','913','1'])
        self.assertEqual(self.rescans,[x[2] for x in self.writes])
        times=self.queue['write_times']
        self.assertEqual(len(times),10)
        self.assertTrue(all(b-a>=q.GAP for a,b in zip(times,times[1:])))
        self.assertEqual(w.budget(self.queue,self.now),0)

    def test_outside_pages_do_not_consume_an_assignment_or_move_rotation(self):
        self.queue.update(write_times=[self.now-800,self.now-700,self.now-600],writer_cursor=3)
        for key in w.RECORD.values():
            self.gs[key].pages.side_effect=lambda edge,p:[] if p in ['1000','1002'] else [{'id':p}]
        self.tick()
        self.assertEqual([x[0] for x in self.writes],list(w.ORDER[3:]+w.ORDER[:3]))
        self.assertEqual(self.queue['jobs']['1000']['status'],'outside')
        self.assertEqual(self.writes[0],('387','1','1001'))
        self.assertEqual(self.writes[-1][2],'1008')

    def test_368_isolated_and_original_writer_only_after_verified_probe(self):
        self.failures['241']='graph_400_368_1390008'
        self.tick()
        self.assertFalse(q.MARKER.exists())
        self.assertEqual(self.queue['phase'],'active')
        self.assertEqual(len(self.writes),9)
        self.assertEqual(len(self.rescans),8)
        self.assertEqual([a for a,_,_ in self.writes].count('241'),1)
        h=self.queue['writer_holds']['241']
        self.assertEqual(h['actor'],'1')
        self.assertFalse(self.run_one('1000'))
        self.now=h['next']
        self.gs.writers.add('241')
        self.assertNotEqual(w.choose(self.queue,self.gs,'new',set(),None),'241')
        self.assertTrue(self.run_one('1000'))
        self.assertEqual(self.writes[-1],self.writes[0])
        self.assertFalse(self.queue['writer_holds'])

    def test_timeout_is_readback_only_and_does_not_stop_other_pages(self):
        self.failures['241']='transport_ReadTimeout'
        self.tick()
        self.assertEqual(len(self.writes),9)
        self.assertEqual(self.queue['jobs']['1000']['status'],'pending')
        self.now+=90000
        self.assertFalse(self.run_one('1000'))
        self.assertEqual(len(self.writes),9)
        self.assertEqual(q.previous('1000')['writer'],'241')

    def test_unavailable_admin_never_sends_and_credential_error_is_local(self):
        self.gs.writers.discard('241')
        self.failures['296']='graph_400_190_460'
        self.tick()
        self.assertEqual(len(self.writes),9)
        self.assertEqual([a for a,_,_ in self.writes].count('296'),1)
        self.assertNotIn('241',[a for a,_,_ in self.writes])
        self.assertEqual(self.writes[1][:2],('343','248'))

    def test_prior_self_assignment_reconciled_without_resubmission(self):
        self.queue['former_writers']={'1':{'page':'1000'}}
        target=TARGETS['1']
        g.atomic(g.RECEIPTS/'1000.json',dict(page='1000',writer='1',operator='1',
            graph_user=target.graph,system_user=target.member,business=g.BM,
            desired=['MODERATE'],result='graph_400_368_1390008'))
        self.assertFalse(self.run_one('1000'))
        self.assertTrue(self.run_one('1001'))
        self.assertEqual(self.writes,[('241','1','1001')])

    def test_role_and_disabled_page_checks(self):
        self.gs.actors.discard('1')
        self.assertTrue(self.run_one('1000',[('id241','1000')]))
        self.assertEqual(self.writes,[('296','248','1000')])
        self.gs.writers.clear()
        self.assertFalse(self.run_one('1001'))
        self.assertEqual(self.queue['jobs']['1001']['status'],'retry')

    def test_shared_app_limit_stops_batch(self):
        self.failures['241']='graph_400_4_0'
        self.tick()
        self.assertTrue(q.MARKER.exists())
        self.assertEqual(len(self.writes),1)
        self.assertEqual(self.queue['phase'],'cooldown')

    def test_app_limit_off_slot_repeats_one_then_restores_batch(self):
        self.now=q.slot(self.now)+24
        for attempt in (1,2):
            start=self.now
            self.failures['241']='graph_403_4_0'
            self.tick()
            self.assertEqual(self.writes,[('241','1','1000')]*attempt)
            self.assertEqual(self.queue['next'],start+1800)
            self.assertEqual(self.queue['jobs']['1000']['due'],start+1800)
            self.assertEqual(g.read(q.PUBLIC)['phase'],'cooldown')
            self.now=start+1800-24
            with patch.object(q.time,'sleep') as sleep:
                q.wait_for_app_probe()
                sleep.assert_called_once_with(24)
            self.now=start+1799
            self.tick()
            self.assertEqual(len(self.writes),attempt)
            self.now+=1
        self.tick()
        self.assertEqual(self.writes,[('241','1','1000')]*3)
        self.assertTrue(q.verified(q.previous('1000')))
        self.assertFalse(q.MARKER.exists())
        self.assertEqual(self.queue['phase'],'active')
        self.assertEqual(self.queue['next'],q.slot(self.now))
        self.now=self.queue['next']
        self.tick()
        self.assertEqual(len(self.rescans),9)
        self.assertEqual(len(set(self.rescans)),9)

    def test_app_limit_waits_for_longer_retry_after(self):
        exc=g.Failure('graph_429_4_0')
        exc.retry_after=4315
        self.assign.side_effect=exc
        self.tick()
        due=self.now+4315
        self.assertEqual(g.read(q.MARKER)['after'],4315)
        self.assertEqual(self.queue['jobs']['1000']['due'],due)
        self.queue['next']=0
        self.now=due-1
        self.tick()
        self.assertEqual(self.assign.call_count,1)
        self.assertEqual(self.queue['next'],due)
        self.now=due
        self.assign.side_effect=self.post
        self.tick()
        self.assertEqual(len(self.writes),1)
        self.assertEqual(self.queue['phase'],'active')

    def test_preflight_app_limit_and_transient_failure_stay_single_page(self):
        self.tick(g.Failure('graph_403_4_0'))
        self.assertEqual(self.queue['next'],self.now+1800)
        self.now=self.queue['next']
        self.tick(g.Failure('transport_ReadTimeout'))
        self.assertEqual(self.queue['next'],self.now+1800)
        self.assertEqual(self.queue['reason'],'graph_403_4_0')
        self.assertFalse(self.writes)
        self.now=self.queue['next']
        self.tick()
        self.assertEqual(self.writes,[('241','1','1000')])
        self.assertEqual(self.queue['phase'],'active')

    def test_app_probe_read_failure_requires_verified_readback(self):
        self.failures['241']='graph_403_4_0'
        self.tick()
        self.now=self.queue['next']
        with patch.object(g,'comments',side_effect=g.Failure('transport_ReadTimeout')):
            self.tick()
        self.assertEqual(self.queue['next'],self.queue['last_write']+1800)
        self.assertEqual(self.queue['phase'],'cooldown')
        self.assertEqual(q.previous('1000')['result'],'accepted')
        self.assertFalse(q.verified(q.previous('1000')))
        self.now=self.queue['next']
        self.tick()
        self.assertEqual(len(self.writes),2)
        self.assertEqual(self.queue['phase'],'active')
        self.assertEqual(self.rescans,['1000'])

    def test_uncertain_app_probe_never_resent_and_next_page_can_probe(self):
        self.failures['241']='graph_403_4_0'
        self.tick()
        self.now=self.queue['next']
        self.failures['241']='transport_ReadTimeout'
        self.tick()
        self.assertEqual(self.queue['phase'],'cooldown')
        self.assertEqual(self.queue['next'],self.queue['last_write']+1800)
        self.now=self.queue['next']
        self.tick()
        self.assertEqual([p for _,_,p in self.writes],['1000','1000','1001'])
        self.assertEqual(self.queue['jobs']['1000']['status'],'pending')
        self.assertEqual(self.rescans,['1001'])

    def test_parallel_app_limits_keep_longest_wait(self):
        def limited(a,rows):
            exc=g.Failure('graph_403_4_0')
            exc.retry_after=7200 if a=='397' else 120
            raise exc
        with patch.object(g,'fetch',return_value={}),patch.object(w,'admin_client',side_effect=limited), \
             patch.object(w,'member_client',side_effect=g.Failure('operator_missing')):
            with self.assertRaises(g.Failure) as caught:w.connect(self.queue,set(),set())
        self.assertEqual(caught.exception.retry_after,7200)

    def test_failed_confirmation_does_not_restart_held_writer(self):
        self.failures['241']='graph_400_368_1390008'
        self.run_one('1000')
        self.now=self.queue['writer_holds']['241']['next']
        self.gs.writers.add('241')
        with patch.object(g,'comments',side_effect=g.Failure('graph_400_10_0')):
            with self.assertRaises(g.Failure):self.run_one('1000')
        self.assertIn('241',self.queue['writer_holds'])
        self.assertFalse(self.run_one('1000'))
        self.assertNotIn('241',self.queue['writer_holds'])
        self.assertEqual(len(self.writes),2)

    def test_only_eligible_ad_stories_move_forward(self):
        path=g.RECEIPTS.parent/'ads.db'
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""create table posts(page,post,ok,cursor,due,error,through);
              create table ads(post,page,brand,error,day,checked);""")
            for i in range(7):
                db.execute('insert into posts values(?,?,?,?,?,?,?)',
                    ('p' if i!=6 else 'different',i,1 if i==1 else 0,'cursor' if i==2 else '',900,
                     'limited' if i==3 else 'missing_pages_read_user_content',ads.ads_source.day()))
                db.execute('insert into ads values(?,?,?,?,?,?)',(i,'p','1479','' if i!=4 else 'bad',
                    ads.ads_source.day(),g.ts()-86401 if i==5 else g.ts()))
            db.commit()
            log=Mock()
            with patch.object(ads,'LEDGER',path):ads.queue_rescan('p',log)
            log.assert_called_once_with('ad_rescan_queued',page='p',posts=1)
            self.assertEqual(db.execute('select post from posts where due=1').fetchall(),[(0,)])
