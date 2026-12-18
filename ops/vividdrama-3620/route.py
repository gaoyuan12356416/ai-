"""Versioned, additive Nginx route with independent rollback."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SRC = HERE / 'vividdrama-library.conf'
LIVE = Path('/etc/nginx/default.d') / SRC.name
REPO = HERE.parents[1]
RECORD = REPO.parent / 'nginx-before.json'


def revision(*args):
    return subprocess.check_output(['git', '-C', str(REPO), *args])


def main(action):
    if action not in ('apply','rollback'):
        raise ValueError('Use apply or rollback')
    raw = SRC.read_bytes()
    if raw != revision('show','HEAD:' + str(SRC.relative_to(REPO))):
        raise RuntimeError('Unverified Nginx snippet')
    rec = dict(commit=revision('rev-parse','HEAD').decode().strip(), target=str(LIVE),
               before=None, installed=hashlib.sha256(raw).hexdigest())
    apply = action == 'apply'
    if apply:
        if LIVE.exists() or LIVE.is_symlink():
            raise RuntimeError('Route already exists, reconcile before installing')
        with RECORD.open('x') as f:
            json.dump(rec,f)
    elif json.loads(RECORD.read_text()) != rec or LIVE.is_symlink() or LIVE.read_bytes() != raw:
        raise RuntimeError('Route changed since deployment')
    with tempfile.TemporaryDirectory(dir=LIVE.parent) as tmp:
        copy = Path(tmp) / 'snippet'
        copy.write_bytes(raw)
        copy.chmod(0o644)
        if apply:
            os.link(copy, LIVE)
        else:
            LIVE.unlink()
        try:
            subprocess.run(['nginx','-t'],check=True)
            subprocess.run(['systemctl','reload','nginx'],check=True)
        except BaseException:
            if apply and LIVE.read_bytes() == raw:
                LIVE.unlink()
            elif not apply and not LIVE.exists():
                copy.replace(LIVE)
            raise
    print(action, rec['commit'], str(LIVE), 'nginx reload ok')


if __name__ == '__main__':
    main(sys.argv[1])
