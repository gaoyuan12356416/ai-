"""Candidate mapping failures must not suppress unrelated valid dramas."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features import publish_candidate_pool as pools
from features.x_auto_posts.core import XAutoPostStore
from features.x_auto_posts.publisher import AutoLiveGates
from features.x_auto_posts.repositories import SourceQueryError
from features.x_auto_posts.service import AutoPostServiceError, XAutoPostService
from features.x_tag_publish.candidate_pool import publish, resolve_pool
from scripts.test_x_auto_post_service import Clock, FakeBridge, FakeSelector, FakeExecutor
from scripts.test_x_auto_post_validation import valid_payload


class CandidatePartialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = XAutoPostStore(Path(temp.name) / 'auto.sqlite3', now_fn=Clock())
        self.service = XAutoPostService(self.store, FakeBridge(), FakeSelector(),
            FakeExecutor(AutoLiveGates(True, True, True)), now_fn=Clock(),
            runner_kick_path=Path(temp.name) / 'kick')
        self.source = self.service.selector.source
        self.source.schema = 'ads'
        self.source.app_id = 1479
        self.source._stream_select = lambda *args: []
        self.actor = dict(user_id='803', name='operator')
        self.template = self.service.create_template(dict(valid_payload(), _actor=self.actor))['template']
        self.request = dict(expected_version=1, confirmed=True, idempotency_key='partial-operation',
            candidate_pool=dict(kind='drama', id_type='content_id', ids=['bad1', 'good1', 'bad2', 'good2']),
            _actor=self.actor)

    @staticmethod
    def resolve(_source, item, _config):
        value = item['drama_id']
        if value.startswith('bad'):
            raise AutoPostServiceError('hit_drama_not_found', '目标产品下未找到该剧 ID', 409)
        return dict(content_ids=[value], by_language={'en': [value]}, languages=['en'])

    def test_mixed_pool_creates_one_run_and_preserves_scope_and_skipped_ids(self):
        before = copy.deepcopy(self.request)
        with patch('features.x_tag_publish.hit_drama.resolve', side_effect=self.resolve) as resolver:
            result = publish(self.service, self.template['id'], self.request)
        self.assertEqual(resolver.call_count, 4)
        self.assertEqual(self.request, before)
        run = self.store.get_run(result['run_id'])
        frozen = run.blacklist_snapshot[pools.MARKER]
        self.assertEqual(frozen['pool']['ids'], before['candidate_pool']['ids'])
        self.assertEqual(pools.allowed_content(frozen), ['good1', 'good2'])
        self.assertFalse(pools.allows(frozen, 'bad1'))
        self.assertFalse(pools.allows(frozen, 'unrequested'))
        self.assertEqual([r['id'] for r in frozen['skipped_candidates']], ['bad1', 'bad2'])
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual([t.account_id for t in self.store.list_tasks(run_id=run.id)], ['101', '102'])
        # The same accepted operation must keep its original subset after catalog changes.
        with patch('features.x_tag_publish.hit_drama.resolve', side_effect=AssertionError('no re-resolution')):
            replay = publish(self.service, self.template['id'], self.request)
        self.assertEqual(replay['run_id'], run.id)
        self.assertEqual(replay['skipped_candidates'], result['skipped_candidates'])
        self.assertTrue(replay['idempotent'])
        self.assertEqual(len(self.store.list_tasks(run_id=run.id)), 2)
        dto = self.service._run_item(run)
        self.assertEqual(dto['candidate_pool_summary']['matched_count'], 2)
        self.assertEqual(dto['candidate_pool_summary']['requested_count'], 4)
        self.assertNotIn('candidate_pool', dto['blacklist_snapshot'])
        self.assertNotIn('idempotency_key', str(dto['candidate_pool_summary']))

    def test_all_missing_creates_no_run_or_account_task(self):
        self.request['candidate_pool']['ids'] = ['bad1', 'bad2']
        with patch('features.x_tag_publish.hit_drama.resolve', side_effect=self.resolve):
            with self.assertRaises(AutoPostServiceError) as caught:
                publish(self.service, self.template['id'], self.request)
        self.assertEqual(caught.exception.code, 'candidate_pool_invalid')
        self.assertIn('bad1', str(caught.exception))
        self.assertIn('bad2', str(caught.exception))
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.store.list_tasks(), [])

    def test_source_outage_is_not_misreported_as_unmatched(self):
        failures = [SourceQueryError('source_unavailable', 'offline', 503),
                    AutoPostServiceError('permission_denied', 'denied', 403)]
        for failure in failures:
            with self.subTest(code=failure.code), patch('features.x_tag_publish.hit_drama.resolve',
                    side_effect=[self.resolve(None, dict(drama_id='good1'), {}), failure]):
                self.request['candidate_pool']['ids'] = ['good1', 'good2']
                with self.assertRaises(type(failure)) as caught:
                    publish(self.service, self.template['id'], self.request)
                self.assertIs(caught.exception, failure)
        self.assertEqual(self.store.list_runs(), [])

    def test_resource_ids_keep_language_boundaries(self):
        pool = dict(kind='drama', id_type='resource_id', ids=['bad1', 'resourceA'])
        target = dict(content_ids=['english', 'spanish'], by_language={'en': ['english'], 'es': ['spanish']})
        with patch('features.x_tag_publish.hit_drama.resolve', side_effect=[
                AutoPostServiceError('hit_drama_not_found', '未关联剧目', 409), target]):
            frozen = resolve_pool(pool, self.source, {})
        self.assertEqual(pools.allowed_content(frozen, 'en'), ['english'])
        self.assertEqual(pools.allowed_content(frozen, 'es'), ['spanish'])
        self.assertEqual(frozen['pool'], pool)

    def test_all_valid_and_material_pool_keep_existing_behavior(self):
        with patch('features.x_tag_publish.hit_drama.resolve', side_effect=self.resolve):
            result = resolve_pool(dict(kind='drama', id_type='content_id', ids=['good1']), self.source, {})
        self.assertEqual(result['skipped_candidates'], [])
        self.source._stream_select = lambda *args: [dict(material_id='101', content_id='good1', product='Dramawave')]
        with patch('features.x_tag_publish.hit_drama.resolve', side_effect=AssertionError('not a drama lookup')):
            result = resolve_pool(dict(kind='material', ids=['101']), self.source, {})
        self.assertNotIn('skipped_candidates', result)
        self.assertTrue(pools.allows(result, 'good1', material_id='101'))
        self.assertFalse(pools.allows(result, 'good1', material_id='102'))


if __name__ == '__main__':
    unittest.main()
