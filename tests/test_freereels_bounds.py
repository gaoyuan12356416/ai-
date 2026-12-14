import json
import sqlite3
import tempfile
from pathlib import Path
import unittest

from features.fb_profile_rules.free_reels import initialize, sync, ordered_work


class BoundedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/'test.db'
        initialize(self.path)

    def test_fresh_ids_ignored_and_priority_retained_across_batches(self):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.executemany('INSERT INTO records VALUES(?,?)',[
            ('a',json.dumps({'fetched_at':'2026'})),('A',json.dumps({'fetched_at':'2021'})),('other','bad')])
        db.execute("INSERT INTO attempts VALUES('000','2019','')")
        ids = ['a','A','a'] + [str(i).zfill(3) for i in range(999)]
        total, work = ordered_work(db, ids, {'998':10}, '2025')
        self.assertEqual(total, 1001)
        self.assertEqual(len(work), 1000)
        self.assertEqual(work[:2], ['998','001'])
        self.assertEqual(work[-2:], ['000','A'])

    def test_expired_round_marks_nothing(self):
        got = sync(['a','b'],self.path,fetcher=lambda _: self.fail(),deadline=0)
        self.assertEqual((got['attempted'],got['deferred'],got['stored']),(0,2,0))

    def test_results_are_committed_including_partial_batch(self):
        got = sync(list(map(str,range(31))),self.path,fetcher=lambda _:dict(status='matched',fetched_at='2026'),limit=25)
        self.assertEqual((got['attempted'],got['matched'],got['deferred'],got['stored']),(25,25,6,25))
