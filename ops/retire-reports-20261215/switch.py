"""One-off cutover for the three reports on the CPU host. No data deletion."""
from hashlib import sha256
from pathlib import Path
import os
import subprocess
import sys
import tarfile
import tempfile

import tt_minis_storage as launcher

ROOT = Path(__file__).resolve().parent
AUDIT = Path('/mnt/data-disk/codex/tasks/retire-reports-20261215')
NG = Path('/etc/nginx/default.d')
SYSTEM = Path('/etc/systemd/system')
JOBS = Path('/root/codex_test')
MIG = Path('/mnt/data-disk/codex/workspaces/storage-migration-20261121')
OLD = {
    'tt-minis-native-growth-auth.conf': 'cfef1a245122d2609e2bfbb7a398d7497d81c9aa5a3ca7f6a4aef18b06f32eac',
    'ai-game-performance-auth.conf': '6b838e38c68b03fe52e97df806482b3e07fc10f772fe280f94e72db4cc6db754',
    'dramawave-attribution-comparison.conf': '04ed514cdcb7090a5cad3433c8b6b3a772e23da7e2bfd23c08eed138b538f8e4',
}
NEW = 'retired-reports.conf'
TIMERS = ['ai-game-performance-refresh.timer', 'cpu-storage-tt-snapshots.timer']
API = 'tt-minis-online-api.service'
UNITS = [API] + TIMERS + [n[:-6]+'.service' for n in TIMERS]
MASKS = ['dramawave-attribution-comparison'+suffix for suffix in
         ('.service', '-refresh.service', '-refresh.timer')]
DROPINS = ['ai-game-performance-refresh.service.d', MASKS[0]+'.d', MASKS[1]+'.d']
GUIDE = JOBS / 'AGENTS.md'
WRAPPER = JOBS / 'tt_minis_storage.py'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*cmd, data=None):
    return subprocess.run(cmd, input=data, check=True, stdout=subprocess.PIPE).stdout


def filtered(cron):
    def removed(line):
        return (line.startswith((b'# tt_minis_multi_dim_dashboard:',
                                 b'# tt_minis_insight_level_consistency_monitor:',
                                 b'# tt-minis-snapshot-lifecycle-20260918')) or
                (line.startswith(b'# PAUSED_BY_USER_') and
                 b'/root/codex_test/tt_minis_insight_level_consistency_monitor.py ' in line) or
                (line.startswith(b'13,43 * * * * ') and
                 b'/root/codex_test/tt_minis_multi_dim_dashboard.py --days 60 ' in line) or
                (line.startswith(b'23 * * * * ') and
                 b'/root/codex_test/tt_minis_storage.py prune --apply ' in line))
    parts = cron.splitlines(keepends=True)
    gone = [line for line in parts if removed(line)]
    require(len(gone) == 6 and sum(not l.startswith(b'#') for l in gone) == 2,
            'cron changed, inspect again')
    return b''.join(line for line in parts if not removed(line)), b''.join(gone)


def guide(before):
    header, sep, rest = before.partition('# Short-drama listing and delivery status')
    require(header.startswith('# TT Minis database and analysis storage') and sep,
            'analysis instructions changed')
    return """# Analysis storage

The TT Minis dashboard, its MySQL views and its local caches were retired on 2026-12-15.
Use the underlying business data for new analysis. The existing data-disk helper
supports `check` and `exec -- <command>` for temporary output only. Store new
reports and temporary files on the verified data disk. Never use a root fallback.

""" + sep + rest


def put(path, content, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(content)
        os.fchmod(out.fileno(), mode)
    os.replace(out.name, path)


def config_files():
    yield from (NG / f for f in OLD)
    yield from (SYSTEM / f for f in UNITS + MASKS + DROPINS)
    yield from [Path('/etc/ai-game-performance.env'), GUIDE, WRAPPER]
    yield from (JOBS / n for n in ('tt_minis_multi_dim_dashboard.py', 'tt_minis_online.py',
                                   'tt_minis_insight_level_consistency_monitor.py'))
    yield from (MIG / n for n in ('tt_minis_api.py', 'tt_minis_multi_dim_dashboard.py',
                                  'tt_minis_online.py', 'tt_minis_storage.py'))
    yield Path('/usr/share/nginx/html/reports/ai-game-performance')
    yield Path('/mnt/data-disk/dramawave-attribution-comparison/dashboard.env')
    yield Path('/usr/share/nginx/html/reports/tt-minis-native-growth')
    yield Path('/mnt/data-disk/tt-minis-storage/online-db-enabled.json')


def nginx_cutover():
    before = {name: (NG / name).read_bytes() for name in OLD}
    try:
        put(NG / NEW, (ROOT / NEW).read_bytes(), 0o644)
        for name in OLD:
            (NG / name).unlink()
        run('nginx', '-t')
        run('systemctl', 'reload', 'nginx')
    except Exception:
        (NG / NEW).unlink(missing_ok=True)
        for name, body in before.items():
            put(NG / name, body, 0o644)
        run('nginx', '-t')
        run('systemctl', 'reload', 'nginx')
        raise


def main(apply):
    os.umask(0o077)
    launcher.prepare_storage()
    require(os.uname().nodename == 'VM-0-108-centos', 'unexpected host')
    require(not (NG / NEW).exists(), 'already installed')
    for f, digest in OLD.items():
        require(sha256((NG / f).read_bytes()).hexdigest() == digest, f)
    require(sha256(WRAPPER.read_bytes()).hexdigest() ==
            'f654b089a78f3e787b61b2e775644a3100bd1988f7457888250a5ab52ad00465', 'wrapper changed')
    before = GUIDE.read_bytes()
    after = guide(before.decode()).encode()
    initial = run('crontab', '-l')
    final, removed = filtered(initial)
    require(b'tt_minis_bid_protection_sync.py' in final and
            b'tt-publish-progress/report.py' in final, 'shared jobs missing')
    for name in UNITS:
        require((SYSTEM / name).is_file() and not (SYSTEM / name).is_symlink(), name)
    for name in MASKS:
        require(os.readlink(SYSTEM / name) == '/dev/null', name)
    for name in DROPINS:
        require(not (SYSTEM / name).is_symlink() and
                sorted(p.name for p in (SYSTEM / name).iterdir()) ==
                (['90-data-disk-required.conf'] if name == DROPINS[0] else ['90-data-disk-temp.conf']), name)
    for p in config_files():
        require(os.path.lexists(p), p)
    for job in ('ai-game-performance-refresh.service', 'cpu-storage-tt-snapshots.service'):
        require(run('systemctl','show','-p','ActiveState','--value',job).strip() == b'inactive', job)
    run('flock','-n','/tmp/tt_minis_multi_dim_dashboard.lock','true')
    run('nginx','-t')
    print('Preflight passed, two active cron jobs and one paused monitor selected.')
    if not apply:
        return
    require(not (AUDIT/'config.tar.gz').exists(), 'backup exists')
    with tarfile.open(AUDIT/'config.tar.gz', 'x:gz', dereference=False) as archive:
        for path in config_files():
            archive.add(path, arcname=str(path).lstrip('/'))
    with tarfile.open(AUDIT/'config.tar.gz', 'r:gz') as archive:
        for info in archive:
            if info.isfile():
                require(archive.extractfile(info).read() == (Path('/')/info.name).read_bytes(),
                        'backup verification failed')
    (AUDIT/'removed.cron').write_bytes(removed)
    (AUDIT/'cron-checksums').write_text('\n'.join(sha256(v).hexdigest() for v in (initial,final)))
    require(run('crontab','-l') == initial and GUIDE.read_bytes() == before, 'concurrent edit')
    run('crontab','-',data=final)
    require(run('crontab','-l') == final,'cron mismatch')
    run('systemctl','disable','--now',*TIMERS)
    nginx_cutover()
    run('systemctl','disable','--now',API)
    for name in UNITS + MASKS:
        (SYSTEM / name).unlink()
    for name in DROPINS:
        path = SYSTEM / name
        for child in path.iterdir():
            child.unlink()
        path.rmdir()
    run('systemctl','daemon-reload')
    require(GUIDE.read_bytes() == before,'analysis instructions changed')
    put(GUIDE, after, GUIDE.stat().st_mode & 0o777)
    put(WRAPPER, (ROOT/'tt_minis_storage.py').read_bytes(), 0o755)
    print('Switched. Validate HTTP, service state and inactive writers before retiring data.')


if __name__ == '__main__':
    if sys.argv[1:] not in (['check'], ['apply']):
        raise SystemExit('Use check or apply')
    main(sys.argv[1] == 'apply')
