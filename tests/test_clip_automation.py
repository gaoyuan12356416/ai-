"""Run actual template/queue code on an isolated ledger. No external submissions."""
from datetime import datetime, timedelta
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_clip_recap as fixture
from clip_batches import automation, recut, recut_schedule as sch, recap_board, recut_publish as pub
from clip_batches.sources import PRODUCTS
from clip_batches.store import TZ, Store
from ai_video_editing.runtime import Fault


def regular(style='hook',product=3214):
    review=style in ('dw_highlight','dw_romance')
    return dict(name='Scheduled clip',product_id=product,catalog=PRODUCTS[product],mode='independent',style=style,
                languages=['en'],free_only=not review,enabled=True,distribution='total',
                intake='review' if review else 'auto',min_seconds=600,max_seconds=600 if style=='hook' else 1200,
                recut=dict(kind='drama',rows=[dict(id='A',count=1)],scheduled=True,times=['07:30','19:00']))


class Plans(unittest.TestCase):
    def setUp(self):
        self.f=fixture.Recaps()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.store=self.f.store
        self.store.sources.products=lambda a:[dict(id=k,name=automation.PRODUCTS[k],catalog=v) for k,v in PRODUCTS.items()]
        self.store.sources.cat.episodes=lambda *args:dict(items=[dict(number=1)])
        self.call=self.f.call
        self.at=datetime.now(TZ).replace(hour=23,minute=59)
        clock=patch('clip_batches.store.now',return_value=(self.at-timedelta(days=1)).strftime('%Y-%m-%d 12:00:00'))
        clock.start()
        self.addCleanup(clock.stop)
        def options(platform,who,lane,**kwargs):
            return [dict(id=tid,version=int(tid),name=lane+tid,minimum=60,maximum=1200,
                         accounts=1,capacity=1,active=True) for tid in ('11','22')]
        for p in (patch.object(pub,'templates',options),patch.object(pub,'submit',side_effect=AssertionError('unexpected submission'))):
            p.start()
            self.addCleanup(p.stop)

    def bind(self, data):
        data['recut'].update(targets=[dict(channel='fb',template='11'),dict(channel='fb',template='22'),
                                      dict(channel='x',template='11')])
        data['destination_versions']={'fb:11':11,'fb:22':22,'x:11':11}
        return data

    def test_every_style_executes_exactly_once_per_clock(self):
        for style in ('hook','long','dw_highlight','dw_romance'):
            cfg=self.call('/templates',regular(style))
            self.assertEqual(cfg['recut']['runs_per_day'],2)
        for _ in range(4):
            recut.due(self.store,self.at)
        batches=self.call('/batches')['items']
        self.assertEqual(len(batches),8)
        self.assertEqual({(b['template']['style'],b['template']['recut_time']) for b in batches},
                         {(s,t) for s in ('long','dw_highlight','dw_romance') for t in ('07:30','19:00')})
        for b in batches:
            self.assertEqual(b['automation']['stage'],'制作中')
        for cfg in self.call('/templates')['items']:
            self.call('/templates',dict(cfg,recut=dict(cfg['recut'],scheduled=False)))
        recut.due(self.store,self.at+timedelta(days=1))
        self.assertEqual(len(self.call('/batches')['items']),8)

    def test_unbounded_highlight_respects_only_explicit_publisher_durations(self):
        data=self.bind(regular('hook',1479))
        data.update(min_seconds=None,max_seconds=None)
        with patch.object(pub, 'templates',return_value=[
                 dict(id=k,version=int(k),name=k,minimum=None,maximum=None) for k in ('11','22')]):
            cfg=self.call('/templates',data)
            self.assertEqual(recap_board.shared_duration(cfg),(None,None))
            self.assertEqual(recap_board.shared_duration(dict(cfg,min_seconds=3000)),(3000,None))
            recut.due(self.store,self.at)
            b,=self.call('/batches')['items']
            self.assertEqual((b['template']['min_seconds'],b['template']['max_seconds']),(None,None))
        cfg=self.call('/templates',data)
        self.assertEqual(recap_board.shared_duration(cfg),(60,1200))
        self.assertEqual(recap_board.shared_duration(dict(destination=dict(minimum=45),min_seconds=None,
                                                          max_seconds=None)),(45,None))
        with self.assertRaises(Fault):
            self.call('/templates',dict(data,min_seconds=1201))

    def test_bound_manual_plan_is_independent_and_unknown_is_not_resent(self):
        data=self.bind(regular('hook',1479))
        data['recut']['scheduled']=False
        cfg=self.call('/templates',data)
        recut.due(self.store,self.at)
        self.assertEqual(self.call('/batches')['items'],[])
        view=self.call('/preview',dict(template_id=cfg['id'],version=1,kind='drama',rows=[dict(id='A',count=1)]))
        bid=self.call('/batches',dict(operation_id='manual1',token=view['token'],
                 items=[dict(key=view['items'][0]['key'],count=1)]))['id']
        row,_=self.f.ready_row(cfg,bid)
        with patch.object(pub,'submit',side_effect=[TimeoutError(),{},{}]) as send:
            recut.handoff(self.store,row)
            self.f.store=Store(self.store.path,self.store.sources)
            self.f.cycle()
            self.assertEqual([(v.args[2],v.args[3],v.args[4]) for v in send.call_args_list],
                             [('fb','11',11),('fb','22',22),('x','11',11)])
            self.assertTrue(all(c.args[5].startswith('clipauto_') for c in send.call_args_list))
        with self.store.db(True) as db:
            db.execute('update recut_delivery set updated=0')
        def receipt(lane,tid,op,pairs,who):
            if (lane,tid)==('fb','11'):
                return None
            return dict(published=1,state='completed',unknown=0)
        with patch.object(pub,'receipt',side_effect=receipt):
            self.f.cycle()
            self.f.cycle()
        status=self.call('/batches/'+bid)['automation']
        self.assertEqual({(d['channel'],d['template'],d['state']) for d in status['deliveries']},
                         {('fb','11','核对中'),('fb','22','已发布'),('x','11','已发布')})
        self.assertEqual(status['stage'],'发布待核对')

    def test_approval_then_scoped_intake_and_duplicate_guard(self):
        cfg=self.call('/templates',self.bind(regular('dw_highlight',3642)))
        recut.due(self.store,self.at)
        b,=self.call('/batches')['items']
        row,_=self.f.ready_row(cfg,b['id'])
        with self.store.db(True) as db:
            db.execute("update outputs set intake='review'")
        recut.handoff(self.store,row)
        with self.store.db(True) as db:
            db.execute("update outputs set intake='sent'")
            db.execute("update ai_youtube_final_material set state='unknown'")
        recut.handoff(self.store,row)
        with self.store.db(True) as db:
            db.execute("update ai_youtube_final_material set state='ready'")
        with patch.object(pub,'submit',return_value={}) as send:
            self.f.cycle()
            self.f.cycle()
            self.assertEqual(send.call_count,3)
            self.assertTrue(all(call.args[5].startswith('moborecap_') for call in send.call_args_list))

    def test_same_platform_recap_and_selected_weekdays(self):
        data=self.bind(fixture.template())
        p=data['recut']
        day=self.at.date()
        p.update(scheduled=True,weekdays=[day.isoweekday()],schedule_mode='random',runs_per_day=3)
        cfg=self.call('/templates',data)
        self.assertEqual(len(sch.times(cfg,day)),3)
        self.assertFalse(sch.times(cfg,day+timedelta(days=1)))
        self.assertEqual(sch.times(cfg,day),sch.times(cfg,day))
        for _ in range(4):
            recut.due(self.store,self.at)
        self.assertEqual(len(self.call('/batches')['items']),3)
        with self.store.db() as db:
            self.assertEqual(sch.overview(db,cfg,day)['next_at'][:10],(day+timedelta(days=7)).isoformat())
        with self.assertRaises(Fault):
            self.call('/templates',dict(data,destination_versions={'fb:11':11,'fb:22':11,'x:11':11}))

    def test_ranked_regular_and_limits(self):
        for catalog in (3642,3214):
            data=regular('long',catalog)
            data.update(max_materials=2,recut=dict(scheduled=True,kind='rank',daily=2,copies=4))
            self.call('/templates',data)
        with patch.object(recap_board,'board',return_value=('today',{'A':['A'],'B':['B']},{})):
            recut.due(self.store,self.at)
        batches=self.call('/batches')['items']
        self.assertEqual([b['total'] for b in batches],[2,2])
        self.assertEqual({b['template']['catalog'] for b in batches},{'moboreels','dramawave'})

    def test_paid_primary_is_separate_from_secondary_profiles(self):
        data=self.bind(regular('dw_recut'))
        data.update(free_only=False)
        p=data['recut']
        p.update(source='paid_top',channel='x',template='11')
        p['targets'].reverse()
        cfg=self.call('/templates',data)
        self.assertEqual(cfg['destination']['version'],11)
        self.assertEqual(cfg['recut']['source'],'paid_top')
        row=dict(config=json.dumps(cfg),current=json.dumps(cfg),bid='b',info='{"picks":[]}')
        with patch.object(recut,'eligible',return_value=([['89','cid',{'accounts':['x1']}]],0,0)), \
             patch.object(recut,'handoff_target') as send,patch.object(recut,'recap_stage'):
            recut.handoff(self.store,row)
        self.assertEqual([len(v.args[4][0]) for v in send.call_args_list],[3,2,2])

    def test_netshort_uses_its_own_product_and_chart(self):
        data=self.bind(regular('long',3731))
        data.update(boards=['new'],board_count=1)
        data['recut'].update(kind='boards',daily=1)
        cfg=self.call('/templates',data)
        self.assertEqual(cfg['boards'],['new'])
        row=dict(key='a',source_key='key',catalog='netshort',language='en',id='N003',content_id='100',
                 count=1,title='Story',episodes=[1],error='')
        with patch('clip_batches.netshort.authorize',side_effect=lambda src,a:a), \
             patch.object(self.store.sources,'preview_boards',return_value=([row],dict(unique=1))):
            recut.due(self.store,self.at)
        b,=self.call('/batches')['items']
        result,_=self.f.ready_row(cfg,b['id'])
        with patch.object(pub,'submit',return_value={}) as send:
            recut.handoff(self.store,result)
            self.assertEqual(send.call_count,3)
            self.assertTrue(all(call.args[5].startswith('clipauto_') for call in send.call_args_list))
