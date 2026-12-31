"""Exercise both inputs and delivery against isolated video-editing ledgers."""
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from features.video_editing import social, VideoEditingError
from features.video_editing.material_source import MaterialSourceWorker
from features.video_editing.recipe import recipe_fingerprint
from features.video_editing.service import Service
from features.video_editing.store import Store, owner
from features.video_editing.uploads import Uploads
from features.video_editing.worker import Dispatcher
from tests.test_video_editing_material_source import ACTOR, ARTIFACT, Catalog, Cos, Http, NotFound

INTRO = 'va_'+'a'*32
BODY = 'va_'+'b'*32
OTHER = dict(ACTOR, user_id='other')
DW = dict(app_id='1479', title='Drama', content_id='D123', series_code='320', country='US', language='en')
META = dict(width=720, height=1280, duration_ms=2000, has_audio=True)


class SocialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, VIDEO_EDITING_MATERIAL_COS_BUCKET='public-12345',
            VIDEO_EDITING_MATERIAL_COS_REGION='ap-hongkong',
            VIDEO_EDITING_MATERIAL_COS_DOMAIN='public-12345.cos.ap-hongkong.myqcloud.com',
            COS_LEGACY_BUCKET_DOMAINS='{"old-12345":"old-12345.cos.ap-hongkong.myqcloud.com"}')
        env.start()
        self.addCleanup(env.stop)
        self.store = Store(os.path.join(self.tmp.name,'editor.sqlite3'))
        self.cos = Cos()
        self.service = Service(self.store,Uploads(self.store,self.cos,'private-12345','ap-hongkong'),
            Mock(AD_MATERIAL_SOURCE_API_URL='https://aa.yingliangads.com/api/material/source',
                 AD_MATERIAL_SOURCE_API_TOKEN='fixture'))
        self.service.catalog = Mock()
        self.service.catalog.variant.return_value = DW
        self.material = self.service.material_source
        self.material.catalog = Catalog()
        self.material.catalog.database='fixture'
        self.material.cos=self.cos
        self.material.http=Http()
        self.worker = MaterialSourceWorker(self.material, social=True)
        self.data = dict(operation_id='social_fixture_1', intro_id=INTRO, body_id=BODY,
                         auto_ingest=True, product='dramawave', content_id='D123')
        with self.store.transaction() as db:
            for sid, kind, actor in [(INTRO,'preroll',OTHER),(BODY,'social_body',ACTOR)]:
                key='video-editing/v1/sources/'+sid+'/source'
                d=dict(identity=dict(bucket='private-12345',key=key,sha256=sid[-1]*64,etag='123',size_bytes=128),
                       library_kind=kind, url='https://example.test/'+sid, metadata=dict(META))
                self.store.insert('source',dict(id=sid,kind='asset',owner=owner(actor),name=kind+'.mp4',
                                               status='ready', data=d),db)

    def finish(self, task):
        row=self.store.get('task',task['id'])
        Dispatcher(self.service).accept(row,dict(status='completed',result=dict(job_id=row['id'],
            operation='render',task_type='video_editing_v1',artifact=ARTIFACT,
            recipe_sha256=recipe_fingerprint(row['data']['payload']['recipe'],operation='render'))))

    def test_local_two_clips_and_durable_auto_delivery(self):
        self.assertEqual(social.intros(self.service,ACTOR,'',0)['total'],1)
        task=social.render(self.service,ACTOR,self.data)
        recipe=self.store.get('task',task['id'])['data']['payload']['recipe']
        self.assertEqual([c['source_id'] for c in recipe['clips']],[INTRO,BODY])
        self.assertEqual([c['end_ms'] for c in recipe['clips']],[2000,2000])
        self.assertTrue(all(c['start_ms']==0 and not c['mute'] and c['transition']=='cut' for c in recipe['clips']))
        self.assertFalse(self.worker.tick())
        self.finish(task)
        self.assertTrue(self.worker.tick())
        self.assertEqual(social.render(self.service,ACTOR,self.data)['id'],task['id'])
        self.assertTrue(self.worker.tick())
        req=self.material.http.post_calls[0][1]['json']
        self.assertEqual((req['app_id'],req['content_id'],req['initiator']),(3214,'D123',777))
        self.assertEqual(self.store.get('material_upload',task['output_id'])['status'],'verifying')
        self.material.catalog.rows=[dict(req,product='Drama-社媒专用素材',type=2,data_source_id='D123',id=456789,is_delete=0)]
        self.worker.tick()
        self.assertEqual(self.material.for_task(self.store.get('task',task['id']))['material_id'],'456789')
        self.assertFalse(self.worker.tick())
        self.assertEqual(len(self.material.http.post_calls),1)
        self.assertEqual(self.material.catalog.person_calls,1)
        with self.assertRaises(VideoEditingError):
            social.render(self.service,ACTOR,dict(self.data,auto_ingest=False))

    @patch('features.video_editing.social.macro_client.lookup_story', return_value={'lang_id':9,'story_name':'Title'})
    def test_mobo_manual_target_frozen_and_no_automatic_intake(self,_):
        task=social.render(self.service,ACTOR,dict(self.data,auto_ingest=False,product='moboreels',content_id='152'))
        self.finish(task)
        self.assertFalse(self.worker.tick())
        self.material.enqueue(task['id'],ACTOR,dict(app_id='1479',content_id='other'))
        self.worker.tick()
        req=self.material.http.post_calls[0][1]['json']
        self.assertEqual((req['app_id'],req['content_id'],req['language'],req['country']),(3642,'152','ja','JP'))
        self.material.catalog.rows=[dict(req,product='社媒moboreel',type=2,data_source_id='152',id=456789,is_delete=0)]
        self.worker.tick()
        self.assertEqual(self.material.for_task(self.store.get('task',task['id']))['material_id'],'456789')

    def test_private_body_and_unbound_preroll_uploads(self):
        for kind in ('preroll','social_body'):
            self.cos.create_multipart_upload=Mock(return_value={'UploadId':'direct'})
            up=self.service.uploads.create(dict(library_kind=kind,operation_id=kind+'_operation',
                size_bytes=100,name='a.mp4',content_type='video/mp4'),ACTOR)
            self.assertEqual(up['data']['series_code'],'')
        self.assertEqual(self.service.assets(OTHER,library_kind='social_body')['total'],0)
        self.assertEqual(self.service.assets(ACTOR)['total'],0)
        with self.assertRaises(VideoEditingError):
            self.service.source(BODY,OTHER)
        with self.assertRaises(VideoEditingError):
            social.render(self.service,OTHER,self.data)

    @patch('features.video_editing.social.probe_identity',return_value={'size_bytes':128,'etag':'abc'})
    def test_id_import_reuse_recheck_and_no_client_url(self,head):
        row=dict(name='Main',url='http://old-12345.cos.ap-hongkong.myqcloud.com/path/main.mp4',
                 product='Drama-社媒专用素材',data_source_id='D123',language='en')
        self.material.catalog.query=Mock(return_value=[row])
        def get(**kwargs):
            if not self.cos.copy_calls:raise NotFound()
            return {'content-length':'128','etag':'copy',**self.cos.copy_calls[0]['Metadata']}
        self.cos.head_object=get
        first=social.import_material(self.service,ACTOR,'123456')
        second=social.import_material(self.service,ACTOR,'123456')
        self.assertEqual(first['probe_task_id'],second['probe_task_id'])
        self.assertNotIn('old-12345',json.dumps(first))
        self.assertEqual(self.cos.copy_calls[0]['ACL'],'private')
        self.assertEqual(self.cos.copy_calls[0]['CopySourceIfMatch'],'"abc"')
        self.assertEqual(len(self.cos.copy_calls),1)
        sid=first['id']
        with self.store.transaction() as db:
            d=self.store.get('source',sid,db)['data']
            d['identity']['sha256']='f'*64
            d['metadata']=META
            self.store.update('source',sid,dict(status='ready',data=d),db)
        req=dict(self.data,body_id=sid,content_id='swap')
        with self.assertRaises(VideoEditingError):social.render(self.service,ACTOR,req)
        task=social.render(self.service,ACTOR,dict(self.data,body_id=sid))
        self.assertEqual(task['social']['material_id'],'123456')
        row['url']='https://localhost/private'
        with self.assertRaises(VideoEditingError):social.import_material(self.service,ACTOR,'123456')
        with self.assertRaises(VideoEditingError):social.import_material(self.service,ACTOR,'12 OR 1=1')
        self.assertNotIn('localhost',str(head.call_args_list))

    def test_previous_bucket_and_shared_material_are_not_retagged(self):
        with self.store.transaction() as db:
            data=self.store.get('source',INTRO,db)['data']
            data.update(library_kind='material',series_code='123')
            data['identity']['bucket']='old-12345'
            self.store.update('source',INTRO,dict(data=data,name='SQ前贴.mp4'),db)
        self.assertEqual(social.intros(self.service,ACTOR,'SQ',0)['total'],1)
        with patch.object(social,'private_copy',return_value=dict(data['identity'],bucket='private-12345')) as cp:
            task=social.render(self.service,ACTOR,self.data)
            cp.assert_called_once()
        self.assertEqual(task['series_code'],'320')
        self.assertEqual(self.store.get('source',INTRO)['series_code'],'123')
