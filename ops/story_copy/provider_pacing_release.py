"""Stage GitHub revisions and switch only caption consumers after natural drain."""

import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time


SHARED = Path('/opt/story-copy/current')
TT = Path('/opt/tt-promotion/current')
WORKER = 'story-copy-worker.service'
TIMER = 'tt-promotion-copy.timer'
ONESHOT = 'tt-promotion-copy.service'
CAPTIONS = Path('/mnt/data-disk/story-copy/captions.sqlite3')
PROMOTION = Path('/mnt/data-disk/tt-promotion/promotion.sqlite3')
GATE = Path('/mnt/data-disk/story-copy/work/provider-gate/state.json')
BASE_SHARED = '501daa7db11e6e5b4a572a919bedb4bf9de3fe03'
BASE_TT = '4aff875638a82f7eccfecbfa11b5caca1046480f'
SHARED_FILES = ['features/story_copy/' + n + '.py' for n in
                ('generator', 'provider_gate', 'store', 'worker')]
TT_FILES = ['features/tt_promotion/pub_copy.py']
PROTECTED = ('tt-promotion.service', 'tt-auto-post-service.service', 'x-tag-auto.service',
             'fb-auto-post-service.service', 'pipeline-coordinator.service', 'drama-material-service.service')


def call(*args):
    return subprocess.check_output([str(x) for x in args], text=True).strip()


def field(unit, name):
    return call('systemctl', 'show', unit, '-p', name, '--value')


def pids():
    return {u: field(u, 'MainPID') for u in PROTECTED}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')


def connect(path, readonly=False):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro' if readonly else str(path),
                           uri=readonly, timeout=3)


def backup(source, dest):
    if dest.exists():
        raise RuntimeError('Refusing to overwrite backup: ' + str(dest))
    with closing(connect(source, True)) as reader, closing(sqlite3.connect(dest)) as writer:
        reader.backup(writer, pages=2048, sleep=.1)
        if writer.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('Backup failed integrity check')
    os.chmod(dest, 0o600)


def git_blob(repo, rev, relative, absent=False):
    if absent and subprocess.run(['git', '-C', str(repo), 'cat-file', '-e', rev + ':' + relative],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        return None
    return subprocess.check_output(['git', '-C', str(repo), 'show', rev + ':' + relative])


def stage_one(repo, root, link, name, base, rev, files):
    old = link.resolve(strict=True)
    new = root / name
    shutil.copytree(old, new, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    hashes = {}
    for relative in files:
        before = git_blob(repo, base, relative, absent=True)
        current = (old / relative).read_bytes() if (old / relative).exists() else None
        if current != before:
            raise RuntimeError('Live file differs from reviewed base: ' + relative)
        after = git_blob(repo, rev, relative)
        target = new / relative
        if target.is_symlink():
            raise RuntimeError('Changed source unexpectedly symlinked: ' + relative)
        target.write_bytes(after)
        hashes[relative] = dict(before=digest(before) if before else None, after=digest(after))
    return dict(link=str(link), before=str(old), after=str(new), base=base, revision=rev, files=hashes)


def stage(args):
    root = args.root
    root.mkdir(parents=True, exist_ok=False)
    os.chmod(root, 0o755)
    (root / 'backup').mkdir(mode=0o700)
    state = dict(shared=stage_one(args.repo, root, SHARED, 'shared', BASE_SHARED, args.shared, SHARED_FILES),
                 tt=stage_one(args.repo, root, TT, 'tt', BASE_TT, args.tt, TT_FILES))
    pin = root / 'tt/features/story_copy'
    if not pin.is_symlink():
        raise RuntimeError('Inspect TT provider dependency before changing it')
    pin.unlink()
    pin.symlink_to(root / 'shared/features/story_copy', target_is_directory=True)
    for source, name in [(CAPTIONS, 'captions.sqlite3'), (PROMOTION, 'promotion.sqlite3')]:
        print('Backing up', source, flush=True)
        backup(source, root / 'backup' / name)
    for unit in (WORKER, ONESHOT, TIMER):
        (root / 'backup' / unit).write_text(call('systemctl', 'cat', unit) + '\n')
    if GATE.exists():
        shutil.copy2(GATE, root / 'backup/provider-state.json')
    write_json(root / 'manifest.json', state)
    shutil.copy2(Path(__file__), root / 'release.py')
    print(json.dumps(dict(staged=str(root), revisions=[args.shared, args.tt])), flush=True)


def point(link, target):
    temp = link.with_name('.pacing-' + str(os.getpid()))
    temp.symlink_to(target, target_is_directory=True)
    os.replace(temp, link)


def check_files(entry, which):
    for rel, hashes in entry['files'].items():
        p = Path(entry[which]) / rel
        actual = digest(p.read_bytes()) if p.exists() else None
        if actual != hashes[which]:
            raise RuntimeError('Release source changed: ' + str(p))


def preserve_cooldown(root, rollback):
    if rollback:
        if not GATE.exists(): return
        gate = json.loads(GATE.read_text())
        if gate['until'] <= time.time(): return
        for path, table in [(CAPTIONS, 'provider_backoff'), (PROMOTION, 'ttp_copy_provider')]:
            with closing(connect(path)) as db:
                suffix = ',NULL' if table == 'provider_backoff' else ''
                db.execute('INSERT OR REPLACE INTO ' + table + ' VALUES(1,?,?' + suffix + ')',
                           (gate['until'], gate['delay']))
                db.commit()
        return
    until = delay = 0
    for path, table in [(CAPTIONS, 'provider_backoff'), (PROMOTION, 'ttp_copy_provider')]:
        with closing(connect(path, True)) as db:
            row = db.execute('SELECT until_at,delay FROM ' + table + ' WHERE id=1').fetchone()
            if row:
                until, delay = max(until, row[0]), max(delay, row[1])
    code = 'from features.story_copy import provider_gate,store; provider_gate.seed_cooldown(store.ROOT / "work",%r,%r)' % (until, delay)
    subprocess.check_call(['/usr/bin/python3', '-B', '-c', code], cwd=root / 'shared')


def wait_idle():
    last_report = 0
    while True:
        with closing(connect(CAPTIONS)) as db:
            try:
                db.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as error:
                if 'locked' not in str(error): raise
                time.sleep(.5)
                continue
            ids = [r[0] for r in db.execute('SELECT id FROM batches WHERE finished IS NULL')]
            busy = ids or db.execute("SELECT 1 FROM jobs WHERE state='generating' LIMIT 1").fetchone()
            if not busy:
                # The write transaction excludes a new claim through the stop.
                last = db.execute('SELECT coalesce(max(id),0) FROM batches').fetchone()[0]
                call('systemctl', 'stop', WORKER)
                db.rollback()
                return last
            db.rollback()
        if time.monotonic() - last_report > 10:
            print('Waiting for existing caption batches', ids, flush=True)
            last_report = time.monotonic()
        time.sleep(.5)


def switch(args, rollback=False):
    root = args.root
    state = json.loads((root / 'manifest.json').read_text())
    before, after = ('after', 'before') if rollback else ('before', 'after')
    for entry in state.values():
        if Path(entry['link']).resolve() != Path(entry[before]):
            raise RuntimeError('A different release is active: ' + entry['link'])
        check_files(entry, before); check_files(entry, after)
    was_timer = field(TIMER, 'ActiveState') == 'active'
    was_worker = field(WORKER, 'ActiveState') == 'active'
    record = dict(at=time.time(), protected_pids=pids(), timer_was_active=was_timer,
                  worker_was_active=was_worker)
    with closing(connect(CAPTIONS, True)) as db:
        record['inflight_batches_before'] = [r[0] for r in db.execute('SELECT id FROM batches WHERE finished IS NULL')]
    mode = 'rollback' if rollback else 'activation'
    write_json(root / (mode + '-start.json'), record)
    try:
        if was_timer: call('systemctl', 'stop', TIMER)
        while field(ONESHOT, 'ActiveState') in ('active', 'activating', 'deactivating'):
            print('Waiting for current TT caption oneshot to finish', flush=True)
            time.sleep(2)
        record['last_previous_batch'] = wait_idle()
        preserve_cooldown(root, rollback)
        for entry in state.values():
            if Path(entry['link']).resolve() != Path(entry[before]):
                raise RuntimeError('Concurrent release detected before activation')
        point(TT, Path(state['tt'][after]))
        point(SHARED, Path(state['shared'][after]))
    finally:
        if was_worker and field(WORKER, 'ActiveState') != 'active':
            call('systemctl', 'start', WORKER)
        if was_timer: call('systemctl', 'start', TIMER)
    record.update(verify(args, rollback))
    if record['protected_pids'] != pids():
        raise RuntimeError('A publishing owner PID changed; investigate before acceptance')
    write_json(root / (mode + '.json'), record)
    print(json.dumps(record), flush=True)


def verify(args, rollback=False):
    root = args.root
    state = json.loads((root / 'manifest.json').read_text())
    which = 'before' if rollback else 'after'
    for entry in state.values():
        check_files(entry, which)
        if Path(entry['link']).resolve() != Path(entry[which]):
            raise RuntimeError('Release link mismatch')
    pid = int(field(WORKER, 'MainPID'))
    if not pid or Path('/proc', str(pid), 'cwd').resolve() != Path(state['shared'][which]):
        raise RuntimeError('Caption worker not serving selected runtime')
    counts = {}
    for source, name, queries in [
        (CAPTIONS, 'captions.sqlite3', {
            'missing_jobs': 'SELECT count(*) FROM old.jobs o LEFT JOIN main.jobs n ON n.key=o.key WHERE n.key IS NULL',
            'changed_final': 'SELECT count(*) FROM old.jobs o JOIN main.jobs n ON n.key=o.key WHERE o.final IS NOT NULL AND o.final IS NOT n.final',
            'changed_drafts': 'SELECT count(*) FROM old.jobs o JOIN main.jobs n ON n.key=o.key WHERE o.draft IS NOT NULL AND o.draft IS NOT n.draft'}),
        (PROMOTION, 'promotion.sqlite3', {
            'missing_copies': 'SELECT count(*) FROM old.ttp_copy o LEFT JOIN main.ttp_copy n ON n.slot_key=o.slot_key WHERE n.slot_key IS NULL',
            'changed_final': "SELECT count(*) FROM old.ttp_copy o JOIN main.ttp_copy n ON n.slot_key=o.slot_key WHERE o.state='final' AND (o.caption_body IS NOT n.caption_body OR o.source IS NOT n.source)",
            'changed_published': "SELECT count(*) FROM old.tt_auto_task o JOIN main.tt_auto_task n ON n.id=o.id WHERE o.status='published' AND (o.publish_id IS NOT n.publish_id OR n.status<>'published')"})]:
        with closing(connect(source, True)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('ATTACH DATABASE ? AS old', ((root / 'backup' / name).as_uri() + '?mode=ro',))
            counts[name] = {key: db.execute(sql).fetchone()[0] for key, sql in queries.items()}
    if any(v for d in counts.values() for v in d.values()):
        raise RuntimeError('Ledger preservation check failed: ' + json.dumps(counts))
    return dict(verified_at=time.time(), caption_pid=pid, ledgers=counts,
                tt_copy_timer=field(TIMER, 'ActiveState'), tt_copy_last_result=field(ONESHOT, 'Result'),
                shared_release=str(SHARED.resolve()), tt_release=str(TT.resolve()))


def main():
    p = argparse.ArgumentParser()
    p.add_argument('mode', choices=['stage', 'activate', 'rollback', 'verify'])
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--repo', type=Path)
    p.add_argument('--shared'); p.add_argument('--tt')
    args = p.parse_args()
    args.root = args.root.resolve()
    if not args.root.is_relative_to(Path('/mnt/data-disk')):
        raise RuntimeError('Release must be on the data disk')
    if call('findmnt', '-nro', 'UUID', '/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Data disk unavailable')
    args.root.parent.mkdir(parents=True, exist_ok=True)
    with (args.root.parent / 'deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.mode == 'stage': stage(args)
        elif args.mode == 'verify': print(json.dumps(verify(args)))
        else: switch(args, rollback=args.mode == 'rollback')


if __name__ == '__main__':
    main()
