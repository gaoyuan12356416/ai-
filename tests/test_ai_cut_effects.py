import sqlite3
import tempfile
import unittest
from pathlib import Path
from features.social_material_effects import ai_report as reports, ai_source as sources

ADMIN = dict(role='admin')
OWNER = dict(role='user',user_id='me',tenant_key='1',
             permissions={'x_material_effects':True,'moboreels_report':True})


def post(mid='1',idx=1,batch='20261215_A',platform='x',day='2026-12-15',**extra):
    return dict(dict(day=day,idx=idx,board_hit=day if not batch else None,platform=platform,account='3',mid=mid,story='17',lang='en',
                     title='Test',batch=batch,number=1,tenant='1',owner='me',known=True,shared=False,
                     clicks={'2026-12-15':3,'2026-12-16':9},samples={'0':[400,4,0],'1':[250,3,0]},
                     income={'2026-12-15':[2,1,'1.20','0.10','0.005'],
                             '2026-12-16':[1,0,'2','0','1.00']}),**extra)


def payload(*rows):
    return dict(posts=list(rows),created='2026-12-16T16:00:00+08:00',start='2026-12-10',end='2026-12-16',
                orders=reports.dates(reports.date(2026,12,10),reports.date(2026,12,16)),
                ads=reports.dates(reports.date(2026,12,10),reports.date(2026,12,15)),
                coverage='2026-12-11',shared=[],metrics={},financial=None,sync=None,
                degraded=False,conflicts=0,editions={'1':'20261215_A','3':'20261216_D'})


class Comparisons(unittest.TestCase):
    def setUp(self):
        self.data = payload(post(),post('1',2,platform='fb',samples={},income={},clicks={}),
                            post('2',3,'',owner='other'),post('3',4,'20261216_D',day='2026-12-16'))

    def report(self,actor=ADMIN,**kw):
        return reports.report(self.data,{k:[v] for k,v in kw.items()},actor)

    def test_dedup_and_maturity(self):
        s=self.report()['summary']['ai']
        self.assertEqual((s['posts'],s['materials'],s['accounts']),(3,2,2))
        self.assertEqual((s['coverage']['views'],s['views_per_post']),(2,400))
        self.assertEqual((s['orders'],s['net'],s['revenue'],s['coverage']['revenue']),(4,'5.10','1.105',2))
        self.assertEqual((s['revenue_per_post'],s['revenue_per_material']),(0.5525,1.105))
        self.assertEqual(s['clicks'],21)
        self.assertEqual(self.report(start='2026-12-16')['summary']['ai']['revenue'],None)
        s=self.report(age='1')
        self.assertEqual(s['pending'],1)
        self.assertEqual(s['summary']['ai']['views'],250)
        self.assertEqual(s['summary']['ai']['clicks'],3)
        self.assertEqual(s['summary']['ai']['orders'],2)
        self.assertEqual(s['summary']['ai']['revenue'],'1.105')
        self.assertEqual(self.report(age='3')['items'],[])

    def test_permissions(self):
        for user in (dict(OWNER,permissions={'x_material_effects':True}),dict(OWNER,permissions={}),
                     dict(OWNER,tenant_key='')):
            with self.assertRaises(PermissionError): self.report(user)
        self.assertFalse(self.report(OWNER)['summary']['other']['posts'])
        self.assertFalse(self.report(dict(OWNER,tenant_key='2'))['items'])
        self.assertIsNone(self.report(OWNER,batch='20261215_A')['batch_size'])

    def test_null_not_zero(self):
        group=self.report(platform='fb')['summary']['ai']
        self.assertIsNone(group['views'])
        self.assertEqual(group['clicks'],0)
        self.assertEqual(group['revenue'],'0')
        self.assertIsNone(self.report(platform='fb')['summary']['other']['revenue'])
        self.data['orders']=[]
        self.assertIsNone(self.report()['summary']['ai']['orders'])

    def test_matched_and_edition(self):
        result=self.report(match='matched')
        self.assertEqual(result['unpaired'],2)
        self.assertEqual(result['summary']['ai']['posts'],1)
        self.data['posts'][2]['story']='99'
        self.assertFalse(self.report(match='story')['items'])
        self.assertEqual(self.report(batch='20261215_A')['summary']['other']['posts'],1)
        self.assertEqual(self.report(batch='20261216_D')['released'],1)
        for g in ('material','batch','lang','platform','story','day','product','product_day'):
            self.assertEqual(sum(r['posts'] for r in self.report(group=g)['items']),4)

    def test_product_day_preserves_cohorts_dedup_and_scope(self):
        rows=self.data['posts']
        for p in rows:
            p['product']='社媒moboreel'
        rows[3]['mid']='1'  # Same material on another Beijing publication day.
        rows.extend([post('4',5,'',product='MoboShort'),post('5',6,'',product='moboreels')])
        summary=self.report()['summary']
        product=self.report(group='product')
        items={(r['kind'],r['product']):r for r in product['items']}
        self.assertEqual(len(items),4)
        self.assertEqual(product['summary'],summary)
        ai=items['ai','社媒moboreel']
        self.assertEqual((ai['posts'],ai['materials'],ai['accounts']),(3,1,2))
        self.assertEqual(ai['revenue_per_material'],1.105)
        self.assertEqual(items['other','社媒moboreel']['posts'],1)
        by_day=self.report(group='product_day')
        self.assertEqual(by_day['summary'],summary)
        days={r['day']:r for r in by_day['items'] if r['kind']=='ai'}
        self.assertEqual(len(days),2)
        self.assertEqual(days['2026-12-15']['posts'],2)
        self.assertEqual(days['2026-12-15']['materials'],1)
        self.assertIsNone(days['2026-12-16']['revenue'])
        self.assertEqual(self.report(group='day')['summary'],summary)
        self.assertEqual(self.report(group='product_day',age='1')['pending'],1)
        own=self.report(OWNER,group='product_day',platform='x',match='matched')
        self.assertEqual({(r['product'],r['day']) for r in own['items']},
                         {(k,'2026-12-15') for k in ('MoboShort','moboreels','社媒moboreel')})
        self.assertEqual(sum(r['posts'] for r in own['items']),3)
        rows[0].pop('product')
        rows[1]['product']=''
        unknown=[r for r in self.report(group='product_day')['items'] if not r['product']]
        self.assertEqual([(r['day'],r['posts']) for r in unknown],[('2026-12-15',2)])

    def test_product_attached_only_to_verified_platform_post(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            for platform in ('x','facebook'):
                db=sqlite3.connect(Path(tmp)/(platform+'.sqlite3'))
                db.executescript("""
                  create table metadata(value);
                  insert into metadata values('{"generated_at":"2026-12-15"}');
                  create table posts(post_id,account_id,material_id,content_id,product,language,
                      drama_name,material_name,views,likes,comments,published_at);
                  insert into posts values('7','3','1','17',' MoboShort ','en','A','B',3,2,1,'2026-12-15');
                  create table counter_day(day,post_id,metric,value);
                """)
                db.close()
            with patch.object(sources,'EFFECTS',Path(tmp)):
                for changes in ({},{'account':'4'},{'mid':'2'},{'story':'18'}):
                    row=dict(post(),post='7',name='',**changes)
                    sources.add_engagement([row],'2026-12-15')
                    self.assertEqual(row.get('product'),None if changes else 'MoboShort')

    def test_duplicate_promotion_does_not_multiply(self):
        links=[dict(koc_code='code',story_id='17',star_user_id='star')]*2
        rows=[post(idx=0),post('9',1,'',lang='ja')]
        f={'facts':[['2026-12-15','code','17','star',True,1,0,'8','0','0.6']]}
        self.data=payload(*rows)
        self.data['shared']=sources.allocate(links,rows,f)
        result=self.report()
        self.assertEqual(result['shared_amount'],'8.6')
        self.assertIsNone(self.report(lang='en')['summary']['ai']['revenue'])
        self.assertIsNone(result['summary']['other']['revenue'])
        self.assertIsNone(self.report(OWNER)['shared_amount'])
        self.assertIsNone(self.report(start='2026-12-16')['shared_amount'])

    def test_bounds(self):
        for args in (dict(start='2026-12-09'),dict(end='2026-12-17'),dict(age='2'),dict(group='owner'),
                     dict(match='guess'),dict(batch='other'),dict(platform='bad')):
            with self.assertRaises(ValueError): self.report(**args)
        self.assertEqual(sources.day_of('2026-12-15T16:00:01Z'),'2026-12-16')

    def test_receipts_bind_account_material_link_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'q.db'
            db=sqlite3.connect(f)
            db.executescript("""
              create table x_post_queue(id,material_id,content_id,material_language,drama_name,material_name);
              create table x_post_publish_log(id,queue_id,account_id,x_post_id,published_at,short_url,post_text,status,unknown_outcome);
              insert into x_post_queue values(2,45,17,'en','title','filename');
              insert into x_post_publish_log values(11,2,'5','456','2026-12-15T16:00:01Z','','https://example.com/xyz','published',0);
              insert into x_post_publish_log select * from x_post_publish_log;
              insert into x_post_publish_log values(11,2,'5','789','2026-12-15T16:00:01Z','https://example.com/xyz','','published',1);
            """)
            db.close()
            link=dict(platform='x',task_id='x-queue:2',account_id='5',material_id='45',
                      story_id='17',short_url='https://example.com/xyz',purpose='post')
            def run(ls):
                return sources.confirmed(ls,'2026-12-16','2026-12-16',[('x',f)])
            self.assertEqual(len(run([link])[0]),1)
            self.assertEqual(run([link,link]),([],1))
            for k in ('account_id','material_id','story_id','purpose','short_url'):
                self.assertEqual(run([dict(link, **{k:'999'})]),([],0))

    def test_only_confirmed_board_hit_controls_even_in_quality_mode(self):
        self.data['control_scope']='recommended_drama_hit'
        for p in self.data['posts']:
            p['second']=120
        self.data['posts'][0]['board_hit']='2026-12-15'
        self.data['posts'].extend([post('50',50,'',board_hit=None,second=120),
                                   post('51',51,'',board_hit=None,unresolved_hit=True,second=120)])
        result=self.report()
        self.assertEqual(result['unresolved_controls'],1)
        self.assertEqual(result['summary']['other']['posts'],1)
        self.assertEqual(result['summary']['ai']['posts'],3)
        self.assertEqual(self.report(mode='quality',platform='x')['quality'][0]['control_posts'],1)
        self.data['posts'][2].pop('board_hit')
        self.assertEqual(self.report()['summary']['other']['posts'],0)
        self.assertEqual(self.report(mode='quality',platform='x')['quality'][0]['control_posts'],0)

    def test_board_match_per_target_and_receipt(self):
        import json
        from unittest.mock import patch
        frozen=dict(pool=dict(kind='drama',id_type='resource_id',ids=['listed','other']),
                    targets=[dict(catalog='moboreels',series_code='listed',content_ids=['3','17']),
                             dict(catalog='moboreels',series_code='other',content_ids=['19']),
                             dict(catalog='moboreels',series_code='absent',content_ids=['3','21'])])
        self.assertEqual(sources.hit_stories(frozen,{'3'},set()),{'3','17'})
        self.assertEqual(sources.hit_stories(frozen,set(),{'other'}),{'19'})
        self.assertFalse(sources.hit_stories(dict(frozen,pool=dict(kind='material')),{'3'},set()))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'p.db'
            db=sqlite3.connect(path)
            db.executescript("""
                create table x_auto_task(execution_queue_id,execution_log_id,account_id,content_id,
                                         material_id,publish_id,run_id,template_id,status,unknown_outcome);
                create table x_auto_run(id,template_id,created_at,blacklist_snapshot_json,trigger_type);
                create table fb_auto_run(id,template_id,created_at_utc,config_json,trigger_type);
                insert into x_auto_task values(4,5,3,17,2,'7',8,9,'published',0);
            """)
            def candidates():
                return [post('2',i,'',platform=plat,story=sid,post='7',run=8,template=9,
                             task=4,log_id=5,board_hit=None) for i,(plat,sid) in
                        enumerate([('x','17'),('fb','17'),('fb','19')])]
            for table,config in (('x_auto_run',dict(candidate_pool=frozen)),
                                 ('fb_auto_run',dict(hit_drama_publish=dict(candidate_pool=frozen)))):
                db.execute('insert into '+table+' values(?,?,?,?,?)',
                           (8,9,'2026-12-13T16:00:01Z',json.dumps(config),'manual'))
            db.commit()
            paths={'x':path,'fb':path}
            with patch.object(sources,'board',return_value=({'3'}, set())) as lookup:
                items=candidates()
                sources.mark_controls(items,None,paths)
                self.assertEqual([p['board_hit'] for p in items],['2026-12-14','2026-12-14',None])
                lookup.assert_called_once_with(None,'2026-12-14')
                for k in ('post','log_id','task','account','mid','story'):
                    item=candidates()[0]
                    item[k]='999'
                    sources.mark_controls([item],None,paths)
                    self.assertFalse(item['board_hit'])
                db.execute("update x_auto_task set unknown_outcome=1")
                db.execute("update fb_auto_run set config_json='{}'")
                db.commit()
                items=candidates()
                sources.mark_controls(items,None,paths)
                self.assertFalse(any(p['board_hit'] for p in items))
            db.close()
