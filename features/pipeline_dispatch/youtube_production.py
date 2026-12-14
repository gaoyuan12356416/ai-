"""Apply the optional comment guide inside the claim's private media directory."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess

from features.fb_gpu.render_process import run_render

ASSETS = Path(__file__).with_name('comment_guide')


def _bottom_clearance(ffmpeg, source, seconds, portrait):
    """Estimate the subtitle band from repeated high-contrast glyph edges near the bottom."""
    width, height = (270, 480) if portrait else (480, 270)
    command = [ffmpeg, '-v', 'error', '-threads', '2', '-ss', str(max(0, seconds - 10)),
               '-i', str(source), '-an', '-vf', f'fps=3,scale={width}:{height}:flags=area',
               '-frames:v', '30', '-pix_fmt', 'gray', '-f', 'rawvideo', 'pipe:1']
    samples = subprocess.run(command, capture_output=True, check=True, timeout=90).stdout
    if not samples:
        return 0
    # Count bright narrow strokes with dark edges on both sides. Require a
    # recurring row rather than moving the overlay from frame to frame.
    counts = [0] * height
    for start in range(0, len(samples), width*height):
        for y in range(int(height*(.69 if portrait else .54)), height):
            left = start + y*width + width//8
            row = samples[left:left+width*3//4]
            strokes = sum(1 for i in range(3, len(row)-3)
                          if row[i] > 152 and row[i]-row[i-3] > 52 and row[i]-row[i+3] > 52)
            if strokes >= (10 if portrait else 14):
                counts[y] += 1
    minimum = min(len(samples)//(width*height), 2)
    rows = [y for y, count in enumerate(counts) if count >= minimum]
    if not len(rows):
        return 0
    # The approved portrait layout is below dialogue, landscape above it.
    if portrait and rows[-1] < height*.795:
        return 0
    if not portrait and rows[0] > height*.795:
        return 0
    return 1 - rows[0]/height + .025


def _layout(stream, clearance):
    width, height = int(stream['width']), int(stream['height'])
    if any(abs(int(float(side.get('rotation', 0)))) % 180 == 90 for side in stream.get('side_data_list', [])):
        width, height = height, width
    portrait = width <= height
    scale = min(width/900, height/1100) if portrait else min(.45*width/900, height/1125)
    w = max(2, 2*round(450*scale))
    h = max(2, 2*round(220*scale))
    y = max(0, 2*int((height*(1-clearance)-h)/2))
    return ('vertical' if portrait else 'wide'), w, h, y


def render(source, info, language, backend, check):
    if not re.fullmatch(r'[a-z]{2,3}(?:-[a-z]{2})?', language):
        raise ValueError('invalid comment guide language')
    stream = next(s for s in info['streams'] if s['codec_type'] == 'video' and not s.get('disposition', {}).get('attached_pic'))
    duration = float(stream.get('duration') or info['format']['duration'])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('invalid video duration')
    ffmpeg = os.environ.get('PIPELINE_FFMPEG_BIN', 'ffmpeg')
    probe = os.environ.get('PIPELINE_FFPROBE_BIN', 'ffprobe')
    check()
    portrait = _layout(stream, 0)[0] == 'vertical'
    clearance = _bottom_clearance(ffmpeg, source, duration, portrait)
    layout, width, height, top = _layout(stream, clearance)
    start = max(0, duration - 10)
    graphic = ASSETS / (layout + '.mkv')
    copy = ASSETS / (language + '.apng')
    output = source.with_name('comment-guide.mp4')
    filters = (
        '[2:v]fps=24,format=rgba,pad=900:440:0:0:color=black@0[copy];'
        '[copy][1:v]overlay=0:0:format=rgb:shortest=1,format=rgba,'
        f'scale={width}:{height}:flags=lanczos,format=rgba,settb=AVTB,setpts=PTS-STARTPTS+{start:.6f}/TB[guide];'
        f"[0:v:0][guide]overlay=0:{top}:enable='gte(t,{start:.6f})':eof_action=repeat:repeatlast=1[out]"
    )
    command = [ffmpeg, '-v', 'error', '-nostdin', '-y', '-filter_complex_threads', '2',
               '-threads', '4', '-i', str(source), '-threads', '1', '-stream_loop', '3', '-i', str(graphic),
               '-threads', '1', '-ignore_loop', '0', '-t', '10', '-i', str(copy),
               '-filter_complex', filters, '-map', '[out]', '-map', '0:a?', '-c:a', 'copy',
               '-pix_fmt', 'yuv420p', '-fps_mode', 'passthrough']
    if backend == 'cpu':
        command.extend(['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-threads', '4'])
    else:
        command.extend(['-c:v', 'h264_nvenc', '-preset', 'p4', '-rc', 'vbr', '-cq', '19', '-b:v', '0'])
    run_render(command + [str(output)], timeout=max(9000, duration * 3), progress_check=check, poll_seconds=1)
    verify = subprocess.run([probe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(output)],
                            capture_output=True, check=True, timeout=60)
    result = json.loads(verify.stdout)
    video = next(s for s in result['streams'] if s['codec_type'] == 'video')
    if (abs(float(video.get('duration') or result['format']['duration']) - duration) > .5
            or _layout(video, 0)[0] != layout
            or sum(s['codec_type']=='audio' for s in result['streams']) != sum(s['codec_type']=='audio' for s in info['streams'])):
        raise ValueError('rendered media mismatch')
    digest = hashlib.sha256()
    with output.open('rb') as fp:
        for chunk in iter(lambda: fp.read(4*1024**2), b''):
            digest.update(chunk)
    check()
    return output, dict(sha256=digest.hexdigest(), size=output.stat().st_size,
                        duration_ms=round(float(result['format']['duration']) * 1000))
