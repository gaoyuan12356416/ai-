"""Switch only Shorts publishing from 0477aad45c to per-channel rendering.

Run from an extracted, narrow GitHub archive. 'check' renders two fake channels
offline before any runtime changes. 'roster' is read-only on the CPU dispatcher.
Use a fresh roster for install / rollback / tick. Other services stay running.
"""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT.parent
spec = importlib.util.spec_from_file_location('shorts_v2', ROOT / 'ops/youtube-shorts-guide-1216/deploy.py')
v2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v2)
v1, require, digest, write = v2.v1, v2.require, v2.digest, v2.write
EXEC, RENDER, ASSETS = v2.EXEC, v2.RENDER, v2.ASSETS
PROFILE = RENDER.with_name('shorts_profile.py')
FONTS = RENDER.parent / 'shorts_fonts'
PLATE = ASSETS / 'guide-v3.mp4'
METHOD_SHA = 'c293e41409769f48974d3535ffa0b89bf8f9d847996991b104127350f8874eee'
RENDER_SHA = 'e4a2cb4b4be187a6a51232126cd52d3c9a270f8f91ad22382b171592a26782f0'
ASSET_SHA = '3744f4fefb51e6e5e67809bc045d64203e32aeba00955956ae9f093fd371adbd'


def roster(node):
    result = v2.roster(node)
    # Old publish children import their renderer lazily. Avoid crossing versions
    # with any due Shorts request, even one not yet assigned to a specific node.
    db = sqlite3.connect('file:/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3?mode=ro', uri=True, timeout=4)
    try:
        result['shorts'] = db.execute("""SELECT count(*) FROM pipeline_job INDEXED BY pipeline_job_channel_status_time
            WHERE channel='youtube' AND stage='publish' AND status IN ('queued','ready','reserved','running','claimed')
            AND (status NOT IN ('queued','ready') OR scheduled_at IS NULL
                 OR scheduled_at<=strftime('%Y-%m-%dT%H:%M:%f','now','+15 minutes'))
            AND (instr(payload_json,'shorts_180_v1') OR instr(source_meta_json,'shorts_180_v1'))""").fetchone()[0]
    finally:
        db.close()
    return result


def patch(data):
    old = v1.part(data)
    new = v1.part((ROOT / EXEC).read_bytes())
    require(digest(old) == METHOD_SHA and b'shorts_profile' in new and b'shorts_render.render(' in new,
            'Unexpected youtube_publish revision')
    staged = data.replace(old, new, 1)
    compile(staged, str(EXEC), 'exec')
    return staged


def inspect(target):
    worker = target / EXEC.with_name('worker.py')
    require(digest(worker.read_bytes()) in v2.WORKER_HASHES, 'Recheck the worker stop and spawn behavior')
    assets = sorted((target / ASSETS).iterdir())
    shared = b''.join(p.name.encode() + hashlib.sha256(p.read_bytes()).digest()
                      for p in assets if p.is_file() and p.name != PLATE.name)
    require(digest(shared) == ASSET_SHA, 'Unexpected change to the 27 shared v2 assets')
    fonts = (FONTS / 'ChannelSans-Bold.ttf', FONTS / 'OFL.txt')
    files = {}
    for rel in (*fonts, PLATE, PROFILE, RENDER, EXEC):
        src, dest = ROOT / rel, target / rel
        require(not src.is_symlink() and src.resolve().is_relative_to(ROOT.resolve())
                and not dest.is_symlink() and dest.resolve().is_relative_to(target.resolve()), 'Unsafe path')
        if rel == EXEC:
            continue
        data = src.read_bytes()
        if rel in (PROFILE, RENDER):
            compile(data, str(rel), 'exec')
        files[str(rel)] = digest(data)
        if rel != RENDER:
            require(not dest.exists() or digest(dest.read_bytes()) == files[str(rel)],
                    'Conflicting runtime addition ' + str(rel))
    require(files[str(RENDER)] != RENDER_SHA, 'Expected a v3 renderer')
    return files


def smoke(target, pid, node, staged=False):
    """Exercise the actual encoder without credentials, network or uploads."""
    from PIL import Image, ImageChops

    env = (Path('/proc') / str(pid) / 'environ').read_bytes()
    for pair in env.split(b'\0'):
        key, sep, value = pair.partition(b'=')
        if sep and key in (b'PATH', b'LD_LIBRARY_PATH', b'PIPELINE_FFMPEG_BIN', b'PIPELINE_FFPROBE_BIN',
                           b'NVIDIA_VISIBLE_DEVICES', b'CUDA_VISIBLE_DEVICES'):
            os.environ[key.decode()] = os.fsdecode(value)
    ff = os.environ['PIPELINE_FFMPEG_BIN']
    gpu = node != 'cpu-main'

    def png(size, color):
        buf = io.BytesIO()
        Image.new('RGB', size, color).save(buf, 'PNG')
        return buf.getvalue()

    def frame(path, at):
        pixels = subprocess.check_output([ff, '-nostdin', '-v', 'error', '-ss', str(at), '-threads', '2',
                                          '-i', str(path), '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
        return Image.frombytes('RGB', (720, 1280), pixels)

    with tempfile.TemporaryDirectory(dir=str(DEPLOY)) as tmp:
        scratch = Path(tmp)
        sys.path.insert(0, str(target))
        import features.youtube_auto_publish as package
        if staged:
            # Load staged Python files with their real package name. Only link
            # unchanged media into the private scratch directory, never live.
            base = scratch / RENDER.parent
            (scratch / ASSETS).mkdir(parents=True)
            for rel in (PROFILE, RENDER):
                shutil.copyfile(ROOT / rel, scratch / rel)
            (scratch / FONTS).symlink_to(ROOT / FONTS, target_is_directory=True)
            for p in (target / ASSETS).iterdir():
                if p.is_file() and p.name != PLATE.name:
                    (scratch / ASSETS / p.name).symlink_to(p)
            (scratch / PLATE).symlink_to(ROOT / PLATE)
            package.__path__ = [str(base), *package.__path__]
        from features.youtube_auto_publish import shorts_profile, shorts_render
        for rel, module in ((PROFILE, shorts_profile), (RENDER, shorts_render)):
            require(Path(module.__file__).read_bytes() == (ROOT / rel).read_bytes(), 'Wrong smoke import')
        trace = []
        run = shorts_render._run

        def watch(command, *args):
            value = run(command, *args)
            if '-c:a' in command:
                require(str(shorts_render.ASSETS / PLATE.name) in list(map(str, command)), 'Wrong plate')
                trace.append(command[command.index('-c:v', command.index('-movflags')) + 1])
            return value

        shorts_render._run = watch
        src = scratch / 'source.mp4'
        dst = scratch / 'output.mp4'
        v1.read(ff, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=0x205070:s=360x640:r=24:d=1',
                '-an', '-c:v', 'libx264', '-threads', '2', src)
        profiles = [shorts_profile.ChannelProfile(channel_id='UC' + letter*22, title='Test ' + letter,
                    handle='@test' + letter, avatar=png((240, 240), color), banner=png((1024, 256), color))
                    for letter, color in [('a', '#ff1010'), ('b', '#1010ff')]]

        def render(profile, channel):
            shorts_render.render(src, dst, code='DEMO', language='es', backend='gpu' if gpu else 'cpu',
                                 channel_id=channel, profile=profile)

        for profile in (None, profiles[1]):
            try:
                render(profile, profiles[0].channel_id)
            except shorts_profile.ProfileError as error:
                expected = 'youtube_shorts_profile_' + ('unavailable' if profile is None else 'identity')
                require(error.code == expected, 'Unexpected profile rejection reason')
                require(not dst.exists() and not trace, 'Unexpected output for invalid profile')
            else:
                raise RuntimeError('Missing or mismatched channel was accepted')

        frames = []
        for profile in profiles:
            render(profile, profile.channel_id)
            meta = shorts_render.probe(dst)
            require(meta['width'] == 720 and meta['height'] == 1280 and abs(meta['duration_ms'] - 10800) < 45,
                    'Unexpected dimensions or duration')
            v1.read(ff, '-nostdin', '-v', 'error', '-xerror', '-threads', '2', '-i', dst, '-f', 'null', '-')
            frames.append([frame(dst, t) for t in (3.8, 5.9)])
        require(trace == ['h264_nvenc' if gpu else 'libx264'] * 2, 'Unexpected encoder or fallback')
        changed = [sum(ImageChops.difference(a, b).getchannel('R').histogram()[100:]) for a, b in zip(*frames)]
        require(min(changed) > 150, 'Both tutorial steps must reflect the supplied channel')
    return dict(encoders=trace, changed_pixels=changed, invalid_rejected=2)


def manifest(node, target, commit, action):
    files = inspect(target)
    if action == 'install' and not (v2.BACKUP / 'manifest.json').exists():
        data = (target / EXEC).read_bytes()
        current = (target / RENDER).read_bytes()
        checked = json.loads((DEPLOY / 'checked.json').read_text())
        require(digest(current) == RENDER_SHA and checked['node'] == node and checked['commit'] == commit
                and checked['files'] == files and checked['patched'] == digest(patch(data)),
                'Stage and check this exact revision before installation')
        v2.BACKUP.mkdir(mode=0o700, exist_ok=True)
        write(v2.BACKUP / EXEC.name, data)
        write(v2.BACKUP / RENDER.name, current)
        v2.save('manifest.json', dict(commit=commit, node=node, target=str(target), files=files,
                                      original=digest(data), staged=checked['patched']))
    record = v2.state('manifest.json')
    old = (v2.BACKUP / EXEC.name).read_bytes()
    require(record['node'] == node and record['target'] == str(target) and record['commit'] == commit
            and record['files'] == files and digest(old) == record['original']
            and digest(patch(old)) == record['staged'] and digest((v2.BACKUP / RENDER.name).read_bytes()) == RENDER_SHA,
            'Backup or staging drift')
    require(digest((target / EXEC).read_bytes()) in (record['original'], record['staged'])
            and digest((target / RENDER).read_bytes()) in (RENDER_SHA, files[str(RENDER)]),
            'Runtime has newer edits; do not overwrite')
    return record


def switch(node, pid, target, record, phase, live):
    def replace(rel, data, prior=None):
        require(v1.target_for(node) == (pid, target), 'Node changed during activation')
        path = target / rel
        if path.exists() and path.read_bytes() == data:
            return
        require((not path.exists() and prior is None) or (prior and digest(path.read_bytes()) == prior),
                'Concurrent update to ' + str(rel))
        write(path, data)
        require(path.read_bytes() == data, 'Readback failed')

    old = (v2.BACKUP / EXEC.name).read_bytes()
    if phase == 'install':
        for name, expected in record['files'].items():
            if name != str(RENDER):
                data = (ROOT / name).read_bytes()
                require(digest(data) == expected, 'Staging changed')
                replace(Path(name), data)
        replace(RENDER, (ROOT / RENDER).read_bytes(), RENDER_SHA)
        replace(EXEC, patch(old), record['original'])
    elif phase == 'rollback':
        replace(EXEC, old, record['staged'])
    else:
        # No running v3 executor may import a v2 renderer without profile=.
        require(phase == 'restore-render' and digest((target / EXEC).read_bytes()) == record['original'],
                'Restore the executor first')
        replace(RENDER, (v2.BACKUP / RENDER.name).read_bytes(), record['files'][str(RENDER)])
    v2.save('activation.json', dict(phase=phase, parent=pid, before=list(live.values()), signaled=[]))


def status(node, pid, target, record, action, data):
    live = v2.participants(node, pid, data)
    if not live:
        return dict(state='wait', reason='waiting for complete set of fresh publish heartbeats')
    if action != 'tick':
        require(data['shorts'] == 0, 'Due Shorts jobs; wait before changing the renderer')
        switch(node, pid, target, record, action, live)
    activation = v2.state('activation.json')
    phase = activation['phase']
    require(activation['parent'] == pid, 'Parent changed during activation')
    expected = record['staged'] if phase == 'install' else record['original']
    require(digest((target / EXEC).read_bytes()) == expected, 'Executor no longer matches activation')
    if phase == 'install':
        require(all((target / name).is_file() for name in record['files'])
                and digest((target / RENDER).read_bytes()) == record['files'][str(RENDER)], 'Renderer drift')
    if phase == 'restore-render':
        require(digest((target / RENDER).read_bytes()) == RENDER_SHA, 'Restored renderer drift')
    old = {child for _, child, _ in activation['before'] if v1.live_child(child, pid)}
    if not old:
        if phase == 'rollback':
            require(data['shorts'] == 0, 'Due Shorts jobs; wait before restoring v2 renderer')
            switch(node, pid, target, record, 'restore-render', live)
            return dict(state='wait', phase='restore-render')
        result = smoke(target, pid, node) if phase == 'install' else v2.smoke(target, pid, node, True)
        report = dict(state='verified', phase=phase, node=node, parent=pid, workers=list(live.values()),
                      commit=record['commit'], smoke=result)
        v2.save(phase + '-verified.json', report)
        return report
    sent = set(activation['signaled'])
    room = max(0, v2.WORKERS[node] // 2 - len(sent & old))
    ready = [p for name, p, idle in live.values() if idle and p in old - sent]
    for child in ready[:room]:
        if v1.live_child(child, pid):
            os.kill(child, signal.SIGTERM)
            activation['signaled'].append(child)
    v2.save('activation.json', activation)
    return dict(state='rotating', phase=phase, old=len(old), sent=activation['signaled'])


def main(args):
    node, action, commit = args.node, args.action, args.commit
    if action == 'roster':
        return roster(node)
    require(re.fullmatch('[a-f0-9]{40}', commit) and (DEPLOY / 'github-commit').read_text().strip() == commit,
            'Incorrect release')
    pid, target = v1.target_for(node)
    if action == 'check':
        files = inspect(target)
        require(digest((target / RENDER).read_bytes()) == RENDER_SHA, 'Renderer baseline drift')
        staged = patch((target / EXEC).read_bytes())
        result = dict(state='checked', node=node, pid=pid, target=str(target), commit=commit,
                      patched=digest(staged), files=files, smoke=smoke(target, pid, node, staged=True))
        write(DEPLOY / 'checked.json', json.dumps(result).encode())
        return result
    record = manifest(node, target, commit, action)
    return status(node, pid, target, record, action, json.loads(args.roster))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('node', choices=v2.WORKERS)
    parser.add_argument('action', choices=('roster', 'check', 'install', 'tick', 'rollback'))
    parser.add_argument('commit', nargs='?')
    parser.add_argument('roster', nargs='?')
    print(json.dumps(main(parser.parse_args()), separators=(',', ':')))
