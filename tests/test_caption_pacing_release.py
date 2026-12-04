"""Rehearse the real switch/rollback logic against isolated ledgers and fake units."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == 'posix', 'Linux deployment rehearsal')
class ReleaseRehearsal(unittest.TestCase):
    def test_natural_drain_and_code_rollback_keep_new_business_facts(self):
        spec = importlib.util.spec_from_file_location('release_under_test',
            Path(__file__).resolve().parents[1] / 'ops/story_copy/provider_pacing_release.py')
        deploy = importlib.util.module_from_spec(spec); spec.loader.exec_module(deploy)
        temporary = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temporary.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        self.addCleanup(patch.stopall)
        root = Path(temporary.name)
        (root / 'backup').mkdir()
        for name in ('shared', 'tt'):
            for version in ('before', 'after'):
                p = root / (name + '-' + version); p.mkdir()
                (p / 'unit.py').write_text(version)
            (root / name).symlink_to(root / (name + '-before'))
        deploy.SHARED, deploy.TT = root / 'shared', root / 'tt'
        deploy.CAPTIONS, deploy.PROMOTION = root / 'captions.sqlite3', root / 'promotion.sqlite3'
        deploy.GATE = root / 'provider-state.json'
        with sqlite3.connect(deploy.CAPTIONS) as db:
            db.executescript('''CREATE TABLE jobs(key PRIMARY KEY,state,draft,final);
                CREATE TABLE batches(id PRIMARY KEY,finished);
                CREATE TABLE provider_backoff(id PRIMARY KEY,until_at,delay,probe_batch);
                INSERT INTO jobs VALUES('running','generating',NULL,NULL);
                INSERT INTO jobs VALUES('old','ai','old draft','old final');
                INSERT INTO batches VALUES(1,NULL);''')
        with sqlite3.connect(deploy.PROMOTION) as db:
            db.executescript('''CREATE TABLE ttp_copy(slot_key PRIMARY KEY,state,caption_body,source);
                CREATE TABLE tt_auto_task(id PRIMARY KEY,status,publish_id);
                CREATE TABLE ttp_copy_provider(id PRIMARY KEY,until_at,delay);
                INSERT INTO ttp_copy VALUES('old','final','old TT draft','ai');
                INSERT INTO tt_auto_task VALUES(1,'published','receipt-old');''')
        deploy.backup(deploy.CAPTIONS, root / 'backup/captions.sqlite3')
        deploy.backup(deploy.PROMOTION, root / 'backup/promotion.sqlite3')
        manifest = {}
        for name, link in [('shared', deploy.SHARED), ('tt', deploy.TT)]:
            manifest[name] = dict(link=str(link), before=str(root / (name+'-before')),
                after=str(root / (name+'-after')), files={'unit.py': {
                    version: deploy.digest(version.encode()) for version in ('before','after')}})
        deploy.write_json(root / 'manifest.json', manifest)
        active = {deploy.WORKER: 'active', deploy.TIMER: 'active', deploy.ONESHOT: 'inactive'}
        events = []
        def field(unit, name):
            return {'ActiveState': active.get(unit, 'active'), 'MainPID': str(os.getpid()),
                    'Result': 'success'}.get(name, '')
        def call(*args):
            self.assertEqual(args[0], 'systemctl')
            _, action, unit = args
            if action == 'stop' and unit == deploy.WORKER:
                with sqlite3.connect(deploy.CAPTIONS) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM jobs WHERE state='generating'").fetchone()[0], 0)
                events.append('worker_stopped_after_drain')
            active[unit] = 'active' if action == 'start' else 'inactive'
            if action == 'start' and unit == deploy.WORKER: os.chdir(deploy.SHARED.resolve())
            return ''
        def finish_inflight(_):
            with sqlite3.connect(deploy.CAPTIONS) as db:
                db.execute("UPDATE jobs SET state='ready',draft='completed naturally' WHERE key='running'")
                db.execute('UPDATE batches SET finished=1 WHERE id=1')
            events.append('inflight_completed')
        original_cooldown = deploy.preserve_cooldown
        patch.object(deploy, 'field', field).start()
        patch.object(deploy, 'call', call).start()
        patch.object(deploy, 'pids', return_value={'publisher': 'unchanged'}).start()
        patch.object(deploy.time, 'sleep', finish_inflight).start()
        patch.object(deploy, 'preserve_cooldown', lambda r, rollback: original_cooldown(r, True) if rollback else None).start()
        args = SimpleNamespace(root=root)
        deploy.switch(args)
        self.assertEqual(events[:2], ['inflight_completed', 'worker_stopped_after_drain'])
        self.assertEqual(deploy.SHARED.resolve(), root / 'shared-after')
        with sqlite3.connect(deploy.CAPTIONS) as db:
            db.execute("INSERT INTO jobs VALUES('new','ai','new draft','new final')")
        with sqlite3.connect(deploy.PROMOTION) as db:
            db.execute("INSERT INTO tt_auto_task VALUES(2,'published','receipt-new')")
        until = time.time() + 60
        deploy.GATE.write_text(json.dumps(dict(until=until, delay=60)))
        deploy.switch(args, rollback=True)
        self.assertEqual(deploy.SHARED.resolve(), root / 'shared-before')
        self.assertEqual(deploy.TT.resolve(), root / 'tt-before')
        self.assertEqual(active[deploy.TIMER], 'active')
        with sqlite3.connect(deploy.CAPTIONS) as db:
            self.assertEqual(db.execute("SELECT final FROM jobs WHERE key='new'").fetchone()[0], 'new final')
            self.assertEqual(db.execute('SELECT until_at FROM provider_backoff').fetchone()[0], until)
        with sqlite3.connect(deploy.PROMOTION) as db:
            self.assertEqual(db.execute('SELECT publish_id FROM tt_auto_task WHERE id=2').fetchone()[0], 'receipt-new')
            self.assertEqual(db.execute('SELECT until_at FROM ttp_copy_provider').fetchone()[0], until)
