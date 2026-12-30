import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from features.social_material_effects import ai_dramawave as dw, ai_report
from test_ai_cut_effects import ADMIN, OWNER, payload, post


def dw_post(**changes):
    p = post(mid='43',batch='DW_20261215',platform='x',product='DramaWave',catalog='dramawave',
             revenue_cents={'0':375,'1':0})
    for k in ('idx','clicks','income','known'):
        p.pop(k)
    return dict(p,**changes)


class DramaWaveReport(unittest.TestCase):
    def setUp(self):
        self.data = payload(post(),post('2',2,''),post('3',3,'',platform='fb'))
        self.data['dramawave'] = dict(posts=[dw_post(),dw_post(platform='fb',tenant='other'),
            dw_post(day='2026-12-16',revenue_cents={})],editions={'43':'DW_20261215'},
            through={'x':'2026-12-15'},issues=[])

    def report(self, actor=ADMIN, **kw):
        return ai_report.report(self.data,{k:[v] for k,v in kw.items()},actor)

    def test_separate_aggregates_and_unknowns(self):
        r = self.report(group='day')
        self.assertEqual(len([x for x in r['items'] if x['day']=='2026-12-15']),3)
        self.assertEqual(r['summary']['ai']['posts'],1)
        self.assertEqual(r['total_ai']['posts'],4)
        self.assertEqual(r['total_ai']['materials'],2)
        self.assertEqual(r['total_ai']['coverage']['clicks'],1)
        s = r['summary']['dw']
        self.assertEqual((s['materials'],s['posts'],s['revenue'],s['coverage']['revenue']),(1,3,'7.50',2))
        for k in ('clicks','orders','net','ads','refunds'):
            self.assertIsNone(s[k])
            self.assertEqual(s['coverage'][k],0)
        for group in ('product','product_day','material','story','day','batch','platform','lang'):
            only = self.report(catalog='dramawave',group=group)
            self.assertEqual(sum(x['posts'] for x in only['items']),3)
            self.assertTrue(all(x['catalog']=='dramawave' and x['kind']=='ai' for x in only['items']))
            if group in ('product','product_day'):
                self.assertTrue(all(x['product']=='DramaWave' for x in only['items']))
        self.assertEqual(len(self.report(catalog='dramawave',group='product_day')['items']),2)
        today = self.report(catalog='dramawave',start='2026-12-16')
        self.assertIsNone(today['total_ai']['revenue'])
        self.assertFalse(today['show_mobo'])

    def test_no_cross_product_match_or_owner_leak(self):
        r = self.report(match='matched',group='product_day')
        self.assertEqual(r['unpaired'],1)
        self.assertEqual(r['summary']['other']['posts'],1)
        self.assertEqual(r['summary']['dw']['posts'],3)
        x = self.report(OWNER,catalog='dramawave',platform='fb')
        self.assertEqual(x['items'],[])
        self.assertIsNone(x['ambiguous'])
        self.assertIsNone(x['batch_size'])
        self.assertEqual(self.report(OWNER,catalog='dramawave')['total_ai']['posts'],2)
        self.assertEqual(self.report(batch='DW_20261215')['summary']['other']['posts'],0)
        self.assertFalse(self.report(batch='20261215_A')['show_dw'])
        self.assertEqual(self.report(catalog='moboreels')['total_ai']['posts'],1)
        self.assertRaises(ValueError,self.report,catalog='wrong')
        self.assertRaises(PermissionError,self.report,actor=dict(OWNER,permissions={}),catalog='dramawave')

    def test_fixed_window_is_independent_of_mobo_sync(self):
        self.data['ads']=[]
        r=self.report(catalog='dramawave',age='1')
        self.assertEqual((r['pending'],r['total_ai']['posts'],r['total_ai']['revenue']),(1,2,'0.00'))
        self.assertFalse(r['delayed'])
        self.assertEqual(self.report(catalog='dramawave',age='3')['items'],[])

    def test_quality_unaffected(self):
        for row in self.data['posts']:
            row['second']=100
        with_dw=self.report(mode='quality',catalog='all')
        del self.data['dramawave']
        self.assertEqual(with_dw,self.report(mode='quality'))
        self.assertEqual(self.report()['dw_issues'],['unavailable'])


class DramaWaveSource(unittest.TestCase):
    def test_exact_ledger_and_commission(self):
        db=sqlite3.connect(':memory:')
        db.executescript("""
            CREATE TABLE batches(id,created,config);
            CREATE TABLE targets(id,batch,target);
            CREATE TABLE outputs(id,target,intake);
            CREATE TABLE ai_youtube_final_material(task_id,state,material_id,receipt_id,sha256,snapshot);
            INSERT INTO batches VALUES('cb_x','2026-12-15 13:00','{"catalog":"dramawave"}');
            INSERT INTO targets VALUES('t','cb_x','{"content_id":"s"}');
        """)
        for i,(state,intake,app,story) in enumerate([
                ('ready','sent',3214,'s'), ('unknown','sent',3214,'s'), ('ready','review',3214,'s'),
                ('ready','sent',3642,'s'), ('ready','sent',3214,'wrong')]):
            db.execute('INSERT INTO outputs VALUES(?,?,?)',(i,'t',intake))
            v=dict(drama=dict(product='dramawave',content_id=story),request=dict(content_id=story,app_id=app))
            db.execute("INSERT INTO ai_youtube_final_material VALUES(?,?,?,'5','sha',?)",(i,state,str(i+1),json.dumps(v)))
        registry={}
        dw.read_batches(db,registry)
        db.close()
        self.assertEqual(set(registry),{'1'})
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            (folder/'distribution').mkdir()
            items=[dict(key=k,cid='s',sha='verified') for k in ['1-001','1-002','1-003']]
            (folder/'pubset.json').write_text(json.dumps(items))
            for i,item in enumerate(items[:2]):
                data=dict(state='verified',sha='verified' if not i else 'mismatch',mid=str(10+i),
                          req=dict(content_id='s',app_id=3214),receipt='6')
                (folder/'distribution'/(item['key']+'.json')).write_text(json.dumps(data))
            issues=set()
            dw.read_commission(folder,'DW_20261225',registry,issues)
            self.assertEqual(set(registry),{'1','10'})
            self.assertEqual(issues,{'commission'})
        dw.register(registry,'10','other','DW_20261225','6','verified')
        self.assertIsNone(registry['10'])

    def test_published_snapshot_scope_and_utc_money(self):
        db=sqlite3.connect(':memory:')
        db.row_factory=sqlite3.Row
        db.executescript("""
            CREATE TABLE posts(post_id,material_id,content_id,namespace,catalog,product,account_id,owner,tenant,
                               drama_name,language,published_at,views,likes,comments);
            CREATE TABLE counter_day(post_id,day,metric,value);
            CREATE TABLE income_day(post_id,day,revenue_cents);
            CREATE TABLE income_scope(post_id,start,end,missing);
            INSERT INTO counter_day VALUES('7','2026-12-16','views',10);
            INSERT INTO income_scope VALUES('7','2026-12-15','2026-12-17','[]');
            INSERT INTO income_day VALUES('7','2026-12-16',123);
        """)
        for pid,mid,cid,product in [('7','4','s',dw.SOURCE_PRODUCT),('8','4','q',dw.SOURCE_PRODUCT),
                                     ('9','7','s',dw.SOURCE_PRODUCT),('10','4','s','unrelated')]:
            db.execute("""INSERT INTO posts VALUES(?,?,?,'ads_custom_source','dramawave',?,'3','a','t',
                        'test','en','2026-12-15T16:01:00Z',20,1,NULL)""",(pid,mid,cid,product))
        items=dw.channel_posts(db,'fb',{'4':('s','DW','6','sha')},'2026-12-16','2026-12-17',set())
        self.assertEqual(set(items),{'7'})
        self.assertEqual(items['7']['day'],'2026-12-16')
        self.assertEqual(items['7']['samples']['1'],[10,None,None])
        self.assertEqual(items['7']['revenue_cents'],{'0':123,'1':0,'3':123})
        db.execute("UPDATE income_scope SET missing=?", (json.dumps(['2026-12-16']),))
        self.assertEqual(dw.income(db,'7','2026-12-15'),{'1':0})
        self.assertEqual(dw.income(db,'99','2026-12-15'),{})
        db.close()
