#!/usr/bin/env python3
"""Low-priority nightly retention on the CPU data disk. No business writes."""
import argparse
import collections
import contextlib
import datetime
import gzip
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path('/mnt/data-disk')
UUID = '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
DAY = 86400
MR = 'moboreels-library/data'
REPORTS = ('dramawave-campaign-device-insights', 'dramawave-tiktok-campaign-device-insights')
RUN = re.compile(r'20\d{6}T\d{6}-[a-f0-9]{8}')


def read(path):
    with path.open(encoding='utf-8') as f:
        return json.load(f)


def syncdir(path):
    if os.name == 'posix':
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def save(path, data):
    tmp = path.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    syncdir(path.parent)


def stamp(value):
    d = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('timestamp has no timezone')
    return d.timestamp()


def sig(p):
    s = p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ValueError('not a single regular file')
    return (s.st_ino, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink,
            getattr(s, 'st_blocks', (s.st_size + 511) // 512) * 512, s.st_size)


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def disk(path):
    return shutil.disk_usage(path).free


def sql_ro(p):
    return sqlite3.connect(p.absolute().as_uri() + '?mode=ro&immutable=1', uri=True, timeout=1)


def sidecar(p):
    return any(os.path.lexists(str(p) + suffix) for suffix in ('-wal', '-shm', '-journal'))


class InUse:
    """Snapshot real file handles, working directories and explicit runtime paths."""
    def __init__(self, root):
        self.root = root
        self.paths = set()
        self.commands = ''
        self.probed = 0

    def refresh(self, force=False):
        if not force and time.monotonic() - self.probed < 5:
            return
        paths, cmds = set(), []
        prefix = str(self.root) + '/'
        for pid in Path('/proc').glob('[0-9]*'):
            if pid.name in (str(os.getpid()), str(os.getppid())):
                continue
            try:
                cmds.append((pid/'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='ignore'))
                for fd in [pid/'cwd', *(pid/'fd').iterdir()]:
                    try:
                        value = os.readlink(fd)
                        if value.startswith(prefix):
                            paths.add(value)
                    except FileNotFoundError:
                        continue
            except (FileNotFoundError, ProcessLookupError):
                continue
        self.paths, self.commands, self.probed = paths, '\n'.join(cmds), time.monotonic()

    def active(self, path, force=False):
        self.refresh(force)
        s = str(path)
        return s in self.commands or any(v == s or v.startswith(s+'/') for v in self.paths)


class Job:
    def __init__(self, root, state, apply, now):
        self.root, self.state, self.apply = root, state, apply
        self.cut = now - 14 * DAY
        self.device = root.stat().st_dev
        self.busy = InUse(root)
        self.start = int(time.time())
        self.stats = collections.defaultdict(collections.Counter)
        self.protected = collections.Counter()
        self.errors = []
        self.keep = {}
        self.preview = []
        self.audit = None
        self.area = 'setup'
        self.freed = 0

    def directory(self, path):
        need(self.root in path.parents and path.resolve(strict=True) == path
             and path.is_dir() and path.stat().st_dev == self.device, 'unsafe directory')
        return path

    def record(self, action, path, **details):
        if self.audit:
            print(json.dumps(dict(ts=int(time.time()), group=self.area, action=action,
                                  path=str(path.relative_to(self.root)), **details), ensure_ascii=False),
                  file=self.audit, flush=True)

    def issue(self, path, ex):
        info = dict(group=self.area, path=str(path.relative_to(self.root)),
                    error=type(ex).__name__, reason=str(ex)[:180])
        self.errors.append(info)
        self.record('error', path, reason=info['reason'])

    def skip(self, path, reason):
        self.protected[self.area+'/'+reason] += 1
        self.record('keep', path, reason=reason)

    def fileset(self, paths, old=True):
        selected, parents = {}, set()
        for p in paths:
            if p.parent not in parents:
                parents.add(self.directory(p.parent))
            s = sig(p)
            need(p.lstat().st_dev == self.device, 'foreign mount')
            if old:
                need(max(s[1], s[2]) < self.cut*10**9, 'recent file')
            selected[p] = s
        return selected

    def remove(self, directory, selected, guard, reason, rmdir=False, target=None):
        if not selected:
            return
        self.directory(directory)
        target = target or directory
        if self.busy.active(target):
            self.skip(target, 'in-use')
            return False
        guard()
        amount = sum(s[4] for s in selected.values())
        self.record('plan', target, reason=reason, count=len(selected), bytes=amount)
        if not self.apply:
            self.stats[self.area].update(candidates=1, files=len(selected), bytes=amount)
            self.preview.append(dict(path=target.relative_to(self.root).as_posix(), reason=reason))
            return
        count = total = 0
        try:
            for p, old in selected.items():
                if count % 256 == 0:
                    if count:
                        time.sleep(.055)
                    need(not self.busy.active(target,force=count==0), 'became active')
                    guard()
                need(p.resolve(strict=True) == p and sig(p) == old and p.lstat().st_dev == self.device,
                     'file changed before unlink')
                p.unlink()
                count += 1
                total += old[4]
            if rmdir:
                s = directory.lstat()
                directory.rmdir()
                total += getattr(s, 'st_blocks', 0) * 512
        finally:
            self.freed += total
            self.stats[self.area].update(batches=int(count > 0), files=count, bytes=total)
            self.record('removed', target, reason=reason, count=count, bytes=total)
        return True

    def archive(self, source, dest, include=None, extra=None):
        """Write, fully read back and fsync before replacing a rollback point."""
        self.directory(source)
        if not self.apply:
            return
        self.directory(dest.parent)
        if include is None:
            include = []
            def fail(exc):
                raise exc
            for here, dirs, files in os.walk(source, onerror=fail):
                for d in dirs:
                    self.directory(Path(here)/d)
                include.extend(Path(here)/f for f in files)
        meta = self.fileset(include, old=False)
        need(meta and disk(self.root) > sum(v[5] for v in meta.values()) + 256*1024**2,
             'insufficient workspace for archive')
        index = {p.relative_to(self.root).as_posix(): v[5] for p, v in meta.items()}
        tmp = dest.with_name(dest.name+'.part')
        try:
            with tmp.open('wb') as raw:
                with tarfile.open(fileobj=raw, mode='w:gz', compresslevel=2) as out:
                    for p in meta:
                        out.add(p, arcname=p.relative_to(self.root).as_posix(), recursive=False)
                    if extra:
                        extra(out, index)
                raw.flush()
                os.fsync(raw.fileno())
            with tarfile.open(tmp, 'r:gz') as arc:
                got = {m.name:m.size for m in arc if m.isfile()}
            need(got == index, 'archive inventory mismatch')
            with gzip.open(tmp, 'rb') as raw:
                while raw.read(1024*1024):
                    pass
            need(all(sig(p) == v for p,v in meta.items()), 'source changed during archive')
            os.replace(tmp, dest)
            syncdir(dest.parent)
            self.record('archived', source, target=dest.name, files=len(index))
        finally:
            if tmp.exists():
                tmp.unlink()

    def rollback(self, key, folder, include=None, extra=None):
        dest = self.state / (key+'.tgz')
        self.archive(folder, dest, include, extra)
        self.keep[key] = str(folder.relative_to(self.root))
        return dest

    def run(self):
        start_free = disk(self.root)
        for area, fn in [('mobo', mobo), *((name, reports) for name in REPORTS),
                         ('databases', databases)]:
            self.area = area
            self.stats[area] = collections.Counter()
            try:
                fn(self)
            except Exception as ex:
                self.issue(self.root, ex)
        return dict(start=self.start, end=int(time.time()), cutoff=int(self.cut),
                    mode='apply' if self.apply else 'preview', groups=self.stats, keep=self.keep,
                    protected=self.protected, errors=self.errors, removed_bytes=self.freed, preview=self.preview,
                    free_before=start_free, free_after=disk(self.root))


def completed(job):
    return (job.get('status') == 'succeeded' and job.get('stage') == 'completed'
            and job.get('verified', 0) > 0 and job['verified'] == job.get('processed'))


def sync_jobs(path):
    # Read only a stable checkpoint. Never open the running ledger for writing.
    for _ in range(5):
        old = sig(path)
        wal = path.with_name(path.name+'-wal')
        if not wal.exists() or wal.stat().st_size == 0:
            with contextlib.closing(sql_ro(path)) as db:
                rows = {i:json.loads(v) for i,v in db.execute('SELECT run_id,payload FROM sync_run')}
            if sig(path) == old and (not wal.exists() or wal.stat().st_size == 0):
                return rows
        time.sleep(.4)
    raise ValueError('sync ledger busy, retry on next run')


def mobofiles(job, base, rid, row, backup=False):
    need(re.fullmatch('[a-f0-9]{32}',rid) and completed(row), 'unverified sync')
    p = job.directory(base/rid)
    src = read(p/'source-complete.json')
    need(src['total'] == row['verified'] and int(src['pages']) > 0, 'source count differs')
    names = {'source-complete.json','plan.json'} | {'page-%05d.json'%i for i in range(1, int(src['pages'])+1)}
    need(set(os.listdir(p)) == names, 'unexpected sync contents')
    if backup:
        plan = read(p/'plan.json')
        need(plan['run_id'] == rid and len(plan['records']) == row['verified'], 'invalid rollback plan')
    return [p/n for n in sorted(names)]


def mobo(job):
    import io
    base = job.directory(job.root/MR/'sync-runs')
    ledger = base.parent/'sync.sqlite3'
    rows = sync_jobs(ledger)
    valid = []
    for rid, row in rows.items():
        if not re.fullmatch('[a-f0-9]{32}',rid) or not (base/rid).exists():
            continue
        try:
            if not completed(row):
                job.skip(base/rid, 'unfinished-or-failed')
                continue
            valid.append((stamp(row['finished_at']),rid))
        except Exception as ex:
            job.issue(base/rid, ex)
    valid.sort(reverse=True)
    need(valid, 'no verified sync')
    keep = None
    for _,rid in valid:
        try:
            files = mobofiles(job, base, rid, rows[rid], backup=True)
            keep = rid
            break
        except Exception as ex:
            job.issue(base/rid, ex)
    need(keep, 'no complete rollback batch')
    job.keep['mobo'] = str((base/keep).relative_to(job.root))
    expired = [i for end,i in valid if end < job.cut and i!=keep and (base/i).stat().st_mtime < job.cut]
    if not expired:
        return

    def add_record(arc, index):
        payload = json.dumps(rows[keep]).encode('utf-8')
        item = tarfile.TarInfo('sync-run-receipt.json')
        item.size, item.mode = len(payload), 0o600
        arc.addfile(item, io.BytesIO(payload))
        index[item.name] = item.size

    backup = job.rollback('mobo', base/keep, files, add_record)
    backup_sig = sig(backup) if job.apply else None
    for rid in expired:
        p = base/rid
        try:
            if job.busy.active(p) or rid in job.busy.commands:
                job.skip(p, 'busy')
                continue
            selected = job.fileset(mobofiles(job,base,rid,rows[rid]))

            def guard():
                if job.apply:
                    need(sig(backup) == backup_sig, 'lost verified backup')
                need(sync_jobs(ledger).get(rid) == rows[rid], 'sync changed')
            job.remove(p, selected, guard, 'verified-sync', rmdir=True)
        except Exception as ex:
            job.issue(p, ex)


INTERVAL = r'\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}'
TOP = re.compile(r'(?:act_)?\d+(?:\.(?:status|info|campaign-scope)\.json|'
                 r'-(?:campaign-(?:ios|android|other)-)?'+INTERVAL+r'\.(?:snapshot\.json|complete\.json|jsonl))')
PART = re.compile(r'(?:(?:request-batches/)?campaign-parts/\d+-'+INTERVAL+r'/[a-f0-9]+'
                  r'|request-batches/\d+-'+INTERVAL+r')\.(?:jsonl|complete\.json)')


def payload(job,p,archived):
    # Only disposable query data. Do not touch receipts, reservations or pointers.
    paths, empty = [], []
    for child in p.iterdir():
        if TOP.fullmatch(child.name) or (archived and child.name == 'events.jsonl'):
            paths.append(child)
        elif child.name in ('campaign-parts','request-batches'):
            job.directory(child)
            def fail(exc):
                raise exc
            for here, subdirs, names in os.walk(child,topdown=False,onerror=fail):
                directory = job.directory(Path(here))
                for sub in subdirs:
                    job.directory(directory/sub)
                for name in names:
                    f = directory/name
                    need(PART.fullmatch(f.relative_to(p).as_posix()), 'unrecognized nested payload')
                    paths.append(f)
                empty.append(directory)
    return paths, empty


def report_guard(base, folder):
    latest = (base/'latest_run.txt').read_text().strip()
    need(RUN.fullmatch(latest) and latest != folder.name, 'current report')
    metadata = folder/'pending-metadata.json'
    need(not metadata.exists() or read(metadata)==[], 'pending metadata')
    # TT uses a separate durable tracker after importing earlier run snapshots.
    if base.name==REPORTS[1]:
        need((base/'pending_refresh/initialized.json').is_file(), 'refresh tracker not initialized')
    for notice in (folder/'notifications').glob('*.json'):
        value = read(notice)
        need(isinstance(value,dict) and value.get('status') in ('sent','success'), 'unsettled notification')


def reports(job):
    base = job.directory(job.root/job.area)
    if any(job.busy.active(base/name) for name in ('workflow.lock','collector.lock')):
        job.skip(base,'report-workflow-active')
        return
    runs = job.directory(base/'runs')
    latest = (base/'latest_run.txt').read_text().strip()
    need(RUN.fullmatch(latest) and (runs/latest).is_dir(), 'invalid latest pointer')
    protected = {latest}
    successful, expired, depends = [], [], {}
    for folder in runs.iterdir():
        if not RUN.fullmatch(folder.name):
            continue
        try:
            job.directory(folder)
            manifest = folder/'manifest.json'
            if manifest.exists():
                source = read(manifest).get('reuse_api_run')
                if source:
                    depends[folder.name] = Path(source).name
            st = read(folder/'status.json')
            status = st.get('status')
            if status not in ('success','partial','failed') or not st.get('finished_at'):
                protected.add(folder.name)
                job.skip(folder, 'no-confirmed-end')
                continue
            finished = stamp(st['finished_at'])
            if (status=='success' and not st.get('dry_run') and manifest.is_file()
                    and st.get('accounts_total',0)>0 and st.get('accounts_done')==st['accounts_total']):
                successful.append((finished,folder))
            if max(finished, folder.stat().st_mtime, (folder/'status.json').stat().st_mtime) >= job.cut:
                protected.add(folder.name)
            else:
                expired.append((folder,status))
        except Exception as ex:
            protected.add(folder.name)
            job.issue(folder, ex)
    need(successful, 'no complete production run')
    keep = max(successful)[1]
    protected.add(keep.name)
    # A referenced source can be needed even when its own run is old.
    protected.update(depends.values())
    job.keep[job.area] = str(keep.relative_to(job.root))
    todo = [(p,s) for p,s in expired if p.name not in protected and
            any(TOP.fullmatch(f.name) or f.name in ('campaign-parts','request-batches')
                or (s!='success' and f.name=='events.jsonl') for f in p.iterdir())]
    if not todo:
        return
    need(any(TOP.fullmatch(x.name) and x.name.endswith('.snapshot.json')
             for x in keep.iterdir()), 'latest success lacks rollback material')
    dest = job.rollback(job.area,keep)
    proof = sig(dest) if job.apply else None
    for p,status in todo:
        try:
            if job.busy.active(p) or p.name in job.busy.commands:
                job.skip(p,'busy')
                continue
            initial = sig(p/'status.json')
            st = read(p/'status.json')
            need(st.get('status')==status and stamp(st['finished_at'])<job.cut
                 and max(initial[1],initial[2])<job.cut*10**9, 'report changed')
            try:
                report_guard(base, p)
            except ValueError:
                job.skip(p,'unsettled-or-current')
                continue
            partial = status != 'success'
            paths, empty = payload(job,p,partial)
            if not paths:
                continue
            selected = job.fileset(paths)
            before = p.stat().st_mtime_ns
            if partial:
                # Keep the entire closed, incomplete run, including resumable data.
                saved = job.state/'recovery'/(job.area+'-'+p.name+'.tgz')
                need(not saved.exists(), 'existing recovery archive, inspect changed run')
                job.archive(p,saved)
            pending = partial and job.apply
            archive_sig = sig(saved) if pending else None
            need(before == p.stat().st_mtime_ns, 'run changed before cleanup')

            def guard():
                need(sig(p/'status.json') == initial, 'report status changed')
                need(not any(job.busy.active(base/n) for n in ('workflow.lock','collector.lock')),
                     'report workflow started')
                report_guard(base,p)
                if job.apply:
                    need(sig(dest) == proof, 'lost rollback')
                if pending:
                    need(sig(saved) == archive_sig, 'lost recovery')
            removed = job.remove(p,selected,guard,'archived-incomplete' if partial else 'finished-report')
            if removed:
                for d in empty:
                    try:
                        s = d.lstat()
                        job.directory(d).rmdir()
                        job.freed += getattr(s,'st_blocks',0)*512
                        job.stats[job.area]['bytes'] += getattr(s,'st_blocks',0)*512
                    except OSError:
                        pass
        except Exception as ex:
            job.issue(p,ex)


# Two schema markers and a small stable sample identify the database lineage
# across otherwise unrelated release directories. No row values are persisted.
FAMILIES = [
    ('meta-cover','cover_creatives','materials','account_id creative_id created_at'),
    ('meta-jobs','fb_asset_delete_v2_jobs','fb_asset_delete_v2_receipts','job_id created_at'),
    ('facebook','fb_auto_run','fb_auto_template','id slot_key created_at_utc'),
    ('dispatch','pipeline_job','pipeline_receipt','id source_key source_id'),
    ('tiktok','tt_auto_run','tt_auto_template','id run_key'),
    ('x-tag','x_auto_run','x_tag_task_activity x_auto_mobo_upcoming','id run_key'),
    ('x-standard','x_auto_run','x_auto_unselected_retry_audit','id run_key'),
    ('social','social_facebook_source','social_facebook_pool_owner','site_id'),
    ('x-posts','x_video_publish_task','x_tag_queue_selection','id batch_id material_id'),
    ('youtube','drama_material_job','drama_youtube_publish','id job_id'),
    ('x-accounts','x_post_queue','x_authorized_account','id idempotency_key'),
    ('copy','jobs','reviewed_facts','key product created'),
    ('opay','material_dim','google_asset_mapping','custom_source_id product'),
    ('ad-monitor','run_log','scope_state','id started_at'),
    ('appeals','ad_material','appeal_rounds','ad_id mid tag'),
    ('comment-watch','events','comment_text','account cid published'),
]
BACKUP = re.compile(r'(?:^|[./_-])(?:backups?|before|prior)(?=[./_-]|$)', re.I)
EXT = re.compile(r'\.(?:sqlite3?|db)(?:\.bak)?$', re.I)
MIN_SIZE = 350 * 1024**2


def inspect_db(path):
    with contextlib.closing(sql_ro(path)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if not r[0].startswith('sqlite_')}
        family = [f for f in FAMILIES if f[1] in tables and tables.intersection(f[2].split())]
        need(len(family)==1, 'unrecognized schema')
        key, table, _, fields = family[0]
        columns = {}
        for name in tables:
            need(re.fullmatch('[A-Za-z0-9_]+', name), 'unexpected identifier')
            columns[name] = {r[1] for r in db.execute('PRAGMA table_info("'+name+'")')}
        need(set(fields.split()) <= columns[table], 'missing lineage fields')
        query = 'SELECT '+','.join('"'+f+'"' for f in fields.split())+' FROM "'+table+'" NOT INDEXED LIMIT 8'
        sample = set(db.execute(query))
        return key, columns, sample


def config_paths():
    parts = []
    for pattern in ('etc/systemd/system/*.service','etc/systemd/system/*.service.d/*.conf',
                    'etc/cron.d/*','var/spool/cron/*','etc/crontab','etc/nginx/conf.d/*.conf'):
        for p in Path('/').glob(pattern):
            if p.is_file():
                parts.append(p.read_text(errors='ignore'))
    return '\n'.join(parts)


SKIP_TREES = {'storage-maintenance','root-storage-20260915','ai-public-links',
              'fb-auto-post-public','codex-image-api/jobs','youtube-auto-publish/generation',
              'tt-resource-discovery/snapshots','fb-page-current-20261123/history',
              'codex-workers','codex/tasks','codex/workspaces','drama-nightly-publisher/evidence',
              'pipeline-node-cpu/pipeline-dispatch', MR+'/sync-runs', *REPORTS}


def backup_tree(rel):
    # All historical release layouts put the first backup marker at or above
    # directory four, or use a before/prior filename in a shallower directory.
    if rel.name in {'__pycache__','node_modules','venv','.venv','overlay2','.codex'} or rel.name.endswith('.git'):
        return False
    path = rel.as_posix()
    return path not in SKIP_TREES and (len(rel.parts)<=3 or bool(BACKUP.search(path)))


def scan(job):
    dirs, found, links = [job.root], [], set()
    while dirs:
        parent = dirs.pop()
        try:
            with os.scandir(parent) as it:
                for e in it:
                    if e.is_symlink():
                        if EXT.search(e.name) or e.is_dir():
                            try:
                                links.add(Path(e.path).resolve())
                            except (RuntimeError, OSError):
                                continue
                    elif e.is_dir(follow_symlinks=False):
                        if (backup_tree(Path(e.path).relative_to(job.root)) and
                                (e.stat().st_dev if os.name=='posix' else Path(e.path).stat().st_dev) == job.device):
                            dirs.append(Path(e.path))
                    elif EXT.search(e.name) and e.is_file(follow_symlinks=False):
                        p = Path(e.path)
                        rel = p.relative_to(job.root).as_posix()
                        if BACKUP.search(rel) and e.stat().st_size >= MIN_SIZE:
                            found.append(p)
        except FileNotFoundError:
            continue
        except OSError as ex:
            job.issue(parent,ex)
    return found, links


def verified(p, s, proofs, job):
    name = p.relative_to(job.root).as_posix()
    if proofs.get(name) == list(s):
        return True
    if not job.apply:
        return False
    need(sig(p)==s and not sidecar(p), 'backup changed')
    with contextlib.closing(sql_ro(p)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA temp_store=MEMORY')
        need(db.execute('PRAGMA quick_check(1)').fetchall()==[('ok',)], 'backup quick_check failed')
    need(sig(p)==s and not sidecar(p), 'backup changed during verification')
    proofs[name] = list(s)
    save(job.state/'verified.json',proofs)
    job.record('verified',p)
    return True


def databases(job):
    from collections import defaultdict
    proof_file = job.state/'verified.json'
    proofs = read(proof_file) if proof_file.exists() else {}
    found, links = scan(job)
    cfg = config_paths()
    groups = defaultdict(list)
    for p in found:
        try:
            rel = p.relative_to(job.root).as_posix()
            if (sidecar(p) or p.lstat().st_nlink!=1 or p in links or links.intersection(p.parents)
                    or rel in cfg or job.busy.active(p) or p.resolve(strict=True)!=p
                    or re.search(r'(?:^|[./_-])(?:test|tmp|scratch|rehearsal|partial|mock)(?=[./_-]|$)',rel,re.I)):
                job.skip(p,'busy-linked-or-unsafe')
                continue
            s = sig(p)
            if s[4] < MIN_SIZE or p.lstat().st_dev!=job.device:
                continue
            key, cols, sample = inspect_db(p)
            if not sample:
                # An already verified but empty sample table is never proof
                # of common ownership. Preserve that copy unconditionally.
                if proofs.get(rel) == list(s):
                    job.keep.setdefault('db/'+key,rel)
                job.skip(p,'empty-lineage')
                continue
            groups[key].append((s[1],p,s,cols,sample))
        except (ValueError,sqlite3.Error):
            job.skip(p,'unrecognized-or-invalid')
        except Exception as ex:
            job.issue(p,ex)

    for key, group in groups.items():
        # A protected copy is never visited again as a removal candidate.
        anchors = []
        for ts,p,s,cols,sample in sorted(group,reverse=True):
            try:
                selected = None
                if max(s[1],s[2]) < job.cut*10**9:
                    for newer,keep,proof,schema,rows in anchors:
                        if (newer<=ts or not sample.issubset(rows)
                                or not all(c <= schema.get(t,set()) for t,c in cols.items())):
                            continue
                        if verified(keep,proof,proofs,job):
                            selected = keep,proof
                            break
                if not selected:
                    anchors.append((ts,p,s,cols,sample))
                    job.skip(p,'recent-or-required')
                    continue
                keep,proof = selected

                def guard():
                    need(not sidecar(p) and not sidecar(keep) and sig(keep)==proof and sig(p)==s,
                         'backup or database changed')
                    need(keep.resolve(strict=True)==keep and not job.busy.active(p), 'database in use')
                job.remove(p.parent,{p:s},guard,keep.relative_to(job.root).as_posix(),target=p)
            except Exception as ex:
                job.issue(p,ex)
        for _,p,s,_,_ in anchors:
            name = p.relative_to(job.root).as_posix()
            if proofs.get(name) == list(s):
                job.keep['db/'+key] = name
                break


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--apply',action='store_true')
    modes.add_argument('--preview-at',help='read-only simulation at an ISO timestamp with timezone')
    arg = parser.parse_args()
    need(os.path.ismount(ROOT) and subprocess.check_output(
        ['findmnt','-n','-o','UUID','-T',str(ROOT)],text=True).strip()==UUID,'unexpected data disk')
    state = ROOT/'storage-maintenance/daily/state'
    now = stamp(arg.preview_at) if arg.preview_at else time.time()
    job = Job(ROOT,state,arg.apply,now)
    job.directory(state)
    with contextlib.ExitStack() as stack:
        if arg.apply:
            import fcntl
            lock = stack.enter_context((state/'lock').open('a'))
            try:
                fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('Retention already running')
                return 0
            log = job.directory(state/'logs')/time.strftime('%Y%m%d-%H%M%S.jsonl')
            job.audit = stack.enter_context(log.open('x', encoding='utf-8'))
        summary = job.run()
        if arg.apply:
            job.record('summary',ROOT,result=summary)
            save(state/'latest.json',summary)
        print(json.dumps(summary,ensure_ascii=False))
        return 1 if summary['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
