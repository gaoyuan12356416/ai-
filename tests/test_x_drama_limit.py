"""Offline X ledger, selection, stale-read and namespace regressions."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from features.x_auto_posts.core import XAutoPostStoreError
from features.x_auto_posts.publisher import _ClaimedSelectionStore
from features.x_auto_posts.service import _PreviewStore
from features.x_auto_posts.selector import NoEligibleMaterial
from features.x_material_effects import reuse
from scripts import test_x_auto_post_store as db, test_x_auto_post_selector as f


class Limit(unittest.TestCase):
    setUp = db.AutoPostStoreTests.setUp
    create_template = db.AutoPostStoreTests.create_template
    create_run = db.AutoPostStoreTests.create_run
    create_task = db.AutoPostStoreTests.create_task

    def task(self, key, account='640'):
        template = self.create_template(key)
        return self.create_task(self.create_run(template, key), account)

    def reserve(self, task, mid, catalog='dramawave'):
        return self.store.reserve_material(task_id=task.id, material_id=mid, content_id='C1',
                                           selection_snapshot={'drama': {'catalog': catalog}})

    def test_concurrent_last_slot_cross_template_idempotent(self):
        first, a, b = (self.task(key) for key in ('a','b','c'))
        self.reserve(first, '101')
        self.assertFalse(self.store.full_dramas('640'))
        def take(task):
            try:
                self.reserve(task, str(task.id + 200))
                return 'ok'
            except XAutoPostStoreError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(take, [a, b]), ['ok', 'x_auto_drama_limit'])
        self.assertEqual(self.reserve(first, '101').task_id, first.id)
        self.assertEqual(_ClaimedSelectionStore(self.store, '').full_dramas('640', a.run_id),
                         {('dramawave', 'C1')})
        self.reserve(self.task('another', '641'), '102')
        self.reserve(self.task('mobo'), '103', 'moboreels')
        self.assertFalse(self.store.full_dramas('641'))

    def test_legacy_readonly_mount_without_sidecars_and_with_pending_wal(self):
        import sqlite3
        from contextlib import closing
        from features.x_auto_posts.drama_limit import _legacy_reader
        path = self.db_path.parent / 'retired.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
            db.execute('CREATE TABLE receipts(n)')
            db.commit()
        self.assertFalse(path.with_name(path.name + '-wal').exists())
        with closing(_legacy_reader(path)) as reader:
            self.assertEqual(reader.execute('SELECT count(*) FROM receipts').fetchone()[0], 0)
            self.assertFalse(path.with_name(path.name + '-wal').exists())
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute('INSERT INTO receipts VALUES(42)')
        with closing(sqlite3.connect(path)) as db:
            db.execute('INSERT INTO receipts VALUES(1)')
            db.commit()
            with closing(_legacy_reader(path)) as reader:
                self.assertEqual(reader.execute('SELECT n FROM receipts').fetchone()[0], 1)

    def test_history_old_lane_unknown_and_definitive_failure(self):
        original = self.store
        self.store = db.XPostAutoStore(self.db_path.parent / 'legacy.sqlite3', now_fn=self.clock)
        old = self.task('old')
        self.reserve(old, '101')
        with self.store._transaction() as conn:
            conn.execute("UPDATE x_auto_task SET status='published', selection_json='{}' WHERE id=?", (old.id,))
        self.store = original
        task = self.task('current')
        self.reserve(task, '102')
        paths = dict(tag=str(self.db_path), ordinary=str(self.db_path.parent / 'legacy.sqlite3'))
        with patch.object(reuse,'AUTO_PATHS',paths):
            for status, unknown, blocked in [('published',0,True),('failed',1,True),('failed',0,False),
                                              ('skipped',0,False),('canceled',0,False)]:
                with self.store._transaction() as conn:
                    conn.execute("UPDATE x_auto_task SET status=?,unknown_outcome=? WHERE id=?",
                                 (status,unknown,task.id))
                self.assertEqual(bool(self.store.full_dramas('640')), blocked)

    def test_preview_and_selection_remove_full_titles_before_metric_and_media_reads(self):
        for key in ('a', 'b'):
            self.reserve(self.task(key), '10'+str(ord(key)))
        task = self.task('c')
        source = f.FakeSource([f.drama('C1'), f.drama('C2')],
                              {'C1':[f.material('101','C1')], 'C2':[f.material('201','C2')]})
        request = f.request(account_id='640', run_id=task.run_id, task_id=task.id,
                            template_id=task.template_id, template_version=1)
        preview = f.selector(source, f.FakeMetricStore(), store=_PreviewStore(self.store))
        with patch.object(preview.metrics, 'load', wraps=preview.metrics.load) as load:
            self.assertEqual(preview.preview(request).drama.content_id, 'C2')
            self.assertEqual(load.call_args.kwargs['content_ids'], ('C2',))
        self.assertIsNone(self.store.get_task_reservation(task.id))
        chosen = f.selector(source, f.FakeMetricStore(), store=self.store).select_and_reserve(request)
        self.assertEqual(chosen.drama.content_id, 'C2')
        self.assertEqual(source.material_calls, [('C2','en'),('C2','en')])

    def test_percent_population_and_stale_capacity(self):
        source = f.FakeSource([f.drama('C1'),f.drama('C2')],
                              {'C1':[f.material('101','C1')], 'C2':[f.material('201','C2')]})
        store = f.FakeStore()
        select = f.selector(source, f.FakeMetricStore(), store=store)
        original = store.reserve_material
        def take(**kw):
            if kw['content_id'] == 'C1':
                raise f.StoreConflict('x_auto_drama_limit')
            return original(**kw)
        with patch.object(store, 'reserve_material', side_effect=take):
            self.assertEqual(select.select_and_reserve(f.request()).drama.content_id,'C2')
        store.full_dramas = lambda account_id, run_id: {('dramawave','C1')}
        from features.social_material_effects import selection as social
        def metrics(*args, **kwargs):
            return {('dramawave',cid):(1,value,1,None,0,None,0,None,0,None,0)
                    for cid,value in [('C1',100),('C2',50)]}, {'x':'fixture'}, 'stamp'
        rule = f.rules(drama={'social_top_percent':dict(metric='views',percent=10)})
        with patch.object(social,'load',side_effect=metrics), patch.object(reuse,'client',return_value={'blocked':[]}):
            chosen = select.preview(f.request(rule))
        self.assertEqual(chosen.drama.content_id,'C2')
        evidence = chosen.reservation['selection_snapshot']['x_effect']['top_percent']['drama']
        self.assertEqual(evidence['population'],1)
        store.full_dramas = lambda *args: {('dramawave','C1'), ('dramawave','C2')}
        with self.assertRaises(NoEligibleMaterial) as exc:
            select.preview(f.request())
        self.assertEqual(exc.exception.rejection_counts['drama_limit'], 2)
