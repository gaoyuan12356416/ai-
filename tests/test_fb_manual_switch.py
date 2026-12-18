"""Exercise the maintenance window with a disposable dispatcher and no real services."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class ManualSwitchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'dispatch.sqlite3'
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE pipeline_job(channel,status,stage,payload_json)')
        db.close()
        self.cfg = dict(enabled_channels=['fb', 'x'], preparation_only_channels=[], version=1)
        self.calls = []

        def enable(active, preparation_only=False):
            self.calls.append((active, preparation_only))
            self.cfg.update(enabled_channels=['fb', 'x'] if active else ['x'],
                            preparation_only_channels=['fb'] if preparation_only else [])

        drain = SimpleNamespace(configuration=lambda: self.cfg.copy(), fb_enabled=enable, DISPATCH_DB=self.path)
        helper = SimpleNamespace(drain=drain, run=Mock(), sha=Mock(), save=Mock())
        path = Path(__file__).resolve().parents[1] / 'scripts' / 'deploy_fb_manual_links.py'
        spec = importlib.util.spec_from_file_location('manual_links', path)
        self.tool = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, deploy_fb_candidate_queue=helper):
            spec.loader.exec_module(self.tool)

    def job(self, lane='fb', stage='publish', kind='fb_publish', state='running'):
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO pipeline_job VALUES(?,?,?,?)', (lane, state, stage, json.dumps({'kind': kind})))
        db.close()

    def test_does_not_interrupt_work_between_rpcs(self):
        self.job()
        self.job(stage='prepare', kind=None)
        self.assertEqual(self.tool.fb_handoffs(), 2)
        with self.assertRaisesRegex(RuntimeError, 'still running'):
            with self.tool.drain_handoffs(self.root, 'apply', timeout=0):
                self.fail('switch with active claim')
        self.assertEqual(self.calls, [(False, False), (True, False)])

    def test_no_global_pause_and_restores_prior_mode_on_error(self):
        self.cfg['preparation_only_channels'] = ['fb']
        self.job(lane='x')
        self.job(stage='prepare', kind='fb_prepare')
        self.job(state='unknown')
        with self.assertRaisesRegex(ValueError, 'switch failed'):
            with self.tool.drain_handoffs(self.root, 'rollback', timeout=0):
                self.assertEqual(self.cfg['enabled_channels'], ['x'])
                raise ValueError('switch failed')
        self.assertEqual(self.calls, [(False, False), (True, True)])

    def test_intentional_pause_is_untouched(self):
        self.cfg['enabled_channels'] = ['x']
        with self.tool.drain_handoffs(self.root, 'apply', timeout=0):
            pass
        self.assertEqual(self.calls, [])
