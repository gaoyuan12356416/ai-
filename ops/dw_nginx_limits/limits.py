"""One reversible Nginx change for the shared short-link origin. Never stop the service."""
from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path('/mnt/data-disk/dw-nginx-limits-20261225')
ACTIVE = Path('/etc/nginx/nginx.conf')
PREVIOUS = ROOT / 'backup/nginx.conf'
CANDIDATE = ROOT / 'candidate.conf'
BIN = '/usr/sbin/nginx'
LIMIT = 8192
CONNECTIONS = 4096
CHANGES = (
    (b'worker_processes auto;\n', b'worker_processes auto;\nworker_rlimit_nofile %d;\n' % LIMIT),
    (b'    worker_connections 1024;\n', b'    worker_connections %d;\n' % CONNECTIONS),
)


def render(data, reverse=False):
    if not reverse and b'worker_rlimit_nofile' in data:
        raise ValueError('existing limit')
    for old, new in CHANGES:
        before, after = (new, old) if reverse else (old, new)
        if data.count(before) != 1:
            raise ValueError('expected a single matching directive')
        data = data.replace(before, after)
    return data


def sha(data):
    return hashlib.sha256(data).hexdigest()


def effective(path):
    # Compare the expanded configuration in memory. Never persist included secrets.
    value = subprocess.check_output([BIN, '-T', '-c', str(path)])
    header = b'# configuration file ' + os.fsencode(path) + b':'
    if value.count(header) != 1:
        raise RuntimeError('nginx -T header')
    return value.replace(header, b'# configuration file /etc/nginx/nginx.conf:')


def master():
    return subprocess.check_output(['systemctl', 'show', 'nginx', '-p', 'MainPID', '--value'], text=True).strip()


def workers(pid):
    ids = Path('/proc', pid, 'task', pid, 'children').read_text().split()
    result = {}
    for child in ids:
        proc = Path('/proc', child)
        try:
            name = (proc / 'cmdline').read_bytes()
            if b'worker process' not in name or b'shutting down' in name:
                continue
            lines = (proc / 'limits').read_text().splitlines()
            result[child] = int(next(s for s in lines if s.startswith('Max open files')).split()[3])
        except (FileNotFoundError, ProcessLookupError):
            continue
    return result


def execute(action):
    reverse = action == 'rollback'
    source = ACTIVE.read_bytes()
    backup = PREVIOUS.read_bytes()
    if not ACTIVE.is_file() or ACTIVE.is_symlink() or sha(backup) != (ROOT / 'backup/old.sha').read_text().split()[0]:
        raise RuntimeError('backup or target')
    if not reverse and source != backup:
        raise RuntimeError('active file changed since backup')
    target = render(source, reverse)
    if render(target, not reverse) != source:
        raise RuntimeError('round trip mismatch')
    if action == 'prepare':
        CANDIDATE.write_bytes(target)
        dump = effective(ACTIVE)
        if sha(dump) != (ROOT / 'backup/loaded.sha').read_text().strip():
            raise RuntimeError('included file changed')
        if effective(CANDIDATE) != dump.replace(source, target, 1):
            raise RuntimeError('unexpected expanded change')
        print('validated only the two worker limits', sha(source), '->', sha(target))
        return
    if not reverse and target != CANDIDATE.read_bytes():
        raise RuntimeError('candidate drift')
    pid = master()
    active = workers(pid)
    if not active:
        raise RuntimeError('no active worker')
    fd, name = tempfile.mkstemp(dir=ACTIVE.parent, prefix='.worker-limits-', suffix='.pending')
    os.close(fd)
    temp = Path(name)
    try:
        shutil.copy2(ACTIVE, temp)
        temp.write_bytes(target)
        dump = effective(ACTIVE)
        if not reverse and sha(dump) != (ROOT / 'backup/loaded.sha').read_text().strip():
            raise RuntimeError('included file changed since preflight')
        if effective(temp) != dump.replace(source, target, 1) or ACTIVE.read_bytes() != source or master() != pid:
            raise RuntimeError('active configuration changed')
        (ROOT / (action + '.before')).write_bytes(source)
        os.replace(temp, ACTIVE)
        try:
            subprocess.run([BIN, '-t'], check=True)
            subprocess.run(['systemctl', 'reload', 'nginx'], check=True)
        except subprocess.CalledProcessError:
            if ACTIVE.read_bytes() == target:
                shutil.copy2(ACTIVE, temp)
                temp.write_bytes(source)
                os.replace(temp, ACTIVE)
            raise
    finally:
        if temp.exists():
            temp.unlink()
    expected = 1024 if reverse else LIMIT
    for _ in range(60):
        time.sleep(.25)
        now = workers(pid)
        if len(now) == len(active) and not (set(now) & set(active)) and set(now.values()) == {expected}:
            if master() != pid or ACTIVE.read_bytes() != target:
                raise RuntimeError('master or config changed')
            print(action, 'master unchanged', pid, 'workers', len(now), 'worker_nofile', expected, 'sha256', sha(target))
            return
    raise RuntimeError('inspect worker generations before any further reload')


if __name__ == '__main__':
    if sys.argv[1:] not in (['prepare'], ['activate'], ['rollback']):
        raise SystemExit('expected prepare, activate or rollback')
    os.umask(0o077)
    execute(sys.argv[1])
