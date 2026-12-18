"""Simulate the two process handoffs without contacting systemd or an upstream API."""
from contextlib import closing
import json
from pathlib import Path
import signal
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from ops.mobo_materials import picker_release as picker
from ops.mobo_materials import upgrade as up


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.record = self.root / "new"
        self.old = self.root / "initial" / "release"
        self.source = self.root / "source"
        self.sites = [self.root / "web", self.root / "app"]
        self.new = self.record / "release"
        self.current = self.old
        self.pid = {up.WORKER: "321", up.base.LIB: "654"}
        self.events = []
        self.proc = self.root / "proc"
        self.jobs = self.root / up.JOBS
        self.jobs.parent.mkdir()
        with closing(sqlite3.connect(self.jobs)) as db:
            db.executescript("""
            CREATE TABLE runs(status TEXT,ratio TEXT DEFAULT 'all');
            INSERT INTO runs(status) VALUES ('running');
            CREATE TABLE items(id INTEGER,stage TEXT,state TEXT,claim TEXT,received INTEGER,total_bytes INTEGER);
            INSERT INTO items VALUES (1,'downloading','downloading','claim1',113,500),
                                     (2,'downloading','downloading','claim2',884,999),
                                     (3,'checking','checking',NULL,1000,1000);
            """)
        for lock in up.LOCKS.values():
            (self.root / lock).touch()
        for unit in self.pid:
            self.fake_process(unit)
        self.unit = self.root / up.WORKER
        self.unit.write_bytes(b"untouched")
        for site in self.sites:
            site.mkdir()
        hashes = {}
        for rel in up.FILES + ["deploy/" + up.WORKER]:
            path = self.source / rel
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"# candidate")
            if rel.endswith("material_ratio.py"):
                continue
            path = self.old / rel
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"untouched" if rel.startswith("deploy") else b"# original")
            hashes[rel] = up.base.sha(path)
            if rel.startswith("static"):
                for site in self.sites:
                    (site / path.name).write_bytes(path.read_bytes())
        (self.old.parent / "manifest.json").write_text(json.dumps({
            "commit": up.BASE_COMMIT, "files": hashes}))
        current_link = Mock()
        current_link.resolve.side_effect = lambda: self.current
        for p in [patch.multiple(up.base, CURRENT=current_link, DATA=self.root, DISK=self.root,
                                 UNIT=self.unit, SITES=self.sites, state=self.state, idle=Mock()),
                  patch.multiple(up, PROC=self.proc, link=self.link, start=self.start, running=self.running),
                  patch.object(up.os, "kill", side_effect=self.term),
                  patch.object(up.time, "sleep"), patch.object(up.subprocess, "run"),
                  patch.dict("sys.modules", fcntl=Mock(LOCK_EX=1, LOCK_NB=2))]:
            p.start()
            self.addCleanup(p.stop)

    def fake_process(self, unit):
        proc = self.proc / self.pid[unit]
        proc.mkdir(parents=True)
        (proc / "status").write_text("SigCgt:\t0000000000004000\n")

    def state(self, unit, field="ActiveState"):
        active = (self.proc / self.pid[unit]).exists()
        return {"MainPID": self.pid[unit] if active else "0", "ActiveState": "active" if active else "inactive",
                "Result": "success", "Restart": "on-failure"}[field]

    def running(self, unit, release):
        return self.state(unit) == "active" and self.current == release

    def term(self, pid, sig):
        self.assertEqual(sig, signal.SIGTERM)
        proc = self.proc / str(pid)
        (proc / "status").unlink()
        proc.rmdir()
        self.events.append(("term", pid))

    def link(self, current, target):
        self.assertEqual(current, self.current)
        self.current = target

    def start(self, unit, release):
        self.assertEqual(self.current, release)
        self.fake_process(unit)
        self.events.append(("start", unit))

    def execute(self, statement):
        with closing(sqlite3.connect(self.jobs)) as db:
            db.execute(statement)
            db.commit()

    def deploy(self):
        up.stage(self.record, self.source, "candidate", self.old)
        up.transition(self.record, self.old, self.new, False)

    def test_picker_switch_keeps_live_importer_and_its_exact_items(self):
        state = up.manifest(self.old)
        state['commit'] = picker.BASE_COMMIT
        (self.old.parent / "manifest.json").write_text(json.dumps(state))
        (self.source / up.base.PACKAGE / "material_picker.py").write_text("# picker")
        picker.stage(self.record, self.source, "candidate", self.old)
        self.execute("UPDATE items SET stage='uploading' WHERE id=2")
        picker.transition(self.record, self.old, self.new)
        self.assertEqual(self.events, [("term", 654), ("start", up.base.LIB)])
        self.execute("UPDATE items SET state='ready' WHERE id=2")
        picker.transition(self.record, self.new, self.old, rollback=True)
        self.assertEqual(self.events, [("term", 654), ("start", up.base.LIB)] * 2)
        self.assertTrue(up.base.pending(up.JOBS, "SELECT 1 FROM items WHERE id=2 AND state='ready'"))
        self.assertTrue(up.base.pending(up.JOBS, "SELECT 1 FROM items WHERE id=1 AND claim='claim1'"))
        up.verify(self.old)

    def test_checkpoint_handoff_and_live_receipts_survive_rollback(self):
        self.deploy()
        self.assertEqual(self.events, [("term", 321), ("term", 654),
                                       ("start", up.WORKER), ("start", up.base.LIB)])
        for path in [self.jobs, *list((self.record / "backup").glob("*sqlite3"))]:
            with closing(sqlite3.connect(path)) as conn:
                self.assertEqual(conn.execute("SELECT received FROM items ORDER BY id").fetchall(),
                                 [(113,), (884,), (1000,)])
        self.assertEqual(len(list((self.record / "backup").glob("deploy-*.sqlite3"))), 1)
        self.execute("UPDATE items SET state='ready' WHERE id=3")
        up.transition(self.record, self.new, self.old, True)
        self.assertEqual(self.current, self.old)
        self.assertEqual(self.unit.read_bytes(), b"untouched")
        self.assertTrue(up.base.pending(up.JOBS, "SELECT 1 FROM items WHERE id=3 AND state='ready'"))
        up.verify(self.old)

    def test_no_signal_across_upload_or_remote_write_or_active_readback(self):
        up.stage(self.record, self.source, "candidate", self.old)
        for state, stage in (("downloading", "uploading"), ("checking", "submitting"),
                             ("checking", "checking")):
            self.execute(f"UPDATE items SET stage='{stage}',state='{state}' WHERE id=1")
            with self.assertRaisesRegex(RuntimeError, "Active upload"):
                up.transition(self.record, self.old, self.new, False)
        self.assertEqual(self.events, [])

    def test_filtered_queue_is_never_given_to_an_old_worker(self):
        self.deploy()
        self.events.clear()
        self.execute("UPDATE runs SET status='queued',ratio='9:16'")
        with self.assertRaisesRegex(RuntimeError, "filtered import"):
            up.transition(self.record, self.new, self.old, True)
        self.assertEqual(self.events, [])
        self.assertEqual(self.current, self.new)

    def test_filtered_job_arriving_during_handoff_keeps_new_release(self):
        self.deploy()
        self.events.clear()
        with patch.object(up.os, "kill", side_effect=self.arrival):
            with self.assertRaisesRegex(RuntimeError, "filtered import"):
                up.transition(self.record, self.new, self.old, True)
        self.assertEqual(self.current, self.new)
        self.assertTrue(all(self.running(unit, self.new) for unit in self.pid))

    def arrival(self, pid, sig):
        if pid == 654:
            self.execute("UPDATE runs SET status='listing',ratio='4:5'")
        self.term(pid, sig)

    def test_static_drift_and_missing_handler_refuse_before_signalling(self):
        file = self.sites[0] / next(iter(up.base.BASE))
        file.write_bytes(b"concurrent release")
        with self.assertRaisesRegex(RuntimeError, "Static drift"):
            self.deploy()
        file.write_bytes(b"# original")
        (self.proc / "321/status").write_text("SigCgt: 0\n")
        with self.assertRaisesRegex(RuntimeError, "graceful"):
            self.deploy()
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
