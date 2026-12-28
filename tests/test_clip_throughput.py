import os
import tempfile
import unittest
from unittest.mock import patch

from ai_video_editing import catalog_imports, source_jobs, runtime


class BatchCapacityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rt = runtime.Runtime(tmp.name)
        catalog_imports.setup(self.rt)
        source_jobs.setup(self.rt)
        self.batch = runtime.owner(dict(tenant_key="clip-batches:t", user_id="a"))
        self.user = runtime.owner(dict(tenant_key="t", user_id="a"))

    def test_claim_and_owner_isolation(self):
        with patch.dict(os.environ, CLIP_IMPORT_QUEUE='72'):
            self.assertEqual(72, catalog_imports.queue_limit(self.batch))
            self.assertEqual(20, catalog_imports.queue_limit(self.user))
        with self.rt.db(True) as db:
            for i, who in enumerate([self.user, self.batch]):
                db.execute("""INSERT INTO catalog_imports
                (id,owner,product,source_key,episode,status,created,updated)
                VALUES (?,?,'dramawave','key',1,'queued',?,0)""", (str(i), who, i))
        job = catalog_imports.claim(self.rt, batches=True)
        self.assertEqual(self.batch, job['owner'])
        self.assertIsNone(catalog_imports.claim(self.rt, batches=True))
        self.assertEqual(self.user, catalog_imports.claim(self.rt)['owner'])

    def test_analysis_uses_existing_leases(self):
        with self.rt.db(True) as db:
            for i in range(4):
                db.execute("""INSERT INTO editor_source_jobs
                (id,owner,fingerprint,asset_id,snapshot,status,created,updated)
                VALUES (?,?,'key','asset','{}','queued',?,0)""", (str(i), self.batch, i))
        self.assertEqual(['0','1'], [source_jobs.claim(self.rt)['id'] for _ in range(2)])
        self.assertIsNone(source_jobs.claim(self.rt))
        self.assertEqual(['2','3'], [source_jobs.claim(self.rt,batches=True)['id'] for _ in range(2)])
        self.assertIsNone(source_jobs.claim(self.rt, batches=True))
