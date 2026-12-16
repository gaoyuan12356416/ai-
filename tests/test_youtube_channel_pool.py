"""Run offline, using only temporary SQLite databases and an in-memory catalog."""
import ast
import io
import re
from urllib.parse import urlsplit, parse_qs
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from PIL import Image
from features.drama_synthesis.core import DramaSynthesisStore
from features.youtube_auto_publish.channel_pool import upcoming, iso
from features.youtube_auto_publish.pool_planner import PoolPlanner, current_operator
from features.youtube_auto_publish.service import YouTubeWorkflow
from features.youtube_auto_publish.source import MaterialSource
from features.youtube_auto_publish.templates import WorkflowError


def jpeg():
    b = io.BytesIO()
    Image.new('RGB', (640, 360), 'teal').save(b, 'JPEG')
    return b.getvalue()


class Catalog:
    def __init__(self):
        self.changed = set()

    def get(self, mid, **kw):
        url = 'https://example.org/' + ('new-' if mid in self.changed else '') + mid
        if mid == '999':
            url = 'https://example.org/ai-video-editing/youtube-final/v1/at_' + 'a'*32 + '-' + 'd'*64 + '.mp4'
        return dict(id=mid, name='Drama ' + mid, content_id='original-'+mid, app_id='1479', url=url,
                    language='ja' if mid == '3' else 'en', macro_name='Title ' + mid, macro_desc='Introduction',
                    drama_cover_url='https://static-v1.mydramawave.com/cover.png', drama_cover_status='available')

    def pool_cards(self, ids):
        return {mid:self.get(mid) for mid in reversed(ids) if mid != '888'}


class ChannelPools(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, PIPELINE_YOUTUBE_DISPATCH_ENABLED='0')
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(temp.name)
        self.engine = DramaSynthesisStore(self.root/'ledger.db')
        self.engine.ensure_storage()
        self.actor = dict(tenant_key='t',user_id='ada',name='Ada')
        self.other = dict(self.actor, user_id='bob',name='Bob')
        self.options = [dict(id=str(i),name='Story '+str(i),channel_id='UC'+str(i)*22,
                             youtube_account_id='5',eligible=True,comment_eligible=True,scopes=['youtube','youtube.force-ssl'])
                        for i in (1,2)]
        self.catalog = Catalog()
        self.sent = []
        self.w = YouTubeWorkflow(self.engine.db_path, self.root/'assets', self.catalog,
               lambda actor:self.options, lambda m:'https://example.org/link', self.engine,
               generate=lambda task,v:jpeg(), fetch_reference_cover=lambda url:jpeg(),
               notify=lambda body,version,url:self.sent.append(body['creator']['user_id']))
        self.pool = self.w.pools
        self.now = (datetime.now(timezone.utc)+timedelta(days=1)).replace(hour=2,minute=0,second=0,microsecond=0)
        clock=patch('features.youtube_auto_publish.channel_pool.utc',side_effect=lambda:self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.resolve = lambda i: self.other if i['owner']=='bob' else self.actor
        self.planner = PoolPlanner(self.w,self.resolve,clock=lambda:self.now)
        self.key=('t',self.options[0]['channel_id'])
        self.save_template('1')

    def save_template(self,local,**changes):
        template=self.w.get_channel_template(self.actor,local)['template']
        template.update(dict(language='en',title_template='{name}',description_template='Watch {desc}',
                             comment_template='Hello',cover_requirements_template='Focus on faces'))
        template.update(changes)
        self.w.save_channel_template(self.actor,local,template)

    def listing(self,tab='pending',local='1',actor=None,page=1):
        return self.pool.listing(actor or self.actor,local,tab,page)

    def change(self,action,local='1',actor=None,**data):
        actor=actor or self.actor
        info = self.listing(local=local,actor=actor)
        payload=dict(channel_id=info['channel_id'],expected_version=info['pool']['version'])
        return self.pool.change(actor,local,action,{**payload,**data})

    def preview(self,ids,local='1',actor=None):
        return self.change('items/preview',local,actor,material_ids=ids)

    def add(self,ids,local='1',actor=None):
        p=self.preview(ids,local,actor)
        self.assertTrue(p['items'],p)
        self.change('items',local,actor,preview_id=p['preview_id'])
        return p

    def enable(self,times=('18:00','09:00')):
        self.change('settings',times=list(times))
        self.change('enable',actor=self.other)

    def tasks(self):
        with self.w.db() as c:
            return [json.loads(r[0]) for r in c.execute('SELECT body FROM youtube_auto_preparation ORDER BY rowid')]

    def test_batch_200_partial_source_and_immutable_preview(self):
        ids=list(map(str,range(200,0,-1)))
        self.assertFalse(self.listing()['pool']['enabled'])
        with self.assertRaises(WorkflowError):
            self.preview(ids+['300'])
        p=self.preview(['2','3','3','99.2','888','999'])
        self.assertEqual(len(p['skipped']),4)
        self.assertIn('语种',p['items'][1]['warning'])
        with self.assertRaises(WorkflowError):
            self.change('items',actor=self.other,preview_id=p['preview_id'])
        r=self.add(ids)
        self.assertTrue(self.change('items',preview_id=r['preview_id'],expected_version=0)['replayed'])
        self.assertEqual(self.listing()['pool']['pending'],200)
        self.assertEqual(self.listing(page=4)['items'][-1]['material_id'],'1')
        self.assertEqual(self.w.channel_list(self.actor)['channels'][0]['pool']['pending'],200)
        self.assertFalse(self.preview(['1'])['items'])
        with self.assertRaises(WorkflowError):
            self.change('items',preview_id=p['preview_id'])

    def test_independent_channels_tenants_and_identity(self):
        self.add(['1'])
        self.add(['1'],local='2')
        alt=dict(self.actor,tenant_key='other')
        self.assertEqual(self.listing(actor=alt)['items'],[])
        self.add(['1'],actor=alt)
        with self.assertRaises(WorkflowError):
            self.change('settings',channel_id='UC'+'3'*22,times=['01:00'])
        with self.assertRaises(WorkflowError):
            self.change('remove',local='2',item_ids=[self.listing()['items'][0]['id']])

    def test_configuration_version_and_order(self):
        for times in (['25:00'],['9:00'],[],['09:00','09:00']):
            with self.assertRaises(WorkflowError):
                self.change('settings',times=times)
        self.add(['1','2','3'])
        ids=[r['id'] for r in self.listing()['items']]
        self.change('move',item_id=ids[1],direction='up')
        self.change('remove',item_ids=[ids[2]])
        self.assertEqual([r['material_id'] for r in self.listing()['items']],['2','1'])
        self.change('settings',local='2',times=['12:00'])
        with self.assertRaises(WorkflowError):
            self.change('enable',local='2')
        self.planner.tick()
        self.assertFalse(self.tasks())

    def test_rollover_ownership_pause_and_restart(self):
        self.add(['1'])
        self.add(['2','3','4'],actor=self.other)
        self.enable()
        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(lambda _:self.planner.tick(),range(2)))
        tasks=self.tasks()
        self.assertEqual([b['creator']['user_id'] for b in tasks],['ada','bob'])
        self.assertEqual([b['publish_at'] for b in tasks],upcoming(['09:00','18:00'],self.now))
        self.assertEqual([b['title'] for b in tasks],['Title 1','Title 2'])
        self.assertEqual(self.listing('slots')['counts']['slots'],2)
        self.assertEqual(self.listing('processing')['items'][0]['task_id'],'')
        self.assertEqual(self.listing('processing',actor=self.other)['items'][0]['task_id'],tasks[1]['id'])
        self.change('pause')
        self.now+=timedelta(hours=10)
        self.planner.tick()
        self.assertEqual(len(self.tasks()),2)
        self.change('enable')
        PoolPlanner(self.w,self.resolve,clock=lambda:self.now).tick()
        self.assertEqual(len(self.tasks()),3)
        self.assertEqual(self.tasks()[0],tasks[0])
        self.assertEqual(self.listing()['pool']['pending'],1)

    def test_production_override_and_channel_default_freeze_at_claim(self):
        self.save_template('1',production_template='comment_guide')
        self.enable(['09:00','18:00'])
        self.add(['3','2'])
        item=self.planner.claim(self.key)
        self.change('settings', times=['09:00','18:00'], production_template='')
        self.planner.prepare(self.key,item)
        self.planner.tick()
        first,second=self.tasks()
        self.assertEqual((first['production_template'],first['production_language']),('comment_guide','ja'))
        self.assertFalse(second.get('production_template'))

    def test_reserved_crash_recovery_and_template_freeze(self):
        self.enable(['09:00'])
        self.add(['1'])
        item=self.planner.claim(self.key)
        self.assertIsNone(self.planner.claim(self.key))
        self.save_template('1',title_template='Edited')
        with self.w.db(True) as c:
            c.execute("UPDATE youtube_channel_pool_item SET lease_until=0")
        self.planner.tick()
        self.planner.prepare(self.key,item)
        self.assertEqual(len(self.tasks()),1)
        self.assertEqual(self.tasks()[0]['title'],'Title 1')
        self.assertEqual(self.tasks()[0]['operation_id'],json.loads(item['request'])['operation_id'])

    def test_empty_no_backfill_and_item_failure_isolated(self):
        self.enable(['11:00'])
        self.planner.tick()
        self.now+=timedelta(hours=2)
        self.add(['1','2'])
        self.catalog.changed.add('1')
        self.planner.tick()
        self.assertEqual(self.tasks()[0]['material']['id'],'2')
        self.assertEqual(self.listing('slots')['counts']['slots'],2)
        self.assertIn('已改变',self.listing('failed')['items'][0]['reason'])
        self.assertEqual(self.tasks()[0]['publish_at'],iso(self.now+timedelta(hours=23)))

    def test_review_title_only_changes_this_task_and_reaches_publisher(self):
        self.add(['17'])
        self.enable(['09:00'])
        self.planner.tick()
        task_id = self.tasks()[0]['id']
        self.w.run_once()
        self.w.run_once()
        before = self.w.get_task(self.actor, task_id)['task']
        old_list = self.w.list_tasks(self.actor, compact=True)
        title = '💖 เจ้าสาวแห่งไททานิก'
        edit = dict(action='edit_title', version=1, title='  ' + title + '  ', title_revision=0)
        saved = self.w.review(dict(self.other, role='admin'), task_id, edit)['task']
        self.assertEqual((saved['title'], saved['title_revision'], saved['status']), (title, 1, 'review'))
        for key in ('current_version', 'versions', 'cover_url', 'publish_at', 'schedule_version',
                    'description', 'comment', 'material', 'channel', 'can_review'):
            self.assertEqual(saved[key], before[key], key)
        self.assertEqual(self.w.get_channel_template(self.actor, '1')['template']['title_template'], '{name}')
        self.assertEqual(self.tasks()[0]['request']['title_template'], '{name}')
        self.assertEqual(self.w.list_tasks(self.actor, compact=True, since=old_list['revision'])['items'][0]['title'], title)
        self.assertFalse(self.w.run_once()['claimed'])
        self.assertEqual(self.sent, ['ada'])
        for stale in (edit, dict(action='approve', version=1), dict(action='manual', version=1)):
            with self.assertRaises(WorkflowError) as error:
                self.w.review(self.actor, task_id, stale)
            self.assertEqual(error.exception.code, 'title_conflict')
        self.w.review(self.actor, task_id, dict(action='approve', version=1, title_revision=1))
        self.w.run_once()
        with self.w.db() as c:
            row = c.execute('SELECT title, publish_at, operator_user_id FROM drama_youtube_publish').fetchone()
            self.assertEqual(tuple(row), (title, before['publish_at'], 'ada'))
        with self.assertRaises(WorkflowError):
            self.w.review(self.actor, task_id, dict(edit, title_revision=1, title='Too late'))

    def test_review_title_validation_and_cover_version(self):
        self.add(['17'])
        self.enable(['09:00'])
        self.planner.tick()
        task_id = self.tasks()[0]['id']
        self.w.run_once()
        edit = dict(action='edit_title', version=1, title='New')
        for actor, payload in ((self.other, edit), (dict(self.actor, tenant_key='other', role='admin'), edit),
                               (self.actor, dict(edit, version=2)), (self.actor, dict(edit, title=' ')),
                               (self.actor, dict(edit, title='🍎' * 101)), (self.actor, dict(edit, title='{unknown}'))):
            with self.assertRaises(WorkflowError):
                self.w.review(actor, task_id, payload)
        self.assertEqual(self.tasks()[0]['title'], 'Title 17')
        self.w.review(self.actor, task_id, dict(edit, title='🍎' * 100))
        self.w.review(self.actor, task_id, dict(action='reject', version=1, title_revision=1, feedback='Try again'))
        self.w.run_once()
        self.w.run_once()
        after = self.w.get_task(self.actor, task_id)['task']
        self.assertEqual((after['title'], after['current_version'], after['status']), ('🍎' * 100, 2, 'review'))
        with self.assertRaises(WorkflowError):
            self.w.review(self.actor, task_id, dict(edit, title_revision=1))

    def test_unknown_outcomes_and_published_cannot_reenter(self):
        self.add(['17'])
        self.enable(['09:00'])
        self.planner.tick()
        task=self.tasks()[0]
        self.w.run_once()
        self.assertEqual(self.listing('processing')['items'][0]['label'],'待审核封面')
        self.w.run_once()
        self.assertEqual(self.sent,['ada'])
        self.w.review(self.actor,task['id'],dict(action='approve',version=1))
        self.w.run_once()
        with self.w.db(True) as c:
            ledger=c.execute('SELECT * FROM drama_youtube_publish').fetchone()
            self.assertIsNotNone(ledger,self.tasks())
            self.assertEqual(ledger['operator_user_id'],'ada')
            self.assertEqual(ledger['publish_at'],task['publish_at'])
            c.execute("UPDATE drama_youtube_publish SET unknown_outcome=1,status='unknown'")
        self.assertFalse(self.preview(['17'])['items'])
        self.assertEqual(self.listing('failed')['items'][0]['label'],'结果待核对')
        with self.w.db(True) as c:
            c.execute("""UPDATE drama_youtube_publish SET status='failed',video_state='published',public_status='succeeded',
                         video_id='test1234567',unknown_outcome=0,comment_status='failed'""")
        self.assertEqual(self.listing('published')['items'][0]['video_id'],'test1234567')
        p=self.preview(['17'])
        self.assertFalse(p['items'])
        self.assertIn('已公开',p['skipped'][0]['reason'])
        self.assertEqual(self.listing()['pool']['pending'],0)

    def test_manual_task_arriving_during_queue_prevents_new_preparation(self):
        self.add(['1','2'])
        self.enable(['09:00'])
        self.w.create_task(self.actor,dict(material_id='1',channel_id='1',title_template='Manual',
            description_template='Watch',cover_source='ai',requirements='Story',operation_id='manual-yt-123456789'))
        self.planner.tick()
        self.assertEqual([r['material']['id'] for r in self.tasks()],['1','2'])
        self.assertEqual(self.listing('failed')['items'][0]['material_id'],'1')

    def test_exact_batch_reads_100_per_query(self):
        sql=self.root/'sample.sql'
        sql.write_text('SELECT * FROM catalog',encoding='utf8')
        seen=[]
        def read(query):
            seen.append(query)
            return []
        source=MaterialSource(sql,read)
        source.pool_cards([str(i) for i in range(1,201)])
        self.assertEqual(len(seen),2)
        self.assertIn('pool.id IN (101,',seen[1])
        with self.assertRaises(WorkflowError):
            source.pool_cards(['1 OR 1=1'])

    def test_removal_of_operator_rights_is_local(self):
        self.add(['11'])
        self.add(['22'],actor=self.other)
        self.enable(['18:00'])
        def resolve(item):
            if item['owner']=='ada':
                raise WorkflowError('owner','入池人已无发布权限',403)
            return self.resolve(item)
        PoolPlanner(self.w,resolve,clock=lambda:self.now).tick()
        self.assertEqual(self.tasks()[0]['material']['id'],'22')
        self.assertEqual(self.listing('failed')['counts']['failed'],1)

    def test_pause_while_preparing_does_not_bind_new_task(self):
        self.enable(['18:00'])
        self.add(['1'])
        item=self.planner.claim(self.key)
        self.change('pause')
        self.planner.prepare(self.key,item)
        self.assertFalse(self.tasks())
        self.assertEqual(self.listing()['pool']['pending'],1)
        self.assertEqual(self.listing('slots')['counts']['slots'],0)
        self.change('enable')
        self.planner.tick()
        self.assertEqual(len(self.tasks()),1)

    def test_missed_review_never_backfills(self):
        self.enable(['18:00'])
        self.add(['1','2'])
        self.planner.tick()
        self.w.run_once()
        self.w.run_once()
        task=self.tasks()[0]
        self.now+=timedelta(hours=9)
        with patch('features.youtube_auto_publish.service.is_due',return_value=True):
            self.w.review(self.actor,task['id'],dict(action='approve',version=1))
        self.assertEqual(self.listing('failed')['items'][0]['label'],'错过预约')
        self.planner.tick()
        self.assertEqual(len(self.tasks()),2)
        self.assertEqual(self.tasks()[1]['material']['id'],'2')
        with self.w.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM drama_youtube_publish').fetchone()[0],0)

    def test_operator_lookup_requires_current_rights(self):
        app=Mock()
        app.navigation_item_access.return_value={'allowed':True}
        app.has_module_permission.return_value=True
        with self.w.db(True) as c:
            c.execute('CREATE TABLE drama_admin_user(tenant_key,user_id,open_id,name,role,permissions_json,status)')
            c.execute("INSERT INTO drama_admin_user VALUES('t','ada','person','Ada','user','{}','active')")
        item=dict(tenant='t',owner='ada')
        actor=current_operator(app,self.w,item)
        self.assertEqual(actor['open_id'],'person')
        self.assertNotIn('permissions_json',actor)
        self.assertEqual(app.navigation_item_access.call_args.args[1],'youtubeAutoPublish')
        self.assertEqual(current_operator(app,self.w,item,shorts=True)['open_id'],'person')
        self.assertEqual(app.has_module_permission.call_args.args[1],'youtube_shorts')
        self.assertEqual(app.navigation_item_access.call_args.args[1],'youtubeShorts')
        app.navigation_item_access.return_value={'allowed':False}
        with self.assertRaises(WorkflowError):
            current_operator(app,self.w,item,shorts=True)
        with self.assertRaises(WorkflowError):
            current_operator(app,self.w,item)
        app.navigation_item_access.return_value={'allowed':True}
        with self.assertRaises(WorkflowError):
            current_operator(app,self.w,dict(item,tenant='other'))

    def test_failed_channel_does_not_consume_queue_or_stop_sibling(self):
        self.add(['1'])
        self.add(['2'],local='2')
        self.save_template('2')
        self.enable(['09:00'])
        self.change('settings',local='2',times=['09:00'])
        self.change('enable',local='2')
        self.options[0]['eligible']=False
        self.planner.tick()
        self.assertEqual(self.listing()['pool']['pending'],1)
        self.assertFalse(self.listing()['pool']['enabled'])
        self.assertEqual(self.tasks()[0]['channel']['id'],'2')

    def test_main_dispatcher_navigation_and_payloads(self):
        # Exercise the production entrypoint without importing process-wide credentials.
        main = Path(__file__).resolve().parents[1]/'app.py'
        tree = ast.parse(main.read_text(encoding='utf8'))
        fn = next(f for f in ast.walk(tree) if isinstance(f,ast.FunctionDef) and f.name=='_dispatch_youtube_auto_publish')
        handler, send = Mock(), Mock()
        ns = dict(re=re, parse_qs=parse_qs, json_response=send, get_youtube_auto_service=lambda:self.w)
        exec(compile(ast.Module(body=[fn], type_ignores=[]),str(main),'exec'),ns)
        dispatch = ns[fn.name]
        url='/api/youtube-auto-publish/channels/1/pool'
        handler.command='GET'
        handler._youtube_auto_actor.return_value=self.actor
        dispatch(handler,urlsplit(url))
        self.assertEqual(send.call_args.args[1],200)
        self.assertEqual(send.call_args.args[2]['channel_id'],self.key[1])
        handler._youtube_auto_actor.assert_called_once_with('youtubeChannelList')
        shared='/api/youtube-auto-publish/global-pool'
        dispatch(handler,urlsplit(shared))
        self.assertEqual(send.call_args.args[1],200)
        self.assertEqual(send.call_args.args[2]['pool']['channels'],[])
        handler._youtube_auto_actor.assert_called_with('youtubeChannelList')
        dispatch(handler,urlsplit('/api/youtube-auto-publish/channels/1/profile'))
        self.assertEqual(send.call_args.args[2]['channel_id'],self.key[1])
        self.assertIn('profile',send.call_args.args[2])
        handler.command='POST'
        handler._youtube_auto_actor.side_effect=[self.actor,None]
        dispatch(handler,urlsplit(url+'/items/preview'))
        handler._youtube_auto_json.assert_not_called()
        handler._youtube_auto_actor.assert_called_with('youtubeAutoPublish')
        for action in ('items/preview','items','settings','enable'):
            handler._youtube_auto_actor.side_effect=[self.actor,None]
            dispatch(handler,urlsplit(shared+'/'+action))
            handler._youtube_auto_json.assert_not_called()
            handler._youtube_auto_actor.assert_called_with('youtubeAutoPublish')
        handler._youtube_auto_actor.side_effect=None
        handler._youtube_auto_json.return_value=dict(expected_version=0,channels=[self.key[1]],mode='random',daily_count=2)
        dispatch(handler,urlsplit(shared+'/settings'))
        self.assertEqual(send.call_args.args[1],200)
        handler._youtube_auto_json.return_value=dict(expected_version=0,channel_id=self.key[1],times=['09:00'])
        dispatch(handler,urlsplit(url+'/settings'))
        self.assertEqual(send.call_args.args[1],200)
        dispatch(handler,urlsplit(url+'/settings'))
        self.assertEqual(send.call_args.args[1],409)
        dispatch(handler,urlsplit(url+'/fake'))
        self.assertEqual(send.call_args.args[1],404)
        directory = '/api/youtube-auto-publish/channel-list/'
        for action,version in [('delete',0),('restore',1)]:
            handler._youtube_auto_json.return_value=dict(channels=[dict(id='1',channel_id=self.key[1],version=version)])
            dispatch(handler,urlsplit(directory+action))
            handler._youtube_auto_actor.assert_called_with('youtubeChannelList')
            self.assertEqual(send.call_args.args[1],200)
            self.assertEqual(send.call_args.args[2]['changed'],[self.key[1]])
        handler._youtube_auto_json.reset_mock()
        handler._youtube_auto_actor.return_value=None
        dispatch(handler,urlsplit(directory+'delete'))
        handler._youtube_auto_json.assert_not_called()

    def test_beijing_exact_boundary_and_next_day(self):
        now=datetime(2026,12,31,15,30,0,tzinfo=timezone.utc)
        self.assertEqual(upcoming(['23:30','00:00','23:40'],now),
            ['2026-12-31T15:40:00Z','2026-12-31T16:00:00Z','2027-01-01T15:30:00Z'])


if __name__ == '__main__':
    unittest.main()
