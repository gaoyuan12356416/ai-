"""Real SQLite transactions with temporary media, no external publishes."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch
import unittest

import test_youtube_channel_pool as support
from features.youtube_auto_publish.global_pool import random_times, upcoming_slots
from features.youtube_auto_publish.pool_titles import catalog_titles
from features.youtube_auto_publish.pool_profiles import attribution, details, refresh, language
from features.youtube_auto_publish.templates import WorkflowError, global_title_template, render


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

    def test_language_totals_before_paging_and_after_final_classification(self):
        self.case.save_template('2',language='pl')
        self.add(*(str(i) for i in range(100,160)))
        with self.w.db(True) as c:
            c.execute("UPDATE youtube_channel_pool_item SET language='JP' WHERE material_id='101'")
            c.execute("UPDATE youtube_channel_pool_item SET language='ja' WHERE material_id='102'")
            c.execute("UPDATE youtube_channel_pool_item SET language=' ' WHERE material_id='103'")
            c.execute("UPDATE youtube_channel_pool_item SET reason='等频道' WHERE material_id='104'")
            c.execute("UPDATE youtube_channel_pool_item SET state='removed' WHERE material_id='105'")
            c.execute("UPDATE youtube_channel_pool_item SET tenant='other', language='es' WHERE material_id='106'")
        def view(code, page=1):
            return self.pool.listing(self.actor,'pending',page,language_filter=code)
        first,second = view('en'),view('en',2)
        self.assertEqual(first['language_counts'],second['language_counts'])
        self.assertEqual((first['counts']['pending'],first['filtered_count']),(57,54))
        self.assertEqual((len(first['items']),len(second['items'])),(50,4))
        self.assertEqual([r['material_id'] for r in second['items']],['156','157','158','159'])
        groups = {r['language']:r for r in first['language_counts']}
        self.assertEqual(list(groups),['pl','','ja','en'])
        self.assertEqual(groups['pl']['counts']['all'],0)
        self.assertEqual(groups['ja']['language_label'],'日语')
        self.assertEqual(groups['en']['counts']['unmatched'],1)
        self.assertEqual(groups['en']['counts']['removed'],1)
        self.assertEqual([r['material_id'] for r in view('jp')['items']],['101','102'])
        self.assertEqual([r['material_id'] for r in view('')['items']],['103'])
        self.assertEqual(view('pl')['items'],[])
        for key,count in first['counts'].items():
            self.assertEqual(sum(g['counts'][key] for g in groups.values()),count)

    def test_recent_publications_use_beijing_days_and_leave_other_views_intact(self):
        self.add('10')
        self.post('enable')
        self.case.planner.tick()
        task,=self.case.tasks()
        self.w.run_once()
        self.w.run_once()
        self.w.review(self.actor,task['id'],dict(action='approve',version=1))
        self.w.run_once()
        self.add('3')
        self.case.now = datetime.fromisoformat('2026-12-22T15:30:00+08:00')
        def recent(tab):
            return self.pool.listing(self.actor,tab,1,published_period='7d')
        with self.w.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET status='scheduled',video_published_at_utc='2026-12-20T04:00:00Z'")
        self.assertEqual(recent('scheduled')['filtered_count'],1)
        self.assertEqual(recent('published')['items'],[])
        for stamp,n in [('2026-12-15T15:59:59Z',0),('2026-12-15T16:00:00Z',1),
                        ('2026-12-22T07:30:00Z',1),('2026-12-22T07:30:01Z',0),
                        ('2026-12-19T23:00:00+08:00',1),('',0),('bad',0)]:
            with self.subTest(stamp=stamp):
                with self.w.db(True) as c:
                    c.execute("""UPDATE drama_youtube_publish SET status='published',public_status='succeeded',
                                 video_state='published',comment_status='failed',video_published_at_utc=?""",(stamp,))
                view=recent('published')
                self.assertEqual((view['counts']['published'],view['filtered_count'],len(view['items'])),(n,n,n))
                self.assertEqual(sum(r['counts']['published'] for r in view['language_counts']),n)
                self.assertEqual(recent('all')['filtered_count'],2)
                self.assertEqual(recent('pending')['filtered_count'],1)
                self.assertEqual(self.listing('published')['filtered_count'],1)

    def test_global_title_lengths_and_macro_protection(self):
        for prefix, length, expected in (
            ('🎄Les Incontournables de Noël：Nos Meilleures Sélections | ⭐ ',42,64),
            ('🎄Świąteczny Specjal：⭐POLECANE SERIALE | ',76,96),
            ('🎄Świąteczny Specjal：⭐POLECANE SERIALE | ',62,82),
            ('🎄Świąteczny Specjal：⭐POLECANE SERIALE | ',64,84),
            ('🎅 Christmas Dramas You Can\'t Miss：⭐ Exclusive Drama World | ',42,62),
            ('À voir：Les meilleures séries | ',82,91),
            ('⭐ ',98,100), ('⭐ ',99,99), ('Drama | ',100,100)):
            m = dict(macro_name='剧' * length)
            template = prefix + '{name}'
            selected = global_title_template(template,m)
            title = render(selected,m,'title')
            self.assertEqual(len(title),expected, (prefix, title))
            self.assertTrue(title.endswith(m['macro_name']))
            if expected == 100 and length == 98:
                self.assertEqual(selected, template)
        for template in ['{name} {url}', '{{m_code}} {name}', '{desc}', 'custom title']:
            self.assertEqual(global_title_template(template,dict(macro_name='x'*100)),template)
        with self.assertRaises(WorkflowError) as missing:
            global_title_template('Only {name}', {})
        self.assertEqual(missing.exception.code,'macro_source_missing')

    def test_original_request_and_channel_template_survive_global_fallback(self):
        template = '🎄Świąteczny Specjal：⭐POLECANE SERIALE | {name}'
        self.case.save_template('1', title_template=template)
        self.configure(channels=self.channels[:1])
        original = self.case.catalog.get
        self.case.catalog.get=lambda mid,**kw:dict(original(mid,**kw),macro_name='Ż'*76)
        self.add('1')
        self.post('enable')
        self.case.planner.tick()
        task, = self.case.tasks()
        self.assertEqual(task['title'], '🎄 Świąteczne hity | ' + 'Ż'*76)
        self.assertEqual(task['request']['title_template'],template)
        self.assertEqual(task['title_template'],'🎄 Świąteczne hity | {name}')
        self.assertEqual(self.w.get_channel_template(self.actor,'1')['template']['title_template'],template)
        self.assertEqual(task['description'],'Watch Introduction')
        self.assertEqual(task['comment'],'Hello')
        with self.assertRaises(WorkflowError) as manual:
            self.w.create_task(self.actor,dict(task['request'],operation_id='manual-original-1234'))
        self.assertEqual(manual.exception.code,'text_too_long')

    def test_requeue_revalidates_owner_source_and_title_then_returns_one_row(self):
        original = self.case.catalog.get
        self.case.catalog.get=lambda mid,**kw:dict(original(mid,**kw),macro_name='🎬'*101)
        self.add('10')
        self.post('enable')
        self.case.planner.tick()
        failed, = self.listing('failed')['items']
        self.assertTrue(failed['can_requeue'])
        self.assertIn('手动',failed['reason'])
        self.assertFalse(self.listing('failed',self.case.other)['items'][0].get('can_requeue'))
        self.assertEqual(self.case.tasks(),[])
        retry=dict(retry_item_id=failed['id'])
        for actor in [self.case.other,dict(self.actor,tenant_key='other',role='admin')]:
            with self.assertRaises(WorkflowError) as denied:
                self.pool.change(actor,'items',retry)
            self.assertEqual(denied.exception.status,404)
        with self.assertRaises(WorkflowError) as long:
            self.post('items',**retry)
        self.assertEqual(long.exception.code,'title_manual_required')
        self.case.catalog.get=original
        self.case.catalog.changed.add('10')
        with self.assertRaises(WorkflowError) as changed:
            self.post('items',**retry)
        self.assertEqual(changed.exception.code,'material_changed')
        self.case.catalog.changed.clear()
        self.add('2')
        def admit(_):
            try:
                return self.pool.change(dict(self.case.other,role='admin'),'items',retry)['accepted']
            except WorkflowError as e:
                return e.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(admit,range(2)),[1,'retry_changed'])
        pending=self.listing('pending')['items']
        self.assertEqual([r['material_id'] for r in pending],['2','10'])
        self.assertEqual(pending[-1]['id'],failed['id'])
        self.assertFalse(pending[-1]['channel_id'])
        self.assertFalse(pending[-1]['publish_at'])
        self.assertEqual(self.listing('failed')['counts']['failed'],0)
        self.case.planner.tick()
        self.assertEqual([t['creator']['user_id'] for t in self.case.tasks()],['ada','ada'])
        with self.assertRaises(WorkflowError):
            self.post('items',**retry)

    def test_requeue_never_revives_replaced_or_occupied_material(self):
        self.add('1','2')
        with self.w.db(True) as c:
            c.execute("UPDATE youtube_channel_pool_item SET state='failed',reason='old failure'")
            c.execute("UPDATE youtube_channel_pool_item SET claim='leased',lease_until=1 WHERE material_id='2'")
        self.add('1')
        self.post('enable')
        self.case.planner.tick()
        self.assertEqual(len(self.case.tasks()),1)
        for row in self.listing('failed')['items']:
            self.assertFalse(row['can_requeue'])
            with self.assertRaises(WorkflowError):
                self.post('items',retry_item_id=row['id'])
        self.assertEqual(self.listing()['counts']['all'],3)

    def test_only_later_confirmed_global_publication_resolves_a_past_failure(self):
        # 10 and 11 share a drama. Only 10 is re-admitted and published.
        self.add(*(str(i) for i in range(100,149)), '11', '10')
        with self.w.db(True) as c:
            c.execute("UPDATE youtube_channel_pool_item SET state='failed',reason='old error'")
        old=self.listing('failed')['items'][0]
        self.add('10')
        self.assertEqual(self.listing('pending')['counts']['failed'],51)
        self.post('enable')
        self.case.planner.tick()
        task,=self.case.tasks()
        self.w.run_once()
        self.w.run_once()
        self.w.review(self.actor,task['id'],dict(action='approve',version=1))
        self.w.run_once()
        with self.w.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET status='scheduled',video_id='test1234567'")
        self.assertEqual(self.listing('scheduled')['counts']['failed'],51)
        with self.w.db(True) as c:
            c.execute("UPDATE drama_youtube_publish SET status='unknown',unknown_outcome=1")
        self.assertEqual(self.listing('failed')['counts']['failed'],52)
        with self.w.db(True) as c:
            c.execute("""UPDATE drama_youtube_publish SET status='published',unknown_outcome=0,
                         video_state='published',public_status='succeeded',comment_status='failed'""")
        failed=self.listing('failed')
        self.assertEqual(len(failed['items']),50)
        self.assertEqual(failed['items'][0]['material_id'],'11')
        self.assertFalse(self.pool.listing(self.actor,'failed',2)['items'])
        for tab in ('pending','failed','published','all'):
            counts=self.listing(tab)['counts']
            self.assertEqual((counts['failed'],counts['published'],counts['resolved'],counts['all']),(50,1,1,52))
        resolved=next(r for r in self.listing()['items'] if r['id']==old['id'])
        self.assertEqual((resolved['group'],resolved['reason']),('resolved',''))
        self.assertFalse(resolved.get('can_requeue'))
        self.assertIn('首评需处理',self.listing('published')['items'][0]['label'])
        english=next(r for r in failed['language_counts'] if r['language']=='en')['counts']
        self.assertEqual((english['published'],english['resolved'],english['failed']),(1,1,50))
        with self.w.db(True) as c:
            self.assertEqual(tuple(c.execute("SELECT state,reason FROM youtube_channel_pool_item WHERE id=?",
                                             (old['id'],)).fetchone()),('failed','old error'))
            c.execute("UPDATE youtube_channel_pool_item SET tenant='other' WHERE id=?",(old['id'],))
        other=self.listing('failed',dict(self.actor,tenant_key='other'))
        self.assertEqual(other['counts']['failed'],1)
        with self.w.db(True) as c:
            c.execute("UPDATE youtube_channel_pool_item SET tenant='t',id=1000 WHERE id=?",(old['id'],))
        self.assertEqual(self.listing('failed')['counts']['failed'],51)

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
        # Parallel preparations can commit in reverse order. Check which
        # material actually won the first-ranked channel's reservation.
        self.assertEqual(sorted((r['channel']['id'],r['material']['id']) for r in self.case.tasks()),
                         [('1','11'),('2','10')])
        self.add('18')
        with patch.object(self.case.planner,'prepare',return_value=False):
            self.case.planner.tick()
        self.post('pause')
        self.assertEqual(len(self.listing('pending')['items']),1)
        self.assertEqual(len(self.case.tasks()),2)

    def test_pin_page_two_multiple_pins_and_restore_normal_order(self):
        self.add(*(str(n) for n in range(100,154)))
        last = self.pool.listing(self.actor,'pending',2)['items'][-1]['id']
        before = self.listing('pending')
        first, second = [r['id'] for r in before['items'][:2]]
        self.post('move', item_id=last, direction='pin')
        with self.assertRaises(WorkflowError) as stale:
            self.post('move', item_id=first, direction='pin', expected_version=before['pool']['version'])
        self.assertEqual(stale.exception.status,409)
        self.post('move', item_id=second, direction='pin')
        self.assertEqual([r['id'] for r in self.listing('pending')['items'][:3]], [second,last,first])
        self.assertEqual([r['id'] for r in self.listing()['items'][:2]], [second,last])
        self.post('move', item_id=last, direction='up')
        self.assertEqual([r['id'] for r in self.listing('pending')['items'][:2]], [last,second])
        with self.assertRaises(WorkflowError):
            self.post('move', item_id=first, direction='up')
        self.post('move', item_id=last, direction='unpin')
        self.post('move', item_id=second, direction='unpin')
        self.assertEqual(self.listing('pending')['items'],before['items'])
        self.assertEqual(self.pool.listing(self.actor,'pending',2)['items'][-1]['id'], last)

    def test_pin_wins_first_eligible_slot_without_blocking_or_reassigning(self):
        self.seed(ch=1)  # Normally wins the drama, but has the later time.
        self.configure(mode='random',daily_count=1)
        with self.w.db(True) as c:
            for ch, at in zip(self.channels,('12:00','18:00')):
                c.execute("UPDATE youtube_global_plan SET times=? WHERE channel_id=?", (json.dumps([at]), ch))
        self.add('11','3','10')
        normal, japanese, priority = [r['id'] for r in self.listing('pending')['items']]
        self.post('move', item_id=priority, direction='pin')
        self.post('move', item_id=japanese, direction='pin')  # No Japanese channel.
        self.post('enable')
        self.case.planner.tick()
        tasks = self.case.tasks()
        self.assertEqual([(t['material']['id'],t['channel']['id']) for t in tasks],[('10','1'),('11','2')])
        self.assertLess(tasks[0]['publish_at'],tasks[1]['publish_at'])
        self.assertTrue(self.listing('unmatched')['items'][0]['pinned'])
        self.assertFalse(any(r['pinned'] or r['queued'] for r in self.listing('assigned')['items']))
        with self.assertRaises(WorkflowError) as bound:
            self.post('move', item_id=normal, direction='pin')
        self.assertEqual(bound.exception.status,409)
        self.post('move', item_id=japanese, direction='unpin')
        self.case.planner.tick()
        self.assertEqual(self.case.tasks(), tasks)

    def test_pin_invalidates_plan_in_progress_and_is_tenant_scoped(self):
        from features.youtube_auto_publish.global_planner import rank
        self.configure(channels=self.channels[:1],times=['12:00'])
        self.add('10','11')
        target = self.listing('pending')['items'][1]['id']
        with self.assertRaises(WorkflowError):
            self.pool.change(dict(self.actor,tenant_key='other'),'move',
                             dict(item_id=target,direction='pin',expected_version=0))
        self.post('enable')
        def on_rank(*args):
            if not self.listing('pending')['items'][0]['pinned']:
                self.post('move',item_id=target,direction='pin')
            return rank(*args)
        with patch('features.youtube_auto_publish.global_planner.rank',side_effect=on_rank):
            self.case.planner.tick()
        self.assertEqual(self.case.tasks(),[])
        self.case.planner.tick()
        self.assertEqual([t['material']['id'] for t in self.case.tasks()],['11'])
        self.assertIn('已安排',self.listing('unmatched')['items'][0]['reason'])

    def test_english_titles_use_product_exact_content_and_unique_series(self):
        keys = (('1479','a'), ('3360','a'), ('1479','b'), ('1479','c'), ('1479','d'))
        rows = [(1479,'a','1','One'),(1479,'A','2','Other'),(3360,'a','4','Two'),
                (1479,'b','3','Name'),(1479,'b','3','Alternate'),(1479,'c','4','Same'),
                (1479,'c','5','Same'),(1479,'d','6',None)]
        def query(sql):
            self.assertIn('e.app_id=s.app_id',sql)
            self.assertIn("e.language='en'",sql)
            return [(json.dumps(r).encode().hex(),) for r in rows]
        titles = catalog_titles(query,keys)
        self.assertEqual([titles[k] for k in keys],[('One','matched'),('Two','matched'),
                         ('','ambiguous'),('','ambiguous'),('','missing')])

    def test_snapshot_and_catalog_fallback_do_not_block_queue(self):
        self.add('10','62')
        self.case.catalog.query_runner = lambda sql: []
        titles = {('1479','a'):('Story <A>', 'matched')}
        with patch('features.youtube_auto_publish.pool_titles.warehouse_titles',return_value=titles) as snapshot, \
             patch.object(self.pool.titles.cache,'read',return_value=([],{'refreshing':True})) as read:
            items = self.listing('pending')['items']
            snapshot.assert_called_once_with(['a'])
            self.assertEqual(read.call_args.args[0],(('3360','original-62'),))
            self.assertEqual(items[0]['english_title'],'Story <A>')
            self.assertEqual(items[1]['english_title_status'],'loading')
        with patch('features.youtube_auto_publish.pool_titles.warehouse_titles',side_effect=OSError), \
             patch.object(self.pool.titles.cache,'read',side_effect=WorkflowError('error','unavailable',503)):
            self.post('move',item_id=items[1]['id'],direction='pin')
            updated = self.listing('pending')['items']
            self.assertTrue(updated[0]['pinned'])
            self.assertEqual([r['english_title_status'] for r in updated],['unavailable','unavailable'])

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
