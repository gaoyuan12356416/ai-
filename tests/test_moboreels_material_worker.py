"""Provider/worker contract tests without any real account or remote writes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from features.moboreels_library.material_jobs import MaterialJobs
from features.moboreels_library.material_download import TransferInterrupted
from features.moboreels_library.material_ratio import asset_ratio, ratio_counts, select_assets
from features.moboreels_library.material_provider import (
    LoginNeeded, MoboBoost, ProviderError, RateLimited, Unavailable,
)
from features.moboreels_library.material_worker import Importer
from features.moboreels_library.settings import Settings

DRAMA = {'story_id': '210046322', 'lang_id': 3, 'story_name': 'Fixture'}
ACTOR = {'user_id': 'operator', 'tenant_key': 'tenant', 'name': 'Operator'}
ROW = dict(agencyName='MoboReels', agencyId=1, language=3, seriesId='210046322',
           projectType=2, core='mobo', hasAssetInfo=True)
ASSET = dict(id='99', assetName='v.mp4', assetId='90123', assetGuid='source-v1', assetUrl=None)


class SourceTests(TestCase):
    def setUp(self):
        self.provider = MoboBoost()
        self.addCleanup(self.provider.session.close)
        self.run_info = dict(DRAMA, id='r')

    def test_product_and_language_match_on_second_page_and_fresh_url(self):
        api = self.provider._request = Mock(side_effect=[
            dict(totalCount=3, list=[dict(ROW, agencyName='MiniDrama'), dict(ROW, language=4)]),
            dict(totalCount=3, list=[ROW]),
            dict(assetList=[ASSET]),
            dict(id='99', assetUrl='https://asset-video.cdreader.com/test.mp4?temp=1'),
            dict(id='98', assetUrl='https://asset-video.cdreader.com/wrong.mp4')])
        rows = self.provider.list_assets(self.run_info)
        self.assertEqual(rows, [dict(id='99', name='v.mp4', asset_id='90123', guid='source-v1')])
        item = dict(asset=rows[0], run=self.run_info)
        self.assertTrue(self.provider.resolve(item).endswith('temp=1'))
        self.assertEqual(api.call_args_list[1].args[1]['pageIndex'], 2)
        self.assertEqual(api.call_args_list[3].args[1], dict(
            id='99', agencyId=1, seriesId=210046322, language=3, projectType=2, core='mobo'))
        with self.assertRaises(ProviderError):
            self.provider.resolve(item)

    def test_ambiguous_unavailable_empty_and_incomplete(self):
        for rows in ([ROW, ROW], [dict(ROW, agencyName='MiniDrama')], [dict(ROW, hasAssetInfo=False)]):
            self.provider._request = Mock(return_value=dict(list=rows, totalCount=len(rows)))
            with self.assertRaises(Unavailable):
                self.provider.list_assets(self.run_info)
        for second in (dict(assetList=None), {}, dict(assetList=[ASSET], hasMore=True)):
            self.provider._request = Mock(side_effect=[dict(list=[ROW], totalCount=1), second])
            with self.assertRaises(ProviderError):
                self.provider.list_assets(self.run_info)
        self.provider._request = Mock(side_effect=[dict(list=[ROW], totalCount=1), dict(assetList=[])])
        self.assertEqual(self.provider.list_assets(self.run_info), [])

    def test_rate_limit_backs_off_and_does_not_relogin(self):
        self.provider.session.headers['Authorization'] = 'fixture'
        self.provider._send = Mock(return_value={'code': 429})
        for _ in range(2):
            with self.assertRaises(RateLimited):
                self.provider._request('getasseturl', {})
        self.provider._send.assert_called_once()

    def test_address_backoff_honors_server_and_allows_listing_while_waiting(self):
        self.provider.session.headers['Authorization'] = 'fixture'
        self.provider._send = Mock(side_effect=[dict(code=429, _retry=180),
            dict(code=200, data={'list': []}), dict(code=429), dict(code=200, data={'id':'99'})])
        with patch('features.moboreels_library.material_provider.time.monotonic') as clock:
            clock.return_value = 1000.
            with self.assertRaises(RateLimited) as limit:
                self.provider._request('getasseturl', {})
            self.assertEqual(limit.exception.delay, 180)
            self.assertFalse(self.provider.can_download())
            self.assertTrue(self.provider.can_list())
            self.assertEqual(self.provider._request('getlistpc', {}), {'list': []})
            clock.return_value = 1181.
            with self.assertRaises(RateLimited) as limit:
                self.provider._request('getasseturl', {})
            self.assertEqual(limit.exception.delay, 190)
            clock.return_value = 1373.
            self.assertTrue(self.provider.can_download())
            self.provider._request('getasseturl', {})
            self.assertEqual(self.provider.asset_backoff, 0)

    def test_ratio_tokens_are_not_arbitrary_numbers_in_the_title(self):
        self.assertEqual(asset_ratio('916-story-$XEY60166$45$#5830572#自动化扩尺寸-IAP.mp4'), '4:5')
        self.assertEqual(asset_ratio('45-EN-$XEY60166$916$#4892329#IAP.mp4'), '9:16')
        self.assertEqual(asset_ratio('episode-916-$XEY450916$11$#45916#.mp4'), 'other')
        self.assertEqual(asset_ratio('other-916.mp4'), 'other')
        items = [dict(name='v$916$#1#'),dict(name='x$45$#2#'),dict(name='other')]
        self.assertEqual(ratio_counts(items), {'all':3, '9:16':1, '4:5':1, 'other':1})
        self.assertEqual(select_assets(items, 'other'), items[-1:])
        with self.assertRaises(ValueError):
            select_assets(items, 'invalid')

    def test_reauthenticate_once_and_reject_unknown_account(self):
        with patch.object(Path, 'read_text', return_value='{"email":"sample","password":"test"}'):
            self.provider.session.headers['Authorization'] = 'fixture'
            self.provider._send = Mock(side_effect=[dict(code=401),
                dict(statusCode='1', accessToken='test', account='sample'), dict(code=200, data={'list': []})])
            self.assertEqual(self.provider._request('getlistpc', {}), {'list': []})
            self.provider._send = Mock(return_value=dict(statusCode='1', account='wrong', accessToken='test'))
            with self.assertRaises(LoginNeeded):
                self.provider._login()

    def test_company_login_failure_holds_only_one_provider_session(self):
        self.provider._login = Mock(side_effect=LoginNeeded('需验证'))
        for _ in range(3):
            with self.assertRaises(LoginNeeded):
                self.provider._request('getlistpc', {})
        self.provider._login.assert_called_once()


class WorkerTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.jobs = MaterialJobs(Settings(Path(tmp.name), 'co', 'x', 'x', 'x', 'x'))
        self.provider = Mock()
        self.provider.list_assets.return_value = [dict(id='10', name='clip.mp4', guid='v1')]
        self.io = Mock()
        self.io.initiator.return_value = 100
        self.io.request.return_value = dict(content_sign='a' * 64)
        self.io.formal.return_value = ('', '', '')
        self.worker = Importer(self.jobs, self.provider, self.io)
        self.jobs.start(DRAMA, ACTOR)
        self.worker.list_run(self.jobs.claim_run())
        fake = patch('features.moboreels_library.material_worker.download',
                     return_value=(Path(tmp.name) / 'fixture.mp4', 'b' * 64, 1000))
        self.download = fake.start()
        self.addCleanup(fake.stop)

    def last(self):
        return self.jobs.latest('210046322', 3)

    def test_real_queue_receipt_and_incremental_replay(self):
        self.io.submit.return_value = ('accepted', '321', '')
        self.worker.process(self.jobs.claim_item())
        self.assertEqual(self.last()['checking'], 1)
        self.io.formal.return_value = ('123', '321', '')
        self.worker.process(self.jobs.claim_item(only_checking=True))
        self.io.formal.assert_called_with(self.io.request.return_value, '321', existing=False)
        self.assertEqual(self.last()['items'][0]['material_id'], '123')
        self.jobs.start(DRAMA, ACTOR)
        self.worker.list_run(self.jobs.claim_run())
        self.assertEqual(self.last()['skipped'], 1)
        self.assertIsNone(self.jobs.claim_item())
        self.io.submit.assert_called_once()
        self.download.assert_called_once()

    def test_picked_run_only_imports_the_requested_asset_and_keeps_its_receipt(self):
        self.jobs.failed(self.jobs.claim_item(), 'fixture')
        self.provider.list_assets.reset_mock()
        selected = dict(id='11', guid='v2', name='chosen$916$#11.mp4')
        self.jobs.start_picked(DRAMA, ACTOR, [selected], {'all': 50, '9:16': 26})
        self.assertIsNone(self.jobs.claim_run())
        self.io.submit.return_value = ('accepted', '777', '')
        self.worker.process(self.jobs.claim_item())
        self.assertEqual(self.download.call_args.args[1]['asset'], selected)
        self.io.ensure_file.assert_called_once()
        self.io.submit.assert_called_once()
        self.io.formal.return_value = ('678', '777', '')
        self.worker.process(self.jobs.claim_item(only_checking=True))
        self.assertEqual(self.last()['items'][0]['material_id'], '678')
        self.jobs.start_picked(DRAMA, ACTOR, [selected], {'all': 50})
        self.assertEqual(self.last()['skipped'], 1)
        self.assertIsNone(self.jobs.claim_item())
        self.provider.list_assets.assert_not_called()
        self.download.assert_called_once()
        self.io.submit.assert_called_once()

    def test_filter_before_signing_and_deduplicate_across_selections(self):
        drama = dict(DRAMA, story_id='73183322')
        self.jobs.failed(self.jobs.claim_item(), 'fixture')
        self.provider.list_assets.return_value = [
            dict(id=str(i), name='EN-$XEY60166$%s$#%d#IAP.mp4' % ('916' if i < 26 else '45',i),
                 guid='g%d' % i) for i in range(50)]
        for ratio, count, skips in [('9:16',26,0), ('all',50,26), ('4:5',24,24), ('other',0,0)]:
            self.jobs.start(drama, ACTOR, ratio=ratio)
            self.worker.list_run(self.jobs.claim_run())
            current = self.jobs.latest('73183322',3)
            self.assertEqual((current['ratio'],current['total'],current['skipped']), (ratio,count,skips))
            self.assertEqual(current['ratio_counts'], {'all':50,'9:16':26,'4:5':24,'other':0})
            while True:
                item = self.jobs.claim_item()
                if not item:
                    break
                if ratio != 'all':
                    self.assertEqual(asset_ratio(item['name']), ratio)
                self.jobs.ready(item, '123'+item['asset_id'])
        self.provider.resolve.assert_not_called()

    def test_transient_failure_keeps_prefix_then_retries_with_bound(self):
        self.download.side_effect = TransferInterrupted('传输中断')
        for n in range(3):
            item = self.jobs.claim_item()
            self.assertEqual(item['transfer_retries'], n)
            self.worker.process(item)
            if n < 2:
                self.assertEqual(self.last()['waiting'],1)
                with self.jobs._db(True) as db:
                    db.execute('UPDATE items SET next_check=0')
        self.assertEqual(self.last()['failed'],1)
        self.io.submit.assert_not_called()

    def test_remote_disconnect_keeps_submission_claim(self):
        self.io.submit.side_effect = ConnectionError()
        self.worker.process(self.jobs.claim_item())
        self.jobs.recover()
        self.jobs.start(DRAMA, ACTOR)
        self.worker.list_run(self.jobs.claim_run())
        self.assertEqual(self.last()['checking'], 1)
        self.assertIsNone(self.jobs.claim_item())
        self.io.submit.assert_called_once()

    def test_duplicate_response_can_reconcile_another_clicker_after_restart(self):
        self.io.submit.return_value = ('duplicate', '', '已存在')
        self.worker.process(self.jobs.claim_item())
        self.assertEqual(self.jobs.claim_item()['stage'], 'duplicate')
        self.jobs.recover()
        self.io.formal.return_value = ('456', '789', '')
        self.worker.process(self.jobs.claim_item(only_checking=True))
        self.io.formal.assert_called_with(self.io.request.return_value, '', existing=True)
        self.assertEqual(self.last()['skipped'], 1)
        self.assertEqual(self.last()['ready'], 0)

    def test_auth_failure_and_rate_limit_are_scoped(self):
        self.download.side_effect = RateLimited('等待上游')
        self.worker.process(self.jobs.claim_item())
        self.assertEqual(self.last()['waiting'], 1)
        self.assertIsNone(self.jobs.claim_item())
        self.provider.list_assets.side_effect = LoginNeeded('需重新登录')
        self.jobs.start(dict(DRAMA, story_id='12'), ACTOR)
        self.worker.list_run(self.jobs.claim_run())
        self.assertEqual(self.jobs.latest('12', 3)['status'], 'queued')
        self.io.submit.assert_not_called()
