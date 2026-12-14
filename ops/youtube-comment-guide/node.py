"""Install only the YouTube render hook on each node, with per-node drift checks."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
FEATURE = Path('features/pipeline_dispatch')
EXECUTOR = FEATURE / 'executors.py'
BACKUP = ROOT.parent / 'node-backup'
NODE, ACTION = sys.argv[1:]
UNIT = 'pipeline-node-' + NODE + '.service'


def run(*args, **opts):
    return subprocess.check_output(list(map(str, args)), text=True, **opts).strip()


def prop(key):
    return run('systemctl', 'show', UNIT, '-p', key, '--value')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify_render(target):
    # Synthetic files stay in a temporary directory. No dispatch or platform calls.
    sys.path.insert(0, str(target))
    spec = importlib.util.spec_from_file_location('guide', ROOT/FEATURE/'youtube_production.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ff = os.environ['PIPELINE_FFMPEG_BIN']
    probe = os.environ['PIPELINE_FFPROBE_BIN']
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
        for size, lang in [('640x360','en'), ('360x640','zh-tw')]:
            src = Path(tmp)/'clean.mp4'
            run(ff,'-v','error','-y','-f','lavfi','-i','color=c=black:s='+size+':r=24:d=12',
                '-f','lavfi','-i','anullsrc=r=44100:cl=stereo','-t','12','-c:v','libx264',
                '-threads','2','-c:a','aac',src)
            meta = json.loads(run(probe,'-v','error','-show_format','-show_streams','-of','json',src))
            file, info = module.render(src,meta,lang,'cpu' if NODE=='cpu-main' else 'gpu',lambda:None)
            raw = subprocess.check_output([ff,'-v','error','-i',str(file),'-vf','scale=90:90','-an',
                                           '-pix_fmt','gray','-f','rawvideo','pipe:1'])
            assert len(raw)==288*8100 and max(raw[:48*8100]) < 12
            assert all(max(raw[i:i+8100]) > 100 for i in range(48*8100,len(raw),8100))
            print(NODE, size, lang, '12s audio+video, frames 48-287 verified', flush=True)


def write(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        stream.write(data)
        os.fchmod(stream.fileno(), 0o644)
        if target.exists():
            st=target.stat()
            os.fchown(stream.fileno(),st.st_uid,st.st_gid)
    os.replace(stream.name, target)


def main():
    target=Path(prop('WorkingDirectory'))
    pid=prop('MainPID')
    if not target.is_absolute() or pid=='0' or prop('ActiveState')!='active':
        raise RuntimeError('Node is already switching')
    if ACTION=='smoke':
        verify_render(target)
        return
    manifest=BACKUP/'manifest.json'
    current=(target/EXECUTOR).read_bytes()
    if ACTION=='rollback':
        record=json.loads(manifest.read_text())
        if record['target']!=str(target) or sha(current)!=record['installed']:
            raise RuntimeError('Executor drift')
        data=(BACKUP/'executors.py').read_bytes()
        if sha(data)!=record['before']:
            raise RuntimeError('Backup drift')
    elif ACTION in ('apply','check','stage-publish'):
        if run('git','hash-object',target/EXECUTOR) not in (
                'd0d506df75e0bdf23c8dbc5c324381931f3b2bc4','f8c3ce10075d39d06a6470691639b6ac7c6926b2'):
            raise RuntimeError('Node executor has changed')
        if (target/FEATURE/'youtube_production.py').exists() or (target/FEATURE/'comment_guide').exists():
            raise RuntimeError('Check existing template installation')
        original=(ROOT/'executor.before').read_bytes()
        new=(ROOT/EXECUTOR).read_bytes()
        anchor=b'                    context.checkpoint("youtube_source", {key: artifact[key] for key in ("url", "sha256", "size", "duration_ms")})'
        head, tail = original.split(anchor)
        if not new.startswith(head) or not new.endswith(tail) or current.count(anchor)!=1:
            raise RuntimeError('Unexpected changes outside source hook')
        data=current.replace(anchor,new[len(head):-len(tail)])
        compile(data,str(target/EXECUTOR),'exec')
        if ACTION=='check':
            node_env=dict(item.split(b'=',1) for item in Path('/proc/'+pid+'/environ').read_bytes().split(b'\0') if b'=' in item)
            env={key:node_env[key.encode()].decode() for key in ('PIPELINE_FFMPEG_BIN','PIPELINE_FFPROBE_BIN','PATH')}
            python=Path('/proc/'+pid+'/cmdline').read_bytes().split(b'\0')[0].decode()
            subprocess.run([python, __file__, NODE, 'smoke'],cwd=target,env=env,check=True)
            print(NODE, 'ready', target, pid)
            return
        BACKUP.mkdir(mode=0o700)
        shutil.copy2(target/EXECUTOR,BACKUP/'executors.py')
        record=dict(target=str(target), pid=pid, before=sha(current),installed=sha(data))
        manifest.write_text(json.dumps(record))
        for f in [ROOT/FEATURE/'youtube_production.py', *(ROOT/FEATURE/'comment_guide').glob('*')]:
            write(target/f.relative_to(ROOT),f.read_bytes())
    else:
        raise ValueError(ACTION)
    if (target/EXECUTOR).read_bytes()!=current or pid!=prop('MainPID'):
        raise RuntimeError('Concurrent activation')
    write(target/EXECUTOR,data)
    if ACTION=='stage-publish':
        # The node uses spawn. Its parent can replace only the publish workers
        # after their current claims settle, without draining unrelated prepares.
        print(NODE, ACTION, 'rotate publish workers separately',pid,sha(data),flush=True)
        return
    run('systemctl','restart','--no-block',UNIT)
    print(NODE, ACTION, 'draining',pid,sha(data),flush=True)


if __name__=='__main__':
    main()
