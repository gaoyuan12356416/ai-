"""Daily per-channel selection, idempotency and verified destination tests."""
from datetime import datetime, timedelta, date
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import json
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'features'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ops/clip-batches/dw-channel'))
from ai_video_editing.runtime import Fault, owner, packed
from ai_video_editing import youtube_material
from clip_batches import dw_clip_pool, recut, recut_channels as ch, recut_paid, recut_publish as pub
from clip_batches.store import Store, TZ, normalize
import recut_target

def item(mid,income,views=None,lang='en'):
    return dict(mid=mid,cid='show'+mid,rid='resource'+mid,revenue=str(income),views=views,
                language=lang,title=mid,spend='480',d0='51')

def target(aid,*options,lang='en'):
    return dict(id=aid,name=aid,language=lang,maximum=1199,reason='',options=list(options))

def options():
    return dict(candidates=[item('12',2,999),item('11',10,2),item('10',10,10),item('13',12,0,'ja')],
                channels=[target('a','11','10','12'),target('b','10'),target('c','13',lang='ja'),
                          dict(target('d'),reason='无可用画像')],capacity=1,metric_days=1)

class ChannelPlan(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.actor=dict(user_id='a',tenant_key='t',admin=False,name='QA')
        self.store=Store(self.root/'db',Mock())
        self.store.sources.product.return_value=dict(name='social')
        youtube_material.setup(self.store)
        self.cfg=dict(name='top',style='dw_recut',enabled=False,mode='independent',catalog='dramawave',
                      languages=['en'],min_seconds=600,max_seconds=1200,distribution='total',product_id=3214,
                      free_only=False,intake='auto',recut=dict(channel='x',template='2',source='paid_top',
                      window=7,daily=1,trials=0),destination_version=4)
        self.dest=dict(id='2',name='X',version=4,maximum=1199)
        self.cooling={'mid':set(),'rid':set()}
        for module,key,value in [(pub,'actor_for',self.actor),(pub,'resolve',self.dest),(ch,'inputs',options())]:
            mock=patch.object(module,key,return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
    def test_rank_filters_capacity_and_language(self):
        r=ch.allocate(options(),self.cooling,set())
        self.assertEqual(r['matched'],3)
        self.assertEqual([(p['mid'],p['accounts']) for p in r['picks']],[('13',['c']),('10',['b']),('11',['a'])])
        self.assertEqual(r['reasons'],{'无可用画像':1})
        data=dict(options(),capacity=2)
        self.assertEqual(ch.allocate(data,self.cooling,set())['picks'][1]['accounts'],['a','b'])
        self.cooling['rid']={('en','resource11'),('en','resource13')}
        self.assertEqual({v['mid'] for v in ch.allocate(data,self.cooling,{'10'})['picks']},{'12','13'})
        self.assertEqual(ch.allocate(data,self.cooling,{'10'},['13'])['matched'],1)
    def test_material_limit_counts_cuts_once_and_keeps_replacements_within_budget(self):
        from clip_batches import parent_reserve as reserve
        data = dict(options(),capacity=2)
        cfg=dict(self.cfg,max_materials=2)
        with patch.object(ch,'inputs',return_value=data):
            result=recut.preview(self.store,self.actor,cfg)
        self.assertEqual([p['mid'] for p in result['picks']],['13','10'])
        self.assertEqual(result['placements'],3)
        # A shared failed parent has two distinct fallbacks but only one free slot.
        data['channels'][1]['options'].append('12')
        result['reserves']=reserve.freeze(data,self.cooling,set(),set())
        nxt=reserve.replacements(result,{'10':{}},set(),set(),2)
        self.assertEqual([p['mid'] for p in nxt['picks']],['11'])
        self.assertEqual(nxt['placements'],1)

    def test_customize_count_and_no_downgrade_on_shortage(self):
        self.assertEqual(normalize(self.cfg)['recut']['per_channel'],1)
        for bad in (0,-1,True,1.5,'2',None):
            with self.assertRaises(Fault):
                normalize(dict(self.cfg,recut=dict(self.cfg['recut'],per_channel=bad)))
        cfg=dict(self.cfg,recut=dict(self.cfg['recut'],per_channel=2))
        result=recut.preview(self.store,self.actor,cfg)
        self.assertEqual((result['matched'],result['filled'],result['placements'],result['requested']),(3,1,4,8))
        self.assertEqual(sorted(len(a['selections']) for a in result['channels']),[0,1,1,2])
        self.assertEqual(self.store.save(self.actor,cfg)['recut']['per_channel'],2)
        data=dict(options(),channels=[target('a','10','11','12'),target('b','10','11','12')],capacity=2)
        r=ch.allocate(data,self.cooling,set(),per_channel=2)
        self.assertEqual([v['mid'] for v in r['picks']],['10','11'])
        self.assertTrue(all([v['rank'] for v in a['selections']]==[1,2] for a in r['channels']))
        data.update(capacity=1)
        r=ch.allocate(data,self.cooling,set(),per_channel=5)
        self.assertEqual((r['matched'],r['placements'],r['filled']),(2,3,0))
        self.assertTrue(all(a['reason'] for a in r['channels']))

    def test_random_rounds_reopen_database_and_refill_from_uncool_materials(self):
        self.check_random_rounds(2, None)

    def test_capped_random_rounds_count_each_execution_independently(self):
        self.check_random_rounds(3, 2)

    def check_random_rounds(self, per_channel, cap):
        from clip_batches import recut_schedule as sch, parent_reserve
        mids = [str(i) for i in range(10, 18)]
        pool = dict(channels=[target('a',*mids)],candidates=[item(mid,100-int(mid)) for mid in mids],capacity=5)
        cfg = self.store.save(self.actor,dict(self.cfg,enabled=True,max_materials=cap,recut=dict(
            self.cfg['recut'],per_channel=per_channel,schedule_mode='random',runs_per_day=3)))
        def preview(cfg,kind,rows,**kwargs):
            return [dict(id=r['id'],key='k'+r['id'],content_id='show'+r['id'],language='en',
                         episodes=[1],title='show',source_key='s'+r['id'],count=1,catalog='dramawave',error='') for r in rows]
        self.store.sources.preview.side_effect=preview
        tomorrow = datetime.now(TZ)+timedelta(days=1)
        plan = sch.times(cfg,tomorrow.date())
        self.assertEqual([s for s,_ in plan],[1,2,3])
        with patch.object(ch,'inputs',return_value=pool) as fetch:
            for i,at in plan:
                hour,minute = map(int,at.split(':'))
                when = tomorrow.replace(hour=hour,minute=minute,second=0)
                recut.due(self.store,when-timedelta(seconds=1))
                self.assertEqual(fetch.call_count,i-1)
                recut.due(self.store,when)
                self.store=Store(self.root/'db',self.store.sources)
                recut.due(self.store,when)
                self.assertEqual(fetch.call_count,i)
                with self.store.db() as db:
                    latest=recut.latest(db,cfg['id'])
                    self.assertEqual((latest['slot'],latest['scheduled_at'],latest['picks']),(i,at,2))
        with self.store.db(True) as db:
            self.assertEqual(db.execute('SELECT COUNT(DISTINCT op) FROM batches').fetchone()[0],3)
            rows=db.execute("""SELECT r.*,b.config,b.owner,t.config AS current FROM recut_run r
                JOIN batches b ON r.bid=b.id JOIN templates t ON t.id=r.template ORDER BY r.slot""").fetchall()
            self.assertEqual([p['mid'] for row in rows for p in json.loads(row['info'])['picks']],mids[:6])
            db.execute("UPDATE targets SET done=1,error=? WHERE json_extract(target,'$.input_id')='10'",
                       (parent_reserve.REJECTED,))
        self.assertTrue(parent_reserve.refill(self.store,rows[0]))
        with self.store.db() as db:
            picked=json.loads(db.execute('SELECT info FROM recut_run WHERE slot=1').fetchone()[0])['picks']
            self.assertEqual([p['mid'] for p in picked],['11','16'])

    def test_multiple_handoffs_keep_whole_cuts_with_native_unique_accounts(self):
        cfg=self.store.save(self.actor,dict(self.cfg,recut=dict(self.cfg['recut'],per_channel=2)))
        pool=dict(channels=[target('1','11','12'),target('2','11','12'),target('3','12','13')],
                  candidates=[item(str(i),100-i) for i in range(11,14)],capacity=3)
        def preview(cfg,kind,rows,**kwargs):
            return [dict(id=r['id'],key='k'+r['id'],content_id='show'+r['id'],language='en',
                         episodes=[1],title='show',source_key='s'+r['id'],count=1,catalog='dramawave',error='') for r in rows]
        self.store.sources.preview.side_effect=preview
        with patch.object(ch,'inputs',return_value=pool):
            bid=recut.start(self.store,owner(self.actor),cfg,datetime.now(TZ).date(),manual=True)['id']
        with self.store.db() as db:
            row=db.execute("""select r.*,b.owner,b.config,t.config as current from recut_run r
                join batches b on b.id=r.bid join templates t on t.id=r.template where r.bid=?""",(bid,)).fetchone()
        info=json.loads(row['info'])
        ready=[['9'+i['mid'],i['cid'],ch.commission(i)] for i in info['picks']]
        sent=[]
        def send(platform,actor,lane,tid,version,key,pairs):
            mapping=recut_target.assignments(pairs,dict(account_ids=['1','2','3'],batch_material_account_limit=3))
            self.assertEqual(len(mapping),3)
            sent.extend((a,m['mid']) for a,m in mapping.items())
            if len(sent)==3:
                raise TimeoutError()  # prior intent remains occupied
            return {}
        with patch.object(pub,'register_durations',side_effect=lambda s,b,r:len(r)),patch.object(recut,'eligible',return_value=(ready,0,0)),patch.object(pub,'submit',side_effect=send) as issue:
            for _ in range(4):
                recut.handoff(self.store,row)
            self.assertEqual(issue.call_count,2)
        self.assertEqual(len(sent),6)
        self.assertEqual(set(sent),{('1','11'),('1','12'),('2','11'),('2','12'),('3','12'),('3','13')})
        with self.store.db() as db:
            self.assertEqual(len(recut.deliveries(db,bid)),2)

    def test_replace_only_dropped_slots_of_partially_delivered_channel(self):
        from clip_batches import parent_reserve as reserve
        raw=dict(channels=[target('a','11','12','13','14','15')],
                 candidates=[item(str(i),100-i) for i in range(11,16)],capacity=5)
        cfg=self.store.save(self.actor,dict(self.cfg,recut=dict(self.cfg['recut'],per_channel=3)))
        def preview(cfg,kind,rows,**kwargs):
            return [dict(id=r['id'],key='k'+r['id'],content_id='show'+r['id'],language='en',
                         episodes=[1],title='show',source_key='s'+r['id'],count=1,catalog='dramawave',error='') for r in rows]
        self.store.sources.preview.side_effect=preview
        with patch.object(ch,'inputs',return_value=raw):
            bid=recut.start(self.store,owner(self.actor),cfg,datetime.now(TZ).date(),manual=True)['id']
        def get(db):
            return db.execute("""select r.*,b.config,b.owner,t.config as current from recut_run r
                join batches b on r.bid=b.id join templates t on t.id=r.template where r.bid=?""",(bid,)).fetchone()
        with self.store.db(True) as db:
            row=get(db)
            info=json.loads(row['info'])
            keep=info['picks'][0]
            pair=[['999',keep['cid'],ch.commission(keep)]]
            db.execute("insert into recut_delivery(op,bid,pairs,state,result,updated) values('op',?,?,'核对中','{}',1)",(bid,packed(pair)))
            db.execute("update targets set done=1,error=? where json_extract(target,'$.input_id') in ('12','13')",(reserve.REJECTED,))
        self.assertTrue(reserve.refill(self.store,row))
        self.assertFalse(reserve.refill(self.store,row))
        with self.store.db() as db:
            info=json.loads(get(db)['info'])
            self.assertEqual(info['placements'],3)
            self.assertEqual(info['filled'],1)
            self.assertEqual([v['mid'] for v in info['channels'][0]['selections']],['11','14','15'])
            self.assertEqual(info['picks'][0],keep)
            self.assertEqual(json.loads(db.execute('select pairs from recut_delivery').fetchone()[0]),pair)

    def test_multi_order_coverage_counts_channels_and_posts_separately(self):
        a={'stage':'已发布'}
        desc=dict(channels=[{},{}],per_channel=2)
        orders=[dict(state='已发布',count=1,published=2,targets=2,published_accounts=['a','b']),
                dict(state='部分发布',count=1,published=1,targets=2,published_accounts=['a'])]
        recut.summarize_delivery(a,desc,orders)
        self.assertEqual(a['stage'],'部分发布')
        self.assertEqual([a['totals'][k] for k in ['covered','filled','posts','requested']],[2,1,3,4])
        orders[1].update(published=2,published_accounts=['a','b'],state='已发布')
        recut.summarize_delivery(a,desc,orders)
        self.assertEqual(a['stage'],'已发布')

    def test_augment_and_ties(self):
        data=dict(options(),channels=[target('a','10','11'),target('b','10','12'),target('c','12')])
        r=ch.allocate(data,self.cooling,set())
        self.assertEqual([v.get('mid') for v in r['channels']],['11','10','12'])
        self.assertEqual([v['mid'] for v in sorted([item('9','10'),item('6','10',0),item('5','10',0),
                            item('8','10.000001')],key=ch.order)],['8','5','6','9'])
    def test_scope_and_read_only(self):
        cfg=normalize(self.cfg)
        self.assertEqual((cfg['languages'],cfg['recut']['window']),([],3))
        with self.assertRaises(Fault):
            normalize(dict(self.cfg,recut=dict(self.cfg['recut'],channel='fb')))
        with self.assertRaises(Fault):
            recut.preview(self.store,self.actor,dict(self.cfg,destination_version=3))
        r=recut.preview(self.store,self.actor,self.cfg)
        self.assertEqual(r['matched'],3)
        with self.store.db() as db:
            for table in ('batches','recut_run','drafts','recut_delivery'):
                self.assertEqual(db.execute('select count(*) from '+table).fetchone()[0],0)
    def test_binding_and_late_completion(self):
        def preview(cfg,kind,rows,**kwargs):
            return [dict(id=r['id'],key='k'+r['id'],content_id='show'+r['id'],language='ja' if r['id']=='13' else 'en',
                    episodes=[1],title='show',source_key='s'+r['id'],count=1,catalog='dramawave',
                    error='missing' if r['id']=='11' else '') for r in rows]
        self.store.sources.preview.side_effect=preview
        when=(datetime.now(TZ)+timedelta(days=1)).replace(hour=12)
        cfg=self.store.save(self.actor,dict(self.cfg,enabled=True))
        recut.due(self.store,when)
        recut.due(self.store,when)
        with self.store.db(True) as db:
            row=db.execute("""select r.*,b.config,b.owner,t.config as current from recut_run r
              join batches b on r.bid=b.id join templates t on r.template=t.id""").fetchone()
            self.assertEqual(db.execute('select count(*) from batches').fetchone()[0],1)
            self.assertEqual(json.loads(row['info'])['skipped'],['11'])
            for t in db.execute('select id,target from targets').fetchall():
                v=json.loads(t['target'])
                mid=v['input_id']
                self.assertEqual(v['channel_max_seconds'],1199)
                db.execute("insert into outputs(id,target,output,intake) values(?,?,?,'sent')",
                    (mid,t['id'],packed(dict(status='ready'))))
                db.execute('update targets set done=1 where id=?',(t['id'],))
                snap=dict(drama=dict(product='dramawave',content_id=v['content_id'],language=v['language'],product_id=3214),
                          request=dict(app_id=3214,content_id=v['content_id']))
                db.execute("""insert into ai_youtube_final_material(task_id,owner,version,sha256,snapshot,state,
                  material_id,receipt_id,created) values(?,'a',1,'sha',?,?,?,'r',0)""",
                  (mid,packed(snap),'ready' if mid=='10' else 'queued','9'+mid))
        with patch.object(pub,'submit',side_effect=TimeoutError()) as submit:
            recut.handoff(self.store,row)
            recut.handoff(self.store,row)
            self.assertEqual(submit.call_count,1)
            with self.store.db(True) as db:
                db.execute("update ai_youtube_final_material set state='ready'")
            recut.handoff(self.store,row)
            recut.handoff(self.store,row)
            self.assertEqual(submit.call_count,2)
            delivered=[p for call in submit.call_args_list for p in call.args[-1]]
            self.assertEqual({p[0]:p[2]['accounts'] for p in delivered},{'910':['b'],'912':['a'],'913':['c']})
            self.assertEqual(ch.unclaimed([['989','other',delivered[0][2]]],delivered),[])
            frozen=recut_target.assignments(delivered,{'account_ids':['a','b','c']})
            self.assertEqual(frozen['b']['material_id'],'910')
            with self.assertRaises(ValueError):
                recut_target.assignments(delivered,{'account_ids':['a','b']})
            with self.assertRaises(ValueError):
                recut_target.assignments(delivered+delivered,{'account_ids':['a','b','c']})
            self.assertEqual(recut_target.narrow({'clip_targets':frozen},NS(account_id='a'),
                [NS(material_id=m) for m in ['910','912']],'material_id'),[NS(material_id='912')])
        cooling,generated=recut.history(self.store,owner(self.actor),cfg,when.date())
        self.assertIn(('ja','resource13'),cooling['rid'])
        self.assertEqual(generated,{'910','912','913'})
    def test_manual_once_leaves_schedule_off_and_honors_later_edits(self):
        def preview(cfg,kind,rows,**kwargs):
            return [dict(id=r['id'],key='k'+r['id'],content_id='show'+r['id'],language='ja' if r['id']=='13' else 'en',
                         episodes=[1],title='show',source_key='s'+r['id'],count=1,catalog='dramawave',error='') for r in rows]
        self.store.sources.preview.side_effect=preview
        cfg=self.store.save(self.actor,self.cfg)
        day=datetime.now(TZ).date()
        with self.assertRaises(Fault):
            self.store.preview(self.actor,dict(template_id=cfg['id'],version=cfg['version'],manual_recut=True),scheduled=True)
        result=recut.start(self.store,owner(self.actor),cfg,day,manual=True)
        repeated=recut.start(self.store,owner(self.actor),cfg,day,manual=True)
        self.assertEqual(result['id'],repeated['id'])
        self.assertTrue(repeated['existing'])
        recut.due(self.store,datetime.now(TZ)+timedelta(days=1))
        with self.store.db() as db:
            self.assertEqual(db.execute('select count(*) from batches').fetchone()[0],1)
            row=dict(db.execute('''select r.*,b.config,b.owner,t.config as current from recut_run r
              join batches b on r.bid=b.id join templates t on r.template=t.id''').fetchone())
        self.assertEqual(cfg,json.loads(row['current']))
        self.assertFalse(cfg['enabled'])
        self.assertTrue(json.loads(row['config'])['recut_once'])
        info=json.loads(row['info'])
        self.assertEqual((info['catalog_count'],info['matched_materials']),(4,4))
        ready=[['999','show13',ch.commission(info['picks'][0])]]
        with patch.object(recut,'eligible',return_value=(ready,0,0)),patch.object(pub,'submit',return_value={}) as submit:
            recut.handoff(self.store,dict(row,current=packed(dict(cfg,version=2))))
            submit.assert_not_called()
            recut.handoff(self.store,row)
            recut.handoff(self.store,row)
            submit.assert_called_once()

    def test_parent_replacement_keeps_intents_and_remaining_capacity(self):
        from clip_batches import parent_reserve as reserve
        raw=dict(channels=[target(a,'11','12','13','14') for a in 'abcd'],
                 candidates=[item(str(i),100-i) for i in range(11,15)],capacity=2)
        cfg=self.store.save(self.actor,self.cfg)
        day=datetime.now(TZ).date()
        def preview(cfg,kind,rows,**kwargs):
            return [dict(id=r['id'],key='k'+r['id'],content_id='show'+r['id'],language='en',
                         episodes=[1],title='show',source_key='s'+r['id'],count=1,catalog='dramawave',error='') for r in rows]
        self.store.sources.preview.side_effect=preview
        with patch.object(ch,'inputs',return_value=raw):
            bid=recut.start(self.store,owner(self.actor),cfg,day,manual=True)['id']
        def get(db):
            return db.execute("""select r.*,b.config,b.owner,t.config as current from recut_run r
                join batches b on r.bid=b.id join templates t on r.template=t.id""").fetchone()
        with self.store.db(True) as db:
            row=get(db)
            info=json.loads(row['info'])
            keep,drop=info['picks']
            pair=[['999',keep['cid'],ch.commission(keep)]]
            db.execute("insert into recut_delivery(op,bid,pairs,state,result,updated) values('op',?,?,'核对中','{}',1)",
                       (bid,packed(pair)))
            db.execute("update targets set done=1,error=? where json_extract(target,'$.input_id')=?",
                       (reserve.REJECTED,drop['mid']))
        self.assertTrue(reserve.refill(self.store,row))
        self.assertFalse(reserve.refill(self.store,row))
        with self.store.db() as db:
            current=json.loads(get(db)['info'])
            self.assertEqual(current['picks'][0],keep)
            self.assertEqual(current['picks'][1]['mid'],'13')
            self.assertEqual(set(current['picks'][1]['accounts']),set(drop['accounts']))
            self.assertEqual(current['matched'],4)
            self.assertEqual(db.execute('select count(*) from targets').fetchone()[0],3)
            self.assertEqual(json.loads(db.execute('select pairs from recut_delivery').fetchone()[0]),pair)

    def test_summary_uses_all_orders_and_counts_posted_materials(self):
        run=dict(stage="已发布")
        info=dict(channels=list(range(9)),materials=300)
        rows=[dict(state="部分发布",count=2,published_materials=2,published=4,targets=5,skipped=1),
              dict(state="已发布",count=1,published=4,targets=4)]
        recut.summarize_delivery(run,info,rows)
        self.assertEqual(run["stage"],"部分发布")
        self.assertEqual(run["totals"],dict(scanned=300,channels=9,posts=8,published_materials=3,failed=1,unknown=0))
        rows[0].pop('published_materials')
        rows[0].update(state='发布处理中')
        recut.summarize_delivery(run,info,rows)
        self.assertIsNone(run['totals']['published_materials'])
        self.assertEqual(run['stage'],'发布处理中')

    def test_product_restriction_cannot_escape_one_channel(self):
        from clip_batches.dw_clip_pool import PRODUCT
        entry=dict(material_id='90',content_id='c',language='ja')
        snapshot={'candidate_pool':dict(dw_recut=True,clip_targets={'9':entry})}
        accepts=recut_target.accepts_product
        self.assertFalse(accepts(PRODUCT,'Dramawave','90','c','ja'))
        with patch.dict(sys.modules,{'features.dw_clip_pool':NS(PRODUCT=PRODUCT),
             'features.x_auto_posts.repositories':NS(canonical_language=lambda v:v)}):
            with recut_target.commissioned(snapshot,'9'):
                self.assertTrue(accepts(PRODUCT,'Dramawave','90','c','ja'))
                for mid,cid,lang in [('91','c','ja'),('90','a','ja'),('90','c','en')]:
                    self.assertFalse(accepts(PRODUCT,'Dramawave',mid,cid,lang))
            with recut_target.commissioned(snapshot,'8'):
                self.assertFalse(accepts(PRODUCT,'Dramawave','90','c','ja'))
        self.assertFalse(accepts(PRODUCT,'Dramawave','90','c','ja'))
        self.assertTrue(accepts('Dramawave','Dramawave','90','c','ja'))

    def test_only_a_dropped_read_is_retried_once(self):
        class Lost(Exception): pass
        class Wrapped(Exception): pass
        with patch.dict(sys.modules,{'pymysql.err':NS(OperationalError=Lost),
            'features.x_auto_posts.repositories':NS(SourceQueryError=Wrapped)}):
            with patch.object(recut_paid,'catalog',side_effect=[Lost(2013), 'fresh']) as lookup:
                self.assertEqual(recut_paid.read_catalog('input'), 'fresh')
                self.assertEqual(lookup.call_count,2)
            for code,attempts in [(1045,1),(2006,2)]:
                with patch.object(recut_paid,'catalog',side_effect=Lost(code)) as lookup:
                    with self.assertRaises(Lost):
                        recut_paid.read_catalog('input')
                    self.assertEqual(lookup.call_count,attempts)

    def test_only_missing_profiles_allow_language_fallback(self):
        missing = dw_clip_pool.no_profile
        for reason in ('no_revenue_history', 'no_positive_revenue', 'no_valid_audience_profile'):
            self.assertTrue(missing(NS(reason=reason)))
        for reason in ('portrait_unavailable', 'portrait_incomplete', 'portrait_mapping_outdated'):
            self.assertFalse(missing(NS(reason=reason)))
        decision=NS(reason='',weights={'audience':1},node_weights={})
        self.assertTrue(missing(decision))
        decision.node_weights[('audience',)]={'romance':1}
        self.assertFalse(missing(decision))

    def test_3_completed_days_and_views(self):
        self.assertEqual(recut_paid.window(date(2027,1,2),3),['2026-12-30','2026-12-31','2027-01-01'])
        path=self.root/'views'
        db=sqlite3.connect(path)
        db.executescript("""
          create table posts(post_id,product,catalog,namespace,content_id,material_id,published_at);
          create table counter_day(post_id,metric,day,value);
          insert into posts values(1,'Dramawave','dramawave','ads_custom_source','c','1','2026-12-25'),
           (2,'Dramawave','dramawave','ads_custom_source','c','2','2026-12-29 16:00:00'),
           (3,'Dramawave','dramawave','ads_custom_source','c','3','2026-12-26');
          insert into counter_day values(1,'views','2026-12-29',12),(1,'views','2027-01-01',25),
              (2,'views','2027-01-01',14),(3,'views','2027-01-01',1000);""")
        db.close()
        self.assertEqual(recut_paid.views(date(2027,1,2),path),{('c','1'):13,('c','2'):14})
