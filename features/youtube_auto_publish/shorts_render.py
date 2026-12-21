"""Render a YouTube Shorts profile tutorial in a private, local publish claim.

The first 300 art frames overlap the programme. Only the last 294 are appended.
All clocks share a 30 fps / 48 kHz origin (1,600 audio samples per frame).
"""
import io
import json
import math
import os
import re
import subprocess
from tempfile import TemporaryDirectory
import time
from fractions import Fraction
from pathlib import Path

from PIL import Image
from features.youtube_auto_publish.shorts_profile import ChannelProfile, cards as profile_cards


ASSETS = Path(__file__).with_name('shorts_assets')
FPS, REMINDER, TAIL, LIMIT = 30, 300, 294, 5100
TEXT_TOP = 224
ALPHABET = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'
LANGUAGES = frozenset('en es fr de pt it id ms tr vi ru pl ro cs zh-cn zh-tw ko ja th hi ar fil'.split())
ALIASES = {'jp': 'ja', 'kr': 'ko', 'in': 'id', 'vn': 'vi', 'tl': 'fil', 'zh': 'zh-cn',
           'zh-hant': 'zh-tw', 'zh-hk': 'zh-tw', 'zh-hans': 'zh-cn', 'tw': 'zh-tw', 'br': 'pt'}
LANCZOS = getattr(Image, 'Resampling', Image).LANCZOS


def _language(value):
    code = str(value or '').strip().lower().replace('_', '-')
    code = ALIASES.get(code, code)
    if code not in LANGUAGES:
        code = code.split('-')[0]
    return code if code in LANGUAGES else 'en'


def _run(command, heartbeat, timeout):
    """Keep a lease live even when ffprobe or an encoder blocks."""
    if heartbeat:
        heartbeat()
    start = time.monotonic()
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            while True:
                if time.monotonic() - start > timeout:
                    raise TimeoutError('Shorts media processing timed out')
                try:
                    result, error = proc.communicate(timeout=8)
                    break
                except subprocess.TimeoutExpired:
                    if heartbeat:
                        heartbeat()
            if proc.returncode:
                raise subprocess.CalledProcessError(proc.returncode, command, stderr=error[-2048:])
            return result
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


def _seconds(stream):
    if stream.get('duration_ts') is not None and stream.get('time_base'):
        return Fraction(stream['duration_ts']) * Fraction(stream['time_base'])
    return Fraction(stream['duration'])


def _probe(path, heartbeat=None):
    raw = _run([os.environ.get('PIPELINE_FFPROBE_BIN') or 'ffprobe', '-v', 'error',
                '-show_format', '-show_streams', '-of', 'json', str(Path(path).resolve())], heartbeat, 60)
    info = json.loads(raw)
    video = next((s for s in info['streams'] if s['codec_type'] == 'video'
                  and not s.get('disposition', {}).get('attached_pic')), None)
    if not video:
        raise ValueError('Shorts source contains no video')
    audio = next((s for s in info['streams'] if s['codec_type'] == 'audio'), None)
    ratio = str(video.get('sample_aspect_ratio') or '1:1')
    sar = Fraction(ratio.replace(':', '/')) if ratio not in ('N/A', '0:1') else Fraction(1)
    width, height = round(int(video['width'])*sar), int(video['height'])
    rotation = next((sd['rotation'] for sd in video.get('side_data_list', []) if 'rotation' in sd),
                    video.get('tags', {}).get('rotate', 0))
    if int(float(rotation)) % 180 == 90:
        width, height = height, width
    container = Fraction(info['format']['duration'])
    video_seconds = _seconds(video) if video.get('duration') not in (None, 'N/A') else container
    if min(width, height, container, video_seconds) <= 0:
        raise ValueError('Invalid Shorts video metadata')
    return dict(width=width, height=height, duration_ms=math.ceil(container*1000)), video, audio, video_seconds


def probe(path) -> dict:
    """Display size (after rotation and SAR) and conservative total duration."""
    return _probe(path)[0]


def _ease(t, start, end):
    p = max(0., min(1., (t-start)/(end-start)))
    return p*p*p*(10+p*(6*p-15))


def _place(layer, sprite, x, y, opacity):
    if opacity <= 0:
        return
    if opacity < 1:
        sprite = sprite.copy()
        sprite.putalpha(sprite.getchannel('A').point(lambda v: int(v*opacity)))
    layer.alpha_composite(sprite, (round(x-sprite.width/2), round(y-sprite.height/2)-TEXT_TOP))


def _labels(path, code, language, skip, heartbeat, identity):
    """Small transparent text plane synchronized to the motion plate.

    Bake only changed poses. A PNG packet is repeated for a held pose so this
    works with stock FFmpeg, including builds without drawtext and local fonts.
    """
    with Image.open(ASSETS / (_language(language)+'.png')) as raw:
        labels = raw.convert('RGBA')
    text = [labels.crop((0, n*112, 600, n*112+112)) for n in range(5)]
    digits = Image.new('RGBA', (384, 130))
    with Image.open(ASSETS / 'glyphs.png') as raw:
        glyphs = raw.convert('RGBA')
        for i, letter in enumerate(code):
            row, col = divmod(ALPHABET.index(letter), 6)
            digits.paste(glyphs.crop((col*96, row*130, col*96+96, row*130+130)), (i*96, 0))
    # Heading, start, end and centre ordinate, in the plate's design coordinates.
    headings = ((-.45, 1.86, 587), (1.77, 3.95, 297), (3.84, 5.99, 297),
                (5.89, 8.17, 470), (8.08, 9.74, 592))
    last, packet = None, None
    with path.open('wb') as stream:
        for i in range(skip, REMINDER+TAIL):
            if heartbeat and (i-skip) % 90 == 0:
                heartbeat()
            t = (i-REMINDER)/FPS
            lift = _ease(t, -1.0, .32)
            dock = _ease(t, 1.46, 2.13) - _ease(t, 7.92, 8.54)
            x = round(148+183*lift)
            y = round(722+140*dock)
            size = round(141+185*lift-147*dock)
            opacity = _ease(i, skip, min(skip+15, REMINDER)) * (1-_ease(t, 9.48, 9.8))
            cards = []
            for k, (start, end, top) in enumerate(headings):
                a, b = _ease(t, start, start+.32), _ease(t, end-.26, end)
                if a > 0 and b < 1:
                    cards.append((k, round(top+15*(1-a)-11*b), round(a*(1-b), 3)))
            entered = max(0, min(4, int((t-6.22)/.21)+1)) if t >= 6.22 else 0
            field = round(1-_ease(t, 7.94, 8.32), 3) if entered else 0
            # Match feed() and profile() in art.js, including the overlapping
            # transition. The moving white profile card occludes the feed.
            slide = _ease(t, 3.68, 3.99)
            f = _ease(t, 1.84, 2.16)*(1-slide)
            p = _ease(t, 3.78, 4.07)*(1-_ease(t, 5.75, 6.05))
            pose = (x, y, size, opacity, cards, entered, field, f, p)
            if pose != last:
                layer = Image.new('RGBA', (640, 944-TEXT_TOP))
                _place(layer, identity[0], 320-24*slide, 577+18*(1-f), f*(1-p))
                _place(layer, identity[1], 320+42*(1-p), 577, p)
                for k, top, a in cards:
                    _place(layer, text[k], 331, top, a)
                _place(layer, digits.resize((size, round(size*130/384)), LANCZOS), x, y, opacity)
                if field:
                    typed = digits.crop((0, 0, entered*96, 130)).resize((46*entered, 62), LANCZOS)
                    _place(layer, typed, 190+23*entered, 708, field)
                buf = io.BytesIO()
                layer.save(buf, format='PNG', compress_level=2)
                packet = buf.getvalue()
                last = pose
            stream.write(packet)


def _filters(meta, video, audio, frames):
    prefix, skip = max(0, frames-REMINDER), max(0, REMINDER-frames)
    clock = 'settb=1/30,setpts=N'
    # Never crop a square or a non-standard portrait video's dialogue.
    w, h = meta['width'], meta['height']
    scale = min(720/w, 1280/h)
    sw, sh = max(2, 2*round(w*scale/2)), max(2, 2*round(h*scale/2))
    filters = [f"[0:{video['index']}]setpts=PTS-STARTPTS,fps=30,scale={sw}:{sh},setsar=1,"
               f"format=yuv420p,tpad=stop_mode=clone:stop=2,trim=end_frame={frames},{clock}[input]"]
    if (sw, sh) == (720, 1280):
        filters.append('[input]null[film]')
    else:
        filters += ['[input]split[front][edges]',
                    '[edges]scale=90:160:force_original_aspect_ratio=increase,crop=90:160,'
                    'setsar=1,gblur=sigma=6,eq=brightness=-0.14,scale=720:1280[back]',
                    '[back][front]overlay=(W-w)/2:(H-h)/2:shortest=1[film]']
    # Two close reactions before the cut from the actual episode supply
    # the two moving backdrops. Never show a different drama or an old code.
    filters += ['[film]split=3[story][hero][reaction]',
                f'[hero]trim=start_frame={max(0,frames-37)}:end_frame={max(1,frames-36)},{clock},'
                "zoompan=z='1+on*.00068':x='iw/2-iw/zoom/2':y='ih*.3-ih*.3/zoom':"
                'd=171:s=720x1280:fps=30,setsar=1,fps=30[slow]',
                f'[reaction]trim=start_frame={max(0,frames-224)}:end_frame={max(1,frames-223)},{clock},'
                "zoompan=z='1.16-on*.00081':x='iw/2-iw/zoom/2':y='ih*.3-ih*.3/zoom':"
                'd=168:s=720x1280:fps=30,setsar=1,fps=30[reverse]',
                '[slow][reverse]xfade=transition=fade:duration=1.5:offset=4.2,format=yuv420p,'
                f'tpad=stop_mode=clone:stop=2,trim=end_frame={TAIL},{clock}[tail]']
    if prefix:
        filters += ['[story]split[lead][rest]',
                    f'[lead]trim=end_frame={prefix},{clock}[head]',
                    f'[rest]trim=start_frame={prefix},{clock}[last]']
    else:
        filters.append('[story]null[last]')
    filters += [f'[last][tail]concat=n=2:v=1:a=0,{clock}[bg]',
                f'[1:v]trim=start_frame={skip},{clock},split[c][m]',
                '[c]crop=720:1280:0:0[colour]',
                '[m]crop=720:1280:0:1280,scale=in_range=tv:out_range=full,format=gray[alpha]',
                '[colour][alpha]alphamerge[art]',
                '[bg][art]overlay=shortest=1:format=yuv420[painted]',
                f'[2:v]{clock},format=yuva420p[type]',
                f'[painted][type]overlay=x=0:y={TEXT_TOP}:shortest=1:format=yuv420,'
                f'fade=t=out:s={REMINDER+TAIL-skip-10}:n=10,{clock}[scene]',
                ('[head][scene]concat=n=2:v=1:a=0' if prefix else '[scene]null') +
                f',{clock},setsar=1,format=yuv420p[outv]']
    # Honor gaps before counting samples. Resetting PTS first pulled dialogue
    # forward and moved missing time to the end of the story.
    program = (f"[0:{audio['index']}]aresample=48000:async=1:first_pts=0:min_hard_comp=0.02"
               if audio else 'anullsrc=r=48000:cl=stereo')
    # Keep the 60 ms de-click. Pad short tracks to the picture cut before
    # joining the music, so even a silent source has no early guide audio.
    cut = frames * 1600
    fade = min(cut, 2880)
    tail = TAIL * 1600
    filters.append(
        f'{program},aformat=sample_fmts=fltp:channel_layouts=stereo,'
        f'atrim=end_sample={cut},asetpts=N/SR/TB,'
        f'afade=t=out:ss={cut-fade}:ns={fade}:curve=hsin,'
        'alimiter=limit=0.84:attack=5:release=62:level=0:latency=1,'
        f'apad=whole_len={cut},asetpts=N/SR/TB[story_audio];'
        '[3:a]aformat=sample_rates=48000:sample_fmts=fltp:channel_layouts=stereo,'
        f'atrim=end_sample={tail},asetpts=N/SR/TB,'
        'volume=0.8,afade=t=in:ns=11520:curve=hsin,'
        f'afade=t=out:ss={tail-57600}:ns=57600:curve=hsin[music];'
        '[story_audio][music]concat=n=2:v=0:a=1,asettb=1/48000,asetpts=N[outa]')
    return ';'.join(filters)


def _verify(path, frames, heartbeat):
    meta, video, audio, duration = _probe(path, heartbeat)
    expected = Fraction(frames+TAIL, FPS)
    if (meta['width'] != 720 or meta['height'] != 1280 or not audio
            or video.get('codec_name') != 'h264' or audio.get('codec_name') != 'aac'
            or int(video.get('nb_frames', 0)) != frames+TAIL
            or meta['duration_ms'] > 180000 or duration > 180 or _seconds(audio) > 180
            or abs(duration-expected) > Fraction(1, FPS)
            or abs(_seconds(audio)-expected) > Fraction(1, 16)
            or abs(meta['duration_ms']-1000*expected) > 65):
        raise ValueError('Invalid Shorts duration, dimensions or audio')


def render(source: Path, target: Path, *, code: str, language: str, heartbeat=None, backend='cpu',
           channel_id: str = '', profile: ChannelProfile = None) -> None:
    """Render and verify before atomically exposing the result to the uploader."""
    if not re.fullmatch('[A-Z0-9]{4}', code or ''):
        raise ValueError('Four uppercase letters or digits required for Shorts')
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target or backend not in ('cpu', 'gpu'):
        raise ValueError('Invalid Shorts target or encoder')
    meta, video, audio, seconds = _probe(source, heartbeat)
    if meta['width'] > meta['height']:
        raise ValueError('Shorts requires a portrait or square source')
    frames = min(LIMIT, max(1, math.floor(seconds*FPS)))
    identity = profile_cards(channel_id, profile)
    with TemporaryDirectory(prefix='yt-shorts-', dir=str(target.parent)) as scratch:
        labels, result = Path(scratch)/'titles.bin', Path(scratch)/'shorts.mp4'
        _labels(labels, code, language, max(0, REMINDER-frames), heartbeat, identity)
        guide = ASSETS / 'guide-v3.mp4'
        command = [os.environ.get('PIPELINE_FFMPEG_BIN') or 'ffmpeg', '-v', 'error', '-nostdin', '-y',
                   '-threads', '2', '-t', f'{frames/FPS:.8f}', '-i', str(source),
                   '-threads', '2', '-i', str(guide),
                   '-threads', '2', '-f', 'image2pipe', '-framerate', '30', '-c:v', 'png', '-i', str(labels),
                   '-i', str(ASSETS / 'guide-music.flac'),
                   '-filter_complex_threads', '2', '-filter_complex', _filters(meta, video, audio, frames),
                   '-map', '[outv]', '-map', '[outa]', '-map_metadata', '-1', '-map_chapters', '-1',
                   '-r', '30', '-fps_mode', 'cfr', '-pix_fmt', 'yuv420p', '-color_range', 'tv',
                   '-c:a', 'aac', '-ar', '48000', '-ac', '2', '-b:a', '160k', '-g', '60', '-movflags', '+faststart']
        cpu = ['-c:v', 'libx264', '-threads', '3', '-preset', 'veryfast', '-crf', '18']
        gpu = ['-c:v', 'h264_nvenc', '-preset', 'p4', '-rc', 'vbr', '-cq', '19', '-b:v', '0']
        try:
            _run(command + (gpu if backend == 'gpu' else cpu) + [str(result)], heartbeat, 1800)
        except subprocess.CalledProcessError as exc:
            if backend != 'gpu' or not re.search(b'nvenc|libcuda|nvidia', exc.stderr or b'', re.I):
                raise
            _run(command + cpu + [str(result)], heartbeat, 1800)
        _verify(result, frames, heartbeat)
        if heartbeat:
            heartbeat()
        os.replace(result, target)
