"""Exercise the actual TT guide worker and private FFmpeg adapter without any queue or upload."""
import array
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace

BASE = Path('/data/tt-post-gpu')
RELEASE = Path(__file__).resolve().parents[2]
GUIDES = BASE/'releases/cinema-fd4d1108/code_guide'
FF = BASE/'ffmpeg/ffmpeg.bin'
FP = BASE/'ffmpeg/ffprobe'


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    pid = subprocess.check_output(['systemctl','show','tt-gpu-direct-outro.service',
                                   '-p','MainPID','--value'],text=True).strip()
    root = Path('/proc',pid,'root')
    target = (BASE/'current/features/tt_gpu/worker.py').resolve()
    src = RELEASE/'features/tt_gpu/worker.py'
    live = root / target.relative_to('/')
    mode = sys.argv[1]
    adapter = root/'data/tt-post-gpu/ffmpeg/ffmpeg'
    check(hashlib.sha256(adapter.read_bytes()).hexdigest() ==
          '186770fb8ddd420473f81bc0b3ac23493d61aeea4b527f5647a459e95eb71d29','Adapter changed')
    if mode=='active':
        check(live.read_bytes()==src.read_bytes(),'Active worker mismatch')
        src = live
    os.environ['TT_POST_GPU_CODE_GUIDE_DIR']=str(GUIDES)
    sys.path.insert(0,str(BASE/'current'))
    import features.tt_gpu as package
    spec = importlib.util.spec_from_file_location('features.tt_gpu.worker',src)
    worker = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = package.worker = worker
    spec.loader.exec_module(worker)
    adapt = runpy.run_path(str(adapter))['adapt_arguments']
    cfg = SimpleNamespace(ffmpeg_bin=str(FF), video_encoder='hevc_nvenc',
                          font_file=BASE/'assets/DejaVuSans-Bold.ttf')
    with tempfile.TemporaryDirectory(prefix='music-1221-',dir=BASE/'validation') as tmp:
        folder = Path(tmp)/'direct_outro/jobs/QA17'
        folder.mkdir(parents=True)
        source, out = folder/'source.mp4', folder/'prepared.mp4'
        for kind,secs,has_audio in [('cinema',4,True),('classic',4,True),('cinema',1,False),('classic',1,False),
                                    ('cinema',180,True),('cinema',580,True)]:
            guide = dict(code='QA17',handle='sample')
            if kind=='cinema':
                guide['style']=worker.CINEMA_STYLE
            worker._guide_assets(guide)
            cmd = worker.build_code_guide_command(cfg,source,out,secs,has_audio,guide,15)
            check(adapt(cmd[1:])==cmd[1:],'Private command verification failed')
            graph = cmd[cmd.index('-filter_complex')+1]
            check('amix=' not in graph and '[story_audio][music]concat=n=2:v=0:a=1' in graph,
                  'Music must follow story')
            expected = secs+worker.GUIDE_SECONDS
            check(f'apad=whole_len={round(secs*48000)}' in graph,'Wrong sample limit')
            if secs>4:
                print(kind,secs,'command verified',expected)
                continue
            make = [str(FF),'-v','error','-nostdin','-y','-f','lavfi','-i',f'color=s=180x320:r=30:d={secs}']
            if has_audio:
                make += ['-f','lavfi','-i','anoisesrc=d=3:r=48000:a=0.2:seed=3',
                         '-af',r'asetpts=PTS+gte(T\,1)/TB','-c:a','aac']
            subprocess.run(make+['-c:v','libx264','-threads','2',str(source)],check=True,timeout=20)
            proc = subprocess.run(cmd,capture_output=True,timeout=100)
            check(proc.returncode==0,proc.stderr.decode(errors='replace')[-480:])
            info = json.loads(subprocess.check_output([str(FP),'-v','error','-show_streams',
                                                       '-show_format','-of','json',str(out)]))
            video = next(s for s in info['streams'] if s['codec_type']=='video')
            check(video['codec_name']=='hevc' and (video['width'],video['height'])==(720,1280)
                  and abs(float(info['format']['duration'])-expected)<0.06,'Video length or layout')
            pcm = array.array('h',subprocess.check_output([str(FF),'-v','error','-xerror','-i',str(out),
                                                         '-vn','-ac','1','-ar','16000','-f','s16le','-']))
            def peak(a,b):
                return max(map(abs,pcm[round(a*16000):round(b*16000)]))
            levels = [peak(secs+.2,secs+.6),peak(expected-2,expected-1.5),peak(expected-.2,expected)]
            check(abs(len(pcm)/16000-expected)<.06 and min(levels[:2])>1000
                  and levels[2]<30,'Missing guide music, wrong length or abrupt end')
            if has_audio:
                check(min(peak(.25,.75),peak(3.6,3.9))>1000 and peak(1.2,1.8)<30,'Missing source or PTS gap')
            else:
                check(peak(0,secs)<30,'Music started during silent story')
            print(kind,secs,has_audio,'encoded',info['format']['duration'],'guide peaks',levels)


if __name__=='__main__':
    main()
