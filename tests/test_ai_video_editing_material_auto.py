import concurrent.futures
import hashlib
import json
import time
import unittest
from unittest.mock import patch

from features.ai_video_editing import material_intake, studio, youtube_material
from features.ai_video_editing.runtime import Fault, owner, packed
from tests import test_ai_video_editing_youtube_material as fixtures


class AutomaticMaterialTests(unittest.TestCase):
    setUp = fixtures.IntakeTests.setUp
    task = fixtures.IntakeTests.task
    due = fixtures.IntakeTests.due

    def ordinary(self, product=None, key=None, *, enroll=True):
        tid = self.task(product, key)
        with self.rt.db(True) as db:
            row = db.execute('SELECT unit_data FROM tasks WHERE id=?', (tid,)).fetchone()
            unit = json.loads(row['unit_data'])
            unit.pop('youtube_regular')
            db.execute('UPDATE tasks SET unit_data=? WHERE id=?', (packed(unit), tid))
            if enroll:
                material_intake.enroll(db, tid, self.actor)
        return tid

    def test_completed_ordinary_outputs_route_both_products_and_survive_restart(self):
        tids = [self.ordinary('dramawave', self.key1), self.ordinary('moboreels', self.key2)]
        for _ in tids:
            self.assertTrue(material_intake.tick(self.flow))
            self.flow.tick()
        self.assertEqual([3214, 3642], [r['app_id'] for r in self.io.posts])
        self.assertEqual(['1001', '902'], [r['content_id'] for r in self.io.posts])
        resumed = youtube_material.Workflow(self.rt, self.catalog, self.io)
        self.assertFalse(material_intake.tick(resumed))
        for tid in tids:
            item = self.rt.list_records('tasks', self.actor, tid)['item']
            self.assertEqual('completed', item['status'])
            self.assertEqual('ready', item['material_upload']['state'])
            self.assertTrue(item['material_upload']['material_id'])
        self.assertEqual(2, len(self.io.posts))

    def test_local_upload_prompts_binding_and_generic_route_preserves_owner(self):
        tid = self.ordinary()
        material_intake.tick(self.flow)
        self.assertEqual('needs_binding', self.rt.list_records('tasks', self.actor, tid)['item']['material_upload']['state'])
        self.assertFalse(self.flow.tick())
        path = '/material-source/tasks/' + tid
        status, data = youtube_material.dispatch(self.rt, self.actor, 'GET', path, {}, {})
        self.assertEqual((200, 'draft', None), (status, data['item']['state'], data['item']['drama']))
        with self.assertRaises(Fault) as caught:
            youtube_material.dispatch(self.rt, self.other, 'POST', path+'/finalize', {'product':'moboreels','key':self.key2}, {})
        self.assertEqual(404, caught.exception.status)
        youtube_material.dispatch(self.rt, self.actor, 'POST', path+'/finalize', {'product':'moboreels','key':self.key2}, {})
        self.flow.tick()
        self.assertEqual(3642, self.io.posts[0]['app_id'])

    def test_no_historical_backfill_or_post_on_read(self):
        tid = self.ordinary('dramawave', self.key1, enroll=False)
        self.assertFalse(material_intake.tick(self.flow))
        self.assertEqual('manual', self.rt.list_records('tasks', self.actor, tid)['item']['material_upload']['state'])
        self.assertFalse(self.flow.tick())
        self.assertEqual([], self.io.posts)

    def test_preparation_failure_is_local_and_does_not_fail_render(self):
        first = self.ordinary('dramawave', self.key1)
        second = self.ordinary('moboreels', self.key2)
        with patch.object(self.catalog, 'query', side_effect=Fault('catalog_down','目录暂不可用',503)):
            material_intake.tick(self.flow)
        material_intake.tick(self.flow)
        self.flow.tick()
        self.assertEqual('retry_wait', self.rt.list_records('tasks', self.actor, first)['item']['material_upload']['state'])
        self.assertEqual('completed', self.rt.list_records('tasks', self.actor, first)['item']['status'])
        self.assertEqual('ready', self.flow.status(self.actor, second)['state'])
        with self.rt.db(True) as db:
            db.execute('UPDATE ai_editor_material_intake SET next_at=0 WHERE task_id=?', (first,))
        material_intake.tick(self.flow)
        self.flow.tick()
        self.assertEqual('ready', self.flow.status(self.actor, first)['state'])

    def test_automatic_manual_race_and_lost_response_never_repost(self):
        tid = self.ordinary('moboreels', self.key2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(material_intake.tick, self.flow),
                    pool.submit(self.flow.finalize, self.actor, tid, {})]
            for job in jobs:
                job.result()
        self.io.drop_response = True
        self.flow.tick()
        self.assertEqual('unknown', self.flow.status(self.actor, tid)['state'])
        resumed = youtube_material.Workflow(self.rt, self.catalog, self.io)
        self.due(tid)
        resumed.tick()
        self.assertEqual('ready', resumed.status(self.actor, tid)['state'])
        self.assertEqual(1, len(self.io.posts))

    def test_mixed_catalog_sources_require_selection_from_actual_origins(self):
        first = self.ordinary('dramawave', self.key1)
        second = self.ordinary('moboreels', self.key2, enroll=False)
        with self.rt.db(True) as db:
            units = [json.loads(db.execute('SELECT unit_data FROM tasks WHERE id=?',(tid,)).fetchone()[0]) for tid in (first,second)]
            units[0]['clips'] += units[1]['clips']
            db.execute('UPDATE tasks SET unit_data=? WHERE id=?',(packed(units[0]),first))
        material_intake.tick(self.flow)
        self.assertIsNone(self.flow.status(self.actor,first)['drama'])
        with self.assertRaises(Fault):
            self.flow.finalize(self.actor,first,{'product':'moboreels','key':'unrelated'})
        self.flow.finalize(self.actor,first,{'product':'moboreels','key':self.key2})
        self.flow.tick()
        self.assertEqual(3642,self.io.posts[0]['app_id'])

    def test_render_enrolls_transactionally_and_only_delivers_after_completion(self):
        seed = self.ordinary('dramawave',self.key1,enroll=False)
        with self.rt.db() as db:
            unit=json.loads(db.execute('SELECT unit_data FROM tasks WHERE id=?',(seed,)).fetchone()[0])
        unit['id'] = 'unit'
        project=self.rt.save(self.actor,{'name':'new','units':[unit],'operation_id':'save'})['item']
        body={'expected_version':1,'operation_id':'render'}
        result=self.rt.render(project['id'],self.actor,body)
        self.assertEqual(result,self.rt.render(project['id'],self.actor,body))
        tid=result['items'][0]['id']
        with self.rt.db() as db:
            row=db.execute('SELECT actor FROM ai_editor_material_intake WHERE task_id=?',(tid,)).fetchone()
            self.assertEqual(self.actor['email'],json.loads(row[0])['email'])
            self.assertEqual(1,db.execute('SELECT count(*) FROM ai_editor_material_intake').fetchone()[0])
        self.assertFalse(material_intake.tick(self.flow))
        claimed=self.rt.claim()
        raw=b'new rendered film';digest=hashlib.sha256(raw).hexdigest()
        path=self.rt.root/'temp'/'render.mp4';path.write_bytes(raw)
        metadata=dict(width=720,height=1280,has_audio=True,duration_ms=10000)
        with patch('features.ai_video_editing.runtime.probe',return_value=metadata):
            self.rt.update_job(tid,claimed['lease'],'complete',path,digest)
        material_intake.tick(self.flow)
        self.flow.tick()
        self.assertEqual('ready',self.flow.status(self.actor,tid)['state'])

    def test_session_email_does_not_change_existing_studio_operation_identity(self):
        tid=self.ordinary(enroll=False)
        with self.rt.db() as db:
            unit=json.loads(db.execute('SELECT unit_data FROM tasks WHERE id=?',(tid,)).fetchone()[0])
        studio.setup(self.rt)
        old_actor={k:v for k,v in self.actor.items() if k!='email'}
        sid=studio.dispatch(self.rt,old_actor,'POST','/sessions',{'source_ids':[unit['clips'][0]['source_id']]},{})['item']['id']
        body={'operation_id':'before-upgrade','config':{'clip':{'method':'hook_first'}}}
        first=studio.submit(self.rt,old_actor,sid,body)
        second=studio.submit(self.rt,self.actor,sid,body)
        self.assertEqual(first,second)


if __name__ == '__main__':
    unittest.main()
