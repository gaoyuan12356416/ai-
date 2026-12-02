from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import os
import tempfile
import unittest
from unittest.mock import patch

from features.social_material_effects import percentile as pct, selection as social, data
from features.fb_auto_posts import catalog_plan
from features.fb_auto_posts.repositories import MaterialCandidate, MaterialRepository
from features.fb_auto_posts.metrics import MetricWindow, MetricTotals
from features.x_material_effects import selection as xs
from scripts import test_x_auto_post_selector as xf
from scripts.test_fb_auto_validation import payload as fb_payload

NOW = datetime(2026,12,1,1,tzinfo=timezone.utc)


def metric_record(views, revenue=0, partial=False):
    return (2 if partial else 1, views, 0 if views is None else 1,
            None,0,None,0,None,0,revenue,1)


def fake_load(level, source, language, products, **kwargs):
    if level == 'drama':
        index = {('dramawave',cid): metric_record(value) for cid,value in [('C1',100),('C2',90),('C3',1)]}
    else:
        index = {('dramawave',cid,'ads_custom_source',str(mid)):metric_record(value)
                 for cid,mid,value in [('C1',101,10),('C1',102,20),('C2',201,100),('C2',202,90),('C3',301,999)]}
    return index, {source:'fixture'}, '2026-12-01T00:00:00Z'


def fb_config(**updates):
    from features.fb_auto_posts.validation import normalize_template_payload
    cfg=normalize_template_payload(fb_payload())
    cfg.update(metric_window_days=1,language='en',message_template='',drama_launch_window_days=0,
               metric_product='Dramawave',metric_platform=0)
    cfg['drama_rule']['social_top_percent']={'metric':'views','percent':50}
    cfg['material_rule']['social_top_percent']={'metric':'views','percent':50}
    cfg.update(updates)
    return cfg


def candidate(mid,cid):
    return MaterialCandidate(str(mid),cid,'https://example.test/v.mp4','m','d','en',Decimal(30),
                             Decimal(0),None,Decimal(0),None,'1')


class PercentileTest(unittest.TestCase):
    def test_counts_ties_unknown_zero_and_invalid(self):
        for size,percent,want in [(100,10,10),(23,10,3),(1,1,1),(100,100,100),(0,10,0)]:
            keep,audit=pct.select(map(str,range(1,size+1)),dict(metric='views',percent=percent),lambda k,m:0,language='ja')
            self.assertEqual(len(keep),want)
            self.assertEqual(keep,{str(n) for n in range(1,want+1)})
        keep,audit=pct.select(['1','2'],dict(metric='views',percent=100),lambda k,m:None if k=='1' else 0,language='en')
        self.assertEqual(keep,{'2'});self.assertEqual(audit['2']['population'],1)
        for val in [0,101,1.1,True,'10']:
            with self.assertRaises(ValueError):pct.normalize(dict(metric='views',percent=val))
        with self.assertRaises(ValueError):pct.normalize(dict(metric='spend',percent=10))
        keep,_=pct.select([('A','20'),('Z','2')],dict(metric='views',percent=50),lambda k,m:5,
                          language='en',identity=lambda key:key[1])
        self.assertEqual(keep,{('Z','2')})

    def test_two_stage_and_order_independent(self):
        cfg=fb_config()
        with patch.object(social,'load',side_effect=fake_load):
            rules=social.facebook_rules(cfg,'en',now=NOW)
        items=[candidate(mid,cid) for cid,mid in [('C1',101),('C1',102),('C2',201),('C2',202),('C3',301)]]
        chosen=rules.filter_candidates(items)
        self.assertEqual([m.material_id for m in chosen],['201','202'])
        ev=chosen[0].social_effect
        self.assertEqual((ev['drama']['top_percent']['population'],ev['drama']['top_percent']['retained']),(3,2))
        self.assertEqual((ev['material']['top_percent']['population'],ev['material']['top_percent']['retained']),(4,2))
        self.assertEqual(ev['window']['start'],'2026-11-30')

    def test_fb_catalog_population_before_limit_and_per_drama_cap(self):
        cfg=fb_config(_candidate_limit=1)
        cfg['drama_rule']['social_top_percent']=None
        cfg['material_rule']['social_top_percent']=dict(metric='views',percent=10)
        total=6001
        def load(level,*args,**kwargs):
            values={('dramawave','C1','ads_custom_source',str(mid)):metric_record(mid) for mid in range(1,total+1)}
            return values,{'facebook':'v'},'stamp'
        # Paid ordering favors a member near the end of the eligible percentile,
        # proving ranking and final selection order are independent.
        metrics=MetricWindow((1,),('2026-11-30',),{}, {('C1','5401'):MetricTotals(Decimal(100))})
        repo=SimpleNamespace(now_fn=lambda:NOW,candidate_limit=1,metric_store=SimpleNamespace(load_metric_window=lambda **kw:metrics))
        facts={'C1':dict(name='D',resource_type_v2='1',deploy_time=1,language='en')}
        def hydrate(cat,ids):
            return {mid:(dict(cid='C1',lang='en',product='Dramawave',name='m',tag_name='',video_duration=30),'https://example.test/v') for mid in ids}
        with patch.object(social,'load',side_effect=load), patch.object(catalog_plan,'BrokerReadOnlyMySQL',return_value=SimpleNamespace(schema='s',blacklist_schema='b')), \
             patch('features.fb_auto_posts.planning_catalog.open_for_plan',return_value=None), \
             patch.object(catalog_plan.Catalog,'index',return_value={('C1','en'):list(range(1,total+1))}), \
             patch.object(catalog_plan.Catalog,'drama_facts',return_value=(facts,{}, {},'')), \
             patch.object(catalog_plan.Catalog,'hydrate',hydrate):
            got=catalog_plan.snapshots(repo,cfg,{('en',False)})['en',False].candidates
        self.assertEqual([m.material_id for m in got],['5401'])
        audit=got[0].social_effect['material']['top_percent']
        self.assertEqual((audit['population'],audit['retained'],audit['rank']),(6001,601,601))

    def test_fb_ordinary_scan_before_limit(self):
        cfg=fb_config();cfg['material_rule']['duration_max_seconds']=600
        rows=[dict(material_id=str(mid),content_id=cid,media_url='https://example.test/v.mp4',
                   material_name='m',video_duration=30,language='en',product='Dramawave')
              for cid,mid in [('C1',101),('C1',102),('C2',201),('C2',202),('C3',301)]]
        def query(sql,args):
            if 'SELECT d.content_id,MAX(d.id)' in sql:
                return [dict(id=i,content_id=cid) for i,cid in enumerate(('C1','C2','C3'),1)]
            if 'SELECT d.id,TRIM(d.content_id)' in sql:
                return [dict(id=i,content_id=cid,language='en') for i,cid in enumerate(('C3','C2','C1'),1)]
            if 'SELECT /*+ MAX_EXECUTION_TIME(45000) */ DISTINCT' in sql:
                return [dict(content_id=cid) for cid in ('C1','C2','C3')]
            if 'FROM `s`.ads_custom_source s FORCE INDEX(idx_source_type_source_id)' in sql:return rows
            if 'SELECT TRIM(d.content_id)' in sql:
                return [dict(content_id=cid,drama_name=cid,language='en',resource_type_v2='1',deploy_time=1) for cid in ('C1','C2','C3')]
            raise AssertionError(sql[:160])
        repo=MaterialRepository(SimpleNamespace(schema='s',blacklist_schema='b',select=query),
            SimpleNamespace(load_metric_window=lambda **kw:MetricWindow((1,),('2026-11-30',),{},{})),
            now_fn=lambda:NOW,candidate_limit=1)
        with patch.object(social,'load',side_effect=fake_load):got=repo.candidate_snapshot(cfg).candidates
        self.assertEqual([m.material_id for m in got],['201'])
        self.assertEqual(got[0].social_effect['material']['top_percent']['population'],4)
        # A drama without a duration-eligible material still belongs to stage 1.
        # Its winning place cannot be silently given to another drama.
        cfg['drama_rule']['social_top_percent']['percent']=1
        rows[:]=[r for r in rows if r['content_id']!='C1']
        with patch.object(social,'load',side_effect=fake_load):
            self.assertEqual(repo.candidate_snapshot(cfg).candidates,())

    def test_partial_unknown_zero_and_pinned_versions(self):
        cfg=fb_config();cfg['drama_rule']['social_top_percent']=None
        cfg['material_rule']['social_top_percent']['percent']=100
        values={('dramawave','C1','ads_custom_source',str(mid)):metric_record(value,partial=True)
                for mid,value in [(1,None),(2,0),(3,20)]}
        with patch.object(social,'load',return_value=(values,{'facebook':'v1'},'stamp')):
            pinned=social.pin_facebook_config(cfg,['en','ja'],NOW)
        # New requests may see a later generation; this selection never does.
        with patch.object(social,'load',side_effect=AssertionError('unpinned read')):
            rules=social.facebook_rules(pinned,'en',now=datetime(2026,12,2,tzinfo=timezone.utc))
            got=rules.filter_candidates([candidate(i,'C1') for i in (1,2,3)])
        self.assertEqual([m.material_id for m in got],['2','3'])
        ev=got[1].social_effect['material']
        self.assertEqual(ev['top_percent']['population'],2)
        self.assertEqual(ev['facts']['coverage']['views'],1)
        self.assertEqual(ev['facts']['post_count'],2)
        self.assertEqual(rules.dates,('2026-11-30','2026-11-30'))

    def test_current_x_profile_ranking_runs_after_both_percentiles(self):
        import importlib.util
        if importlib.util.find_spec('features.x_tag_publish.transport') is None:
            self.skipTest('requires current X runtime dependencies; exercised in staged X release')
        from features.x_tag_publish.selection import ProfileSelector
        rules=xf.rules(drama={'social_top_percent':dict(metric='views',percent=50)},
                       material={'social_top_percent':dict(metric='views',percent=50)})
        source=xf.FakeSource([xf.drama('C1'),xf.drama('C2'),xf.drama('C3')],
            {cid:[xf.material(mid,cid) for mid in mids] for cid,mids in [('C1',[101,102]),('C2',[201,202]),('C3',[301])]})
        base=xf.selector(source,xf.FakeMetricStore())
        base.store.get_task=lambda _:SimpleNamespace(account_snapshot={'selection_profile':{}})
        sel=ProfileSelector(source,base.metrics,base.history,base.store,material_validator=base.material_validator)
        def ranked(source,dramas,context):
            self.assertEqual([d.content_id for d in dramas],['C1','C2'])
            self.assertEqual(xs.ACTIVE.get()['top_percent']['material']['201']['population'],4)
            yield from reversed(dramas)
        with patch.object(social,'load',side_effect=fake_load), \
             patch('features.x_material_effects.reuse.client',return_value={'blocked':[]}), \
             patch.dict(os.environ,X_POST_AUTOMATION_INTERNAL_URL='http://127.0.0.1:1',X_POST_AUTO_INTERNAL_TOKEN='isolated-fixture'), \
             patch('features.x_tag_publish.selection.XPostAutoBridgeClient') as bridge, \
             patch('features.x_tag_publish.selection.Decision'), \
             patch('features.x_tag_publish.selection.ranked_dramas',side_effect=ranked):
            bridge.return_value.account_snapshot.return_value={'id':'101'}
            with xs.scope(xf.request(rules)):
                got=sel._select_with_effects(xf.request(rules),reserve=False)
        self.assertEqual(got.material.source.material_id,'201')

    def test_x_complete_language_pool_and_no_outside_refill(self):
        rules=xf.rules(drama={'social_top_percent':dict(metric='views',percent=50)},
                       material={'social_top_percent':dict(metric='views',percent=50)})
        source=xf.FakeSource([xf.drama('C1'),xf.drama('C2'),xf.drama('C3')],
                            {cid:[xf.material(mid,cid) for mid in mids] for cid,mids in [('C1',[101,102]),('C2',[201,202]),('C3',[301])]})
        sel=xf.selector(source,xf.FakeMetricStore())
        with patch.object(social,'load',side_effect=fake_load), \
             patch('features.x_material_effects.reuse.client',return_value={'blocked':[]}), \
             patch.object(xs,'x_snapshot',side_effect=AssertionError('window must not use lifetime')):
            selected=sel.preview(xf.request(rules))
        self.assertEqual(selected.material.source.material_id,'201')
        self.assertEqual(source.material_calls,[('C1','en'),('C2','en')])
        self.assertEqual(selected.reservation['selection_snapshot']['x_effect']['top_percent']['material']['population'],4)
        with patch.object(social,'load',side_effect=fake_load), \
             patch('features.x_material_effects.reuse.client',return_value={'blocked':['201','202']}):
            with self.assertRaises(xf.NoEligibleMaterial):sel.preview(xf.request(rules))
        # A top drama under cooldown does not enlarge the pool to C3.
        sel.store.cooldown={'C1','C2'}
        rules=replace(rules,drama=replace(rules.drama,cooldown_days=1))
        with patch.object(social,'load',side_effect=fake_load), patch('features.x_material_effects.reuse.client',return_value={'blocked':[]}):
            with self.assertRaises(xf.NoEligibleMaterial):sel.preview(xf.request(rules))

    def test_x_percent_blacklist_alternative_and_resolved_hold(self):
        from features.x_auto_posts.selector import MaterialAvailabilityWait
        rules = xf.rules(drama={'social_top_percent':dict(metric='views', percent=100)},
                         material={'social_top_percent':dict(metric='views', percent=100)})
        request = xf.request(rules, wait_for_availability=True)
        source = xf.FakeSource([xf.drama('C1'), xf.drama('C2')],
            {'C1':[xf.material(101,'C1'), xf.material(102,'C1')], 'C2':[xf.material(201,'C2')]},
            [xf.blacklist(dramas=['S-C1'], materials=['C2'])])
        selector = xf.selector(source, xf.FakeMetricStore())
        held = {'101':'active','102':'receipt'}
        def check(action, *, material_ids, explain, **kwargs):
            self.assertEqual((action, explain), ('check', True))
            reasons = {mid:held[mid] for mid in material_ids if mid in held}
            return dict(blocked=list(reasons), reasons=reasons)
        with patch.object(social,'load',side_effect=fake_load), patch('features.x_material_effects.reuse.client',side_effect=check):
            with self.assertRaises(MaterialAvailabilityWait) as busy:
                selector.select_and_reserve(request)
            self.assertEqual(busy.exception.code, 'x_auto_material_busy')
            held['101'] = 'history'
            with self.assertRaises(MaterialAvailabilityWait) as receipt:
                selector.select_and_reserve(request)
            self.assertEqual(receipt.exception.code, 'x_auto_material_receipt_pending')
            del held['101']
            selected = selector.select_and_reserve(request)
            self.assertEqual(selected.material.source.material_id,'101')
            self.assertNotIn(('C2','en'),source.material_calls)
            source.blacklists = [xf.blacklist(dramas=['S-C1']), xf.blacklist(materials=['C1','C2'])]
            source.blacklist_calls = 0
            with self.assertRaises(xf.NoEligibleMaterial):
                selector.preview(request)

    def test_x_config_round_trip_and_legacy_window_compatibility(self):
        rules=xf.rules(material={'social_top_percent':dict(metric='views',percent=10)})
        self.assertEqual(xf.SelectionRules.from_mapping(rules.as_dict()).material.social_top_percent,dict(metric='views',percent=10))
        with patch.object(social,'load',side_effect=fake_load) as load:
            with xs.scope(xf.request(rules)):
                self.assertEqual(xs.ACTIVE.get()['window']['mode'],'window_increment')
            self.assertEqual(load.call_args.kwargs['dates'],('2026-07-29','2026-08-04'))
        legacy=xf.rules(material={'sort':dict(field='x_views',direction='desc')})
        with patch.object(xs,'x_snapshot',return_value={'meta':{},'drama':{},'material':{}}) as old:
            with xs.scope(xf.request(legacy)):self.assertNotIn('window',xs.ACTIVE.get())
            old.assert_called_once()

    def test_fb_and_x_api_validation(self):
        from features.fb_auto_posts.validation import normalize_template_payload as fb
        from features.x_auto_posts.validation import _material_rule as x
        payload=fb_payload();payload['material_rule']['social_top_percent']=dict(metric='revenue',percent=10)
        self.assertEqual(fb(payload)['material_rule']['social_top_percent']['metric'],'revenue')
        self.assertEqual(x(payload['material_rule'])['social_top_percent']['percent'],10)
        for fn in [lambda v:fb(dict(payload,material_rule=v)),x]:
            with self.assertRaises(ValueError):fn(dict(payload['material_rule'],social_top_percent={'metric':'views','percent':0}))


class RealWindowTest(unittest.TestCase):
    def test_languages_aliases_partial_known_zero_and_window(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,SOCIAL_MATERIAL_EFFECT_ROOT=directory):
            rows=[]
            for lang,count in [('en',100),('jp',23)]:
                for i in range(1,count+1):
                    rows.append(dict(post_id=lang+str(i),namespace='ads_custom_source',material_id=str(i),
                        catalog='dramawave',content_id='C'+str(i),product='Dramawave',language=lang,
                        account_id='1',published_at='2026-11-01T00:00:00Z',views=10000-i))
            for source in ('facebook','x'):
                for day,delta in [('2026-11-29',0),('2026-11-30',1)]:
                    stamp=day+'T15:30:00Z'
                    data.publish(Path(directory),source,[dict(r,views=r['views']+int(r['material_id'])*delta,metrics_at=stamp) for r in rows],dict(version=stamp,generated_at=stamp))
            cfg=fb_config();cfg['drama_rule']['social_top_percent']=None
            cfg['material_rule'].update(social_top_percent=dict(metric='views',percent=10),effect_channel='all')
            for lang,count,retained in [('en',100,10),('ja',23,3)]:
                rule=social.facebook_rules(cfg,lang,now=NOW)
                keep=rule.retain('material',[(f'C{i}',str(i)) for i in range(1,count+1)])
                self.assertEqual(len(keep),retained)
                self.assertIn((f'C{count}',str(count)),keep)
                self.assertEqual(rule.percent_audit['material'][(f'C{count}',str(count))]['value'],str(count*2))


if __name__=='__main__':unittest.main()
