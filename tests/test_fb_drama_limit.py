"""Temp DB and full-source regressions for the per-Page two-post ceiling."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features.fb_auto_posts import catalog_plan, drama_limit
from features.fb_auto_posts.metrics import MetricWindow
from features.social_material_effects import selection as social
from tests import test_fb_profile_integration as profile
from tests import test_fb_mobo_allocation as mobo
from features.fb_auto_posts.validation import normalize_template_payload
from scripts.test_fb_auto_validation import payload


def fb_config(**updates):
    cfg = normalize_template_payload(payload())
    cfg.update(metric_window_days=1, language='en', message_template='', drama_launch_window_days=0,
               metric_product='Dramawave', metric_platform=0)
    for level in ('drama_rule', 'material_rule'):
        cfg[level]['social_top_percent'] = dict(metric='views', percent=50)
    cfg.update(updates)
    return cfg


def fake_load(level, source, *args, **kwargs):
    def record(views):
        return (1, views, 1, None, 0, None, 0, None, 0, 0, 1)
    if level == 'drama':
        index = {('dramawave',cid): record(value) for cid,value in [('C1',100),('C2',90),('C3',1)]}
    else:
        index = {('dramawave',cid,'ads_custom_source',str(mid)): record(value)
                 for cid,mid,value in [('C1',101,10),('C1',102,20),('C2',201,100),('C2',202,90),('C3',301,999)]}
    return index, {source:'fixture'}, '2026-11-12T00:00:00Z'


def history(store, pid, title, statuses, *, mobo=False):
    with store.connect() as conn:
        for status in statuses:
            serial = conn.execute("SELECT COALESCE(MAX(id),0)+1 FROM fb_auto_task").fetchone()[0]
            conn.execute("""INSERT INTO fb_auto_task(run_id,template_id,template_version,page_id,group_id,
                            material_id,content_id,status,created_at_utc,planned_publish_at_utc,moboreels_json)
                            VALUES(?,123,4,?,'6',?,?,?,'2024-10-01T00:00:00+00:00',?,?)""",
                         (-serial, pid, str(100000+serial), title, status, f'2024-10-{serial:02}T00:00:00+00:00',
                          '{"material":{}}' if mobo else '{}'))


class PageLimit(unittest.TestCase):
    setUp = profile.PlannerTests.setUp
    run_slot = profile.PlannerTests.run_slot
    tasks = profile.PlannerTests.tasks

    def test_saturated_leader_refills_beyond_top_n_and_does_not_block_peer(self):
        history(self.store,'11','a',['published','ready'])
        history(self.store,'12','a',['published','skipped','failed','failed_without_retry'])
        self.rows = tuple(profile.material(i,'a') for i in range(1,1002)) + (profile.material(1002,'b'),)
        with patch('features.fb_auto_posts.core.load_profiles', return_value=profile.profiles({})):
            self.store.set_template_status(self.template['id'], True, self.actor, 1)
            at = profile.NOW.isoformat(timespec='seconds')
            with self.store.connect() as conn:
                conn.execute("""INSERT INTO fb_auto_due_slot(template_id,template_version,slot_key,
                    planned_publish_at_utc,created_at_utc,updated_at_utc,trigger_type)
                    VALUES(?,1,'daily:10:30',?,?,?,'auto')""", (self.template['id'],at,at,at))
            self.store.claim_due_slot('fixture')
            result = self.store.create_run(self.template['id'], 'daily:10:30', 'auto', self.actor,
                                           self.pages, self.materials, expected_template_version=1)
        self.assertEqual(result['summary']['queued_tasks'],2)
        self.assertEqual([t['content_id'] for t in self.tasks()[-2:]], ['b','a'])
        self.assertEqual(len(self.configs),1)
        self.assertEqual(self.configs[0]['_drama_depths']['en'],1)
        with self.store.connect() as conn:
            self.assertEqual(drama_limit.full(conn,'12',{}),{'a'})

    def test_second_reservation_during_catalog_read_and_profile_rerank(self):
        history(self.store,'11','female',['published'])
        original = self.materials.candidate_snapshot
        def lookup(config):
            history(self.store,'11','female',['submitted'])
            return original(config)
        self.materials.candidate_snapshot = lookup
        with patch('features.fb_auto_posts.core.load_profiles',return_value=self.profile):
            self.run_slot('manual-run')
        # Page 11 cannot use female. Page 12 must take a fresh eligible
        # alternative before reusing Page 11's only material.
        self.assertEqual([r['content_id'] for r in self.tasks()[-2:]],['male','female'])
        self.assertEqual(len({r['material_id'] for r in self.tasks()[-2:]}), 2)

    def test_full_pool_is_scoped_and_replay_does_not_consume_capacity(self):
        history(self.store,'11','a',['published','unknown'])
        self.rows = (profile.material(3,'a'),)
        with patch('features.fb_auto_posts.core.load_profiles',return_value=profile.profiles({})):
            result = self.run_slot('one')
            self.assertTrue(self.run_slot('one')['idempotent'])
        self.assertEqual(result['summary']['queued_tasks'],1)
        rows = self.tasks()
        self.assertEqual(len(rows),4)
        self.assertEqual(rows[-2]['skip_reason'],drama_limit.EXHAUSTED)
        self.assertEqual(rows[-1]['content_id'],'a')
        self.assertIn('2', self.store.get_run(result['run_id'],self.actor)['run']['skipped_pages'][0]['message'])

    def test_profile_bucket_shared_read_extra_depth(self):
        cfg = fb_config(_candidate_limit=1, _drama_depths={'en':1})
        cfg['drama_rule']['social_top_percent'] = cfg['material_rule']['social_top_percent'] = None
        snap = catalog(cfg)
        self.assertEqual([m.content_id for m in snap.candidates], ['C1','C2','C3'])
        self.assertEqual(drama_limit.page_candidates(snap,{'C1'})[0].content_id,'C2')

    def test_page_specific_drama_then_material_percent_before_cutoff(self):
        cfg=fb_config(_candidate_limit=1, _drama_depths={'en':1})
        cfg['drama_rule']['social_top_percent']['percent'] = 10
        snap = catalog(cfg)
        for blocked, expected, size in [(set(),'102',3), ({'C1'},'201',2), (set(),'102',3)]:
            rows = drama_limit.page_candidates(snap, blocked)
            self.assertEqual([m.material_id for m in rows],[expected])
            self.assertEqual(rows[0].social_effect['drama']['top_percent']['population'],size)
            self.assertEqual(rows[0].social_effect['material']['top_percent']['population'],2)

    def test_percent_audit_matches_native_filter_after_removing_capped_titles(self):
        for levels in [('drama',),('material',),('drama','material')]:
            cfg = fb_config()
            for name in {'drama','material'} - set(levels):
                cfg[name+'_rule']['social_top_percent'] = None
            with patch.object(social,'load',side_effect=fake_load):
                rules = social.facebook_rules(cfg,'en',now=profile.NOW)
            ids = {'C1','C2','C3'}
            pairs = [('C1','101'),('C1','102'),('C2','201'),('C2','202'),('C3','301')]
            from dataclasses import replace
            items = [replace(profile.material(mid,cid),social_effect=rules.audit(cid,mid)) for cid,mid in pairs]
            ranks = drama_limit.PagePercentiles(rules, ids, pairs)
            for full in [set(),{'C1'},{'C1','C3'},ids]:
                expected = rules.filter_candidates([m for m in items if m.content_id not in full], ids-full)
                got = list(ranks.filter(items,full))
                self.assertEqual([(m.material_id,m.social_effect) for m in got],
                                 [(m.material_id,m.social_effect) for m in expected])


def catalog(config):
    win = MetricWindow((1,),('2026-11-30',),{}, {})
    repo = SimpleNamespace(now_fn=lambda:profile.NOW,candidate_limit=1,
                           metric_store=SimpleNamespace(load_metric_window=lambda **kw:win))
    facts = {cid:dict(name=cid,resource_type_v2='1',deploy_time=1,language='en') for cid in ('C1','C2','C3')}
    index = {('C1','en'):[101,102],('C2','en'):[201,202],('C3','en'):[301]}
    def hydrate(_, ids):
        return {mid:(dict(cid='C'+str(mid//100),lang='en',product='Dramawave',name='',tag_name='',
                          video_duration=30),'https://example.test/video') for mid in ids}
    with patch.object(social,'load',side_effect=fake_load), \
         patch.object(catalog_plan,'BrokerReadOnlyMySQL',return_value=SimpleNamespace(schema='s',blacklist_schema='b')), \
         patch('features.fb_auto_posts.social_population.drama_populations',return_value={'en':set(facts)}), \
         patch.object(catalog_plan.Catalog,'index',return_value=index), \
         patch.object(catalog_plan.Catalog,'drama_facts',return_value=(facts,{}, {},'')), \
         patch.object(catalog_plan.Catalog,'hydrate',hydrate):
        return catalog_plan.snapshots(repo,config,{('en',False)})['en',False]


class MoboLimit(unittest.TestCase):
    setUp = mobo.PaidBatchTests.setUp
    plan = mobo.PaidBatchTests.plan

    def test_paid_assignment_and_distinct_catalogs(self):
        self.pages = self.pages[1:3]
        history(self.store,'12','102',['published','published'],mobo=True)
        history(self.store,'13','102',['published','published'])
        _, rows = self.plan('mobo')
        self.assertEqual((rows['12']['content_id'],rows['13']['content_id']),('101','102'))
