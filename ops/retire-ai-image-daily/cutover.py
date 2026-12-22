"""One-off CPU retirement. Switch only workbench assets, daily units and selected cache pins."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

DISK = Path('/mnt/data-disk')
BASE = DISK/'retire-ai-image-daily-20261222'
SOURCE = Path(__file__).resolve().parents[2]
OPS = DISK/'ai-ops-20261214'
WORK = OPS/'workbench'
OLD = OPS/'source-ffbad170/ops/ai-workbench'
NEW = SOURCE/'ops/ai-workbench'
LINK = Path('/opt/ai-image-daily/current')
REPORT = OPS/'source-bce81b42'
ROOTS = [Path('/root/drama_material_service/static'), Path('/usr/share/nginx/html')]
NGINX = Path('/etc/nginx/default.d/ai-ops-snapshot.conf')
SYSTEM = Path('/etc/systemd/system')
TIMER, SERVICE = 'ai-image-daily.timer', 'ai-image-daily.service'
FILES = BASE/'before'
PLAN = BASE/'changes.json'
SNAPSHOT = 'ai-ops-snapshot.service'
PINS = OPS/'navigation-20261222'
ASSETS = {'quick-nav.js': 'e16716ef7c07791ab4591ab32269a28552fc5b4e',
          'ai-workbench.js': '64ae4ca0f0914f927b6a3599c2f55b31ef492ea2'}
RETIRED = {'ai-image-daily.html': 'ce254b51e7ebffe8351102a7c4ab30f1db42c5c1',
           'ai-image-daily.js': 'e62733f94bdae3f31207827b9fb674687d0326ff'}


def require(ok, reason):
    if not ok:
        raise RuntimeError(str(reason))


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def host():
    require(os.uname().nodename == 'VM-0-108-centos' and
            run('findmnt', '-no', 'UUID', str(DISK)) == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
            and os.access(DISK, os.W_OK), 'wrong CPU or filesystem')


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def fingerprint(p):
    return digest(p.read_bytes()) if p.exists() else None


def baseline(path, oid):
    data = path.read_bytes()
    require(not path.is_symlink() and hashlib.sha1(
        b'blob %d\0' % len(data) + data).hexdigest() == oid, 'changed baseline '+str(path))


def nav(body):
    groups = json.loads(body)
    count = 0
    for group in groups:
        items = group.get('items', [])
        keep = [item for item in items if not (item.get('key') == 'aiImageDaily'
                                                and item.get('href') == '/ai-image-daily.html')]
        if len(keep) != len(items):
            group['items'] = keep
            count += len(items) - len(keep)
    require(count == 1, 'unexpected navigation')
    return (json.dumps(groups, ensure_ascii=False, indent=2)+'\n').encode()


def changes():
    require(WORK.readlink() == OLD and LINK.readlink() == REPORT, 'changed release')
    baseline(OLD/'snapshot.py', '8bb1beec3b8c98a7640fe85f4d95ff935fa6f46e')
    baseline(NGINX, '8159afd83c63fb5a70ec949aedf4e1a323831d0b')
    baseline(SYSTEM/TIMER, 'c2f187c294d17b7cb7fc8661cc1c174c9fd023bb')
    baseline(SYSTEM/SERVICE, '9a7cb4a16a574d9e4c0f0fc41d99587d0b380417')
    baseline(REPORT/'ops/ai-image-daily/report.py', '9692064d9f14b72252062dcdf1152afaf9e46fd3')
    require(run('systemctl', 'is-enabled', TIMER) == 'enabled', TIMER)
    idle_report()
    run('nginx', '-t')
    assets = {n: (SOURCE/'static'/n).read_bytes() for n in ASSETS}
    for root in ROOTS:
        for name, oid in {**ASSETS, **RETIRED}.items():
            baseline(root/name, oid)
            yield root/name, assets.get(name)
        navigation = root/'navigation.json'
        yield navigation, nav(navigation.read_bytes())
        # Existing hash-like versions may be cached for an entire year.
        # Only change script query strings, never rebuild a page from an old checkout.
        for page in sorted(root.glob('*.html')):
            if page.name in RETIRED or page.name.startswith(('ad-control', 'ad-material')):
                continue
            data = page.read_bytes()
            updated = data
            for name, content in assets.items():
                ref = b'src="/'+name.encode()+b'?v='
                updated = re.sub(re.escape(ref)+b'[0-9a-f]{12,64}"',
                                 ref+digest(content)[:12].encode()+b'"', updated)
            if data != updated:
                if page.is_symlink():
                    require(page.name == 'x-tag-auto-publish-runs.html' and
                            str(page.resolve()).startswith('/mnt/data-disk/x-execution-review-20261208/releases/'),
                            page)
                yield page, updated
    yield NGINX, (NEW/NGINX.name).read_bytes()
    yield SYSTEM/TIMER, None
    yield SYSTEM/SERVICE, None


def idle_report():
    require(run('systemctl', 'show', SERVICE, '-p', 'ActiveState', '--value') in ('failed','inactive')
            and run('systemctl', 'show', SERVICE, '-p', 'MainPID', '--value') == '0', 'daily is running')
    for state in (DISK/'ai-image-daily', DISK/'ai-image-daily-v3'):
        require(not (state/'pending.json').exists(), 'pending report publication')
        run('flock', '-n', str(state/'run.lock'), 'true')


def symlink(link, target):
    tmp = link.with_name('.retire-daily-'+link.name)
    tmp.symlink_to(target)
    os.replace(tmp, link)


def install(path, body, attrs):
    if body is None:
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(body)
        os.fchown(f.fileno(), attrs.st_uid, attrs.st_gid)
        os.fchmod(f.fileno(), attrs.st_mode & 0o777)
    os.replace(f.name, path)


def matches(p, step, stage):
    link = step.get(stage+'_link')
    return fingerprint(p) == step[stage] and (str(p.readlink()) if p.is_symlink() else None) == link


def refresh():
    # Let any old, read-only snapshot finish before refreshing the workbench.
    for _ in range(95):
        if run('systemctl','show',SNAPSHOT,'-p','ActiveState','--value') not in ('activating','active'):
            break
        time.sleep(1)
    run('systemctl', 'start', SNAPSHOT)
    require(run('systemctl','is-active','ai-ops-snapshot.timer') == 'active', 'snapshot timer')
    return json.loads((OPS/'facts/summary.json').read_bytes())


def reload_web():
    run('nginx','-t')
    run('systemctl','reload','nginx')


def switch(apply):
    work = []
    for p, body in changes():
        step = dict(path=str(p), before=fingerprint(p), after=digest(body))
        if p.name == 'navigation.json':
            require(nav(p.read_bytes()) == body, 'navigation changed')
        if p.is_symlink():
            step.update(before_link=str(p.readlink()), after_link=str(PINS/p.name))
        work.append((p, body, step))
    print('planned', len(work), 'files including', sum('after_link' in s for _,_,s in work), 'links')
    if not apply:
        return
    require(not PLAN.exists() and not PINS.exists(), 'existing deployment')
    FILES.mkdir(mode=0o700)
    for p, _, step in work:
        backup = FILES/p.relative_to('/')
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, backup)
        require(fingerprint(backup) == step['before'], p)
    PLAN.write_text(json.dumps([s for _,_,s in work], indent=2))
    run('systemctl','disable','--now',TIMER)
    idle_report()
    if run('systemctl','show',SERVICE,'-p','ActiveState','--value') == 'failed':
        run('systemctl','reset-failed',SERVICE)
    symlink(WORK, NEW)
    for p, body, step in work:
        require(matches(p, step, 'before'), 'concurrent edit '+str(p))
        if 'after_link' in step:
            PINS.mkdir(exist_ok=True)
            PINS.chmod(0o755)
            copy = PINS/p.name
            if not copy.exists():
                install(copy, body, p.stat())
            require(fingerprint(copy) == step['after'], copy)
            symlink(p, copy)
        else:
            install(p, body, p.stat())
        require(matches(p, step, 'after'), p)
    require(LINK.readlink() == REPORT, LINK)
    LINK.unlink()
    run('systemctl','daemon-reload')
    reload_web()
    summary = refresh()
    require('daily' not in summary, 'old workbench still running')
    print('unavailable workbench sources:', [k for k,v in summary.items() if v is None])
    (OPS/'facts/daily.json').unlink(missing_ok=True)
    print('retired; workbench sources:', sorted(summary.keys()))


def rollback():
    plan = json.loads(PLAN.read_bytes())
    require(WORK.readlink() in (NEW, OLD) and (not LINK.is_symlink() or LINK.readlink() == REPORT), WORK)
    for step in plan:
        p = Path(step['path'])
        require(matches(p, step, 'after') or matches(p, step, 'before'), 'concurrent edit '+str(p))
        require(fingerprint(FILES/p.relative_to('/')) == step['before'], p)
        if 'before_link' in step:
            require(fingerprint(Path(step['before_link'])) == step['before'], p)
    from storage import recover
    recover()
    if not LINK.is_symlink():
        symlink(LINK, REPORT)
    for step in reversed(plan):
        p = Path(step['path'])
        if matches(p, step, 'before'):
            continue
        require(matches(p, step, 'after'), p)
        backup = FILES/p.relative_to('/')
        if 'before_link' in step:
            symlink(p, step['before_link'])
        else:
            install(p, backup.read_bytes(), backup.stat())
        require(matches(p, step, 'before'), p)
    symlink(WORK, OLD)
    run('systemctl','daemon-reload')
    require('daily' in refresh(), 'workbench')
    reload_web()
    run('systemctl','enable','--now',TIMER)
    print('restored timer and verified previous files')


if __name__ == '__main__':
    os.umask(0o077)
    host()
    if sys.argv[1:] == ['rollback']:
        rollback()
    else:
        require(sys.argv[1:] in (['check'], ['apply']), 'use check, apply, or rollback')
        switch(sys.argv[1] == 'apply')
