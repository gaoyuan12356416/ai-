import os
from types import SimpleNamespace
from unittest.mock import Mock
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch

from ai_video_editing import catalog_imports, source_jobs, runtime
from clip_batches import media_bridge
from clip_batches import archive_sources
from clip_batches import batch_download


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

    def test_no_anonymous_worker(self):
        path = self.rt.root/'keys'
        path.write_text(json.dumps({'hk1': hashlib.sha256(b'test-token').hexdigest()}))
        with patch.dict(os.environ, CLIP_MEDIA_KEYS=str(path)):
            for headers in ({}, {'X-Clip-Node':'hk1','Authorization':'Bearer bad'},
                            {'X-Clip-Node':'hk2','Authorization':'Bearer test-token'}):
                with self.assertRaises(runtime.Fault):
                    media_bridge.authenticate(headers)
            self.assertEqual('hk1', media_bridge.authenticate(
                {'X-Clip-Node':'hk1','Authorization':'Bearer test-token'}))

    def test_cpu_copy_scope_and_digest(self):
        aid = 'aa_' + 'a'*32
        data = b'existing-original'
        path = self.rt.root/'uploads'/(aid+'.mp4')
        path.write_bytes(data)
        self.rt.cloud = Mock()
        with self.rt.db(True) as db:
            db.execute("INSERT INTO assets VALUES(?,?,?,?,?,?,?,?)", (aid,self.batch,'s','d',1,
                hashlib.sha256(data).hexdigest(),'{}',1))
            db.execute("""INSERT INTO catalog_imports
                (id,owner,product,source_key,episode,status,asset_id,created,updated)
                VALUES ('1',?,'dramawave','key',1,'ready',?,0,0)""",(self.batch,aid))
        self.assertEqual([],archive_sources.local_rows(self.rt,self.batch,{('dramawave','key',2)}))
        selected = {('dramawave','key',1)}
        row = archive_sources.local_rows(self.rt,self.batch,selected)[0]
        with patch.object(archive_sources,'object_info',side_effect=[dict(stored=True),dict(key='f')]):
            self.assertEqual(1,archive_sources.archive(self.rt,row))
        self.assertEqual(data,path.read_bytes())
        self.assertEqual([],archive_sources.local_rows(self.rt,self.batch,selected))
        path.write_bytes(b'changed')
        with self.assertRaises(runtime.Fault):
            archive_sources.archive(self.rt,row)

    def test_accelerator_yields_inflight_and_prefers_near_completion(self):
        with self.rt.db(True) as db:
            for i,key in enumerate(['unrelated','many','few','busy']):
                db.execute("""INSERT INTO catalog_imports
                    (id,owner,product,source_key,episode,status,created,updated)
                    VALUES (?,?,'dramawave',?,1,?,?,0)""",
                    (str(i),self.batch,key,'downloading' if key=='busy' else 'queued',i))
        ranks = {('dramawave','many',1):20,('dramawave','few',1):3,('dramawave','busy',1):1}
        for key in ['few','many']:
            job=batch_download.pick(self.rt,self.batch,ranks)
            self.assertEqual(key,job['source_key'])
        self.assertIsNone(batch_download.pick(self.rt,self.batch,ranks))

    def test_node_lease_and_private_receipt(self):
        with self.rt.db(True) as db:
            for i, key in enumerate(('other','preferred')):
                db.execute("""INSERT INTO catalog_imports
                (id,owner,product,source_key,episode,status,created,updated)
                VALUES (?,?,'dramawave',?,1,'queued',?,0)""", (str(i), self.batch,key,i))
        cat = Mock()
        cat.episodes.return_value = dict(items=[dict(number=1,name='drama',language='en',url='url')])
        self.rt.batch_order = lambda: ({(self.batch, 'dramawave', 'preferred', 1): 0}, {})
        job = media_bridge.claim(self.rt, cat, 'hk1')
        self.assertEqual(job['id'],'1')
        coord = SimpleNamespace(rt=self.rt)
        req = dict(action='finish', **job, sha256='f'*64, md5='1'*32, size=100,
                   meta=dict(width=100,height=200,display_width=100,display_height=200,
                             has_audio=True,duration_ms=20000),download_ms=400,validate_ms=100)
        cloud = self.rt.cloud = Mock(bucket='test')
        cloud.client.head_object.return_value = {'Content-Length':'100', 'ETag':'"'+('1'*32)+'"',
                                                  'x-cos-meta-sha256':'f'*64}
        cloud.client.get_object_acl.return_value = {'AccessControlList':{'Grant':[{'Grantee':{'URI':'all'}}]}}
        with self.assertRaises(runtime.Fault):
            media_bridge.dispatch(coord,'hk2',req)
        with self.assertRaises(runtime.Fault):
            media_bridge.dispatch(coord,'hk1',req)
        cloud.client.get_object_acl.return_value = {'AccessControlList':{'Grant':[{'Grantee':{'ID':'private'}}]}}
        with self.assertRaises(runtime.Fault):
            media_bridge.dispatch(coord,'hk1',dict(req,size=101))
        with patch.object(source_jobs, 'enqueue') as enqueue:
            self.assertEqual(media_bridge.dispatch(coord,'hk1',req), {'ready':True})
            enqueue.assert_called_once()
        with self.assertRaises(runtime.Fault):
            media_bridge.dispatch(coord,'hk1',req)
        with self.rt.db() as db:
            self.assertEqual(1,db.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
            receipt = db.execute("SELECT * FROM catalog_imports WHERE id='1'").fetchone()
            asset = db.execute("SELECT * FROM assets WHERE id=?",(receipt['asset_id'],)).fetchone()
            self.assertEqual('ready',receipt['status'])
            self.assertEqual(100,json.loads(asset['meta'])['_cos']['size'])
            self.assertEqual('f'*64,asset['sha256'])
