"""Offline regression using X's own disposable fixtures. Never contact a publisher."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0,str(Path.cwd()))
from scripts import test_x_video_publish_core as fixtures
from features.x_posts import service as posts
from features.x_video_publish.service import PublishingService
from features.x_video_publish.core import product_caption
from features.pipeline_dispatch.x_native import XNativeBridge


class Product(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.PersonalPublishTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.materials['501'].update(source_provider='moboreels',content_id='173651322')
        self.f.materials['502'].update(tag='Moboreels',content_id='173651322')

    def test_routing(self):
        for source in ('manual','excel','pool'):
            for supplied in ('', 'Check {url}', '{{m_url}}', 'Only {name}'):
                preview=self.f.preview([dict(account_id='1',material_id='501',caption=supplied),
                                        dict(account_id='2',material_id='502',caption='{url}')],source=source)
                first,other=preview['rows']
                self.assertTrue(first['valid'],first)
                self.assertEqual(first['source_snapshot']['source_provider'],'moboreels')
                self.assertEqual('{{m_url}}' in first['caption'],supplied!='Only {name}')
                self.assertEqual('/m/preview' in first['rendered_caption'],supplied!='Only {name}')
                self.assertNotIn('{url}',first['caption'])
                self.assertEqual(other['caption'],'{url}')
                self.assertNotIn('/m/',other['rendered_caption'])

    def test_freeze_and_dispatch(self):
        candidate=fixtures.material_candidate({'source_date':'2026-01-01'},1,'501')
        candidate.update(source_provider='moboreels',content_id='173651322')
        self.f.materials['501'].update(drama_name=candidate['drama_name'],
                                        drama_description=candidate['description'])
        preview=self.f.preview([dict(account_id='1',material_id='501',caption='Watch {url} {name}')])
        task=self.f.commit(preview)['tasks'][0]
        run=self.f.legacy.get_manual_run(task['manual_run_id'])
        self.assertEqual(run['body_template'],'Watch {{m_url}} {name}')
        candidate['source_date']=run['source_date']
        q=self.f.legacy.create_manual_plan(run['id'],[candidate])['queues'][0]
        q=self.f.legacy.get_queue(q['id'])
        self.assertEqual(q['body_template'],run['body_template'])
        q.update(preflight_duration=42)
        destination='https://ai.yingliangads.com/m/example_test_link'
        bridge=SimpleNamespace(r=SimpleNamespace(POST_DB_PATH=self.f.path,
                                                 preflight_post_storage_request=Mock()),
                               store=self.f.legacy)
        log=self.f.legacy.reserve_log(q['id'])
        with patch('features.x_posts.moboreels.assert_queue_publishable'), \
                patch('features.x_posts.moboreels.resolve_x_url',return_value=destination) as provider, \
                patch.object(posts,'_build_short_url',side_effect=AssertionError('allocated DW')), \
                patch.object(posts,'write_short_redirect',side_effect=AssertionError('wrote DW')), \
                patch.dict(os.environ,X_POST_ATTRIBUTION_V2_ENABLED='0'):
            result=XNativeBridge._links(bridge,q,log)
            self.assertEqual(result['short_url'],destination)
            self.assertIn(destination,result['post_text'])
            self.assertNotIn('dramawave',result['post_text'].lower())
            self.assertEqual(result,XNativeBridge._links(bridge,q,result))
            provider.assert_called_once()

    def test_source(self):
        from features.x_video_publish.sources import SourceRepository
        repo=SourceRepository(SimpleNamespace(schema='offline'))
        for product,app in (('MoboShort',0), ('moboreels',0), ('社媒moboreel',0), ('',2373)):
            raw=dict(material_id='501',product=product,source_app_id=app,material_type=2,
                     material_is_deleted=0, material_url='https://example.test/media.mp4',
                     material_name='sample',material_language='en',content_id='173651322',
                     source_tag_name='Drama',video_duration=60)
            meta=dict(language='en',drama_name='Drama',description='Test',labels=['Different tag'],
                      series_code='173651322')
            with patch('features.x_posts.moboreels.story_metadata',return_value=meta):
                resolved=repo._resolve_rows(['501'],[raw],mappings=([],[]))
            self.assertEqual(resolved['items']['501']['source_provider'],'moboreels')
            self.assertEqual(resolved['items']['501']['tag'],'Different tag')

    def test_v1(self):
        candidate=fixtures.material_candidate({'source_date':'2026-01-01'},1,'501')
        candidate.update(source_provider='moboreels',content_id='173651322',body_template='{{drama_name}} {{desc}} Go {{url}}')
        row=self.f.legacy._queue_payload(candidate,run_date='2026-01-02',candidate_rank=1,require_compliance=True)
        self.assertEqual(row['body_template'],'{{drama_name}} {{desc}} Go {{m_url}}')
        self.assertEqual(candidate['body_template'],'{{drama_name}} {{desc}} Go {{url}}')

    def test_mixed(self):
        source=Mock()
        source.resolve.side_effect=lambda mids,**kw:dict(items={mid:self.f.materials[mid] for mid in mids})
        service=SimpleNamespace(source=source)
        rows=[dict(material_id=mid,caption=copy) for mid in ('501','502') for copy in ('{url}','{{m_url}}')]
        result=PublishingService._resolve_rows(service,fixtures.ACTOR,rows)
        self.assertEqual(set(result['items']),{'501'})
        self.assertEqual(result['errors']['502']['code'],'material_provider_conflict')

    def test_stale(self):
        preview=self.f.preview([dict(account_id='1',material_id='501',caption='Watch {url}')])
        self.f.materials['501']['content_id']='999999999'
        with self.assertRaises(posts.XPostError):
            self.f.commit(preview)

    def test_separate(self):
        self.assertEqual(product_caption('{url}',{'tag':'Moboreels','content_id':'173651322'}),'{url}')
        self.assertEqual(product_caption('{{m_url}}',self.f.materials['501']),'{{m_url}}')
        self.assertEqual(product_caption('{url} {url}',self.f.materials['501']),'{{m_url}} {{m_url}}')


if __name__=='__main__':
    unittest.main()
