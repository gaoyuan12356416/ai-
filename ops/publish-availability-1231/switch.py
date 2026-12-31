"""Scoped release switch for the verified 2026-12-31 artifacts. Never restore data."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess as sp
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if ROOT not in (Path('/mnt/data-disk/x-manual-turns-01a2cb52'),
                Path('/mnt/data-disk/x-manual-turns-01a2cb52/rollback-582a6cc6'),
                Path('/mnt/data-disk/x-manual-turns-01a2cb52/rollback-56ec3301'),
                Path('/mnt/data-disk/social-repair-20261231-01a2cae2'),
                Path('/mnt/data-disk/social-repair-20261231-01a2cae2/fair'),
                Path('/mnt/data-disk/social-repair-20261231-01a2cae2/language'),
                Path('/mnt/data-disk/social-repair-20261231-01a2cae2/shared')):
    raise RuntimeError('run the verified script from the appropriate evidence directory')
A = ROOT / 'evidence'
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
TTDB = '/mnt/data-disk/tt-promotion/promotion.sqlite3'
XDB = '/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3'
LINK = {'x':Path('/opt/x-tag-publisher/current'), 'tt':Path('/opt/tt-promotion/current')}


def log(*args):
    print(time.strftime('%Y-%m-%d %T %z'), *args, flush=True)


def run(*args, cwd=None):
    return sp.check_output(list(map(str,args)),cwd=cwd,text=True).strip()


def prop(unit, name):
    return run('systemctl','show',unit,'-p',name,'--value')


def cwd(unit):
    return Path('/proc',prop(unit,'MainPID'),'cwd').resolve(strict=True)


def original(role):
    return Path((A/(role+'-prev')).read_text().strip())


def point(link, before, after):
    assert link.is_symlink() and link.resolve()==before
    staging=link.with_name('availability-'+str(os.getpid()))
    staging.symlink_to(after)
    os.replace(staging,link)


@contextlib.contextmanager
def boundary(name):
    path = Path('/run/x-tag-auto',name+'.lock')
    with path.open('rb') as fd:
        fcntl.flock(fd,fcntl.LOCK_EX)
        assert os.path.samestat(os.fstat(fd.fileno()),path.stat())
        yield


@contextlib.contextmanager
def overrides(entries):
    paths=[]
    try:
        for unit,values in entries.items():
            file=Path('/run/systemd/system',unit+'.d','zz-social-availability-01a2cae2.conf')
            file.parent.mkdir(exist_ok=True,parents=True,mode=0o755)
            with file.open('x') as out:
                paths.append(file)
                out.write('[Service]\n'+values+'\n')
            file.chmod(0o644)
        run('systemctl','daemon-reload')
        yield
    finally:
        for path in paths:
            path.unlink()
        run('systemctl','daemon-reload')


def ready(unit,tree,port=None):
    for attempt in range(75):
        try:
            if prop(unit,'ActiveState')=='active' and cwd(unit)==tree:
                if port:
                    with urllib.request.urlopen('http://127.0.0.1:%s/health'%port,timeout=2) as response:
                        if response.status!=200:
                            continue
                log('ready',unit,prop(unit,'MainPID'),tree)
                return
        except (OSError,sp.SubprocessError):
            pass
        time.sleep(.4)
    raise RuntimeError('readiness failed '+unit)


def snap(lane,folder):
    run(sys.executable,HEALTH,'snapshot','--lane',lane,'--output',folder/'before.json')


def check(lane,folder):
    code=sp.call([sys.executable,HEALTH,'restore','--lane',lane,'--baseline',str(folder/'before.json'),
                  '--wait-seconds','25','--output',str(folder/'after.json')],stdout=sp.DEVNULL)
    data=json.loads((folder/'after.json').read_text())
    log('health',lane,code,data['ok'],len(data['checks']),data['started'],
        [v['unit'] for v in data['checks'] if not v['ok']])
    if code or not data['ok']:
        raise RuntimeError('scheduler review needed')


def verify(lane):
    for key in (['x'] if lane=='x' else ['tt','tt-http','tt-dispatch']):
        old,new=original(key),ROOT/key
        run('sha256sum','-c',A/(key+'-files'),cwd=new)
        skip=['core.py','prelaunch_turns.py'] if lane=='x' else ['pub_native.py','supply.py','test_ttp_supply.py']
        if lane=='x' and ROOT.name=='language':
            skip=['core.py','prelaunch_accounts.py','selection.py','release_coverage.py']
        if lane=='x' and ROOT.name=='shared':
            skip=['core.py','prelaunch_accounts.py','release_coverage.py']
        run('diff','-qr','--exclude=__pycache__',*['--exclude='+k for k in skip],old,new)
    assert (A/('auto-before.sqlite3' if lane=='x' else 'before-release.sqlite3')).stat().st_size>0


def switch_x(action,folder):
    unit='x-tag-auto.service'
    link=LINK['x']
    before,after=original('x'),ROOT/'x'
    if action=='rollback':
        before,after=after,before
    assert link.resolve()==before and cwd(unit)==before
    assert prop(unit,'TimeoutStopUSec')=='infinity'
    ready(unit,before,18843)
    if action=='check':return
    log('waiting for natural runner boundary')
    with boundary('runner'),boundary('scheduler'):
        assert link.resolve()==before and cwd(unit)==before
        snap('x',folder)
        try:
            with contextlib.closing(sqlite3.connect('file:'+XDB+'?mode=ro',uri=True)) as c:
                floor=c.execute('SELECT max(id) FROM x_auto_event').fetchone()[0]
                (folder/'floor').write_text(str(floor))
                if ROOT.name=='shared':
                    c.row_factory=sqlite3.Row
                    frozen = {str(r['id']):dict(r) for r in c.execute("""
                        SELECT id,account_id,run_id,language,template_id,material_id,content_id,
                               scheduled_at_utc,execution_run_id,execution_queue_id,body_sha256,
                               selected_at_utc,reserved_at_utc,
                               json_extract(selection_json,'$.hit_publish_timing.release_at_utc') rel,
                               json_extract(selection_json,'$.release_coverage.shared_slots') shared
                        FROM x_auto_task WHERE status='ready'""")}
                    (folder/'ready.json').write_text(json.dumps(frozen,sort_keys=True))
                    log('ready tasks at boundary',len(frozen))
            with overrides({unit:'KillMode=mixed\nTimeoutStopSec=infinity'}):
                assert prop(unit,'KillMode')=='mixed'
                point(link,before,after)
                try:
                    run('systemctl','restart',unit)
                    ready(unit,after,18843)
                except BaseException:
                    point(link,after,before)
                    run('systemctl','restart',unit)
                    ready(unit,before,18843)
                    raise
        finally:
            check('x',folder)
    ready(unit,after,18843)


def replace_worker(unit,tree):
    # The dispatcher records the claim inside BEGIN IMMEDIATE. Hold that same
    # write boundary only while an idle worker exits, never during a restart.
    worker='ttp-'+unit.split('@')[1].split('.')[0]
    while True:
        pid=prop(unit,'MainPID')
        if pid=='0':
            break
        with contextlib.closing(sqlite3.connect(TTDB,timeout=15)) as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute("SELECT 1 FROM tt_auto_task WHERE claim_worker=? AND claim_token<>'' LIMIT 1",(worker,)).fetchone():
                assert prop(unit,'MainPID')==pid
                run('systemctl','stop','--no-block',unit)
                for _ in range(50):
                    if not Path('/proc',pid).exists():
                        break
                    time.sleep(.02)
                break
        time.sleep(.35)
    run('systemctl','start',unit)
    ready(unit,tree)


def switch_tt(action,folder):
    link=LINK['tt']
    api='tt-promotion.service'
    units={f'tt-promotion-dispatch@{i}.service':'tt-dispatch' for i in range(1,5)}
    units[api]='tt-http'
    rollback=action=='rollback'
    previous={k:(ROOT/k if rollback else original(k)) for k in ['tt','tt-http','tt-dispatch']}
    desired={k:(original(k) if rollback else ROOT/k) for k in previous}
    assert link.resolve()==previous['tt']
    for unit,role in units.items():
        assert cwd(unit) in (previous[role],previous['tt'],desired[role])
        assert prop(unit,'ActiveState')=='active'
    assert prop('tt-promotion-dispatch@receipts.service','ActiveState')=='active'
    assert prop('tt-promotion-run.timer','ActiveState')=='active'
    ready(api,cwd(api),18920)
    if action=='check':return
    snap('tt',folder)
    prev_api=prop(api,'MainPID')
    try:
        with overrides({unit:'WorkingDirectory='+str(desired[role]) for unit,role in units.items()}):
            for unit,role in units.items():
                assert prop(unit,'WorkingDirectory')==str(desired[role])
            # Switch consumers first so that the next planner can safely bind
            # HTTPS candidates. The dedicated receipt daemon is never restarted.
            order=list(units)
            if rollback:
                point(link,previous['tt'],desired['tt'])
            for unit in order:
                tree=desired[units[unit]]
                if cwd(unit)==tree:continue
                if unit==api:
                    while len(list(Path('/proc',prev_api,'task').iterdir()))>1:
                        time.sleep(.25)
                    run('systemctl','restart',unit)
                    ready(unit,tree,18920)
                else:
                    replace_worker(unit,tree)
            if not rollback:
                point(link,previous['tt'],desired['tt'])
    finally:
        check('tt',folder)
    time.sleep(2)
    for unit,role in units.items():
        ready(unit,desired[role],18920 if unit==api else None)
    assert prop('tt-promotion-dispatch@receipts.service','ActiveState')=='active'
    assert prop('tt-promotion-run.timer','ActiveState')=='active'


if __name__=='__main__':
    if not __debug__ or len(sys.argv)!=3 or sys.argv[1] not in LINK or sys.argv[2] not in ('apply','check','rollback'):
        raise SystemExit('switch.py x|tt check|apply|rollback')
    os.umask(0o022)
    lane,action=sys.argv[1:]
    folder=A/(lane+'-'+action+'-'+time.strftime('%Y%m%dT%H%M%S'))
    folder.mkdir(mode=0o700)
    verify(lane)
    (switch_x if lane=='x' else switch_tt)(action,folder)
    log('done',lane,action,folder)
