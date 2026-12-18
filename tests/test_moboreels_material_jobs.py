"""No network, no production files. Exercise durable import and request identity."""
from concurrent.futures import ThreadPoolExecutor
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

from features.moboreels_library.material_jobs import MaterialJobs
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
        self.assertEqual(send('POST', '/dramas/0/materials')[0], 404)
        with self.assertRaises(ValueError):
            send('POST', body={'user_id': 'attacker'})
        self.assertEqual(send('POST', query={'lang_id': '4'})[0], 409)
        status, created = send('POST', query={'lang_id': '3', 'user_id': 'attacker'})
        self.assertEqual(status, 202)
        self.assertIsNone(send(query={'lang_id': '4'})[1]['run'])
        self.assertFalse(created['reused'])
        run = self.jobs.claim_run()
        self.assertEqual(run['actor'], ACTOR)
        self.assertEqual(run['lang_id'], DRAMA['lang_id'])
        self.jobs.set_assets(run['id'], [dict(asset(1), assetUrl='https://cdn.invalid/private')])
        item = self.jobs.claim_item()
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
