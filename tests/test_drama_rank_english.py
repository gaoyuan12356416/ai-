import json
import tempfile
import unittest
from contextlib import closing

from features.drama_pay_rank import core, metadata


class EnglishTitleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        with closing(core.database(self.root, True)) as db, db:
            db.execute('CREATE TABLE rank_metadata (app_id INTEGER, content_id TEXT COLLATE BINARY, language TEXT, payload TEXT, fetched_at TEXT, PRIMARY KEY(app_id,content_id,language))')
            for cid, lang, code, status in [('DeA', 'de', '42', 'matched'), ('JaA', 'ja', '42', 'matched'),
                                             ('Other', 'fr', '43', 'matched'), ('Conflict', 'es', '', 'conflict')]:
                db.execute('INSERT INTO rank_metadata VALUES(1479,?,?,?,?)',
                           (cid, lang, json.dumps(dict(resource_id=code, status=status, labels=['Sweet'], resource_type_v2='14')), 'metadata-time'))
            self.snapshot = dict(date='2026-12-07', list=[dict(date='2026-12-07', series_key='DeA', language_code='de', rank=7)])
            db.execute('INSERT INTO snapshots VALUES(?,?,?)', ('2026-12-07', 'provider-time', json.dumps(self.snapshot)))
            db.execute('INSERT INTO status VALUES(1,?)', ('{"status":"ok"}',))

    @staticmethod
    def reader(rows=None, failure=False):
        class Reader:
            def query(self, statements, timeout):
                if failure:
                    raise TimeoutError()
                assert "app_id=1479 AND language='en'" in statements[0]
                return rows or []
        return Reader()

    def test_shared_resource_exact_product_language_and_ambiguity(self):
        rows = [dict(app_id=1479, series_code='42', language='en', name=' English title '),
                dict(app_id=1479, series_code='42', language='en', name='English title'),
                dict(app_id=1479, series_code='42', language='en', name='English title(Dubbed)'),
                dict(app_id=3360, series_code='42', language='en', name='Wrong product'),
                dict(app_id=1479, series_code='42', language='de', name='Wrong language'),
                dict(app_id=1479, series_code='43', language='en', name='Title one'),
                dict(app_id=1479, series_code='43', language='en', name='Title two')]
        metadata.refresh_english_titles(self.reader(rows), self.root)
        values = metadata.read(self.root)
        for key in [('DeA', 'de'), ('JaA', 'ja')]:
            self.assertEqual(values[key]['english_name'], 'English title')
            self.assertEqual(values[key]['labels'], ['Sweet'])
        for key in [('Other', 'fr'), ('Conflict', 'es')]:
            self.assertEqual(values[key]['english_name_status'], 'ambiguous')
            self.assertEqual(values[key]['english_name'], '')

    def test_failure_preserves_good_title_and_retries_missing(self):
        row = dict(app_id=1479, series_code='42', language='en', name='Known title')
        metadata.refresh_english_titles(self.reader([row]), self.root)
        metadata.refresh_english_titles(self.reader(failure=True), self.root, {('DeA', 'de')})
        values = metadata.read(self.root)
        self.assertEqual(values[('DeA', 'de')]['english_name'], 'Known title')
        self.assertEqual(values[('Other', 'fr')]['english_name_status'], 'unavailable')
        metadata.refresh_english_titles(self.reader([dict(row, series_code='43', name='New title')]), self.root)
        self.assertEqual(metadata.read(self.root)[('Other', 'fr')]['english_name'], 'New title')

    def test_projection_preserves_rank_date_timestamps_and_status(self):
        metadata.refresh_english_titles(self.reader([dict(app_id=1479, series_code='42', language='en', name='Title')]), self.root)
        self.assertEqual(metadata.project_types(self.root), 1)
        self.assertEqual(metadata.project_types(self.root), 0)
        with closing(core.database(self.root)) as db:
            stamp, data = db.execute('SELECT fetched_at,payload FROM snapshots').fetchone()
            self.assertEqual(stamp, 'provider-time')
            self.assertEqual(db.execute('SELECT payload FROM status').fetchone()[0], '{"status":"ok"}')
        data = json.loads(data)
        row = data['list'][0]
        self.assertEqual({k: row[k] for k in self.snapshot['list'][0]}, self.snapshot['list'][0])
        self.assertEqual(row['english_name'], 'Title')
        self.assertEqual(row['resource_type_v2'], '14')


if __name__ == '__main__':
    unittest.main()
