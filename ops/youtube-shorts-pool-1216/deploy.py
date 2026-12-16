"""Pinned Shorts pool switch for the main API and its enqueue-only planner.

Use check/apply/status/verify/rollback FULL_COMMIT in a private CPU checkout.
Launch apply and rollback detached: the API's systemd stop barrier can wait
for dependent uploads. Never send a signal or clear the barrier manually.
"""
import argparse
import contextlib
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT.parent
BACKUP = FOLDER / 'backup'
MANIFEST = BACKUP / 'manifest.json'
BASE = 'd9abe4fa72d857ad1928faa9fb110d86b49414d2'
PACKAGE = 'features/youtube_auto_publish/'
MODULES = [PACKAGE + 'shorts_' + part + '.py' for part in ('source', 'store', 'plan', 'worker')]
STATIC = ['static/youtube-shorts.' + ext for ext in ('css', 'js', 'html')]
TOOLS = ['ops/' + path for path in ('youtube-shorts-pool-1216/deploy.py', 'youtube-shorts-1215/deploy.py',
         'youtube-comment-guide/activate.py', 'youtube-channel-pool-20261214/deploy.py',
         'youtube-shorts-1216/deploy_static.py')]
LEGACY = 'drama-youtube-publish-worker.service'
DRAIN = '/opt/x-upload-continuity/current/scripts/pipeline_service_drain.py'
LATEST = Path('/mnt/data-disk/publish-scheduler-health/latest-youtube.json')
ROUTE = '/api/youtube-auto-publish/shorts/templates'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


shorts = load('shorts', TOOLS[1])
ui = load('shorts_static', TOOLS[-1])
owner = shorts.deploy
run, sha, require = shorts.run, shorts.sha, ui.require
shorts.guide.BASE = ui.BASE = BASE
shorts.NEW = []  # Every file is present on the previous release.
API, WORKER = owner.API, owner.WORKER


def prepare(action, commit):
    require(re.fullmatch('[0-9a-f]{40}', commit) and run('git', '-C', ROOT, 'rev-parse', 'HEAD') == commit,
            'Use the exact GitHub checkout')
    for name in TOOLS:
        require(ui.read(ROOT / name) == ui.git('show', commit + ':' + name), 'Tool drift: ' + name)
    # Verify both the JS syntax and the HTML asset version bump.
    ui.prepare(action, commit)
    diff = set(run('git', '-C', ROOT, 'diff', '--name-only', BASE, commit, '--',
                   PACKAGE + 'shorts_*.py', 'static/youtube-shorts.*').splitlines())
    require(diff <= set(MODULES + STATIC) and diff.intersection(MODULES),
            'Review changed Shorts paths: ' + ', '.join(sorted(diff)))
    shorts.FILES = [name for name in MODULES + STATIC if name in diff]
    owner.verified_entries = shorts.entries


def property_of(unit, name):
    return run('systemctl', 'show', unit, '-p', name, '--value')


def drain():
    state = json.loads(run('python3', '-B', DRAIN, 'status', '--unit', API))
    return dict(held=state['held'], pending=len(state['pending']))


def activity():
    with contextlib.closing(sqlite3.connect(shorts.DB.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as c:
        c.execute('BEGIN')
        def number(query):
            return c.execute('SELECT count(*) FROM ' + query).fetchone()[0]
        return dict(enabled=number('youtube_shorts_template WHERE enabled=1'),
                    preparing=number("youtube_shorts_job WHERE state IN ('pending','preparing')"),
                    runs=number('youtube_shorts_run'), jobs=number('youtube_shorts_job'),
                    codes=number('youtube_shorts_code'), slots=number('youtube_shorts_slot'),
                    enqueue_leases=number("youtube_auto_preparation WHERE lease_token<>'' AND lease_until > "
                                          "CAST(strftime('%s','now') AS INTEGER)"),
                    creating=number("youtube_channel_pool_item WHERE state='creating'"))


def flags():
    # The legacy engine must remain disabled. Inspect only non-secret mode
    # switches, both for the running planner and for its next systemd start.
    key = 'PIPELINE_YOUTUBE_DISPATCH_ENABLED'
    setting = None
    for line in property_of(WORKER, 'EnvironmentFiles').splitlines():
        path = Path(line.split(' (', 1)[0])
        if path.is_file():
            for text in path.read_text().splitlines():
                if text.strip().partition('=')[0].strip() == key:
                    setting = text.partition('=')[2].strip().strip('"\'')
    require(setting == '1', 'Next worker start does not select distributed dispatch')
    pid = int(property_of(WORKER, 'MainPID'))
    if pid > 1:
        env = (Path('/proc') / str(pid) / 'environ').read_bytes().split(b'\0')
        require((key + '=1').encode() in env, 'Live worker is not in enqueue-only mode')
    require(property_of(LEGACY, 'ActiveState') == 'inactive', 'Unexpected legacy publisher')
    for unit in (API, WORKER):
        require(property_of(unit, 'TimeoutStopUSec') == 'infinity', 'Graceful shutdown not guaranteed')
    require(DRAIN + ' stop' in property_of(API, 'ExecStop') and DRAIN + ' start' in property_of(API, 'ExecStartPost'),
            'Missing API upload drain')
    script = 'scripts/youtube_auto_publish_worker.py'
    require(ui.read(owner.MAIN / script) == ui.git('show', BASE + ':' + script), 'Recheck worker entry point')


def quiet(wait=False):
    deadline = time.monotonic() + (180 if wait else 0)
    while True:
        counts = activity()
        require(not counts['enabled'] and not counts['preparing'],
                'Shorts scheduling or preparation active; no automatic pause or cancellation')
        if not counts['enqueue_leases'] and not counts['creating']:
            return counts
        require(time.monotonic() < deadline, 'Wait for active planner claims to drain')
        time.sleep(2)


def endpoints(public=False):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = 'https://ai.yingliangads.com' if public else 'http://127.0.0.1:8787'
    try:
        with opener.open(base + ROUTE, timeout=8):
            raise RuntimeError('Shorts templates unexpectedly accessible without login')
    except urllib.error.HTTPError as exc:
        require(exc.code == 401, 'Unexpected template API response')
    if public:
        html = ui.read(owner.WEB / 'youtube-shorts.html')
        for name in ui.NAMES:
            path = '/' + name
            if not name.endswith('.html'):
                path = re.search(re.escape(path) + r'\?v=[\w.-]+', html.decode())[0]
            with opener.open(base + path, timeout=12) as reply:
                require(reply.status == 200 and reply.read() == ui.read(owner.WEB / name), 'Public drift: ' + name)
    else:
        with opener.open(base + '/api/ui/topbar', timeout=5) as reply:
            require(reply.status == 200, 'API readiness failed')


def guarded_run(*args):
    if args[:2] == ('systemctl', 'restart'):
        require(args[2] in (API, WORKER), 'Unexpected restart scope')
        if args[2] == WORKER:
            flags()
            quiet(wait=True)
    return run(*args)


def status():
    record = json.loads(MANIFEST.read_text()) if MANIFEST.is_file() else {}
    return dict(phase=record.get('phase', 'staged'), activity=activity(), api_drain=drain(),
                services={unit: [property_of(unit, 'ActiveState'), property_of(unit, 'MainPID')]
                          for unit in (API, WORKER, LEGACY, shorts.guide.unit)})


def verify(commit, public=False):
    record = json.loads(MANIFEST.read_text())
    require(record['commit'] == commit and record['phase'] in ('apply_verified', 'rollback_verified'),
            'Activation incomplete; inspect status and log')
    action = record['phase'].split('_')[0]
    before = json.loads((FOLDER / (action + '-activity.json')).read_text())
    for entry in record['entries']:
        expected = entry['after' if action == 'apply' else 'before']
        require(sha(Path(entry['target'])) == expected and sha(BACKUP / entry['backup']) == entry['before'],
                'Runtime or backup changed: ' + entry['target'])
    for unit in (API, WORKER):
        pid = property_of(unit, 'MainPID')
        require(int(pid) > 1 and property_of(unit, 'ActiveState') == 'active'
                and record[action + '-before-pids'][unit] != pid, 'Owner not activated: ' + unit)
    flags()
    require(not drain()['held'], 'API still draining')
    endpoints()
    for lane in owner.LANES:
        result = json.loads((BACKUP / (action + '-after-' + lane + '.json')).read_text())
        require(result['ok'], 'Scheduler acceptance failed for ' + lane)
    deadline = time.monotonic() + 30
    while not LATEST.exists() or LATEST.stat().st_mtime < before['started']:
        require(time.monotonic() < deadline, 'Missing startup YouTube scheduler report')
        time.sleep(1)
    require(json.loads(LATEST.read_text())['ok'], 'Unhealthy startup YouTube scheduler report')
    now = activity()
    require(all(now[k] == before['activity'][k] for k in ('enabled', 'runs', 'jobs', 'codes', 'slots')),
            'Shorts activity changed; inspect the ledger without retrying anything')
    if public:
        endpoints(public=True)
    print(json.dumps(dict(commit=commit, phase=record['phase'], files=len(record['entries']),
                          backup=str(BACKUP), public_checked=public, activity=now)), flush=True)


def command(action, commit):
    if action == 'status':
        print(json.dumps(status()), flush=True)
        return
    prepare(action, commit)
    if action == 'verify':
        return verify(commit, public=True)
    flags()
    if action != 'rollback':
        require(not BACKUP.exists(), 'Use a new release checkout or verify the existing one')
        require(not drain()['held'], 'Another API drain in progress')
        require(property_of(WORKER, 'ActiveState') == 'active', 'Planner is not running')
        endpoints()
    counts = quiet(wait=action != 'check')
    if action != 'check':
        snapshot = FOLDER / (action + '-activity.json')
        snapshot.write_text(json.dumps(dict(started=time.time(), activity=counts)))
    # Use the previous owner's exact backup, atomic write, X/YouTube
    # scheduler acceptance, API activation, planner activation and rollback.
    # No Shorts historical import, canonical bridge or dispatch node changes.
    sys.argv = [sys.argv[0], action]
    owner.run = guarded_run
    owner.main()
    if action == 'check':
        print(json.dumps(dict(paths=shorts.FILES, activity=counts, api_drain=drain())), flush=True)
    else:
        verify(commit)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('check', 'apply', 'rollback', 'status', 'verify'))
    parser.add_argument('commit')
    args = parser.parse_args()
    if args.action in ('apply', 'rollback'):
        descriptor = os.open(FOLDER, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            command(args.action, args.commit)
        finally:
            os.close(descriptor)
    else:
        command(args.action, args.commit)
