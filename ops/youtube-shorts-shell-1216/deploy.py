"""Deploy the Shorts navigation, permission gate and list using the existing owner drain."""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
BASE = 'f6395b8f1bd46e6f9f31411eb647296c1e9879a0'
NAV_BEFORE = '706daaedb4e58bb16d13f26fea4afcdb24931e1753f7fc0e18dd29b2ba5561be'
NAV = 'static/navigation.json'
CHANNELS = 'static/youtube-channels.html'
# The independent global pool release 2801a8e9 updated just two asset URLs.
CHANNELS_BEFORE = '1dcde6bc75d2cd42a87853f3ae4917da47050904b884ea8ed7b66c172d9ddf28'
WORKER_SCRIPT = 'scripts/youtube_auto_publish_worker.py'
PAGES = ['static/'+name+'.html' for name in ('index','youtube-publish','youtube-channels')]
spec = importlib.util.spec_from_file_location('pool', ROOT/'ops/youtube-shorts-pool-1216/deploy.py')
pool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pool)
pool.BASE = pool.shorts.guide.BASE = pool.ui.BASE = BASE
pool.TOOLS.append(Path(__file__).resolve().relative_to(ROOT).as_posix())
ui, owner, require = pool.ui, pool.owner, pool.require
base_prepare, base_flags, base_verify = pool.prepare, pool.flags, pool.verify


def navigation():
    # The administrator's live config contains other menus absent from the
    # historical repository seed. Only transplant the one reviewed menu item.
    targets = [owner.MAIN/NAV, owner.WEB/'navigation.json']
    for target in targets:
        require(ui.digest(ui.read(target)) == NAV_BEFORE, 'Reconcile live navigation changes first')
    groups = json.loads(ui.read(targets[0]))
    [group] = [g for g in groups if g['key']=='youtube_platform']
    require(group.get('module')=='youtube_auto_publish' and
            all(i.get('module')=='youtube_auto_publish' for i in group['items']),
            'Keep all existing item permissions')
    require(not any(i['key']=='youtubeShorts' for g in groups for i in g['items']), 'Duplicate Shorts item')
    [item] = [i for g in json.loads(ui.read(ROOT/NAV)) for i in g['items'] if i['key']=='youtubeShorts']
    require(item['module']=='youtube_shorts' and item['href']=='/youtube-shorts.html', 'Unexpected Shorts access')
    del group['module']
    pos = next(k for k,i in enumerate(group['items']) if i['key']=='youtubeAutoPublish')
    group['items'].insert(pos+1, item)
    # Install with the API permission gate, before the static page is switched.
    staged = ROOT/'shorts-navigation.json'
    require(not staged.is_symlink(), 'Invalid navigation staging file')
    staged.write_text(json.dumps(groups, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return [dict(source=staged.name, target=str(target), before=NAV_BEFORE, after=pool.sha(staged))
            for target in targets]


def channels():
    targets = [owner.MAIN/CHANNELS, owner.WEB/'youtube-channels.html']
    for target in targets:
        require(ui.digest(ui.read(target))==CHANNELS_BEFORE, 'Reconcile channel page changes first')
    before = ui.git('show', BASE+':'+CHANNELS)
    after = ui.read(ROOT/CHANNELS)
    require(after==ui.git('show', 'HEAD:'+CHANNELS), 'Unreviewed channel page')
    old = b'/quick-nav.js?v=yt-shorts-1'
    new = b'/quick-nav.js?v='+pool.sha(ROOT/'static/quick-nav.js')[:12].encode()
    live = ui.read(targets[0])
    require(before.replace(old,new)==after and live.count(old)==1, 'Only bump shared navigation')
    staged = ROOT/'static/merged-channels.html'
    require(not staged.is_symlink(), 'Invalid staging path')
    staged.write_bytes(live.replace(old,new))
    return [dict(source=staged.relative_to(ROOT).as_posix(), target=str(target),
                 before=CHANNELS_BEFORE, after=pool.sha(staged)) for target in targets]


def entries():
    return pool.shorts.entries() + navigation() + channels()


def prepare(action, commit):
    base_prepare(action, commit)
    require(ui.read(ROOT/NAV)==ui.git('show',commit+':'+NAV), 'Navigation seed drift')
    pool.run('node','--check',ROOT/'static/quick-nav.js')
    tag = '/quick-nav.js?v='+pool.sha(ROOT/'static/quick-nav.js')[:12]
    for page in PAGES + ['static/youtube-shorts.html']:
        require(tag in ui.read(ROOT/page).decode(), 'Stale navigation version in '+page)
    pool.shorts.FILES = ['app.py', pool.PACKAGE+'pool_planner.py', WORKER_SCRIPT,
                          'static/quick-nav.js', *(p for p in PAGES if p!=CHANNELS), *pool.shorts.FILES]
    owner.verified_entries = entries


def flags():
    # The old preflight pins the worker entry point to its parent revision.
    # Here that file changes too. Accept only one of the two signed-off blobs.
    commit = pool.run('git','-C',ROOT,'rev-parse','HEAD')
    if ui.read(owner.MAIN/WORKER_SCRIPT)==ui.git('show',commit+':'+WORKER_SCRIPT):
        pool.BASE = commit
    try:
        base_flags()
    finally:
        pool.BASE = BASE


def verify(commit, public=False):
    base_verify(commit, public)
    if public:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for name in ('navigation.json','quick-nav.js'):
            path = owner.WEB/name
            suffix = '?v='+pool.sha(path)[:12] if name.endswith('.js') else ''
            with opener.open('https://ai.yingliangads.com/'+name+suffix, timeout=12) as reply:
                require(reply.status==200 and reply.read()==ui.read(path), 'Public drift: '+name)
        print('Public navigation and shared script verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['check','apply','rollback','status','verify'])
    parser.add_argument('commit')
    args = parser.parse_args()
    pool.prepare, pool.flags, pool.verify = prepare, flags, verify
    descriptor = os.open(pool.FOLDER, os.O_RDONLY)
    try:
        if args.action in ('apply','rollback'):
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pool.command(args.action, args.commit)
    finally:
        os.close(descriptor)
