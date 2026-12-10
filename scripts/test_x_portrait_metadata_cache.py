import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.x_tag_revenue.metadata_cache import cached_metadata


class Source:
    now = 1800000000

    def __init__(self):
        self.members = {'a': [2, 7]}
        self.labels = {'a': ['one', 'two']}
        self.info = {'a': 'local'}
        self.changed = set()
        self.fail = False

    def query(self, statements, timeout):
        sql, = statements
        if 'UNIX_TIMESTAMP()' in sql:
            return [[self.now]]
        ids = {bytes.fromhex(key).decode() for key in re.findall(r'0x([0-9a-f]+)', sql)}
        if 'BIT_XOR' in sql:
            return [[cid, *self.members[cid]] for cid in ids if cid in self.members]
        if 'SHA2' in sql:
            return [[cid, self.info[cid]] for cid in ids if cid in self.info]
        if 'SELECT DISTINCT drama_status' in sql:
            return [[1]]
        if 'updated_at>=' in sql:
            return [[cid] for cid in ids & self.changed]
        raise AssertionError(sql)

    def read_labels(self, reader, ids, stats):
        stats['label_queries'] += bool(ids)
        return [dict(content_id=cid, labels=value) for cid in ids for value in self.labels.get(cid, [])]

    def read_info(self, reader, ids, stats):
        if ids and self.fail:
            raise RuntimeError('source unavailable')
        stats['info_queries'] += bool(ids)
        return [dict(content_id=cid, resource_type=self.info[cid]) for cid in ids if cid in self.info]


class MetadataCacheTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'metadata.json'
        self.source = Source()

    def run_cache(self, *ids):
        return cached_metadata(self.path, self.source, ids, self.source.read_labels, self.source.read_info)

    def test_cold_warm_negative_then_new_and_independent_edits(self):
        labels, info, cold = self.run_cache('a', 'empty', 'a')
        self.assertEqual((2, 2), (cold['labels_read'], cold['info_read']))
        self.source.now += 1
        warm_labels, warm_info, warm = self.run_cache('a', 'empty')
        self.assertEqual((labels, info), (warm_labels, warm_info))
        self.assertEqual((0, 0), (warm['label_queries'], warm['info_queries']))
        self.source.info['a'] = 'translated'
        _, info, stats = self.run_cache('a', 'empty')
        self.assertEqual((0, 1, 'translated'), (stats['labels_read'], stats['info_read'], info[0]['resource_type']))
        self.source.changed.add('a')
        self.source.labels['a'] = ['edited']
        self.source.members['empty'] = [1, 10]
        self.source.labels['empty'] = ['newly labelled']
        labels, _, stats = self.run_cache('a', 'empty', 'new')
        self.assertEqual((3, 1), (stats['labels_read'], stats['new']))
        self.assertEqual(['edited', 'newly labelled'], [r['labels'] for r in labels])

    def test_delete_and_leave_catalog_then_reenter(self):
        self.run_cache('a', 'gone')
        self.source.labels.clear()
        self.source.members.clear()
        labels, _, stats = self.run_cache('a')
        self.assertEqual(([], 1), (labels, stats['labels_read']))
        self.assertNotIn('gone', json.loads(self.path.read_text())['entries'])
        self.assertEqual(1, self.run_cache('a', 'gone')[2]['new'])

    def test_failed_second_source_cannot_commit_partial_cache(self):
        self.run_cache('a')
        before = self.path.read_bytes()
        self.source.changed.add('a')
        self.source.info['a'] = 'edited'
        self.source.fail = True
        with self.assertRaises(RuntimeError):
            self.run_cache('a')
        self.assertEqual(before, self.path.read_bytes())
        self.source.fail = False
        self.assertEqual(1, self.run_cache('a')[2]['info_read'])

    def test_due_audit_replaces_all_rows_and_long_gap_or_corruption_rebuilds(self):
        self.run_cache('a')
        data = json.loads(self.path.read_text())
        data['entries']['a']['audit_after'] = self.source.now
        self.path.write_text(json.dumps(data))
        self.source.labels['a'] = ['backdated edit']
        labels, _, stats = self.run_cache('a')
        self.assertEqual(('backdated edit', 1), (labels[0]['labels'], stats['labels_read']))
        self.source.now += 86401
        self.assertEqual(1, self.run_cache('a')[2]['info_read'])
        self.path.write_text('{')
        self.assertEqual(1, self.run_cache('a')[2]['labels_read'])


if __name__ == '__main__':
    unittest.main()
