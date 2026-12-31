"""Exercise the native planner on disposable data only, with network calls disabled."""
import json
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch


def forbidden(*args, **kwargs):
    raise AssertionError("unexpected network or generic catalog access")


sys.path.insert(0, str(Path(sys.argv.pop(1)).resolve()))
socket.socket.connect = socket.socket.connect_ex = forbidden
from features import maiya_client as api
from features.fb_auto_posts import candidate_pool as cp, core, maiya_fb, moboreels
from features.fb_auto_posts.repositories import MaterialRepository, PageTarget, RepositoryError
from features.pipeline_dispatch.fb_native import FBNativeBridge


def item(mid, cid, lang='en'):
    return dict(material_id=mid, cid=cid, language=lang, title='Drama', description='Synopsis',
                published=1, name='source-' + mid, url='https://example.invalid/' + mid + '.mp4',
                duration_ms=1160900)


class MaterialTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = core.FBAutoPostStore(Path(tmp.name) / 'offline.sqlite3')
        self.actor = core.ActorScope('operator', 'test', True, '100')
        owner = core.ActorScope('creator', 'owner', True, '100')
        rule = dict(spend_min=None, spend_max=None, roas_min=None, roas_max=None,
                    sort_by='spend', sort_direction='desc')
        raw = dict(name='Page test', material_products=[api.PRODUCT], message_template='',
                   group_ids=['1'], video_template='original', max_pages_per_material=2,
                   drama_rule=rule, material_rule=dict(rule, duration_min_seconds=1, duration_max_seconds=6000),
                   schedule=dict(mode='random', daily_count=1, start='01:15', end='23:55'))
        self.t = self.store.create_template(raw, owner)
        pages = [PageTarget('1', ('1',), str(n), '100', 'UTC', lang, int(n != 5))
                 for n, lang in enumerate(['en', 'en', 'en', 'es', 'en'], 1)]
        self.runtime = NS(store=self.store, pages=NS(legacy_conflicts=lambda *a, **k: [],
                          list_pages=lambda *a, **k: pages), executor=NS(live_enabled=True),
                          prebuild_enabled=True, max_publishable_pages=10, max_jobs_per_slot=10,
                          max_daily_jobs=10, materials=MaterialRepository(NS(select=forbidden, schema='test')))
        self.request = dict(expected_version=1, operation_id='offline_01',
                            candidate_pool=dict(kind='material', ids=['11', '12', '13']))
        self.rows = [item('11', '901'), item('13', '902'), item('13', '903'), item('14', '901')]

    def submit(self):
        return cp.publish(self.runtime, self.t['id'], self.actor, self.request)

    def test_plan_and_replay(self):
        receipt = self.submit()
        self.assertEqual(self.t['status'], 'disabled')
        due = self.store.claim_due_slot('isolated')
        with patch.object(api, 'call', return_value=self.rows) as catalog:
            result = cp.plan(self.runtime, due)
            self.assertEqual(result['summary']['queued_tasks'], 2)
            self.assertTrue(cp.plan(self.runtime, due)['idempotent'])
            self.assertEqual(self.submit()['due_slot_id'], receipt['due_slot_id'])
            for args, kw in catalog.call_args_list:
                self.assertEqual((args, kw), (('fb', 'catalog'), {'uid': 'creator'}))
        with self.store.connect() as db:
            tasks = [dict(r) for r in db.execute("SELECT * FROM fb_auto_task WHERE status='ready'")]
            self.assertEqual(db.execute("SELECT count(*) FROM fb_auto_run").fetchone()[0], 1)
            cfg = json.loads(db.execute("SELECT config_json FROM fb_auto_run").fetchone()[0])
        pool = cfg['hit_drama_publish']['candidate_pool']
        self.assertEqual(pool['maiya_bindings'], {'11': '901'})
        self.assertEqual([v['id'] for v in pool['skipped_candidates']], ['12', '13'])
        self.assertEqual(len({r['page_id'] for r in tasks}), 2)
        for task in tasks:
            self.assertIn(task['page_id'], {'1', '2', '3'})
            self.assertEqual((task['material_id'], task['content_id']), ('11', '901'))
            self.assertEqual(json.loads(task['moboreels_json'])['provider'], 'netshort')
        short = 'https://ai.yingliangads.com/n/TESTONLY00000000'
        link = dict(short_url=short, target_url='https://example.invalid/', link_id='test',
                    origin='ai', copy={'body': short + ' test'})
        with patch.object(api, 'prepare', return_value=link) as prepare:
            ready = moboreels.ensure_link(self.store, tasks[0])
            self.assertEqual(prepare.call_args.args[:4], ('fb', 'creator', '11', '901'))
            self.assertEqual(FBNativeBridge._auto_preflight(NS(), ready)['message'], link['copy']['body'])
        self.request['candidate_pool']['ids'] = ['15']
        with self.assertRaises(core.StoreError):
            self.submit()

    def test_mismatch_and_other_hit_blocked(self):
        hit = dict(catalog='netshort', candidate_pool=dict(pool=dict(kind='material'),
                   maiya_bindings={'11': '901', '12': '902'}))
        cfg = dict(self.t['config'], hit_drama_publish=hit, _template_uid='creator')
        page = NS(page_id='1', language='en')
        with patch.object(api, 'call', return_value=[item('11', '902'), item('12', '901'), item('14', '901')]):
            snap = maiya_fb.snapshots(cfg, [page], self.runtime.materials)
            self.assertFalse(snap['1'].candidates)
            ordinary = dict(self.t['config'], _template_uid='creator')
            self.assertEqual(len(maiya_fb.snapshots(ordinary, [page], self.runtime.materials)['1'].candidates), 3)
        for bad in ({'catalog': 'dramawave'}, dict(hit, candidate_pool={'pool': {'kind': 'drama'}})):
            with self.assertRaises(RepositoryError):
                maiya_fb.validate(dict(cfg, hit_drama_publish=bad))

    def test_no_binding(self):
        self.submit()
        with patch.object(api, 'call', return_value=[]):
            res = cp.process(self.runtime, self.store.claim_due_slot('isolated'))
        self.assertEqual(res['error'], 'candidate_pool_invalid')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM fb_auto_task').fetchone()[0], 0)

    def test_outage_defers(self):
        self.submit()
        with patch.object(api, 'call', side_effect=api.Unavailable('offline')):
            res = cp.process(self.runtime, self.store.claim_due_slot('isolated'))
        self.assertEqual((res['status'], res['error']), ('deferred', 'netshort_source'))


if __name__ == '__main__':
    unittest.main()
