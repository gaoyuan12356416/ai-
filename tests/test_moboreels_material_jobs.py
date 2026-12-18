"""No network, no production files. Exercise durable import and request identity."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

try:
    import fcntl
except ImportError:
    sys.modules['fcntl'] = SimpleNamespace()
    try:
        from features.moboreels_library.service import Application
    finally:
        del sys.modules['fcntl']
else:
    from features.moboreels_library.service import Application

from features.moboreels_library.material_jobs import MaterialJobs, _SCHEMA
from features.moboreels_library.material_provider import MoboBoost, RateLimited
from features.moboreels_library.material_intake import MaterialIntake
from features.moboreels_library.promotions import PromotionError
from features.moboreels_library.settings import Settings


ACTOR = dict(user_id='operator-a', tenant_key='tenant', name='Operator A')
DRAMA = dict(story_id='210046322', story_name='Sample film', lang_id=3)


def asset(i):
    return dict(id=i, name=f'asset-{i}', asset_id=100+i, guid=f'version-{i}')


class MaterialQueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = Settings(Path(tmp.name), 'institution', 'unused', 'internal', 'unused', 'unused')
        self.jobs = MaterialJobs(self.settings)

    def begin(self, assets, actor=ACTOR, drama=DRAMA):
        started = self.jobs.start(drama, actor)
        self.assertFalse(started['reused'])
        run = self.jobs.claim_run()
        self.assertEqual(started['run']['id'], run['id'])
        self.jobs.set_assets(run['id'], assets)
        return run

    def latest(self):
        return self.jobs.latest(DRAMA['story_id'], DRAMA['lang_id'])

    def test_clicks_reuse_one_active_run_and_one_item_claim(self):
        with ThreadPoolExecutor(6) as pool:
            clicks = list(pool.map(lambda n: self.jobs.start(DRAMA, dict(ACTOR, user_id=str(n))), range(6)))
        self.assertEqual(1, len({c['run']['id'] for c in clicks}))
        first = next(i for i, result in enumerate(clicks) if not result['reused'])
        run = self.jobs.claim_run()
        self.assertEqual(run['actor']['user_id'], str(first))
        self.assertTrue(self.jobs.start(DRAMA, ACTOR)['reused'])
        self.assertIsNone(self.jobs.claim_run())
        self.jobs.set_assets(run['id'], [asset(1), asset(1)])
        with ThreadPoolExecutor(4) as pool:
            claims = list(pool.map(lambda _: self.jobs.claim_item(), range(4)))
        self.assertEqual(1, sum(bool(c) for c in claims))
        self.assertTrue(self.jobs.start(DRAMA, ACTOR)['reused'])
        self.assertEqual(1, self.latest()['total'])

    def picker_app(self):
        db = Mock()
        db.get_drama.return_value = DRAMA
        app = Application(self.settings, db=db, provider=Mock(), sync=SimpleNamespace(latest=lambda: {}),
                          promotions=Mock(), short_links=Mock(), reports=Mock())
        app.picker.provider = Mock()
        return app

    def test_preview_list_and_filtered_subset_are_independent(self):
        app = self.picker_app()
        provider = app.picker.provider
        route = '/dramas/210046322/materials/'
        rows = [dict(asset(1), name='first$916$#x'), dict(asset(2), name='second$45$#x'), asset(3)]
        def load(run, thumbnails):
            thumbnails.update({1: 'https://asset-video.cdreader.com/a.png', 2: 'https://invalid.example/p.png'})
            return rows + [asset(4), asset(4), dict(id=5, invalid='bad')]

        def send(action, keys='', lang='3', **query):
            return app.dispatch(dict(method='GET' if action == 'choices' else 'POST', path=route+action,
                                     actor=ACTOR, query=dict(lang_id=lang, keys=keys, **query)))

        provider.list_assets.side_effect = load
        status, data = send('choices')
        self.assertEqual((status, data['can_add'], data['omitted']), (200, True, 3))
        self.assertEqual(data['ratio_counts'], {'all':3, '9:16':1, '4:5':1, 'other':1})
        a,b,c = [entry['key'] for entry in data['choices']]
        self.assertTrue(data['choices'][0]['thumbnail'].endswith('/a.png'))
        self.assertFalse(data['choices'][1]['thumbnail'])
        self.assertNotIn('guid', json.dumps(data))
        self.assertNotIn('version-', json.dumps(data))
        provider.resolve.assert_not_called()
        for key in ('', a+',', '*', a+','+b):
            self.assertEqual(send('preview', key)[0], 400)
        self.assertEqual(send('preview', 'f'*24)[0], 409)
        provider.resolve.return_value = 'https://asset-video.cdreader.com/preview.mp4'
        self.assertEqual(send('preview', a)[1]['url'], provider.resolve.return_value)
        self.assertEqual(send('preview', a)[0], 200)
        self.assertEqual(provider.resolve.call_count, 1)
        self.assertEqual(provider.resolve.call_args.args[0]['asset'], rows[0])
        provider.resolve.return_value = 'https://asset-video.cdreader.com.evil.invalid/preview.mp4'
        self.assertEqual(send('preview', a, refresh='1')[0], 503)
        provider.resolve.side_effect = RateLimited('later', 90)
        self.assertEqual(send('preview', b)[1]['retry_after'], 90)
        for bad in ('', 'x', a+',', '1', '*'):
            self.assertEqual(send('picked', bad)[0], 400)
        self.assertEqual(send('picked', b, lang='4')[0], 409)
        self.assertEqual(send('picked', b+','+'f'*24)[0], 409)
        self.assertIsNone(self.latest())
        rows.reverse()
        rows[2]['guid'] = 'new-version'
        send('choices', refresh='1')
        self.assertEqual(send('picked', a+','+b)[0], 409)
        self.assertIsNone(self.latest())
        status, data = send('picked', b+','+b)
        self.assertEqual((status, data['added'], data['run']['picked'], data['run']['ratio']), (202, 1, True, '4:5'))
        self.assertEqual([r['key'] for r in data['run']['items']], [b])
        self.assertEqual(send('picked', b)[1]['added'], 0)
        self.assertIsNone(self.jobs.claim_run())
        first = self.jobs.claim_item()
        self.assertEqual(first['asset'], rows[1])
        self.assertTrue(send('choices')[1]['choices'][1]['in_progress'])
        self.assertEqual(send('picked', c+','+b)[1]['added'], 1)
        self.assertEqual(self.latest()['ratio'], 'all')
        self.jobs.ready(first, '88', '99')
        self.jobs.failed(self.jobs.claim_item(), 'interrupted')
        self.assertIsNone(self.jobs.claim_item())
        again = send('picked', b+','+c)[1]['run']
        self.assertEqual((again['skipped'], again['queued']), (1, 1))
        self.assertEqual(self.jobs.claim_item()['asset'], rows[0])

    def test_confirmed_preview_uses_only_original_verified_object_and_no_mobo_url(self):
        app = self.picker_app()
        app.picker.provider.list_assets.return_value = [asset(1)]
        env = {'COS_BUCKET':'fixture-1000', 'COS_REGION':'ap-hongkong'}
        with patch.dict('os.environ', env):
            intake = MaterialIntake(self.settings, db=app.db)
            req = intake.request(DRAMA, 123, 'a' * 64, 'a.mp4')
            self.jobs.start_picked(DRAMA, ACTOR, [asset(1)], {})
            item = self.jobs.claim_item()
            self.jobs.mark_submitting(item, req)
            self.assertIsNone(self.jobs.confirmed_request(DRAMA, asset(1)))
            self.jobs.ready(item, '198', '321')
            self.assertIsNone(self.jobs.confirmed_request(DRAMA, dict(asset(1), guid='replaced')))
            self.assertIsNone(self.jobs.confirmed_request(dict(DRAMA, lang_id=4), asset(1)))
            self.assertFalse(intake.preview_url(DRAMA, dict(req, url='https://example.org/a.mp4')))
            self.assertFalse(intake.preview_url(DRAMA, dict(req, app_id=1)))
            self.assertFalse(intake.preview_url(DRAMA, dict(req, language='fr')))
            cards = app.picker.choices(DRAMA)['cards']
            status, obj = app.dispatch(dict(method='POST', path='/dramas/210046322/materials/preview',
                actor=ACTOR, query=dict(lang_id='3', keys=cards[0]['key'])))
            self.assertEqual((status, obj['source'], obj['url']), (200, 'library', req['url']))
            app.picker.provider.resolve.assert_not_called()

    def test_explicit_retry_after_survives_restart_and_only_delays_new_url_work(self):
        import time
        self.begin([asset(i) for i in range(1,6)])
        a,b,c,d = (self.jobs.claim_item() for _ in range(4))
        self.jobs.progress(a, 100, 200)
        self.jobs.progress(b, 20, 50)
        self.jobs.defer(b, 'partial', 60)
        self.jobs.defer(c, 'already waiting', 50000)
        self.jobs.mark_submitting(d, dict(content_sign='frozen'))
        self.jobs.checking(d, '198', delay=0)
        provider = MoboBoost(url_limits=lambda:self.jobs)
        self.addCleanup(provider.session.close)
        with self.assertRaises(RateLimited):
            provider._limit('getasseturl', dict(_retry=24138))
        restarted = MaterialJobs(self.settings)
        self.assertGreater(restarted.url_retry_at(), time.time()+24130)
        self.assertEqual(self.jobs.latest(DRAMA['story_id'])['active'][0]['received'], 100)
        with self.jobs._db() as db:
            remaining = {r['asset_id']:r['next_check']-time.time() for r in db.execute(
                         "SELECT * FROM items WHERE state='queued'")}
        self.assertLess(remaining['2'], 61)
        self.assertGreater(remaining['3'], 49000)
        self.assertGreater(remaining['5'], 24130)
        self.assertEqual(self.jobs.claim_item(only_checking=True)['receipt_id'], '198')
        result = restarted.start_picked(dict(DRAMA,story_id='123'), ACTOR, [asset(6)], {})
        self.assertEqual(result['run']['waiting'], 1)
        later = MoboBoost(url_limits=lambda:restarted)
        self.addCleanup(later.session.close)
        later._send = Mock()
        with self.assertRaises(RateLimited):
            later._request('getasseturl', {})
        later._send.assert_not_called()
        with patch('features.moboreels_library.material_jobs.time.time',return_value=time.time()+25000):
            self.assertEqual(restarted.url_retry_at(), 0)
            self.assertIsNotNone(restarted.claim_item())

    def test_concurrent_subset_clicks_preserve_owner_and_active_legacy_run(self):
        with ThreadPoolExecutor(4) as pool:
            clicks = list(pool.map(lambda n: self.jobs.start_picked(DRAMA, ACTOR, [asset(n)], {}), [1,2,1,2]))
        self.assertEqual(len({c['run']['id'] for c in clicks}), 1)
        self.assertEqual(sum(c['added'] for c in clicks), 2)
        other = dict(ACTOR, user_id='B')
        self.assertFalse(self.jobs.choice_states(DRAMA, other)[1])
        with self.assertRaises(PromotionError):
            self.jobs.start_picked(DRAMA, other, [asset(3)], {})
        with self.assertRaises(PromotionError):
            self.jobs.start_picked(DRAMA, ACTOR, [dict(asset(1), guid='v2')], {})
        self.assertEqual(self.latest()['total'], 2)
        for _ in range(2):
            self.jobs.ready(self.jobs.claim_item(), '88', '99')
        self.begin([asset(3)])
        with self.assertRaises(PromotionError):
            self.jobs.start_picked(DRAMA, ACTOR, [asset(4)], {})
        self.assertEqual(self.latest()['total'], 1)
        self.assertFalse(self.latest()['picked'])

    def test_ratio_is_frozen_and_mixed_versions_of_the_ui_cannot_widen_it(self):
        app = self.picker_app()
        for suffix in ('', '/select'):
            status, data = app.dispatch(dict(method='POST', path='/dramas/210046322/materials'+suffix,
                                             actor=ACTOR, query=dict(lang_id='3', ratio='9:16')))
            self.assertEqual((status, data['error']), (409, 'picker_required'))
        self.assertIsNone(self.jobs.claim_run())
        first = self.jobs.start(DRAMA, ACTOR, ratio='9:16')
        with self.assertRaises(PromotionError):
            self.jobs.start(DRAMA, ACTOR, ratio='4:5')
        run = self.jobs.claim_run()
        self.assertEqual((run['ratio'], run['id']), ('9:16', first['run']['id']))
        self.assertIsNone(self.jobs.claim_run())
        counts = {'all': 50, '9:16': 1, '4:5': 45, 'other': 4}
        self.jobs.set_assets(run['id'], [asset(1)], ratio_counts=counts)
        detail = self.latest()
        self.assertEqual((detail['total'], detail['ratio_counts']), (1, counts))
        self.assertEqual(self.jobs.summaries([DRAMA])[(DRAMA['story_id'], 3)]['ratio_counts'], counts)
        item = self.jobs.claim_item()
        self.assertEqual(item['run']['ratio_counts'], counts)
        self.assertEqual(item['asset'], asset(1))
        self.jobs.ready(item, '80', '90')
        self.assertEqual(self.jobs.start(DRAMA, ACTOR)['run']['ratio'], 'all')
        run = self.jobs.claim_run()
        self.jobs.set_assets(run['id'], [asset(1), asset(2)])
        self.assertEqual(self.latest()['skipped'], 1)
        self.jobs.ready(self.jobs.claim_item(), '81', '91')
        self.assertEqual(self.jobs.start(DRAMA, ACTOR, ratio='other')['run']['ratio'], 'other')
        self.jobs.set_assets(self.jobs.claim_run()['id'], [], ratio_counts=counts)
        self.assertEqual(self.latest()['status'], 'empty')
        self.assertEqual(self.latest()['ratio_counts'], counts)

    def test_concurrent_schema_upgrade_preserves_old_runs_and_prioritizes_inflight_files(self):
        self.settings.data_dir /= 'legacy'
        base = self.settings.data_dir / 'material-import'
        base.mkdir(parents=True)
        with closing(sqlite3.connect(base / 'jobs.sqlite3')) as db, db:
            db.executescript(_SCHEMA)
            db.execute("""INSERT INTO runs(id,institution,story_id,lang_id,story_name,actor,status,updated_at)
                          VALUES ('prior','institution',?,3,'film',?,'running','old')""",
                       (DRAMA['story_id'], json.dumps(ACTOR)))
            for n, state in enumerate(('queued', 'ready', 'failed', 'downloading', 'downloading'), 1):
                source = dict(asset(n), name=f'x${"916" if n < 4 else "45"}$#{n}#.mp4')
                db.execute("""INSERT INTO items(run_id,asset_id,name,asset,state,received,stage,next_check,
                             error,material_id,receipt_id) VALUES ('prior',?,?,?,?,?,?,?,?,?,?)""",
                           (str(n), source['name'], json.dumps(source, sort_keys=True), state, 500 if n == 5 else 0,
                            'waiting' if n == 1 else '', 1 if n == 1 else None,
                            '上游限流' if n == 1 else '', '22' if n == 2 else '', '44' if n == 2 else ''))
        with ThreadPoolExecutor(2) as pool:
            self.jobs, other = list(pool.map(MaterialJobs, [self.settings, self.settings]))
        before = other.latest(DRAMA['story_id'])
        self.assertEqual(before['ratio'], 'all')
        self.assertEqual(before['ratio_counts'], {'all': 5, '9:16': 3, '4:5': 2, 'other': 0})
        self.assertEqual((before['waiting'], before['queued'], before['retry_after']), (0, 1, 0))
        self.assertNotIn('上游限流', json.dumps(before, ensure_ascii=False))
        self.assertEqual(len(before['active']), 2)
        self.jobs.recover()
        with other._db() as db:
            self.assertEqual(db.execute("SELECT receipt_id FROM items WHERE state='ready'").fetchone()[0], '44')
        for n in (5, 4, 1):
            claimed = self.jobs.claim_item()
            self.assertEqual(claimed['asset_id'], str(n))
            self.assertEqual(claimed['transfer_retries'], 0)
            self.jobs.ready(claimed, f'9{n}')
        self.assertIsNone(self.jobs.claim_item())
        self.assertEqual((self.latest()['status'], self.latest()['failed']), ('partial', 1))

    def test_queued_and_delayed_are_disjoint_and_only_transfer_failures_increment_retries(self):
        self.begin([asset(1), asset(2), asset(3)])
        transfer, throttled = self.jobs.claim_item(), self.jobs.claim_item()
        with patch('time.time', return_value=1000):
            self.jobs.defer(transfer, '传输中断', delay=40, transfer_retry=True)
            self.jobs.defer(transfer, '迟到的回调', delay=50, transfer_retry=True)
            self.jobs.defer(throttled, '请求限流', delay=20)
            run = self.latest()
            self.assertEqual((run['waiting'], run['queued'], run['retry_after']), (2, 1, 20))
            self.assertIn('请求限流', run['error'])
        with patch('time.time', return_value=1020.2):
            run = self.latest()
            self.assertEqual((run['waiting'], run['queued'], run['retry_after']), (1, 2, 20))
            self.assertIn('传输中断', run['error'])
            self.assertNotIn('请求限流', json.dumps(run, ensure_ascii=False))
            self.assertEqual(self.jobs.claim_item()['transfer_retries'], 0)
        with patch('time.time', return_value=1040):
            run = self.jobs.summaries([DRAMA])[(DRAMA['story_id'], 3)]
            self.assertEqual((run['waiting'], run['queued'], run['retry_after'], run['error']), (0, 2, 0, ''))
            remaining = self.jobs.claim_item()
            self.assertEqual(remaining['transfer_retries'], 1)
            self.jobs.defer(remaining, '登录失效', delay=0)
            self.assertEqual(self.jobs.claim_item()['transfer_retries'], 1)

    def test_retry_adds_new_and_failed_only_in_same_language(self):
        self.begin([asset(i) for i in range(1, 51)])
        for n in range(1, 51):
            item = self.jobs.claim_item()
            self.assertEqual(str(n), item['asset_id'])
            if n <= 47:
                self.jobs.ready(item, f'{500+n}', f'{600+n}')
            else:
                self.jobs.failed(item, '素材下载失败')
        self.assertEqual(self.latest()['status'], 'partial')
        self.begin([asset(i) for i in range(1, 61)], actor=dict(ACTOR, user_id='new-user'))
        self.assertEqual(47, self.latest()['skipped'])
        for n in range(48, 61):
            item = self.jobs.claim_item()
            self.assertEqual(n, item['asset']['id'])
            self.assertEqual('new-user', item['run']['actor']['user_id'])
            self.jobs.ready(item, f'{500+n}', f'{600+n}')
        self.assertIsNone(self.jobs.claim_item())
        result = self.latest()
        self.assertEqual((result['ready'], result['skipped'], result['status']), (13, 47, 'completed'))
        self.assertEqual('501', result['items'][0]['material_id'])
        self.assertFalse(self.jobs.has_pending())
        self.begin([asset(1), dict(asset(2), guid='replacement')])
        self.assertEqual(self.jobs.claim_item()['asset_id'], '2')
        self.begin([asset(1)], drama=dict(DRAMA, lang_id=4))
        self.assertEqual(self.jobs.claim_item()['run']['lang_id'], 4)

    def test_recovery_and_receipt_ambiguity_do_not_block_unrelated_items(self):
        first = self.jobs.start(DRAMA, ACTOR)['run']
        self.jobs.claim_run()
        self.jobs.recover()
        self.assertEqual(first['id'], self.jobs.claim_run()['id'])
        self.jobs.set_assets(first['id'], [asset(1)])
        interrupted = self.jobs.claim_item()
        self.jobs.progress(interrupted, 10, 23, 'downloading')
        self.assertEqual(self.latest()['active'][0]['received'], 10)
        self.jobs.recover()
        item = self.jobs.claim_item()
        self.assertNotEqual(item['claim'], interrupted['claim'])
        request = {'content_sign': 'signature-a', 'initiator': 1001}
        self.assertFalse(self.jobs.mark_submitting(interrupted, request))
        self.assertTrue(self.jobs.mark_submitting(item, request))
        self.assertFalse(self.jobs.mark_submitting(item, request))
        self.assertTrue(self.jobs.start(DRAMA, ACTOR)['reused'])
        self.jobs = MaterialJobs(self.settings)
        self.assertIsNone(self.jobs.claim_item())  # API restarts leave worker ownership intact.
        self.jobs.recover()
        self.assertEqual(self.latest()['status'], 'checking')
        checking = self.jobs.claim_item()
        self.assertEqual(checking['state'], 'checking')
        self.assertEqual(checking['request'], request)
        self.assertFalse(self.jobs.mark_submitting(checking, request))
        self.jobs.checking(checking, '900', delay=0)
        self.jobs.failed(checking, 'stale callback')
        self.begin([asset(1), asset(2)], actor=dict(ACTOR, user_id='other-user'))
        fresh = self.jobs.claim_item()
        self.assertEqual(fresh['asset_id'], '2')
        original = self.jobs.claim_item()
        self.assertEqual(original['receipt_id'], '900')
        self.assertEqual(original['run']['actor'], ACTOR)
        self.jobs.checking(original, delay=0)
        self.assertEqual(self.latest()['checking'], 1)
        original = self.jobs.claim_item()
        self.assertEqual(original['receipt_id'], '900')
        self.jobs.ready(fresh, '302')
        self.assertEqual(self.latest()['status'], 'checking')
        self.assertIsNone(self.jobs.claim_item())
        self.jobs.ready(original, '301')
        result = self.latest()
        self.assertEqual((result['status'], result['skipped'], result['ready']), ('completed', 1, 1))
        self.assertEqual('301', result['items'][0]['material_id'])

    def test_content_sign_conflicts_follow_the_original_post(self):
        self.begin([asset(1), asset(2), asset(3)])
        a, b, c = [self.jobs.claim_item() for _ in range(3)]
        self.assertTrue(self.jobs.mark_submitting(a, {'content_sign': 'same'}))
        self.assertFalse(self.jobs.mark_submitting(b, {'content_sign': 'same'}))
        self.jobs.ready(a, '77', '88')
        self.assertFalse(self.jobs.mark_submitting(c, {'content_sign': 'same'}))
        result = self.latest()
        self.assertEqual([x['material_id'] for x in result['items']], ['77'] * 3)
        self.assertEqual((result['ready'], result['skipped']), (1, 2))

    def test_only_confirmed_rejection_permits_a_new_post(self):
        self.begin([asset(1), asset(2)])
        a, b = self.jobs.claim_item(), self.jobs.claim_item()
        self.jobs.mark_submitting(a, {'content_sign': 'same'})
        self.assertFalse(self.jobs.mark_submitting(b, {'content_sign': 'same'}))
        self.jobs.failed(a, '参数拒绝')
        self.assertEqual(2, self.latest()['failed'])
        self.begin([asset(2)])
        self.assertTrue(self.jobs.mark_submitting(self.jobs.claim_item(), {'content_sign': 'same'}))

    def test_empty_unavailable_and_list_failure_are_distinct(self):
        self.begin([])
        self.assertEqual(self.latest()['status'], 'empty')
        self.jobs.start(DRAMA, ACTOR)
        run = self.jobs.claim_run()
        self.jobs.fail_run(run['id'], '上游未开放', status='unavailable')
        self.assertEqual(self.latest()['status'], 'unavailable')
        self.jobs.start(DRAMA, ACTOR)
        run = self.jobs.claim_run()
        self.jobs.fail_run(run['id'], '清单读取失败')
        self.assertEqual(self.latest()['status'], 'failed')
        self.assertIsNone(self.jobs.claim_item())

    def test_bad_source_keys_and_conflicts_do_not_block_other_files(self):
        self.begin([asset(1), {}, asset(2), dict(asset(2), guid='another'),
                    dict(id='invalid-5', name='unavailable', invalid='上游未提供视频 ID'),
                    {'id': ['bad']}, asset(3), asset(3)])
        self.assertEqual((self.latest()['total'], self.latest()['failed']), (7, 5))
        for i in (1, 3):
            item = self.jobs.claim_item()
            self.assertEqual(item['asset_id'], str(i))
            self.jobs.ready(item, str(111 + i))
        self.assertIsNone(self.jobs.claim_item())
        self.assertEqual('partial', self.latest()['status'])
        self.assertIn('上游未提供视频 ID', [i['error'] for i in self.latest()['items']])
        self.begin([asset(2)])
        self.assertEqual('2', self.jobs.claim_item()['asset_id'])

    def test_deferred_list_and_file_preserve_progress_and_allow_other_work(self):
        self.jobs.start(DRAMA, ACTOR)
        first = self.jobs.claim_run()
        self.jobs.defer_run(first['id'], '请重新登录')
        self.assertEqual('请重新登录', self.latest()['error'])
        self.assertTrue(self.jobs.start(DRAMA, ACTOR)['reused'])
        self.assertIsNone(self.jobs.claim_run())
        self.begin([asset(1), asset(2), asset(3)], drama=dict(DRAMA, story_id='other'))
        active = self.jobs.claim_item()
        self.jobs.progress(active, 32, 100)
        self.jobs.defer(active, '上游限流')
        self.assertIsNone(self.jobs.claim_item(only_checking=True))
        self.assertFalse(self.jobs.mark_submitting(active, {'content_sign': 'stale'}))
        second = self.jobs.claim_item()
        self.jobs.mark_submitting(second, {'content_sign': 'second'})
        self.jobs.defer(second, '提交后不得重放', delay=0)
        self.jobs.checking(second, '42', delay=0)
        with ThreadPoolExecutor(3) as pool:
            claims = list(pool.map(lambda _: self.jobs.claim_item(only_checking=True), range(3)))
        self.assertEqual(1, sum(bool(c) for c in claims))
        check = next(c for c in claims if c)
        self.assertEqual(check['receipt_id'], '42')
        self.jobs.ready(check, '462')
        self.jobs.ready(self.jobs.claim_item(), '463')
        self.jobs.recover()
        self.assertIsNone(self.jobs.claim_item())
        run = self.jobs.latest('other')
        self.assertIn('上游限流', run['error'])
        self.assertEqual('waiting', run['active'][0]['stage'])
        self.assertEqual(1, run['waiting'])
        self.assertEqual(1, self.jobs.summaries([{'story_id': 'other'}])[('other', 3)]['waiting'])
        with patch('time.time', return_value=10**11):
            resumed = self.jobs.claim_run()
            remaining = self.jobs.claim_item()
        self.assertEqual(resumed['id'], first['id'])
        self.assertEqual('', self.latest()['error'])
        self.assertEqual((active['id'], 32, ''), (remaining['id'], remaining['received'], remaining['error']))
        self.assertNotEqual(active['claim'], remaining['claim'])
        self.jobs.ready(remaining, '461')
        self.assertEqual('completed', self.jobs.latest('other')['status'])
        self.assertEqual('', self.jobs.latest('other')['error'])

    def test_sqlite_interruption_preserves_receipt_and_does_not_hold_other_titles(self):
        self.begin([asset(1)])
        item = self.jobs.claim_item()
        self.jobs.mark_submitting(item, {'content_sign': 'signed'})
        # Fail after UPDATE, before COMMIT. Only the local transaction is retried.
        refresh = self.jobs._refresh
        attempts = iter((True, False))

        def transient(db, run_id):
            if next(attempts):
                raise sqlite3.OperationalError('busy')
            refresh(db, run_id)

        with patch.object(self.jobs, '_refresh', side_effect=transient):
            self.jobs.checking(item, '900', delay=0)
        self.assertEqual('checking', self.latest()['status'])
        self.begin([asset(1)], drama=dict(DRAMA, story_id='second'))
        other = self.jobs.claim_item()
        self.assertEqual('second', other['run']['story_id'])
        self.assertFalse(self.jobs.mark_submitting(other, {'content_sign': 'signed'}))
        self.assertEqual('failed', self.jobs.latest('second')['status'])
        check = self.jobs.claim_item()
        self.assertEqual('900', check['receipt_id'])
        self.jobs.checking(check, '901', delay=0)
        check = self.jobs.claim_item()
        self.assertEqual('900', check['receipt_id'])
        self.jobs.failed(check, '外部目录暂不可用')
        self.assertEqual('checking', self.latest()['status'])
        with patch('time.time', return_value=10**11):
            check = self.jobs.claim_item()
        self.assertEqual('900', check['receipt_id'])
        self.jobs.ready(check, '123', '900')
        self.assertEqual('completed', self.latest()['status'])

    def test_routes_read_catalog_and_hide_private_fields(self):
        db = Mock()
        db.get_drama.side_effect = lambda story: DRAMA if story == DRAMA['story_id'] else None
        db.list_dramas.return_value = {'list': [DRAMA]}
        promotions = Mock()
        promotions.statuses.return_value = {}
        app = Application(self.settings, db=db, provider=Mock(), sync=SimpleNamespace(latest=lambda: {}),
                          promotions=promotions, short_links=Mock(), reports=Mock())
        route = '/dramas/210046322/materials'

        def send(method='GET', path=route, actor=ACTOR, **kwargs):
            return app.dispatch(dict(method=method, path=path, actor=actor, **kwargs))

        self.assertIsNone(send()[1]['run'])
        with self.assertRaises(PromotionError):
            send('POST', actor={})
        self.assertEqual(send('GET', '/dramas/0/materials/choices', query={'lang_id':'3'})[0], 404)
        with self.assertRaises(ValueError):
            send('POST', body={'user_id': 'attacker'})
        self.assertEqual(send('GET', route+'/choices', query={'lang_id': '4'})[0], 409)
        app.picker.provider = Mock()
        app.picker.provider.list_assets.return_value = [dict(asset(1), assetUrl='https://cdn.invalid/private')]
        key = send('GET', route+'/choices', query={'lang_id':'3'})[1]['choices'][0]['key']
        status, created = send('POST', route+'/picked', query={'lang_id': '3', 'user_id': 'attacker', 'keys': key})
        self.assertEqual(status, 202)
        self.assertIsNone(send(query={'lang_id': '4'})[1]['run'])
        self.assertFalse(created['reused'])
        self.assertIsNone(self.jobs.claim_run())
        item = self.jobs.claim_item()
        self.assertEqual(item['run']['actor'], ACTOR)
        self.assertEqual(item['run']['lang_id'], DRAMA['lang_id'])
        self.assertNotIn('assetUrl', item['asset'])
        self.jobs.mark_submitting(item, dict(content_sign='frozen-signature', url='https://private'))
        self.jobs.checking(item, 'private-receipt', '异常 https://secret.invalid/ token=secret')
        body = send()[1]
        summary = send(path='/dramas')[1]['list'][0]['material_run']
        self.assertEqual(summary['checking'], 1)
        self.assertNotIn('items', summary)
        for fragment in ('private', 'secret', 'frozen-signature', 'operator-a', 'tenant'):
            self.assertNotIn(fragment, json.dumps([body, summary]))
        with patch.object(app.materials, 'summaries', side_effect=sqlite3.OperationalError):
            with self.assertLogs(level='WARNING'):
                status, data = send(path='/dramas')
            self.assertEqual(status, 200)
            self.assertIsNone(data['list'][0]['material_run'])


if __name__ == '__main__':
    unittest.main()
