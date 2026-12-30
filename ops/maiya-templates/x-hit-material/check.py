"""Exercise the installed tag lane in a temporary store without publisher/network access."""
from pathlib import Path
import sys
import socket
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd()))

def blocked(*args, **kwargs):
    raise AssertionError('no network in candidate tests')

socket.socket.connect = socket.socket.connect_ex = blocked

from features import maiya_client as api, publish_candidate_pool as pools
from features.x_tag_publish.candidate_pool import publish, resolve_pool
from features.x_auto_posts.service import AutoPostServiceError
from scripts import test_x_tag_candidate_partial as harness

MID = '9406097'
CID = '1808055875428081665'
CONFIG = dict(material_products=[api.PRODUCT])
ROW = dict(material_id=MID, cid=CID)


class MaiyaCandidates(unittest.TestCase):
    def resolve(self, ids, rows):
        with patch.object(api, 'call', return_value=rows) as get:
            result = resolve_pool(dict(kind='material', ids=ids), None, CONFIG, template_id=17)
        get.assert_called_once_with('x', 'catalog', template=17, language='')
        return result

    def test_bound_material_matches_only_its_story_and_product(self):
        frozen = self.resolve([MID], [ROW, dict(material_id='999', cid='77')])
        self.assertEqual(pools.allowed_content(frozen, catalog='netshort'), [CID])
        self.assertTrue(pools.allows(frozen, CID, 'en', 'netshort', MID))
        for source in ('dramawave', 'moboreels'):
            self.assertFalse(pools.allows(frozen, CID, 'en', source, MID))
        self.assertFalse(pools.allows(frozen, CID, 'en', 'netshort', '999'))

    def test_partial_excludes_missing_and_ambiguous_and_prevents_cross_pairing(self):
        frozen = self.resolve([MID, '2', '3', '4'], [
            ROW, dict(material_id='2',cid='88'), dict(material_id='4',cid='88'), dict(material_id='4',cid=CID)])
        self.assertEqual([s['id'] for s in frozen['skipped_candidates']], ['3','4'])
        self.assertEqual(frozen['pool']['ids'], [MID, '2', '3', '4'])
        self.assertTrue(pools.allows(frozen, '88', 'fr', 'netshort', '2'))
        for mid in ('2','3','4'):
            self.assertFalse(pools.allows(frozen, CID, 'en', 'netshort', mid))

    def test_missing_and_unavailable_are_distinct(self):
        with self.assertRaisesRegex(ValueError, '麦芽成片'):
            self.resolve([MID], [])
        with patch.object(api, 'call', side_effect=api.Unavailable('test')):
            with self.assertRaises(AutoPostServiceError) as failure:
                resolve_pool(dict(kind='material',ids=[MID]), None, CONFIG, template_id=17)
        self.assertEqual(failure.exception.status, 503)

    def test_create_and_idempotent_repeat_only_in_disposable_store(self):
        fake = harness.CandidatePartialTests()
        self.addCleanup(fake.doCleanups)
        fake.setUp()
        payload = harness.valid_payload(name='isolated maiya', material_products=[api.PRODUCT])
        service = fake.service
        template = service.create_template(dict(payload, _actor=fake.actor))['template']
        request = dict(fake.request, candidate_pool=dict(kind='material',ids=[MID]))
        with patch.object(service, '_kick', return_value=False), patch.object(api, 'call', return_value=[ROW]) as get:
            result = publish(service, template['id'], request)
            self.assertTrue(result['created'])
            repeat = publish(service, template['id'], request)
            self.assertEqual(repeat['run_id'], result['run_id'])
            get.assert_called_once_with('x','catalog',template=template['id'],language='')
        run = fake.store.get_run(result['run_id'])
        self.assertEqual(len(fake.store.list_runs()), 1)
        self.assertEqual(len(fake.store.list_tasks(run_id=run.id)), 2)
        self.assertTrue(pools.allows(run.blacklist_snapshot[pools.MARKER],CID,'en','netshort',MID))


if __name__ == '__main__':
    unittest.main()
