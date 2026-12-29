"""One-shot X Tag prefilter cutover. Run from the verified release's audit directory."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess as sp
import sys
import time
import urllib.request

audit = Path(__file__).resolve().parent
release = audit.parent
backup = audit / 'backup'
api = 'x-tag-auto.service'
link = Path('/opt/x-tag-publisher/current')
health = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
drop = Path('/run/systemd/system/x-tag-auto.service.d/zz-income-prefilter-01a2bfea.conf')
db = 'file:/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3?mode=ro'
module = 'x_tag_metric_prefilter.py'
previous = Path((backup / 'current').read_text().strip())
live = Path((backup / 'live').read_text().strip())
original = '66ad84062ee1a642d9ecc9d249066880a536114fa0e967aa62dffacd9d2eba9c'
candidate = 'ba4f12e8147f39e05584a7cf38dccdadaa91a7ee46f27ec0b5a114acf87d2f84'


def log(*args):
    print(time.strftime('%F %T %z'), *args, flush=True)


def run(*argv):
    return sp.check_output([str(v) for v in argv], text=True).strip()


def prop(key):
    return run('systemctl', 'show', api, '-p', key, '--value')


def pid():
    return prop('MainPID')


def base():
    return Path('/proc', pid(), 'cwd').resolve(strict=True)


def check_files():
    for old, new in [(live, release / 'xlive'), (previous, release / 'x')]:
        assert hashlib.sha256((old / module).read_bytes()).hexdigest() == original
        assert hashlib.sha256((new / module).read_bytes()).hexdigest() == candidate
        run('diff', '-qr', '--exclude=__pycache__', '--exclude=' + module, old, new)
    assert (backup / 'auto-before.sqlite3').stat().st_size > 0
    assert prop('TimeoutStopUSec') == 'infinity'


def point(before, after):
    assert link.is_symlink() and link.resolve() == before
    temp = link.with_name('current.income.' + str(os.getpid()))
    temp.symlink_to(after)
    os.replace(temp, link)


@contextlib.contextmanager
def owner(tree):
    # Retain the separate in-use and next-start trees of the preceding release.
    # Only the old API main process receives TERM; its non-daemon threads finish.
    drop.parent.mkdir(exist_ok=True, parents=True)
    with drop.open('x') as f:
        f.write('[Service]\nKillMode=mixed\nTimeoutStopSec=infinity\nWorkingDirectory='
                + str(tree) + '\nEnvironment=X_TAG_SELECTION_BASE=' + str(tree) + '\n')
    try:
        run('systemctl', 'daemon-reload')
        assert prop('WorkingDirectory') == str(tree) and prop('KillMode') == 'mixed'
        yield
    finally:
        drop.unlink()
        run('systemctl', 'daemon-reload')


@contextlib.contextmanager
def boundary(name):
    # Block on the same flock used by x_auto_post_runner. Never replace/unlink a lock.
    path = Path('/run/x-tag-auto', name + '.lock')
    with path.open('rb') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert os.path.samestat(os.fstat(handle.fileno()), path.stat())
        yield


def ready(tree):
    for _ in range(50):
        if prop('ActiveState') == 'active' and base() == tree:
            env = Path('/proc', pid(), 'environ').read_bytes().split(bytes([0]))
            assert b'X_TAG_SELECTION_BASE=' + os.fsencode(tree) in env
            try:
                with urllib.request.urlopen('http://127.0.0.1:18843/health', timeout=2) as r:
                    if r.status == 200:
                        return
            except OSError:
                pass
        time.sleep(.4)
    raise RuntimeError('API readiness failed')


def activate(action):
    check_files()
    prior, target = previous, release / 'x'
    old, new = live, release / 'xlive'
    if action == 'rollback':
        prior, target, old, new = target, prior, new, old
        if base() == prior:
            old, new = prior, target
    if link.resolve() == target and base() == new:
        ready(new)
        log('already active', new)
        return
    assert link.resolve() == prior and base() == old and not drop.exists()
    ready(old)
    if action == 'check':
        log('verified', old, '=>', new)
        return
    before_pid = pid()
    d = audit / (action + '-' + time.strftime('%Y%m%dT%H%M%S'))
    d.mkdir(mode=0o700)
    baseline = d / 'schedulers-before.json'
    after = d / 'schedulers-after.json'
    log('waiting on existing runner lock', before_pid, d)
    with boundary('runner'):
        log('runner released its lock')
        check_files()
        assert link.resolve() == prior and base() == old and pid() == before_pid
        run(sys.executable, health, 'snapshot', '--lane', 'x', '--output', baseline)
        with contextlib.closing(sqlite3.connect(db, uri=True, timeout=3)) as c:
            floor = c.execute('SELECT max(id) FROM x_auto_event').fetchone()[0]
        (d / 'event_floor').write_text(str(floor))
        try:
            with boundary('scheduler'), owner(new):
                assert pid() == before_pid and base() == old and prop('ActiveState') == 'active'
                point(prior, target)
                try:
                    run('systemctl', 'restart', api)
                    ready(new)
                    assert pid() != before_pid
                except Exception:
                    if link.resolve() == target:
                        point(target, prior)
                    raise
            log('activated', pid(), base(), 'event floor', floor)
        except Exception:
            if link.resolve() == prior and (prop('ActiveState') != 'active' or base() != old):
                with owner(old):
                    run('systemctl', 'restart', api)
                    ready(old)
            raise
        finally:
            code = sp.call([sys.executable, health, 'restore', '--lane', 'x', '--baseline',
                            str(baseline), '--wait-seconds', '25', '--output', str(after)],
                           stdout=sp.DEVNULL)
            result = json.loads(after.read_text())
            log('scheduler restore', result['ok'], len(result['checks']), result['started'],
                [r['unit'] for r in result['checks'] if not r['ok']])
            if code or not result['ok']:
                raise RuntimeError('inspect scheduler recovery report')
    ready(new)
    assert link.resolve() == target and not drop.exists()
    log('done', action, pid(), new)


if __name__ == '__main__':
    if not __debug__ or sys.argv[1:] not in (['check'], ['apply'], ['rollback']):
        raise SystemExit('use python3 cutover.py check|apply|rollback')
    activate(sys.argv[1])
