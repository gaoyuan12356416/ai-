"""Exercise actual removals only inside temporary directories."""
import contextlib
import datetime
import json
import os
import sqlite3
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import retention as r


class Cases(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.state = self.root/'storage-maintenance/daily/state'
        (self.state/'recovery').mkdir(parents=True)
        self.now = time.time()+16*r.DAY
        self.old = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.recent = datetime.datetime.fromtimestamp(self.now-r.DAY,datetime.timezone.utc).isoformat()
        self.job = self.new(True)
        for name,value in [('MIN_SIZE',1),('config_paths',lambda:'')]:
            m = patch.object(r,name,value)
            m.start()
            self.addCleanup(m.stop)

    def new(self,apply):
        j = r.Job(self.root,self.state,apply,self.now)
        j.busy = Mock(commands='',active=Mock(return_value=False))
        return j

    def db(self,name,age=0,owner='abc',col=''):
        p = self.root/'backups'/(name+'.sqlite3')
        p.parent.mkdir(exist_ok=True)
        with contextlib.closing(sqlite3.connect(p)) as c:
            c.executescript('CREATE TABLE fb_auto_run (id INTEGER,slot_key TEXT, created_at_utc TEXT'+col+');'
                            'CREATE TABLE fb_auto_template (id INTEGER);')
            c.execute('INSERT INTO fb_auto_run(id,slot_key,created_at_utc) VALUES(1,?,?)',(owner,self.old))
            c.commit()
        ts = time.time()-age
        os.utime(p,(ts,ts))
        return p

    def test_db_families_age_and_usage(self):
        old = self.db('old',1000)
        keep = self.db('only-suitable',900)
        foreign = self.db('independent',800,'other')
        extra = self.db('more-columns',950,col=',extra TEXT')
        busy = self.db('open',2000)
        wal = self.db('withwal',1800)
        Path(str(wal)+'-wal').touch()
        newest = self.db('unmatched',100,'third')
        recent = self.db('recent',0,'third')
        os.utime(recent,(self.now,self.now))
        self.job.busy.active.side_effect = lambda p,**k:p==busy
        r.databases(self.job)
        self.assertFalse(self.job.errors,self.job.errors)
        self.assertFalse(old.exists())
        self.assertEqual([True]*7,[p.exists() for p in (keep,foreign,extra,busy,wal,recent,self.dbpath())])
        self.assertFalse(newest.exists())
        r.databases(self.job)
        self.assertTrue(keep.exists())
        self.assertTrue(foreign.exists())

    def dbpath(self):
        return self.state/'verified.json'

    def test_failed_integrity_preserves_old(self):
        a,b = self.db('prev',900),self.db('new')
        with patch.object(r,'verified',side_effect=ValueError('bad backup')):
            r.databases(self.job)
        self.assertTrue(a.exists() and b.exists())
        self.assertTrue(self.job.errors)

    def test_last_backup_and_runtime_links(self):
        a,b = self.db('prev',900),self.db('new')
        os.link(a,a.with_suffix('.safe'))
        lone = self.db('only',1200,'independent')
        r.databases(self.job)
        self.assertTrue(all(p.exists() for p in (a,b,lone)))

    def mobo(self):
        base = self.root/r.MR
        base.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(base/'sync.sqlite3')) as c:
            c.execute('CREATE TABLE sync_run (run_id TEXT,payload TEXT)')
            folders=[]
            for i in range(6):
                rid = '%032x'%i
                p = base/'sync-runs'/rid
                p.mkdir(parents=True)
                folders.append(p)
                r.save(p/'source-complete.json',{'total':1,'pages':1})
                r.save(p/'plan.json',{'run_id':rid,'records':[1]})
                r.save(p/'page-00001.json',{'items':[1]})
                row = dict(status={1:'failed',2:'running'}.get(i,'succeeded'),stage='completed',
                           processed=1,verified=1,finished_at=self.recent if i>=4 else self.old)
                c.execute('INSERT INTO sync_run VALUES(?,?)',(rid,json.dumps(row)))
            c.commit()
        return folders

    def test_mobo_preview_apply_retry(self):
        folders=self.mobo()
        j = self.new(False)
        r.mobo(j)
        self.assertTrue(all(p.exists() for p in folders))
        self.assertFalse((self.state/'mobo.tgz').exists())
        (folders[3]/'other.file').touch()
        r.mobo(self.job)
        self.assertTrue(self.job.errors)
        self.assertFalse(folders[0].exists())
        self.assertTrue(all(p.exists() for p in folders[1:]))
        with tarfile.open(self.state/'mobo.tgz') as t:
            self.assertEqual(len(t.getmembers()),4)
            self.assertIn('sync-run-receipt.json',t.getnames())
        r.mobo(self.job)
        self.assertTrue(folders[-1].exists())

    def report(self):
        self.job.area = r.REPORTS[0]
        base = self.root/self.job.area
        folders=[]
        for i in range(10):
            p = base/'runs'/('20260101T01000%d-abcdef01'%i)
            p.mkdir(parents=True)
            folders.append(p)
            status = {1:'running',2:'failed',3:'partial',9:'running'}.get(i,'success')
            r.save(p/'status.json',dict(status=status,accounts_total=1,accounts_done=1,
                                       finished_at=self.recent if i==7 else self.old))
            r.save(p/'manifest.json',dict(reuse_api_run=folders[4].name if i==7 else ''))
            r.save(p/'123.status.json',{})
            r.save(p/'123-2026-01-01_2026-01-01.snapshot.json',{'data':1})
            (p/'events.jsonl').touch()
            nested=p/'request-batches'/'campaign-parts'/'123-2026-01-01_2026-01-01'
            nested.mkdir(parents=True)
            (nested/'aaaa.jsonl').touch()
        (base/'latest_run.txt').write_text(folders[9].name)
        (folders[5]/'notifications').mkdir()
        r.save(folders[5]/'notifications'/'a.json',{'status':'pending'})
        r.save(folders[6]/'pending-metadata.json',[{'account':1}])
        return folders

    def test_reports_apply_and_retry(self):
        folders=self.report()
        r.reports(self.job)
        self.assertFalse(self.job.errors,self.job.errors)
        for i,p in enumerate(folders):
            self.assertEqual((p/'123.status.json').exists(),i not in (0,2,3,8))
            self.assertEqual((p/'request-batches').exists(),i not in (0,2,3,8))
            self.assertTrue((p/'status.json').is_file() and (p/'manifest.json').is_file())
        self.assertEqual(len(list((self.state/'recovery').glob('*.tgz'))),2)
        self.assertTrue((self.state/(self.job.area+'.tgz')).exists())
        r.reports(self.job)
        self.assertFalse(self.job.errors,self.job.errors)

    def test_tt_preserves_uninitialized_and_pending_tracker(self):
        self.report()
        new=self.root/r.REPORTS[1]
        (self.root/r.REPORTS[0]).rename(new)
        self.job.area=r.REPORTS[1]
        p=new/'runs/20260101T010000-abcdef01'
        r.save(p/'waiting-refresh.json',[{'account':1}])
        r.reports(self.job)
        self.assertTrue((p/'123.status.json').exists())
        (new/'pending_refresh').mkdir()
        r.save(new/'pending_refresh/initialized.json',{'version':1})
        r.reports(self.job)
        self.assertFalse((p/'123.status.json').exists())
        self.assertTrue((p/'waiting-refresh.json').exists())
        self.assertTrue((new/'pending_refresh/initialized.json').exists())

    def test_busy_workflow_skips_without_locking(self):
        folders=self.report()
        self.job.busy.active.side_effect=lambda p,**kw:p.name=='collector.lock'
        r.reports(self.job)
        self.assertFalse(self.job.errors)
        self.assertTrue(all((p/'123.status.json').is_file() for p in folders))
        self.assertFalse((self.state/(self.job.area+'.tgz')).exists())

    def test_reports_cannot_archive(self):
        folders=self.report()
        with patch.object(self.job,'archive',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                r.reports(self.job)
        self.assertTrue(all((p/'123.status.json').is_file() for p in folders))

    def test_release_layouts(self):
        for name in ('publish/fb/release/backup','publish/backups/revision/worker',
                     'project/maintenance/20261103/backup','project/release/x'):
            self.assertTrue(r.backup_tree(Path(name)))
        for name in ('project/app/build/temp','codex-image-api/jobs','project/source.git'):
            self.assertFalse(r.backup_tree(Path(name)))

    def test_newer_file_is_not_deleted(self):
        p=self.db('fresh')
        j=r.Job(self.root,self.state,True,time.time())
        with self.assertRaises(ValueError):
            j.fileset([p])
        self.assertTrue(p.exists())


if __name__ == '__main__':
    unittest.main()
