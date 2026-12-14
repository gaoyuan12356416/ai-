"""Apply or roll back a verified static delta in the two live roots."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from build import HERE, build

BASE = Path('/mnt/data-disk/ai-ops-20261214')
ROOTS = (Path('/root/drama_material_service/static'),Path('/usr/share/nginx/html'))
ASSETS = json.loads((HERE/'assets.json').read_text())
NAMES = sorted(ASSETS, key=lambda n: n.endswith('.html'))


def digest(path):
    return sha256(path.read_bytes()).hexdigest() if path.exists() else None


def install(target, src):
    if src is None:
        target.unlink()
        return
    prior = target.stat() if target.exists() else None
    handle, name = tempfile.mkstemp(prefix='.workbench-',dir=str(target.parent))
    try:
        with os.fdopen(handle,'wb') as stream:
            stream.write(src.read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, (prior.st_mode & 0o777) if prior else 0o644)
        if prior:
            os.chown(name, prior.st_uid, prior.st_gid)
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def main(mode, release, prior=None):
    if mode not in ('apply','rollback','check') or not release.isalnum():
        raise ValueError('invalid mode or version')
    rollback = mode == 'rollback'
    archive = BASE/('ui-'+release)
    built = archive/'built'
    assets = ASSETS
    if prior:
        # Rebuild from the original verified input. Only install the delta from a known release.
        if not prior.isalnum() or prior == release:
            raise ValueError('invalid prior release')
        previous = json.loads((BASE/('source-'+prior)/'ops/ai-workbench/assets.json').read_text())
        if previous.keys() != ASSETS.keys() or any(previous[k][0] != v[0] for k, v in ASSETS.items()):
            raise ValueError('different baseline')
        assets = {k: [previous[k][1], v[1]] for k, v in ASSETS.items()}
    if not rollback:
        for index, root in enumerate(ROOTS):
            baseline = BASE/('ui-'+prior)/'before'/str(index) if prior else root
            result = build(baseline,built/str(index))
            if result != ASSETS:
                raise RuntimeError('baseline or generated files changed: '+str(root))
    steps = []
    for name in (reversed(NAMES) if rollback else NAMES):
        before, after = assets[name]
        for index, root in enumerate(ROOTS):
            stored = archive/'before'/str(index)/name
            destination = root/name
            src = stored if rollback and before else (None if rollback else built/str(index)/name)
            old, new = (after,before) if rollback else (before,after)
            if (destination.is_symlink() or digest(destination) != old or
                    (old != new and src and digest(src) != new)):
                raise RuntimeError('source or live file changed: '+str(destination))
            if old != new:
                steps.append((destination, src, stored, new, old, built/str(index)/name))
    if mode == 'check':
        print('baseline and generated hashes match',len(steps))
        return
    if not rollback:
        (archive/'before').mkdir(mode=0o700)
        for dst, _, backup, _, old, _ in steps:
            backup.parent.mkdir(exist_ok=True)
            if old:
                shutil.copy2(dst, backup)
                if digest(backup) != old:
                    raise RuntimeError('backup mismatch')
    applied = []
    try:
        for dst, src, backup, new, old, built_src in steps:
            if digest(dst) != old:
                raise RuntimeError('concurrent edit')
            install(dst,src)
            applied.append((dst,built_src if rollback else backup if old else None,new))
            if digest(dst) != new:
                raise RuntimeError('verification failed')
    except Exception:
        for dst, original, sha in reversed(applied):
            if digest(dst) == sha:
                install(dst, original)
        raise
    print('verified',mode,len(applied),'files',archive)


if __name__ == '__main__':
    main(*sys.argv[1:])
