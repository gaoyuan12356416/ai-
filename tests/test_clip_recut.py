"""Isolated scheduler, intake and native delivery checks. No social or rendering requests."""
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import json
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'features'))
from ai_video_editing.runtime import Fault, packed, owner
from ai_video_editing import youtube_material
from clip_batches import recut, recut_publish as bridge, recut_rank as rank, dw_clip_pool as pool
from clip_batches.api import api
from clip_batches.store import Store, TZ, normalize


class Recut(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.actor=dict(user_id='a',tenant_key='t',admin=False,name='test')
        src=Mock()
        src.product.return_value={'name':pool.PRODUCT}
        self.store=Store(self.root/'batch',src)
        youtube_material.setup(self.store)
        self.config=dict(name='Daily', style='dw_recut', enabled=False, mode='independent', catalog='dramawave',
                         languages=['en'], min_seconds=600, max_seconds=1200, recut={}, distribution='total',
                         product_id=3214, free_only=False,intake='auto')
        self.when=datetime.now(TZ)+timedelta(days=1)
        self.when=self.when.replace(hour=11,minute=30)
        for fn,value in [('actor_for',self.actor),('resolve',{'version':12,'name':'chosen','maximum':1199})]:
            mock=patch.object(bridge,fn,return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        src.preview.return_value=[dict(id='7',content_id='c',language='en',key='k',count=1,source_key='s',
                                       episodes=[1],title='Drama',catalog='dramawave',error='')]
        self.selection={'picks':[dict(mid='7',cid='c',rid='res')],'reserves':[]}
        mock=patch.object(rank,'rank',side_effect=lambda *a:dict(self.selection))
        self.rank=mock.start()
        self.addCleanup(mock.stop)

    def test_recut_ledger_upgrade_preserves_existing_work(self):
        import sqlite3
        from contextlib import closing
        path=self.root/'old'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE recut_run(template TEXT,day TEXT,version INTEGER,bid TEXT UNIQUE,
                        info TEXT,stage TEXT,error TEXT,updated REAL,PRIMARY KEY(template,day))""")
            db.execute("INSERT INTO recut_run VALUES('t','2026-12-28',2,'b','{}','已发布','',12)")
        for _ in range(2):
            upgraded=Store(path,Mock())
            with upgraded.db() as db:
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM recut_run')],
                    [('t','2026-12-28',2,'b','{}','已发布','',12,1)])

    def test_random_schedule_and_daily_budget_on_edit(self):
        from clip_batches import recut_schedule as sch
        params=dict(self.config,enabled=True,recut=dict(schedule_mode='random',runs_per_day=4))
        for n in (0,1.5,-1,'3',None,True,1441):
            with self.assertRaises(Fault):
                normalize(dict(params,recut=dict(params['recut'],runs_per_day=n)))
        with self.assertRaises(Fault):
            normalize(dict(params,recut=dict(schedule_mode='other')))
        with patch('clip_batches.store.now',return_value='2026-12-01 15:20:00'):
            cfg=self.store.save(self.actor,params)
        day=datetime.fromisoformat('2026-12-01').date()
        first=sch.times(cfg,day)
        self.assertEqual(len(first),4)
        self.assertTrue(all(t>'15:20' for _,t in first))
        following=sch.times(cfg,day+timedelta(days=1))
        self.assertTrue(all(int(t[:2])//6==i-1 for i,t in following))
        self.assertEqual(following,sch.times(cfg,day+timedelta(days=1)))
        self.assertNotEqual(following,sch.times(cfg,day+timedelta(days=2)))
        with self.store.db(True) as db:
            db.execute("""INSERT INTO recut_run(template,day,slot,version,info,stage,updated)
                    VALUES(?,'2026-12-01',1,1,'{}','无合格素材',1)""",(cfg['id'],))
        with patch('clip_batches.store.now',return_value='2026-12-01 21:00:00'):
            edited=self.store.save(self.actor,dict(cfg,recut=dict(cfg['recut'],runs_per_day=3)))
        self.assertEqual([s for s,_ in sch.times(edited,day)],[2,3])
        self.assertTrue(all(t>'21:00' for _,t in sch.times(edited,day)))
        self.assertEqual(len(sch.times(edited,day+timedelta(days=1))),3)
        self.assertEqual(sch.times(dict(edited,enabled=False),day),[])
        self.assertEqual(sch.times(dict(edited,updated_at='2026-12-01 23:59:40'),day),[])
        self.assertEqual(len(set(t for _,t in sch.times(dict(edited,recut=dict(
            edited['recut'],runs_per_day=1440)),day+timedelta(days=1)))),1440)

    def test_random_error_and_empty_selection_are_independent_slots(self):
        from clip_batches import recut_schedule as sch
        cfg=self.store.save(self.actor,dict(self.config,enabled=True,
                            recut=dict(schedule_mode='random',runs_per_day=3)))
        self.rank.side_effect=[RuntimeError('offline'),dict(picks=[],reserves=[]),dict(self.selection)]
        for i,at in sch.times(cfg,self.when.date()):
            h,m=map(int,at.split(':'))
            when=self.when.replace(hour=h,minute=m)
            recut.due(self.store,when)
            recut.due(self.store,when)
        with self.store.db() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT slot,stage FROM recut_run ORDER BY slot')],
                             [(1,'选材待重试'),(2,'无合格素材'),(3,'制作中')])
            self.assertEqual(db.execute('SELECT count(*) FROM batches').fetchone()[0],1)
            self.assertEqual(len(sch.pending(db,cfg,self.when.date())),0)

    def test_limits_and_isolation(self):
        for updates in [dict(product_id=1479),dict(recut={'channel':'x'}),dict(recut={'time':'24:00'}),
                        dict(recut={'channel':'tt','template':3}),dict(recut={'trials':4}),dict(recut={'paid':-1}),
                        dict(languages=['en','es']),dict(recut={'source':'tt'}),dict(intake='review')]:
            with self.assertRaises(Fault):
                normalize(dict(self.config,**updates))
        with self.assertRaises(Fault):
            self.store.save(self.actor,dict(self.config,recut=dict(channel='fb',template='1'),destination_version=1))
        saved=self.store.save(self.actor,self.config)
        recut.due(self.store,self.when)
        self.rank.assert_not_called()
        self.assertEqual(api(self.store,self.actor,'POST','/recut-preview',saved)['picks'][0]['mid'],'7')
        with self.store.db() as db:
            self.assertEqual(db.execute('select count(*) from batches').fetchone()[0],0)
        with self.assertRaises(Fault):
            self.store.save(dict(self.actor,user_id='new-owner',admin=True),saved)

    def test_preview_and_automatic_selection_obey_the_same_limit(self):
        params = dict(self.config, enabled=True, max_materials=1, recut=dict(daily=3))
        self.selection["picks"].append(dict(mid='8',cid='d',rid='other'))
        self.store.sources.preview.return_value.append(dict(
            self.store.sources.preview.return_value[0],id='8',content_id='d',key='k2'))
        self.assertEqual(len(recut.preview(self.store,self.actor,params)['picks']),1)
        cfg=self.store.save(self.actor,params)
        recut.due(self.store,self.when)
        with self.store.db() as db:
            self.assertEqual(recut.latest(db,cfg['id'])['picks'],1)
            self.assertEqual(db.execute("select count(*) from targets").fetchone()[0],1)

    def test_ranking(self):
        rows=[('9','b','one','Single',50000),('8','a','p','Missing',None)]
        for i in range(3):
            rows += [(str(mid),cid,'p'+str(i),'d',10000) for mid,cid in [(1,'a'),(2,'a'),(3,'c'),(4,'d'),(5,'e')]]
        # Complete zero posts belong in the reference mean.
        rows += [('11','z','zz','zero',0)]*100
        result=rank.select(rows,dict(rank.DEFAULT,pages=3),dict(a='A',b='B',c='C',d='D',e='E'),
                           dict(mid={'3'},rid={'D'}),{'5'})
        self.assertEqual([v['mid'] for v in result['picks']],['1'])
        self.assertEqual(result['missing'],1)
        self.assertEqual(result['posts'],113)

    def planned(self):
        cfg=self.store.save(self.actor,dict(self.config,enabled=True,recut=dict(channel='tt',template='1'),
                                             destination_version=12))
        recut.due(self.store,self.when-timedelta(minutes=1))
        self.rank.assert_not_called()
        recut.due(self.store,self.when)
        recut.due(self.store,self.when)
        self.rank.assert_called_once()
        with self.store.db(True) as db:
            self.assertEqual(db.execute('select count(*) from recut_run').fetchone()[0],1)
            row=db.execute('''select r.*,b.config,b.owner,t.config as current from recut_run r
                join batches b on r.bid=b.id join templates t on r.template=t.id''').fetchone()
            self.assertEqual(json.loads(row['config'])['max_seconds'],1199)
            self.assertEqual(cfg['max_seconds'],1200)
            target=db.execute('select id from targets').fetchone()[0]
            db.execute("update targets set done=1")
            db.execute("insert into outputs(id,target,output,intake) values('o',?,?,'sent')",
                       (target,packed(dict(status='ready'))))
            snapshot=dict(drama=dict(product='dramawave',content_id='c',language='en',product_id=3214),
                          request=dict(app_id=3214,content_id='c'))
            db.execute("""insert into ai_youtube_final_material(task_id,owner,version,sha256,snapshot,state,
                       material_id,receipt_id,created) values('o','a',1,'sha',?,'unknown','44','r',0)""",
                       (packed(snapshot),))
        return cfg,row

    def test_receipts_and_unknown(self):
        cfg,row=self.planned()
        with patch.object(bridge,'submit',side_effect=TimeoutError()) as submit:
            recut.handoff(self.store,row)
            submit.assert_not_called()
            with self.store.db(True) as db:
                db.execute("update ai_youtube_final_material set state='ready'")
            recut.handoff(self.store,row)
            recut.handoff(self.store,row)
            submit.assert_called_once()
            self.assertEqual(submit.call_args.args[-1],[['44','c']])
            with self.store.db() as db:
                self.assertEqual(recut.deliveries(db,row['bid'])[0]['state'],'核对中')
        cooling,generated=recut.history(self.store,owner(self.actor),cfg,self.when.date())
        self.assertEqual((cooling['mid'],cooling['rid'],generated),({'7'},{'res'},{'44'}))

    def test_deselect_while_rendering(self):
        cfg,row=self.planned()
        self.store.save(self.actor,dict(cfg,enabled=False))
        with self.store.db(True) as db:
            db.execute("update ai_youtube_final_material set state='ready'")
        with patch.object(bridge,'submit') as submit:
            recut.handoff(self.store,row)
            submit.assert_not_called()

    def test_order_scope(self):
        key='dwcut_'+'0'*48
        pairs=[['78','xyz']]
        with patch.object(pool,'ROOT',self.root):
            bridge.authorize('tt',2,'user',3,key,pairs)
        self.assertEqual(pool.authorization('tt',key,2,'user',3,['78'],self.root),pairs)
        self.assertIsNone(pool.authorization('tt','normal',2,'user',3,['78'],self.root))
        for lane,uid,ver,ids in [('fb','user',3,['78']),('tt','user',4,['78']),('tt','user',3,['8']),
                                ('tt','other',3,['78'])]:
            with self.assertRaises(ValueError):
                pool.authorization(lane,key,2,uid,ver,ids,self.root)
        source=Mock(product='Dramawave')
        source.list_material_rows.return_value=[SimpleNamespace(product=p,material_id=m,content_id='xyz')
                                                 for p,m in [(pool.PRODUCT,'78'),(pool.PRODUCT,'88'),('Dramawave','78')]]
        scoped=pool.RestrictedSource(source,pairs)
        self.assertEqual(len(scoped.list_material_rows()),1)
        self.assertEqual(source.product,'Dramawave')
