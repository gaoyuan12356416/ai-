"""Private in-memory catalogs and temporary ledgers. No external YouTube calls."""
import io
import hashlib
import os
import json
import tempfile
import unittest
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch, Mock, MagicMock
from urllib.parse import parse_qs, urlsplit
from PIL import Image

from features.drama_synthesis.core import DramaSynthesisStore
from features.youtube_auto_publish.attribution import AttributionLinks
from features.youtube_auto_publish.service import YouTubeWorkflow
from features.youtube_auto_publish.templates import WorkflowError
from features.youtube_auto_publish import shorts_store as db
from features.youtube_auto_publish.shorts_plan import execute
from features.youtube_auto_publish.shorts_worker import prepare, plan, upcoming, continuation
from features.youtube_auto_publish.shorts_routes import route
from features.youtube_auto_publish.channel_pool import utc, iso
from features.youtube_auto_publish.pool_history import reservations

class Catalog:
    def get(self,mid,**kw):
        return dict(id=mid,app_id='1479',content_id='abc1234567',language='en',name='Clip '+mid,
                    url='https://example.org/'+mid+'.mp4',macro_name='The test',macro_desc='Two stories.',
                    drama_status='matched',drama_cover_status='available',drama_cover_url='https://static-v1.mydramawave.com/cover.png')
    def candidates(self,cfg,lang,opt,profile=None,now=None):
        for mid in opt.get('material_ids') or [opt.get('material_id','101')]:
            m=self.get(mid)
            yield dict(material_id=mid,content_id=m['content_id'],source_url=m['url'],drama_name=m['macro_name'],
                       material_name=m['name'],language=lang)
    def portrait(self,candidate):
        return True


class Shorts(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env=patch.dict(os.environ,PIPELINE_YOUTUBE_DISPATCH_ENABLED='0',YOUTUBE_LIVE_ENABLED='1',YOUTUBE_AUTO_ENABLED='1')
        env.start()
        self.addCleanup(env.stop)
        self.root=Path(tmp.name)
        engine=DramaSynthesisStore(self.root/'tmp.db')
        engine.ensure_storage()
        self.actor=dict(user_id='user',tenant_key='test',name='Alice')
        self.channels=[dict(id=str(i),channel_id='UC'+str(i)*22,name='Show '+str(i),youtube_account_id='5',
                            eligible=True,comment_eligible=True,scopes=['youtube','youtube.force-ssl']) for i in (1,2)]
        self.src=Catalog()
        wrapped=Mock()
        wrapped.publish.return_value={}
        links=AttributionLinks(engine.db_path,engine,wrapped,lambda a:'75')
        b=io.BytesIO()
        Image.new('RGB',(640,360),'blue').save(b,'JPEG')
        self.w=YouTubeWorkflow(engine.db_path,self.root/'assets',self.src,lambda actor:self.channels, None,engine,
                           attribution_links=links, generate=lambda b_,v:b.getvalue(),fetch_reference_cover=lambda u:b.getvalue())
        for channel in self.channels:
            t=self.w.get_channel_template(self.actor,channel['id'])['template']
            t.update(language='en',cover_requirements_template='Faces')
            self.w.save_channel_template(self.actor,channel['id'],t)
        self.cfg=dict(channel_ids=['1','2'],schedule=dict(mode='fixed',times=['08:00']),title_template='{name}',
                      caption_template='{desc}',cover_mode='auto',cooldown_days=7)
        self.t=self.make()
        self.args=dict(version=1,mode='template',operation_id='abc_123456')
    def make(self):
        return db.save(self.w,self.actor,None,None,dict(name='Example',config=self.cfg))['template']
    def count(self,table):
        with self.w.db() as c:
            return c.execute('SELECT count(*) FROM '+table).fetchone()[0]
    def go(self,commit=False,t=None,**kwargs):
        data=dict(self.args,**kwargs)
        return execute(self.w,self.actor,(t or self.t)['id'],data,source=self.src,commit=commit)
    def run_batch(self,**kwargs):
        return self.go(True,preview_hash=self.go(**kwargs)['preview_hash'],**kwargs)
    def one(self):
        self.assertTrue(prepare(self.w,lambda item:self.actor))
        with self.w.db() as c:
            job=c.execute('SELECT * FROM youtube_shorts_job ORDER BY rowid LIMIT 1').fetchone()
            self.assertEqual(job['state'],'queued',job['reason'])
        result=self.w.run_once()
        self.assertTrue(result['claimed'])
    def test_idempotent_and_isolated(self):
        self.assertFalse(self.t['enabled'])
        preview=self.go()
        self.assertEqual(self.count('youtube_shorts_code'),0)
        self.assertEqual(preview['skipped'],1)
        self.assertNotIn('https://example.org',db.dump(preview))
        with self.assertRaises(WorkflowError):
            self.go(True,preview_hash='x')
        batch=self.go(True,preview_hash=preview['preview_hash'])
        again=self.go(True,preview_hash=preview['preview_hash'])
        self.assertEqual(batch['id'],again['id'])
        self.assertEqual(self.count('youtube_shorts_code'),1)
        self.assertEqual(self.go(t=self.make())['skipped'],2)
        self.assertEqual(self.go(mode='material',material_id='106',channel_ids=['1'])['skipped'],1)
        self.assertEqual(self.go(mode='material',material_id='106',channel_ids=['2'])['skipped'],0)
        with self.assertRaises(WorkflowError):
            db.runs(self.w,dict(self.actor,user_id='other'),batch['id'])
        with self.assertRaises(WorkflowError):
            db.save(self.w,self.actor,self.t['id'],'enable',dict(version=3))
    def test_real_prepare_and_code(self):
        batch=self.run_batch()
        self.one()
        with self.w.db() as c:
            rec=dict(c.execute('SELECT * FROM youtube_shorts_code').fetchone())
            ledger=c.execute('SELECT * FROM drama_youtube_publish').fetchone()
            if not ledger:
                self.fail(dict(c.execute('SELECT state,json_extract(body,"$.error") FROM youtube_auto_preparation').fetchone()))
            self.assertEqual(ledger['thumbnail_status'],'skipped')
            self.assertEqual(ledger['production_template'],'shorts_180_v1')
            self.assertEqual(ledger['reviewed_phase'],'upload')
            self.assertEqual(rec['task_id'],ledger['preparation_id'])
            self.assertTrue(ledger['title'].startswith('【'+rec['code']+'】'))
            self.assertEqual(ledger['description_rendered'].splitlines()[0],'🔍 【'+rec['code']+'】')
            self.assertNotIn('http',ledger['description_rendered'])
            self.assertIn('/2284/view?',rec['long_url'])
            q=parse_qs(urlsplit(rec['long_url']).query)
            self.assertEqual(q['af_c_id'],[rec['task_id']])
            self.assertEqual(q['af_channel'],['75'])
            self.assertFalse(reservations(c,'test'))
        self.assertEqual(db.runs(self.w,self.actor,batch['id'])['rows'][0]['status'],'queued')
        with self.assertRaises(WorkflowError):
            route(self.w,self.actor,'POST','/runs/1/retry',dict(task_id=rec['task_id']))
    def test_canonical(self):
        import features
        import features.pipeline_dispatch as dispatch
        if os.environ.get('SHORTS_DISPATCH_ROOT'):
            root=Path(os.environ['SHORTS_DISPATCH_ROOT'])/'features'
            features.__path__.append(str(root))
            # Production runs a separate RPC bundle. Use its own executors and
            # adapters, but always import the bridge under test from this checkout.
            dispatch.__path__.append(str(root/'pipeline_dispatch'))
            if (root/'random_gpu/profiles.py').exists():
                import features.random_gpu as gpu
                gpu.__path__.append(str(root/'random_gpu'))
            else:
                import importlib.util,sys
                module='features.pipeline_dispatch.executors'
                spec=importlib.util.spec_from_file_location(module,root/'pipeline_dispatch/executors.py')
                mod=importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                runtime=patch.dict(sys.modules,{module:mod})
                runtime.start()
                self.addCleanup(runtime.stop)
        try:
            from features.pipeline_dispatch.youtube_native import YouTubeNativeBridge,AdapterError
        except ModuleNotFoundError:
            if os.environ.get('SHORTS_DISPATCH_ROOT'):
                raise
            self.skipTest('requires canonical runtime')
        batch=self.run_batch()
        self.one()
        b=YouTubeNativeBridge(self.w)
        job=dict(id=9,channel='youtube',stage='publish',family='publish',generation=1,source_key='youtube:video:1',source_id='1')
        claim=dict(claim_token='c'*32)
        self.w.channel_directory = Mock()
        b.client = MagicMock()
        owner = self.channels[0]['channel_id']
        item = dict(id=owner, snippet=dict(title='Show 1', customUrl='@show1',
                    thumbnails=dict(high=dict(url='https://yt3.ggpht.com/one'))),
                    brandingSettings=dict(image=dict(bannerExternalUrl='https://yt3.googleusercontent.com/two')))
        response = b.client.session_factory.return_value.__enter__.return_value.get.return_value
        response.status_code = 200
        response.json.return_value = {'items': [item]}
        b.client.refresh_access_token.return_value = 'private-test-value'
        d=b.reserve(job,claim)
        profile = d['request']['shorts_profile']
        self.assertEqual(profile, dict(id=owner, name='Show 1', handle='@show1',
                         avatar='https://yt3.ggpht.com/one', banner='https://yt3.googleusercontent.com/two'))
        self.assertNotIn('private-test-value', json.dumps(d))
        self.assertEqual(b.reserve(job,claim), d)
        b.client.refresh_access_token.assert_called_once()
        task = dict(channel_id=owner, channel_local_id='1', app_id='1479', youtube_account_id='5')
        item['brandingSettings'] = {}
        self.assertEqual(b._shorts_profile(task)['banner'], '')
        item['id'] = self.channels[1]['channel_id']
        self.assertEqual(b._shorts_profile(task), {'error':'identity'})
        response.status_code = 403
        self.assertEqual(b._shorts_profile(task), {'error':'unavailable'})
        # Stop the real node path at the local source checkpoint. No platform
        # operation may occur before the correct profile has been composed.
        if os.environ.get('SHORTS_DISPATCH_ROOT'):
            from features.pipeline_dispatch.executors import NodeExecutors, ExecutionError
            from features.youtube_auto_publish import shorts_profile, shorts_render
            from types import SimpleNamespace
            class StopAtSource(Exception):
                pass
            import sys
            api, context = Mock(), Mock()
            context.checkpoint.side_effect = StopAtSource()
            api.download.side_effect = lambda url,path,**kw: path.write_bytes(b'video')
            node = SimpleNamespace(work_root=self.root, config={'backend':'cpu'},
                                   platform_clients={'youtube_publish':api})
            wrong = dict(d,request=dict(d['request'],shorts_profile=dict(profile,id=item['id'])))
            with self.assertRaisesRegex(ExecutionError, 'profile_identity'):
                NodeExecutors.youtube_publish(node,wrong,d['artifact'],context)
            api.download.assert_not_called()
            with patch.dict(sys.modules,{'features.pipeline_dispatch.youtube_production':Mock()}), \
                    patch.dict(os.environ,PIPELINE_MEDIA_ALLOWED_HOSTS='example.org'), \
                    patch('subprocess.run',return_value=Mock(stdout='{"streams":[{"codec_type":"video"}],"format":{"duration":"200"}}')), \
                    patch.object(shorts_profile,'load_profile',return_value=object()) as load, \
                    patch.object(shorts_render,'render',side_effect=lambda src,dst,**kw:dst.write_bytes(b'render')) as render, \
                    patch.object(shorts_render,'probe',return_value=dict(width=720,height=1280,duration_ms=179800)):
                with self.assertRaises(StopAtSource):
                    NodeExecutors.youtube_publish(node,d,d['artifact'],context)
                load.assert_called_once_with(owner,profile,context.check)
                self.assertIs(render.call_args.kwargs['profile'],load.return_value)
                self.assertEqual(render.call_args.kwargs['channel_id'],owner)
                source=context.checkpoint.call_args.args[1]
                self.assertEqual(source['production']['profile_sha256'],hashlib.sha256(json.dumps(profile,sort_keys=True).encode()).hexdigest())
                context.operation.assert_not_called()
        self.assertNotIn('approved_cover',d['request'])
        prod=d['request']['production']
        self.assertEqual(prod['code'],batch['rows'][0]['code'])
        receipt=dict(url=d['artifact']['url'],sha256='a'*64,size=500,duration_ms=180001,width=720,height=1280,
                     production=dict(prod,sha256='b'*64,size=600))
        with self.assertRaisesRegex(AdapterError, 'profile_mismatch'):
            b.checkpoint(job,claim,'youtube_source',dict(receipt,duration_ms=179800))
        receipt['production']['profile_sha256'] = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
        with self.assertRaises(AdapterError):
            b.checkpoint(job,claim,'youtube_source',receipt)
        receipt['duration_ms']=179800
        with self.assertRaises(AdapterError):
            b.checkpoint(job,claim,'youtube_source',dict(receipt,production=dict(receipt['production'],code='!')))
        self.assertTrue(b.checkpoint(job,claim,'youtube_source',receipt)['accepted'])
        self.w.channel_directory=Mock()
        self.w.channel_directory.repository.credential.return_value.scopes=['youtube.force-ssl','youtube']
        b.client=Mock()
        def begin(name,**details):
            return b.begin_operation(job,claim,dict(operation=name,details=details,account_resource=d['account_resource'],
                    operation_id='operation_'+name,request_sha256='a'*64))
        begin('youtube_begin_resumable',title=d['request']['title'],description=d['request']['description'],
              privacy_status='private',size=500)
        b.checkpoint(job,claim,'youtube_session',dict(session_uri='https://www.googleapis.com/mock',size=500))
        info=dict(video_id='TEST1234567')
        b.checkpoint(job,claim,'youtube_upload',dict(info,state='submitted'))
        with self.assertRaises(AdapterError):
            begin('youtube_visibility',**info,publish_at='')
        b.checkpoint(job,claim,'youtube_processing',dict(info,state='succeeded',visibility='private'))
        begin('youtube_visibility',**info,publish_at='')
        b.checkpoint(job,claim,'youtube_visibility',dict(info,confirmed=dict(state='succeeded',visibility='public'),publish_at=''))
        self.assertEqual(db.runs(self.w,self.actor,batch['id'])['published'],1)

    def test_inventory_serial(self):
        db.inventory(self.w,self.actor,1,dict(material_ids=['101','102']))
        self.assertEqual(self.go(mode='pool')['skipped'],0)
        self.run_batch(mode='serial',material_ids=['101','102'],content_id='abc1234567')
        with self.w.db(True) as c:
            self.assertTrue(continuation(c,self.t,'1',iso(utc()+timedelta(hours=4))))
            self.assertEqual(c.execute('SELECT state FROM youtube_shorts_job WHERE episode=2').fetchone()[0],'waiting')
        self.assertEqual(self.count('youtube_shorts_code'),2)
        self.assertEqual(db.inventory(self.w,self.actor,1)['items'][1]['status'],'reserved')
    def test_draft_auto_disabled(self):
        plan(self.w,lambda item:self.actor,utc())
        self.assertEqual(self.count('youtube_shorts_run'),0)
        t=db.save(self.w,self.actor,1,'enable',dict(version=1))['template']
        now=utc()
        for kind in ('fixed','random'):
            t['config']['schedule'].update(mode=kind,daily_count=4)
            self.assertEqual(list(upcoming(t,'1',now)),list(upcoming(t,'1',now)))
    def test_scheduled_slot_and_preview(self):
        self.assertEqual(len(route(self.w,self.actor,'GET','/channels',None)['channels']),2)
        db.save(self.w,self.actor,1,'enable',dict(version=1))
        with patch('features.youtube_auto_publish.shorts_worker.source_for',return_value=self.src):
            plan(self.w,lambda _:self.actor,utc())
            plan(self.w,lambda _:self.actor,utc())
        self.assertEqual(self.count('youtube_shorts_run'),1)
        self.assertEqual(self.count('youtube_shorts_slot'),2)
        self.assertEqual(self.count('youtube_channel_pool_slot'),1)
        self.assertEqual(self.count('youtube_shorts_job'),1)
        self.one()
        self.assertEqual(self.count('drama_youtube_publish'),1)

    def test_skip_existing_pool_slot(self):
        self.cfg['schedule']['times']=['08:00','18:00']
        self.cfg['channel_ids']=['1']
        t=self.make()
        t=db.save(self.w,self.actor,t['id'],'enable',dict(version=1))['template']
        now=utc()
        first,second=list(upcoming(t,'1',now))
        with self.w.db(True) as c:
            c.execute('INSERT INTO youtube_channel_pool_slot(tenant,channel_id,at_utc) VALUES(?,?,?)',
                      ('test',self.channels[0]['channel_id'],first))
        with patch('features.youtube_auto_publish.shorts_worker.source_for',return_value=self.src):
            plan(self.w,lambda _:self.actor,now)
        with self.w.db() as c:
            self.assertEqual(c.execute('SELECT scheduled_at FROM youtube_shorts_job').fetchone()[0],second)

    def test_schedule_and_cancel(self):
        later=iso(utc()+timedelta(hours=8))
        rows=self.run_batch(mode='serial',material_ids=['110','111','112'],content_id='abc1234567',publish_at=later)['rows']
        self.one()
        newer=iso(utc()+timedelta(hours=9))
        self.w.schedule(self.actor,rows[0]['task_id'],dict(action='reschedule',operation_id='newer_aaaaaaaaaa',schedule_version=0,publish_at=newer))
        with self.w.db() as c:
            self.assertEqual(c.execute('SELECT at_utc FROM youtube_channel_pool_slot').fetchone()[0],newer)
        self.w.schedule(self.actor,rows[0]['task_id'],dict(action='cancel',operation_id='cancel_aaaaaaaaaa',schedule_version=1))
        self.assertEqual(self.count('youtube_channel_pool_slot'),0)
        self.assertEqual([r['status'] for r in db.runs(self.w,self.actor,1)['rows']],['cancelled']*3)
        self.assertEqual(self.go(mode='material',material_id='111',channel_ids=['2'])['skipped'],0)

    def test_expired_retry_and_release(self):
        slot=iso(utc()+timedelta(minutes=2))
        rows=self.run_batch(mode='serial',material_ids=['101','102','103'],content_id='abc1234567',publish_at=slot)['rows']
        task=rows[0]['task_id']
        with self.w.db(True) as c:
            c.execute("UPDATE youtube_shorts_job SET scheduled_at='2001-01-01T00:00:00Z',state='failed' WHERE task_id=?",(task,))
            c.execute("UPDATE youtube_channel_pool_slot SET at_utc='2001-01-01T00:00:00Z'")
        with self.assertRaises(WorkflowError):
            route(self.w,self.actor,'POST','/runs/1/retry',dict(task_id=task))
        route(self.w,self.actor,'POST','/runs/1/retry',dict(task_id=task,publish_at=slot))
        self.one()
        route(self.w,self.actor,'POST','/runs/1/release',dict(task_id=rows[1]['task_id']))
        self.assertEqual([r['status'] for r in db.runs(self.w,self.actor,1)['rows']],['queued','cancelled','cancelled'])

    def test_review(self):
        self.cfg['cover_mode']='review'
        self.t=self.make()
        self.run_batch(mode='drama',content_ids=['abc1234567'])
        self.one()
        with self.w.db() as c:
            self.assertEqual(c.execute("SELECT state FROM youtube_auto_preparation").fetchone()[0],'review')
        self.assertEqual(self.count('drama_youtube_publish'),0)
    def test_changed_source_and_retry(self):
        row=self.run_batch()['rows'][0]
        with patch.object(self.src,'get',return_value=dict(self.src.get('101'),url='changed')):
            prepare(self.w,lambda _:self.actor)
        self.assertEqual(self.count('youtube_auto_preparation'),0)
        route(self.w,self.actor,'POST','/runs/1/retry',dict(task_id=row['task_id']))
        self.one()
        self.assertEqual(self.count('youtube_shorts_code'),1)
    def test_cannot_claim_automatic_from_normal_form(self):
        with self.assertRaises(WorkflowError):
            self.w.create_task(self.actor,dict(operation_id='test-untrusted-1234',channel_id='1',material_id='101',
                    title_template='title',description_template='description',cover_source='auto',shorts=dict(code='ABCD')))
