"""Real SQLite transactions with temporary media, no external publishes."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch
import unittest

import test_youtube_channel_pool as support
from features.youtube_auto_publish.global_pool import random_times, upcoming_slots
from features.youtube_auto_publish.pool_profiles import attribution, details, refresh, language
from features.youtube_auto_publish.templates import WorkflowError


def portrait(bp=5200,cents=2000):
    return dict(revenue_cents=cents,audiences=[dict(key='women',name='女性',matchable=True,share_bp=7000,
        children=[dict(key='love',name='甜宠',matchable=True,share_bp=7429,channel_share_bp=bp,
                       dramas=[dict(name='剧情',allocated_cents=10,content_id='a',language='en')])])])


class GlobalTests(unittest.TestCase):
    def setUp(self):
        case = self.case = support.ChannelPools()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.save_template('2',production_template='comment_guide')
        self.w = case.w
        self.pool = self.w.global_pool
        self.actor = case.actor
        self.channels = [r['channel_id'] for r in case.options]
        clock = patch('features.youtube_auto_publish.global_pool.utc',side_effect=lambda:case.now)
        clock.start()
        self.addCleanup(clock.stop)
        original = case.catalog.get
        def same(mid,**kw):
            card = original(mid,**kw)
            if mid in ('10','11','12','13'):
                card['content_id']='a'
            if mid=='61':
                card['content_id']=''
            if mid=='62':
                card['app_id']='3360'
            return card
        case.catalog.get=same
        with self.w.db(True) as c:
            c.execute("INSERT INTO youtube_pool_profile_meta VALUES(1,'2026-10-10','2026-12-13','time','v')")
            c.executemany("INSERT INTO youtube_pool_classification VALUES(?,'en','{}',0)",
                          [(cid,) for cid in ['a']+['original-'+str(i) for i in range(100)]])
        self.configure()

    def listing(self,state='all',actor=None):
        return self.pool.listing(actor or self.actor,state,1)

    def post(self,action,**data):
        data.setdefault('expected_version',self.listing()['pool']['version'])
        return self.pool.change(self.actor,action,data)

    def configure(self,**overrides):
        payload=dict(mode='fixed',channels=self.channels,times=['12:00','18:00'])
        self.post('settings',**dict(payload,**overrides))

    def add(self,*ids):
        result = self.post('items/preview',material_ids=list(ids))
        self.assertTrue(result['items'],result)
        result['accepted']=self.post('items',preview_id=result['preview_id'])['accepted']
        return result

    def seed(self,ch=1,bp=5200,cents=2000):
        with self.w.db(True) as c:
            c.execute("INSERT OR REPLACE INTO youtube_pool_profile VALUES('t',?,?)",
                      (self.channels[ch],json.dumps(portrait(bp,cents))))
            c.execute("INSERT OR REPLACE INTO youtube_pool_classification VALUES('a','en',?,0)",
                      (json.dumps(dict(audience='women',themes=['love'],matchable=True)),))

    def test_match_two_channels_per_drama_and_ownership(self):
        self.seed()
        r=self.add('10','11','12','3','61','888','999','11')
        self.assertEqual(len(r['skipped']),4)
        self.assertTrue(self.post('items',preview_id=r['preview_id'])['replayed'])
        self.case.planner.tick()
        self.assertEqual(self.case.tasks(),[])
        self.post('enable')
        self.case.planner.tick()
        tasks=self.case.tasks()
        self.assertEqual([b['channel']['id'] for b in tasks],['2','1'])
        self.assertEqual(tasks[0]['production_template'],'comment_guide')
        self.assertEqual(self.listing('unmatched')['counts']['unmatched'],2)
        self.assertIn('女性',self.listing('assigned')['items'][-1]['assignment'])
        self.assertFalse(self.listing('assigned',self.case.other)['items'][0].get('task_id'))
        self.assertFalse(self.case.preview(['13'])['items'])
        self.assertFalse(self.post('items/preview',material_ids=['10'])['items'])
        self.w.run_once()
        self.assertEqual(self.listing()['counts']['review'],1)
        self.w.run_once()
        self.assertEqual(self.case.sent,['ada'])
        self.w.review(self.actor,tasks[0]['id'],dict(action='approve',version=1))
        self.w.run_once()
        with self.w.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET status='scheduled'")
        self.assertEqual(self.listing()['counts']['scheduled'],1)
        with self.w.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET video_state='published',comment_status='failed'")
        self.assertEqual(self.listing()['counts']['published'],1)
        self.post('pause')
        self.assertEqual(len(self.case.tasks()),2)

    def test_shared_priority_and_historical_manual(self):
        self.seed()
        self.case.add(['10','12'])
        self.assertEqual(self.case.listing()['counts']['pending'],1)
        self.case.enable(['12:00'])
        self.add('11','14','15','16')
        self.post('enable')
        self.case.planner.tick()
        tasks=self.case.tasks()
        self.assertEqual(tasks[0]['material']['id'],'10')
        self.assertEqual(tasks[1]['channel']['id'],'2')
        self.assertEqual(len({(b['channel']['id'],b['publish_at']) for b in tasks}),4)
        self.assertEqual(self.listing()['counts']['pending'],1)
        self.assertEqual(self.case.listing()['counts']['processing'],1)

    def test_revenue_fallback_new_then_low_and_match(self):
        self.seed(0,1000,500)
        self.add('10','62')
        self.post('enable')
        self.case.planner.tick()
        self.assertEqual([t['channel']['id'] for t in self.case.tasks()],['1','2'])
        self.seed(1,7800,10)
        self.add('18')
        self.case.planner.tick()
        self.assertEqual(self.case.tasks()[-1]['channel']['id'],'2')
        self.assertIn('较低',self.listing()['items'][0]['assignment'])

    def test_highest_match_profile_and_private_amounts(self):
        self.seed(0,1500,100000)
        self.seed(1,6900,500)
        self.add('10')
        self.post('enable')
        self.case.planner.tick()
        self.assertEqual(self.case.tasks()[0]['channel']['id'],'2')
        for actor,allowed in [(self.actor,False),(dict(self.actor,role='admin'),True)]:
            profile = details(self.w,actor,'2')['profile']
            self.assertEqual('revenue_cents' in profile,allowed)
            self.assertEqual('allocated_cents' in profile['audiences'][0]['children'][0]['dramas'][0],allowed)
        self.assertFalse(self.listing(actor=dict(self.actor,tenant_key='another'))['items'])

    def test_random_day_restart_rolling_and_change(self):
        for count in range(1,25):
            times = random_times(count)
            minutes = [60*int(t[:2])+int(t[3:]) for t in times]
            self.assertTrue(all(b-a>=60 for a,b in zip(minutes,minutes[1:])))
            self.assertLess(minutes[-1],1440)
            self.assertEqual(len(times),count)
        self.configure(mode='random',daily_count=3)
        plans=self.listing()['plans']
        self.post('enable')
        self.case.planner.tick()
        self.assertEqual(self.listing()['plans'],plans)
        for days in plans.values():
            self.assertEqual([len(v) for v in days.values()],[3,3])
            for at in upcoming_slots(days,self.case.now):
                self.assertTrue(self.case.now < datetime.fromisoformat(at.replace('Z','+00:00')) <= self.case.now+timedelta(days=1))
        self.case.now += timedelta(days=1)
        self.case.planner.tick()
        for ch,p in self.listing()['plans'].items():
            self.assertEqual(list(p.values())[0],list(plans[ch].values())[1])

    def test_race_reorder_remove_and_paused_claim(self):
        self.add('10','11','12','3')
        ids=[r['id'] for r in self.listing('pending')['items']]
        self.post('move',item_id=ids[1],direction='up')
        self.post('remove',item_ids=[ids[3]])
        self.post('enable')
        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(lambda _:self.case.planner.tick(),range(2)))
        self.case.planner.tick()
        self.assertEqual([r['material']['id'] for r in self.case.tasks()],['11','10'])
        self.assertEqual(len({r['channel']['id'] for r in self.case.tasks()}),2)
        self.add('18')
        with patch.object(self.case.planner,'prepare',return_value=False):
            self.case.planner.tick()
        self.post('pause')
        self.assertEqual(len(self.listing('pending')['items']),1)
        self.assertEqual(len(self.case.tasks()),2)

    def test_manual_repeat_not_blocked_and_pool_recheck(self):
        self.configure(channels=self.channels[:1])
        self.add('10')
        self.post('enable')
        self.case.planner.tick()
        task=self.case.tasks()[0]
        for mid in ['11','12']:
            self.w.create_task(self.actor,dict(material_id=mid,channel_id='1',title_template='Manual',
                description_template='Watch',cover_source='ai',requirements='Story',operation_id='manual-yt-123456789'+mid))
        self.assertEqual(len(self.case.tasks()),3)
        self.w.run_once()
        self.w.run_once()
        self.w.review(self.actor,task['id'],dict(action='approve',version=1))
        for _ in range(6):
            self.w.run_once()
        self.assertEqual(self.listing()['counts']['failed'],1)
        self.assertIn('同剧',self.listing()['items'][0]['reason'])

    def test_retry_after_worker_loss_reuses_the_reservation(self):
        self.add('10')
        self.post('enable')
        with patch.object(self.case.planner,'prepare',return_value=False):
            self.case.planner.tick()
        with self.w.db(True) as c:
            row=c.execute("SELECT * FROM youtube_channel_pool_item WHERE state='creating'").fetchone()
            c.execute("UPDATE youtube_channel_pool_item SET lease_until=0")
        self.case.planner.tick()
        self.assertEqual(len(self.case.tasks()),1)
        self.assertEqual(self.case.tasks()[0]['operation_id'],json.loads(row['request'])['operation_id'])
        self.assertEqual(self.case.tasks()[0]['publish_at'],row['slot'])

    def test_refresh_and_late_preview_idempotence(self):
        previews=[self.post('items/preview',material_ids=['10','11']) for i in range(2)]
        self.assertEqual(self.post('items',preview_id=previews[0]['preview_id'])['accepted'],2)
        self.assertEqual(self.post('items',preview_id=previews[1]['preview_id'])['accepted'],0)
        self.assertEqual(self.listing()['counts']['pending'],2)
        self.configure(channels=self.channels[1:])
        self.post('enable')
        self.case.planner.tick()
        self.assertEqual([r['channel']['id'] for r in self.case.tasks()],['2'])
        self.configure(channels=self.channels[:1])
        self.case.planner.tick()
        self.assertEqual([r['channel']['id'] for r in self.case.tasks()],['2','1'])

    def test_global_unmatched_and_waiting_for_first_snapshot(self):
        with self.w.db(True) as c:
            c.execute("DELETE FROM youtube_pool_profile_meta")
        self.add('10')
        self.post('enable')
        self.case.planner.tick()
        self.assertIn('收入画像',self.listing()['items'][0]['reason'])
        self.assertEqual(self.case.tasks(),[])
        self.seed()
        with self.w.db(True) as c:
            c.execute("INSERT INTO youtube_pool_profile_meta VALUES(1,'2026-10-10','2026-12-13','time','v')")
        self.case.planner.tick()
        self.assertEqual(self.case.tasks()[0]['channel']['id'],'2')

    def test_validation(self):
        for changes in [dict(channels=['unknown']),dict(mode='random',daily_count=0),dict(mode='random',daily_count=25),
                        dict(mode='fixed',times=['24:00']),dict(times=['12:00','12:00']),dict(expected_version=0)]:
            with self.assertRaises(WorkflowError):
                self.configure(**changes)
        self.assertEqual(language('zh_TW'),'zh-tw')
        self.assertEqual(language('pt-BR'),'pt')
        self.assertNotEqual(language(''),language('en'))

    def test_snapshot_rollback_and_attribution(self):
        row=dict(channel='youtube:'+self.channels[0],tenant='t',drama='a',language='en')
        metric=dict(campaign_id='one',site_id=2284,date='2026-12-01',revenue_cents=105)
        data=attribution([row],[metric,dict(metric,campaign_id='bad')],lambda cat:{('youtube','2284','one'):cat},
                         lambda rows:rows[0],lambda r,d:True)
        self.assertEqual(data[('t',self.channels[0])][('a','en')]['revenue_cents'],105)
        self.seed()
        with patch('features.youtube_auto_publish.pool_profiles.warehouse',side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                refresh(self.w)
        self.assertTrue(self.w.channel_list(self.actor)['channels'][1]['profile']['available'])


if __name__=='__main__':
    unittest.main()
