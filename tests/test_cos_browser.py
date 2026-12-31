import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import sys

from features.ai_video_editing import cos_browser as browser, output_storage
from features.ai_video_editing.cloud_uploads import CloudUploads, PREFIX

ROOT = Path(__file__).resolve().parents[1]
BUCKET = 'ads-ai-1306474899'
REGION = 'ap-hongkong'
HOST = 'ads-ai.yingliang.tech'
ORIGIN = BUCKET + '.cos.' + REGION + '.myqcloud.com'


class PreviewLinks(unittest.TestCase):
    def test_artifact_public_and_signed_paths_use_host_before_signing(self):
        spec = importlib.util.spec_from_file_location('publisher', ROOT / 'ops/cos-preview/publish_codex_artifact.py')
        pub = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pub)
        env = dict(COS_BUCKET=BUCKET, COS_REGION=REGION, COS_DOMAIN=ORIGIN, COS_SECRET_ID='id', COS_SECRET_KEY='fixture')
        self.assertEqual(pub.cos_url(env, 'folder/page.html'), 'https://' + HOST + '/folder/page.html')
        self.assertEqual(pub.cos_url(dict(env, COS_DOMAIN='configured.example'), 'a'), 'https://configured.example/a')
        sdk = Mock()
        with patch.dict(sys.modules, {'qcloud_cos': sdk}), patch.object(pub, 'prepare_urllib3_six_compat'):
            pub.preview_url(env, 'folder/preview.mp4', 450)
            config = sdk.CosConfig.call_args.kwargs
            self.assertEqual((config['Domain'], config['SignHost'], config['Scheme']), (HOST, True, 'https'))
            args = sdk.CosS3Client.return_value.get_presigned_url.call_args.kwargs
            self.assertEqual((args['Key'], args['Method'], args['Expired']), ('folder/preview.mp4', 'GET', 450))
            self.assertEqual(args['Params'], {'response-content-disposition': 'inline', 'response-content-type': 'video/mp4'})
            with self.assertRaises(ValueError):
                pub.preview_url(env, 'folder/preview.mp4', 0)
        self.assertIsNone(browser.preview_client('other', REGION, 'id', 'test'))
        self.assertEqual(browser.public_host('other', REGION, 'stored.example'), 'stored.example')

    def test_user_routes_keep_downloads_and_workers_on_storage_origin(self):
        from features.ai_video_editing.http_api import Handler
        v, c = Mock(), Mock()
        c.get_presigned_url.return_value = 'https://' + ORIGIN + '/file'
        v.get_presigned_url.return_value = 'https://' + HOST + '/file'
        cloud = object.__new__(CloudUploads)
        cloud.bucket, cloud.client, cloud.viewer = BUCKET, c, v
        asset = dict(_cos=dict(bucket=BUCKET, key=PREFIX+'sample/source.mp4'), name='原片.mp4')
        rt = SimpleNamespace(cloud=cloud, asset=Mock(return_value=asset),
                             list_records=Mock(return_value={'item': {'status': 'completed', 'name': '成片'}}))
        h = Mock(runtime=rt, command='GET')
        path = '/assets/aa_' + 'b'*32 + '/media'
        actor = {'user_id': 'test'}
        Handler.user_route(h, path, {}, actor)
        h.send_header.assert_any_call('Location', 'https://' + HOST + '/file')
        rt.asset.assert_called_once_with('aa_' + 'b'*32, actor)
        self.assertEqual(v.get_presigned_url.call_args.kwargs['Expired'], 3600)
        h.command = 'HEAD'
        Handler.user_route(h, path, {}, actor)
        self.assertEqual(v.get_presigned_url.call_args.kwargs['Method'], 'HEAD')
        self.assertIn(ORIGIN, cloud.location(asset)['url'])
        tid = 'at_' + 'f'*32
        task = '/tasks/' + tid + '/media'
        key = output_storage.object_key(tid, 'a'*64)
        short = output_storage.object_key(tid, 'b'*64)
        meta = dict(_cos=dict(bucket=BUCKET, key=key), sha256='a'*64,
                    _cos_preview=dict(bucket=BUCKET, key=short, sha256='b'*64))
        with patch.object(output_storage, 'record', return_value=meta):
            h.command = 'GET'
            Handler.user_route(h, task, {}, actor)
            self.assertEqual(v.get_presigned_url.call_args.kwargs['Key'], short)
            Handler.user_route(h, task, {'quality': ['original']}, actor)
            self.assertEqual(v.get_presigned_url.call_args.kwargs['Key'], key)
            self.assertIn(ORIGIN, output_storage.location(rt, tid)['url'])
            self.assertEqual(c.get_presigned_url.call_args.kwargs['Params'], {})
            for media in (task, path):
                h.send_header.reset_mock()
                Handler.user_route(h, media, {'download': ['1']}, actor)
                h.send_header.assert_any_call('Location', 'https://' + ORIGIN + '/file')
                params = c.get_presigned_url.call_args.kwargs['Params']
                self.assertTrue(params['response-content-disposition'].startswith('attachment; filename*='))
