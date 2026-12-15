"""Encode verified episode inputs for the isolated TT preview. No source URL in the output."""
from pathlib import Path
from fractions import Fraction
import json, sys, subprocess, hashlib, math, re, time

# width, height, crf, video cap, audio rate (kbit/s)
levels = [(360,640,25,285,56),(540,960,23,700,64),(720,1280,22,1450,80)]
def probe(path):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries',
        'format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,duration','-of','json',str(path)]))

def command(args):
    subprocess.run(['ffmpeg','-nostdin','-y','-hide_banner','-loglevel','error','-xerror']+args,check=True)

def encode(src, dest):
    ref=json.loads(src.with_suffix('.json').read_text(encoding='utf-8'))
    if not re.fullmatch('[A-Za-z0-9_-]{10,32}',ref['cid']) or hashlib.sha256(src.read_bytes()).hexdigest()!=ref['sha256']:
        raise ValueError('Unverified episode')
    media=probe(src)
    duration=float(media['format']['duration'])
    video=next(s for s in media['streams'] if s['codec_type']=='video')
    fps=Fraction(video['avg_frame_rate'])
    if fps not in (24,25,30) or video['width']*16!=video['height']*9:
        raise ValueError('Check FPS and aspect ratio')
    root=dest/ref['cid']
    root.mkdir(parents=True,exist_ok=True)
    gop=str(2*int(fps))
    options=['-threads','2','-i',str(src),'-filter_complex_threads','2']
    filters=['[0:v]split=3[a][b][c]']
    for i,(width,height,crf,rate,audio) in enumerate(levels):
        folder=root/str(width)
        folder.mkdir(exist_ok=True)
        filters.append(f'[{chr(97+i)}]scale={width}:{height}:flags=bicubic,setsar=1[v{i}]')
    options+=['-filter_complex',';'.join(filters)]
    for i,(width,height,crf,rate,audio) in enumerate(levels):
        folder=root/str(width)
        options+=['-map',f'[v{i}]','-map','0:a:0','-map_metadata','-1',
            '-c:v','libx264','-threads:v','2','-preset','veryfast','-pix_fmt','yuv420p',
            '-profile:v','main','-level:v','3.1','-crf',str(crf),'-maxrate',f'{rate}k',
            '-bufsize',f'{rate}k','-g',gop,'-keyint_min',gop,'-sc_threshold','0',
            '-x264-params','open-gop=0','-c:a','aac','-ar','48000','-ac','2','-b:a',f'{audio}k',
            '-f','hls','-hls_time','2','-hls_playlist_type','vod','-hls_list_size','0',
            '-hls_flags','independent_segments','-hls_segment_filename',str(folder/'s%04d.ts'),
            str(folder/'stream.m3u8')]
    started=time.monotonic()
    print('Encoding',src.stem,duration,'seconds',fps,'fps',flush=True)
    command(options)
    master=['#EXTM3U','#EXT-X-VERSION:6','#EXT-X-INDEPENDENT-SEGMENTS']
    boundaries=[]
    for width,height,*_ in levels:
        folder=root/str(width)
        hls=(folder/'stream.m3u8').read_text()
        entries=re.findall(r'#EXTINF:([0-9.]+),\s*(s\d{4}\.ts)',hls)
        times=[float(x) for x,_ in entries]
        sizes=[(folder/f).stat().st_size for _,f in entries]
        if not hls.strip().endswith('#EXT-X-ENDLIST') or not entries or min(sizes)<1000 or abs(sum(times)-duration)>.06:
            raise ValueError('Incomplete playlist')
        if boundaries and times!=boundaries: raise ValueError('Unaligned variants')
        boundaries=times
        # Measure peak for a full segment, including short end segments with a predecessor.
        rates=[s*8/d for s,d in zip(sizes,times) if d>=1.0]
        if times[-1]<1:rates.append(sum(sizes[-2:])*8/sum(times[-2:]))
        peak=math.ceil(max(rates)*1.04)
        avg=round(sum(sizes)*8/sum(times))
        master+=['#EXT-X-STREAM-INF:BANDWIDTH=%d,AVERAGE-BANDWIDTH=%d,RESOLUTION=%dx%d,FRAME-RATE=%.3f,CODECS="avc1.4d401f,mp4a.40.2"'%(peak,avg,width,height,float(fps)),f'{width}/stream.m3u8']
        print(src.stem,width,len(times),'avg',avg,'peak',peak,'start',sizes[0],flush=True)
    fallback=root/'mobile.mp4'
    command(['-i',str(root/'360'/'stream.m3u8'),'-map','0:v:0','-map','0:a:0','-c','copy','-bsf:a','aac_adtstoasc','-movflags','+faststart',str(fallback)])
    if abs(float(probe(fallback)['format']['duration'])-duration)>.15:
        raise ValueError('Truncated fallback')
    (root/'master.m3u8').write_text('\n'.join(master)+'\n',encoding='ascii',newline='\n')
    print('Finished',src.stem,round(time.monotonic()-started,1),'seconds',flush=True)

if __name__=='__main__':
    for source in sys.argv[2:]:encode(Path(source),Path(sys.argv[1]))
