"""Upgrade Shorts v1 without overwriting node-local changes outside youtube_publish.

Stage one commit on each node. 'roster' reads the CPU dispatch database only.
Use a fresh roster with install/rollback and each tick. The parent supervisor
replaces idle children. No API, trigger, queue or lease state is changed here.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT.parent
BACKUP = DEPLOY / 'node-backup'
OLD_TOOL = ROOT / 'ops/youtube-shorts-1215/nodes.py'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


v1 = load('shorts_nodes_1215', OLD_TOOL)
require, digest, write = v1.require, v1.digest, v1.write
EXEC, RENDER = v1.EXECUTOR, v1.RENDER
ASSETS = RENDER.parent / 'shorts_assets'
CHANNEL = 'UCWHFGxdz9Da5xLxyFpY6O4A'
GUIDES = (ASSETS / 'guide-v2.mp4', ASSETS / f'guide-v2-{CHANNEL}.mp4')
# 5da7566c. CPU and GPU executors have different surrounding methods.
METHOD_SHA = '018024a49f77bcae5818d77599d0d44dbe9b9baa675c6f55546e44ccef64a91c'
RENDER_SHA = '153269be415e490421e8b2713fe03d1ac0318b67825b61a4f82d73a71cf9978f'
ASSET_SHA = '0ec8b1eac597112f3072af0fcc9cc3ca9297f852911086fad5587ec974c931cc'
EXTRA = b'                                                     channel_id=request.get("channel_id", ""),\n'
WORKERS = {'cpu-main': 8, 'hk-gpu': 4, 'hk-gpu-02': 4}
WORKER_HASHES = {'1f88b59a2d59bf31c83967a1ba7812e576a2ba284c1937efe18fa919c3ed509a',
                 'f7deaf1a188984813ef328e645f5e39b3c8f8ebe036b387c9a6e48325212520c'}


def roster(node):
    """Use the node/stage/status index. A busy worker is never forced out."""
    uri = 'file:/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3?mode=ro'
    c = sqlite3.connect(uri, uri=True, timeout=4)
    try:
        c.execute('BEGIN')
        busy = {r[0] for r in c.execute("""SELECT worker_id FROM pipeline_job INDEXED BY pipeline_job_node
            WHERE node_id=? AND stage='publish' AND status IN ('claimed','running','reserved')""", (node,))}
        rows = list(c.execute("""SELECT worker_id,pid,observation_json FROM pipeline_worker
            WHERE node_id=? AND stage='publish' AND draining=0
            AND last_seen_at>=strftime('%Y-%m-%dT%H:%M:%f','now','-45 seconds') ORDER BY worker_id""", (node,)))
        return dict(node=node, stamp=time.time(), workers=[
            [name, pid, name not in busy and json.loads(obs or '{}').get('phase') == 'idle']
            for name, pid, obs in rows])
    finally:
        c.close()


def files_sha(folder):
    base = folder / ASSETS
    return digest(b''.join(p.name.encode() + hashlib.sha256(p.read_bytes()).digest()
                           for p in sorted(base.iterdir()) if p.is_file() and p.name not in {g.name for g in GUIDES}))


def patch(data):
    old = v1.part(data)
    new = v1.part((ROOT / EXEC).read_bytes())
    require(digest(old) == METHOD_SHA and new.count(EXTRA) == 1 and new.replace(EXTRA, b'') == old,
            'Unexpected changes in youtube_publish')
    staged = data.replace(old, new, 1)
    compile(staged, str(EXEC), 'exec')
    return staged


def smoke(target, pid, node, v2):
    """Use production FFmpeg but isolated generated media, never a publisher."""
    proc = Path('/proc') / str(pid)
    allowed = {'PATH', 'LD_LIBRARY_PATH', 'PIPELINE_FFMPEG_BIN', 'PIPELINE_FFPROBE_BIN',
               'NVIDIA_VISIBLE_DEVICES', 'CUDA_VISIBLE_DEVICES'}
    for pair in (proc / 'environ').read_bytes().split(b'\0'):
        k, sep, value = pair.partition(b'=')
        if sep and k.decode() in allowed:
            os.environ[k.decode()] = os.fsdecode(value)
    if not v2:
        return v1.smoke(node, target)
    module = load('shorts_guide', target / RENDER)
    trace = []
    run = module._run

    def inspect(command, *args):
        result = run(command, *args)
        if '-c:a' in command:
            trace.append([Path(command[command.index('-i', command.index('-i') + 1)+1]).name,
                          command[command.index('-c:v', command.index('-movflags'))+1]])
        return result

    module._run = inspect
    gpu = node != 'cpu-main'
    ff = os.environ['PIPELINE_FFMPEG_BIN']
    with tempfile.TemporaryDirectory(dir=str(DEPLOY)) as tmp:
        src = Path(tmp) / 'source.mp4'
        dst = Path(tmp) / 'output.mp4'
        v1.read(ff, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=0x205070:s=360x640:r=24:d=1',
                '-an', '-c:v', 'libx264', '-threads', '2', src)
        for ident, expected in zip(('', CHANNEL), GUIDES):
            kwargs = {'channel_id': ident} if ident else {}
            module.render(src, dst, code='DEMO', language='es', backend='gpu' if gpu else 'cpu', **kwargs)
            meta = module.probe(dst)
            require(trace[-1] == [expected.name, 'h264_nvenc' if gpu else 'libx264']
                    and meta['width'] == 720 and meta['height'] == 1280
                    and abs(meta['duration_ms'] - 10800) < 45, 'Smoke payload mismatch')
            v1.read(ff, '-nostdin', '-v', 'error', '-xerror', '-threads', '2', '-i', dst, '-f', 'null', '-')
    return trace


def save(name, record):
    write(BACKUP / name, json.dumps(record, sort_keys=True, indent=2).encode())


def state(name):
    return json.loads((BACKUP / name).read_text())


def runtime(node, target):
    require(digest((target / EXEC.with_name('worker.py')).read_bytes()) in WORKER_HASHES,
            'Recheck the supervisor stop and spawn behavior')
    require(files_sha(target) == files_sha(ROOT) == ASSET_SHA, 'Unexpected changes in shared v1 assets')
    for rel in (*GUIDES, RENDER, EXEC):
        path = target / rel
        require(not path.is_symlink() and path.resolve().is_relative_to(target.resolve()), 'Unsafe path')
    guides = {str(g): digest((ROOT / g).read_bytes()) for g in GUIDES}
    require(len(set(guides.values())) == len(GUIDES), 'Channel artwork must differ from fallback')
    for g in GUIDES:
        p = target / g
        require(not p.exists() or digest(p.read_bytes()) == guides[str(g)], 'Unexpected existing guide')
    compile((ROOT / RENDER).read_bytes(), str(RENDER), 'exec')
    return guides


def manifest(node, target, commit, create=False):
    guides = runtime(node, target)
    if create and not (BACKUP / 'manifest.json').exists():
        current = (target / EXEC).read_bytes()
        new = patch(current)
        old_render = (target / RENDER).read_bytes()
        require(digest(old_render) == RENDER_SHA, 'Existing renderer changed')
        BACKUP.mkdir(mode=0o700, exist_ok=True)
        write(BACKUP / EXEC.name, current)
        write(BACKUP / RENDER.name, old_render)
        save('manifest.json', dict(commit=commit, node=node, target=str(target), guides=guides,
             original=digest(current), staged=digest(new), render=digest((ROOT / RENDER).read_bytes())))
    result = state('manifest.json')
    old = (BACKUP / EXEC.name).read_bytes()
    require(result['node'] == node and result['target'] == str(target) and result['commit'] == commit
            and result['guides'] == guides and result['render'] == digest((ROOT / RENDER).read_bytes())
            and digest(old) == result['original'] and digest(patch(old)) == result['staged']
            and digest((BACKUP / RENDER.name).read_bytes()) == RENDER_SHA, 'Backup or staging drift')
    require(digest((target / EXEC).read_bytes()) in (result['original'], result['staged'])
            and digest((target / RENDER).read_bytes()) in (RENDER_SHA, result['render']),
            'Runtime has newer edits; do not overwrite')
    return result


def participants(node, pid, roster_data):
    require(roster_data['node'] == node and abs(time.time() - roster_data['stamp']) < 30,
            'Stale heartbeat list')
    live = {}
    for name, child, idle in roster_data['workers']:
        m = re.fullmatch(node + '-publish-([0-9]+)-[a-f0-9]{8}', name)
        require(m and type(child) is int and child > 1 and type(idle) is bool, 'Invalid worker roster')
        if v1.live_child(child, pid):
            key = int(m[1])
            if key in live:
                return {}
            live[key] = (name, child, idle)
    return live if set(live) == set(range(WORKERS[node])) else {}


def switch(node, pid, target, record, phase, live):
    def replace(rel, data, prior):
        require(v1.target_for(node) == (pid, target), 'Node changed during installation')
        path = target / rel
        if path.exists() and path.read_bytes() == data:
            return
        require((not path.exists() and prior is None) or (prior and digest(path.read_bytes()) == prior),
                'Concurrent update to ' + str(rel))
        write(path, data)
        require(path.read_bytes() == data, 'Readback failed')
    original = (BACKUP / EXEC.name).read_bytes()
    if phase == 'install':
        for guide in GUIDES:
            replace(guide, (ROOT / guide).read_bytes(), None)
        replace(RENDER, (ROOT / RENDER).read_bytes(), RENDER_SHA)
        replace(EXEC, patch(original), record['original'])
    elif phase == 'rollback':
        # Keep v2 callable until *all* channel-aware executors have retired.
        replace(EXEC, original, record['staged'])
    else:
        require(phase == 'restore-render' and digest((target / EXEC).read_bytes()) == record['original'],
                'Restore the executor first')
        replace(RENDER, (BACKUP / RENDER.name).read_bytes(), record['render'])
    save('activation.json', dict(phase=phase, parent=pid, before=list(live.values()), signaled=[]))


def status(node, pid, target, record, action, roster_data):
    live = participants(node, pid, roster_data)
    if not live:
        return dict(state='wait', reason='waiting for complete set of fresh publish heartbeats')
    if action != 'tick':
        switch(node, pid, target, record, action, live)
    activation = state('activation.json')
    phase = activation['phase']
    require(activation['parent'] == pid, 'Parent changed during activation')
    expected = record['staged'] if phase == 'install' else record['original']
    require(digest((target / EXEC).read_bytes()) == expected, 'Executor no longer matches activation')
    if phase == 'install':
        require(digest((target / RENDER).read_bytes()) == record['render'] and
                all((target / g).exists() for g in GUIDES), 'Renderer no longer matches activation')
    if phase == 'restore-render':
        require(digest((target / RENDER).read_bytes()) == RENDER_SHA, 'Restored renderer drift')
    old = {child for _, child, _ in activation['before'] if v1.live_child(child, pid)}
    if not old:
        if phase == 'rollback':
            switch(node, pid, target, record, 'restore-render', live)
            return dict(state='wait', phase='restore-render')
        report = dict(state='verified', phase=phase, node=node, parent=pid, workers=list(live.values()),
                      commit=record['commit'], smoke=smoke(target, pid, node, phase == 'install'))
        save(phase + '-verified.json', report)
        return report
    # Replace at most half of this stage at a time. Busy children keep working.
    sent = set(activation['signaled'])
    room = max(0, WORKERS[node] // 2 - len(sent & old))
    ready = [p for name, p, idle in live.values() if idle and p in old - sent]
    for p in ready[:room]:
        if v1.live_child(p, pid):
            os.kill(p, signal.SIGTERM)
            activation['signaled'].append(p)
    save('activation.json', activation)
    return dict(state='rotating', phase=phase, old=len(old), sent=activation['signaled'])


def main(args):
    node, action, commit = args.node, args.action, args.commit
    if action == 'roster':
        return roster(node)
    require(re.fullmatch('[a-f0-9]{40}', commit) and (DEPLOY / 'github-commit').read_text().strip() == commit,
            'Incorrect release')
    pid, target = v1.target_for(node)
    if action == 'check':
        guides = runtime(node, target)
        require(digest((target / RENDER).read_bytes()) == RENDER_SHA, 'Renderer baseline drift')
        staged = patch((target / EXEC).read_bytes())
        return dict(state='checked', node=node, pid=pid, target=str(target), commit=commit,
                    patched=digest(staged), guides=guides, smoke=smoke(ROOT, pid, node, True))
    record = manifest(node, target, commit, create=(action == 'install'))
    return status(node, pid, target, record, action, json.loads(args.roster))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('node', choices=WORKERS)
    parser.add_argument('action', choices=('roster', 'check', 'install', 'tick', 'rollback'))
    parser.add_argument('commit', nargs='?')
    parser.add_argument('roster', nargs='?')
    print(json.dumps(main(parser.parse_args()), separators=(',', ':')))
