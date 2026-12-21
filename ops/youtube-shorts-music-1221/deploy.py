"""Install the Shorts score and renderer. Recycle only workers that imported it."""
import argparse
from array import array
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
STAGE = ROOT.parent
spec = importlib.util.spec_from_file_location("guide", ROOT/"ops/youtube-shorts-guide-1216/deploy.py")
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)
v1, RENDER, BACKUP = guide.v1, guide.RENDER, guide.BACKUP
require, digest, write = guide.require, guide.digest, guide.write
BEFORE = "b98597aa58888be765ca9cf2fb303605aaa4531a1711048be26ea27bfcf81fee"
MUSIC = guide.ASSETS / "guide-music.flac"


def roster(node):
    result = guide.roster(node)
    # The only import of shorts_render is inside the actual Shorts render path.
    # Match successful reservations, including any earlier claim generations.
    business = Path("/root/drama_material_service/data/drama_material_jobs.sqlite3")
    with sqlite3.connect(business.resolve().as_uri()+"?mode=ro", uri=True, timeout=4) as db:
        sources = list(db.execute("""SELECT DISTINCT c.source_key
            FROM drama_youtube_publish l JOIN pipeline_youtube_claim c
            ON c.source_key='youtube:publish:'||l.id AND c.stage='publish'
            WHERE l.production_template='shorts_180_v1'"""))
    affected = set()
    with sqlite3.connect("file:/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3?mode=ro",
                         uri=True, timeout=4) as db:
        for source in sources:
            affected.update(r[0] for r in db.execute("""SELECT json_extract(e.details_json,'$.worker_id')
                FROM pipeline_job j JOIN pipeline_event e ON e.job_id=j.id
                WHERE j.source_key=? AND j.stage='publish' AND j.channel='youtube'
                AND e.event_type='claimed'""", source))
        result['inflight'] = [row[0] for row in db.execute("""SELECT id FROM pipeline_job
            WHERE node_id=? AND stage='publish' AND status IN ('running','claimed','reserved')
            AND worker_id IN (SELECT value FROM json_each(?))""",(node,json.dumps(list(affected))))]
    result['cached'] = [worker for worker,pid,idle in result['workers'] if worker in affected]
    return result


def smoke(target, parent, node, staged):
    from PIL import Image
    for pair in Path('/proc',str(parent),'environ').read_bytes().split(b'\0'):
        key, _, value = pair.partition(b'=')
        if key in (b'PIPELINE_FFMPEG_BIN', b'PIPELINE_FFPROBE_BIN', b'LD_LIBRARY_PATH', b'CUDA_VISIBLE_DEVICES'):
            os.environ[key.decode()] = os.fsdecode(value)
    sys.path.insert(0,str(target))
    from features.youtube_auto_publish.shorts_profile import ChannelProfile
    module = guide.load("audio_test", (ROOT if staged else target)/RENDER)
    module.ASSETS = target/RENDER.parent/'shorts_assets'
    ff = os.environ['PIPELINE_FFMPEG_BIN']
    avatar = io.BytesIO()
    Image.new('RGB',(128,128),'blue').save(avatar,format='PNG')
    profile = ChannelProfile('UC'+'c'*22,'Channel','@sample',avatar.getvalue())
    with tempfile.TemporaryDirectory(dir=STAGE) as tmp:
        if staged:
            # Reuse the deployed visual assets without touching the live directory.
            for name in ('fr.png', 'glyphs.png', 'guide-v3.mp4'):
                (Path(tmp)/name).symlink_to(module.ASSETS/name)
            (Path(tmp)/MUSIC.name).symlink_to(ROOT/MUSIC)
            module.ASSETS = Path(tmp)
        src, dst = Path(tmp)/'source.mp4', Path(tmp)/'test.mp4'
        v1.read(ff,'-nostdin','-v','error','-f','lavfi','-i','color=s=180x320:r=30:d=4',
                '-f','lavfi','-i','anoisesrc=d=3:r=48000:a=0.2:seed=3',
                '-af',r'asetpts=PTS+gte(T\,1)/TB','-c:a','aac','-c:v','libx264','-threads','2',src)
        module.render(src,dst,code='QA17',language='fr',channel_id=profile.channel_id,profile=profile,
                      backend='cpu' if node=='cpu-main' else 'gpu')
        meta = module.probe(dst)
        pcm = array('h',subprocess.check_output([ff,'-v','error','-xerror','-i',str(dst),'-vn',
                                                '-ac','1','-ar','16000','-f','s16le','-']))
        def peak(a,b):
            return max(map(abs,pcm[round(16000*a):round(16000*b)]))
        levels = [peak(.25,.75),peak(1.2,1.8),peak(3.6,3.9),
                  peak(4.2,4.6),peak(11.6,12.3),peak(13.6,13.8)]
        require(abs(meta['duration_ms']-13800)<40 and meta['width']==720 and meta['height']==1280,
                'Length or layout changed')
        require(min(levels[0],*levels[2:5])>1000 and max(levels[1],levels[5])<30,
                'Source gap, guide start, or fade error')
        return dict(meta=meta,peaks=levels)


def run(node, action, commit, payload):
    if action=='roster':
        return roster(node)
    require(re.fullmatch('[0-9a-f]{40}',commit) and (STAGE/'github-commit').read_text().strip()==commit,
            'Unexpected checkout')
    parent,target = v1.target_for(node)
    live, candidate = target/RENDER, (ROOT/RENDER).read_bytes()
    track, music = target/MUSIC, (ROOT/MUSIC).read_bytes()
    require(not track.is_symlink() and track.resolve().is_relative_to(target.resolve()),'Score path')
    require(not live.is_symlink() and live.resolve().is_relative_to(target.resolve()),'Renderer path')
    require(digest((target/guide.EXEC.with_name('worker.py')).read_bytes()) in guide.WORKER_HASHES,
            'Confirm the drain protocol before switching a new supervisor')
    baseline = digest(live.read_bytes())
    if action=='check':
        require(baseline==BEFORE,'Renderer changed')
        require(not track.exists() or track.read_bytes()==music,'Different score exists')
        result = dict(state='checked',node=node,commit=commit,parent=parent,after=digest(candidate),
                      music=digest(music),target=str(target),smoke=smoke(target,parent,node,True))
        write(STAGE/'checked.json',json.dumps(result).encode())
        return result
    live_workers = guide.participants(node,parent,payload)
    if not live_workers:
        return dict(state='wait')
    if action in ('install','rollback'):
        install = action=='install'
        check = json.loads((STAGE/'checked.json').read_text())
        require(check['commit']==commit and check['after']==digest(candidate) and
                (str(target),parent)==(check['target'],check['parent']),'Check runtime')
        if install:
            require(baseline==BEFORE,'Renderer drift')
            require(check['music']==digest(music),'Staged music changed')
            # A unique, unused filename can be installed before the renderer.
            # Leave it inert after rollback for any active renders.
            if not track.exists():
                write(track,music)
            require(track.read_bytes()==music,'Score drift')
            BACKUP.mkdir(mode=0o700,exist_ok=False)
            write(BACKUP/RENDER.name,live.read_bytes())
        require(digest((BACKUP/RENDER.name).read_bytes())==BEFORE,'Backup mismatch')
        data = candidate if install else (BACKUP/RENDER.name).read_bytes()
        require(baseline==(BEFORE if install else digest(candidate)) and
                digest(live.read_bytes())==baseline,'Renderer drift before switch')
        old = [pid for worker,pid,idle in live_workers.values() if worker in payload['cached']]
        record = dict(phase=action,node=node,parent=parent,old=old,expected=digest(data),
                      before=baseline,commit=commit,inflight=payload['inflight'],signaled=[])
        guide.save('activation.json',record)
        write(live,data)
    record=guide.state('activation.json')
    require(record['parent']==parent and record['node']==node and record['commit']==commit and
            digest(live.read_bytes())==record['expected'],'Activation changed')
    old=[pid for pid in record['old'] if v1.live_child(pid,parent)]
    if old:
        # This worker's SIGTERM handler sets a stop event. execute_claim and
        # receipt delivery finish normally before returning to the claim loop.
        for child in old:
            if child not in record['signaled'] and v1.live_child(child,parent):
                os.kill(child,signal.SIGTERM)
                record['signaled'].append(child)
        guide.save('activation.json',record)
        return dict(state='rotating',old=old,inflight=record['inflight'])
    require(digest((BACKUP/RENDER.name).read_bytes())==BEFORE,'Backup mismatch')
    if record['phase']=='install':
        require(track.read_bytes()==music,'Live music differs')
        record['music']=digest(music)
        record['smoke']=smoke(target,parent,node,False)
    record.update(state='verified',workers=[p for _,p,_ in live_workers.values()],target=str(live))
    guide.save(record['phase']+'-verified.json',record)
    return record


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('node',choices=v1.NODES)
    parser.add_argument('action',choices=('roster','check','install','rollback','tick'))
    parser.add_argument('commit',nargs='?')
    parser.add_argument('payload',nargs='?',type=json.loads)
    print(json.dumps(run(**vars(parser.parse_args()))))
