import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from features.gpu_offload.local_social import LocalReports
from features.social_analytics import prepared_views as views, routes, warehouse_reader
from tests.test_social_analytics import ACTOR, catalog


class FilterViews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'snapshots').mkdir()
        self.reader = LocalReports(self.root, dict(compute_revision='test', primary_file_stats={}))
        self.user = dict(ACTOR, role='user', user_id='alice')
        self.publish('v1')

    def publish(self, version):
        self.manifest = dict(database='snapshots/' + version + '.sqlite3', version=version,
                             generated_at='2026-12-01T09:00:00+00:00', coverage={})
        rows = [catalog(campaign='one', drama=version), catalog(campaign='two', owner='bob', drama='other'),
                catalog(campaign='three', tenant='other', drama='private'),
                catalog(campaign='conflict'), catalog(campaign='conflict', owner='bob')]
        with closing(sqlite3.connect(self.root / self.manifest['database'])) as db:
            db.execute('create table catalog(row_key integer primary key, payload text)')
            db.executemany('insert into catalog(payload) values (?)', [(json.dumps(r),) for r in rows])
            db.commit()
        (self.root / 'current.json').write_text(json.dumps(self.manifest))

    def test_options_do_not_wait_for_reports_or_costs(self):
        with patch.object(warehouse_reader, 'build_report', side_effect=AssertionError), \
                patch.object(views.publishing_costs, 'version', side_effect=AssertionError):
            views.prepare(self.root, options_only=True)
            snapshot = self.reader.confirmed_snapshot(dict(state='complete', version='v1'))
            for actor, expected in [(ACTOR, {'other', 'v1'}), (self.user, {'v1'}),
                                    (dict(self.user, tenant_key='other'), {'private'})]:
                original = routes.build_options({'SOCIAL_ANALYTICS_WAREHOUSE_ROOT': self.root}, actor)
                with patch.object(routes, 'build_options', side_effect=AssertionError):
                    actual = self.reader.render(actor, '/api/social-analytics/options', snapshot)
                self.assertEqual(actual.status, 200)
                self.assertEqual(json.loads(actual.body), original)
                self.assertEqual({d['value'] for d in original['options']['drama']}, expected)
                for fields in ('owner,link_type,language,publish_template', 'drama', 'channel', 'drama,owner'):
                    partial = self.reader.render(actor, '/api/social-analytics/options', snapshot, option_fields=fields)
                    self.assertEqual(json.loads(partial.body)['options'],
                                     {name: original['options'][name] for name in fields.split(',')})
            with patch.object(warehouse_reader, 'catalogs', side_effect=AssertionError):
                views.prepare(self.root, options_only=True)
        for actor in [dict(self.user, user_id='unseen'), dict(ACTOR, _system_report=True),
                      dict(ACTOR, tenant_key='unseen'), dict(ACTOR, user_id='')]:
            self.assertIsNone(views.read_options(self.root, self.manifest, actor))

    def test_new_snapshot_never_serves_previous_choices(self):
        views.prepare(self.root, options_only=True)
        self.publish('v2')
        self.assertIsNone(self.reader.confirmed_snapshot(dict(state='complete', version='v1')))
        self.assertIsNone(views.read_options(self.root, self.manifest, self.user))
        snapshot = warehouse_reader.current(self.root)
        cold = self.reader.render(self.user, '/api/social-analytics/options', snapshot)
        self.assertEqual(json.loads(cold.body)['options']['drama'][0]['value'], 'v2')
        views.prepare(self.root, options_only=True)
        self.assertEqual(views.read_options(self.root, self.manifest, self.user), json.loads(cold.body))
        self.assertEqual(self.reader.render(self.user, '/api/social-analytics/options?x=1', snapshot).status, 400)
