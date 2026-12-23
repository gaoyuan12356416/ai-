"""Apply the optional comment guide inside the claim's private media directory."""
import hashlib
import json
import math
import logging
import tempfile
from fractions import Fraction
import os
from pathlib import Path
import re
import subprocess
import time
from typing import NamedTuple, Optional

from features.fb_gpu.render_process import run_render

ASSETS = Path(__file__).with_name('comment_guide')
GUIDE_SECONDS = 10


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


# The prefix can have fewer packets than its duration in nominal frame ticks.
class _Splice(NamedTuple):
    pts: int
    dts: int
    step: int
    tb: Fraction
    depth: int
    outpoint: Optional[float]
    prefix_frames: int
    end: int
    prefix_times: Optional[list]


def _video_times(probe, path):
    # Only needed for sources with gaps. Do not seek past an initial B-frame.
    cmd = [probe, '-v', 'error', '-select_streams', 'v:0',
           '-show_entries', 'packet=pts,dts', '-of', 'csv=p=0', str(path)]
    raw = subprocess.run(cmd, timeout=60, check=True, capture_output=True).stdout
    return [(int(pts), int(dts)) for pts, dts in (line.split(b',') for line in raw.splitlines())]


def _check_prefix(times, origin, depth, step, pts, dts):
    # Accept only single skipped ticks, never at the splice itself. A nominal
    # rate or a close average alone does not prove either timeline is safe.
    presentation = sorted(p for p, _ in times)
    decode = [d for _, d in times]
    for seq, start, stop in ((presentation, origin, pts), (decode, origin-depth*step, dts)):
        if (not seq or seq[0] != start or seq[-1] != stop-step
                or any(b-a not in (step, 2*step) for a,b in zip(seq, seq[1:]))):
            raise ValueError('guide irregular prefix timing')


def _packets(probe, path, since, *, all_tracks=False):
    streams = [] if all_tracks else ['-select_streams', 'v:0']
    fields = 'packet=pts,dts,flags' + (',stream_index,dts_time' if all_tracks else '')
    cmd = [probe, '-v', 'error', *streams, '-read_intervals',
           f'{max(0, since):.6f}%', '-show_entries', fields, '-of', 'json', str(path)]
    return json.loads(subprocess.run(cmd, timeout=45, check=True, capture_output=True).stdout)['packets']


def _prefix_outpoint(packets, dts, step, tb):
    # concat stops on the FIRST stream crossing the outpoint, even when
    # only video is mapped. Look at demux order, not sorted timestamps.
    # Cut between adjacent video packets to avoid microsecond rounding.
    outpoint = float((2*dts-step)*tb/2)
    for packet in packets:
        if packet['stream_index'] == 0:
            if int(packet['dts']) == dts-step:
                return outpoint
        elif float(packet.get('dts_time', '-inf')) >= outpoint:
            break
    return None  # Isolate a frame-counted video prefix instead.


def _splice(probe, source, stream, duration, format_start=0):
    if (duration < 35 or stream.get('codec_name') != 'h264'
            or stream.get('codec_tag_string') != 'avc1' or stream.get('pix_fmt') != 'yuv420p'
            or stream.get('index') != 0 or float(format_start) != 0
            or stream.get('field_order') not in ('progressive', 'unknown', None)
            or any(x.get('rotation') for x in stream.get('side_data_list', []))):
        return None
    tb = Fraction(stream['time_base'])
    fps = Fraction(stream['r_frame_rate'])
    average = Fraction(stream['avg_frame_rate'])
    depth = int(stream['has_b_frames'])
    if (tb.numerator != 1 or not 1 <= fps <= 120
            or depth not in (0, 1, 2) or (1 / (fps * tb)).denominator != 1):
        return None
    step = int(1 / (fps * tb))
    # Production files can start audio at zero and video 507 ticks later
    # on a 15360 Hz clock. Keep absolute media timestamps in the mux.
    origin = int(stream['start_pts'])
    if not 0 <= origin < step or abs(float(stream['start_time']) - float(origin*tb)) > .000001:
        return None
    frames = int(stream['nb_frames'])
    ticks = frames*step
    if average != fps:
        # Only the one- and two-gap cases verified on production AVC inputs.
        ticks = int(stream['duration_ts'])
        if (ticks - frames*step not in (step, 2*step)
                or average*ticks*tb != frames):
            return None
    if abs(float(ticks*tb)-duration) > .001:
        return None
    end = origin+ticks
    mixed = _packets(probe, source, duration-27, all_tracks=True)
    packets = [p for p in mixed if p['stream_index'] == 0]
    keys = [p for p in packets if 'K' in p['flags'] and duration-25 <= int(p['pts'])*tb <= duration-GUIDE_SECONDS-.1]
    if not keys:
        return None
    key = keys[-1]
    pts, dts = int(key['pts']), int(key['dts'])
    tail = packets[packets.index(key):]
    count = frames-len(tail)
    if (count <= 0 or (pts-origin) % step or pts-dts != depth*step
            or sorted(int(p['pts']) for p in tail) != list(range(pts, end, step))):
        return None
    prefix_times = None
    if average != fps:
        times = _video_times(probe, source)
        if (len(times) != frames or times[count:] != [(int(p['pts']), int(p['dts'])) for p in tail]
                or any(t[1] != dts+i*step for i,t in enumerate(times[count:]))):
            return None
        prefix_times = times[:count]
        _check_prefix(prefix_times, origin, depth, step, pts, dts)
    return _Splice(pts, dts, step, tb, depth, _prefix_outpoint(mixed, dts, step, tb),
                   count, end, prefix_times)


def _tail_hash(ffmpeg, file, seek, pts=0):
    cmd = [ffmpeg, '-nostdin', '-v', 'error', '-xerror', '-threads', '2', '-copyts', '-ss', f'{seek:.6f}',
           '-i', str(file), '-map', '0:v:0', '-an', '-vf', f'trim=start_pts={pts}', '-fps_mode', 'passthrough',
           '-threads', '1', '-f', 'hash', '-hash', 'sha256', '-']
    return subprocess.run(cmd, check=True, timeout=90, capture_output=True).stdout.strip()


def _join_tail(source, stream, command, ffmpeg, probe, start, output, split, check):
    pts, dts, step, tb, depth, outpoint = split[:6]
    cut = float(pts*tb)
    # avc3 permits the tail IDR to carry its own parameter sets. End the
    # first file by decode time and position the second by presentation time.
    with tempfile.TemporaryDirectory(dir=source.parent) as scratch:
        root = Path(scratch)
        tail = root/'tail.mp4'
        args = command.copy()
        pos = args.index('-i')
        args[pos:pos] = ['-ss', f'{cut:.6f}']
        pos = args.index('-filter_complex') + 1
        # Round down on the FFmpeg microsecond clock. Rounding 59/30 up to
        # 1.966667 delays the overlay by one frame even when the join is exact.
        offset = (split.end-int(stream['start_pts'])-pts)*tb - GUIDE_SECONDS
        trigger = math.floor(offset*1_000_000)/1_000_000
        args[pos] = args[pos].replace(f'{start:.6f}', f'{trigger:.6f}')
        pos = args.index('0:a?') - 1
        args[pos:pos+4] = ['-an']
        if depth < 2:
            args.extend(['-bf', str(depth)])
        elif 'h264_nvenc' in args:
            # P4 may put the first DTS three frames before the IDR even when
            # ffprobe reports two reorder frames. Match the source's two-tick
            # delay for this tail only; the full NVENC command is unchanged.
            args.extend(['-bf', '2', '-b_ref_mode', 'middle'])
        args.extend(['-video_track_timescale', str(tb.denominator)])
        run_render(args+[str(tail)], timeout=300, progress_check=check, poll_seconds=.25)
        check()
        prefix = root/'prefix.mp4'
        if outpoint is None:
            # Prevent early audio packets from cutting off the last GOP.
            # Count only complete video packets before the selected key.
            copy = [ffmpeg, '-v', 'error', '-nostdin', '-y', '-copyts', '-i', str(source),
                    '-map', '0:v:0', '-c:v', 'copy', '-frames:v', str(split.prefix_frames),
                    '-video_track_timescale', str(tb.denominator), str(prefix)]
            run_render(copy, timeout=600, progress_check=check, poll_seconds=.25)
            check()
            # A video-only MP4 may start after the original audio at zero.
            boundary = "inpoint 0"
        else:
            os.link(source, prefix)
            boundary = f"outpoint {outpoint:.6f}"
        manifest = root/'join.ffconcat'
        manifest.write_text("ffconcat version 1.0\nfile prefix.mp4\n"
                            f"{boundary}\nduration {cut:.6f}\nfile tail.mp4\n",
                            encoding="ascii")
        mux = [ffmpeg, '-v', 'error', '-nostdin', '-y', '-copyts', '-f', 'concat', '-safe', '1', '-i', str(manifest),
               '-i', str(source), '-map', '0:v:0', '-map', '1:a?', '-c', 'copy', '-tag:v', 'avc3',
               '-video_track_timescale', str(tb.denominator), str(output)]
        run_render(mux, timeout=600, progress_check=check, poll_seconds=.25)
        check()
        packets = _packets(probe, output, cut-1)
        edge = next((i for i,p in enumerate(packets) if int(p['pts']) == pts and 'K' in p['flags']), None)
        if (not edge or int(packets[edge-1]['dts']) != dts-step
                or any(int(p['dts']) != dts+i*step for i,p in enumerate(packets[edge:]))
                or sorted(int(p['pts']) for p in packets[edge:]) != list(range(pts, split.end, step))):
            raise ValueError('guide boundary changed')
        check()
        if split.prefix_times is not None:
            if _video_times(probe, output)[:split.prefix_frames] != split.prefix_times:
                raise ValueError('guide prefix timing changed')
            check()
        if _tail_hash(ffmpeg, tail, 0) != _tail_hash(ffmpeg, output, cut-1, pts):
            raise ValueError('guide decode mismatch')


def _probe(probe, path):
    cmd = [probe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)]
    return json.loads(subprocess.run(cmd, capture_output=True, timeout=60, check=True).stdout)


def _check_tracks(original, result):
    for kind in ('video', 'audio'):
        a = [x for x in original['streams'] if x['codec_type'] == kind]
        b = [x for x in result['streams'] if x['codec_type'] == kind]
        if len(a) != len(b):
            raise ValueError('guide track count')
        for old, new in zip(a, b):
            if (any(old.get(k) != new.get(k) for k in ('codec_name', 'nb_frames', 'width', 'height',
                                                       'sample_rate', 'channels', 'sample_aspect_ratio'))
                    or abs(float(old['duration']) - float(new['duration'])) > .001
                    or abs(float(old['start_time']) - float(new['start_time'])) > .001):
                raise ValueError('guide track timing')


def render(source, info, language, backend, check):
    started, usage = time.monotonic(), os.times()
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
    start = max(0, duration - GUIDE_SECONDS)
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
               '-threads', '1', '-ignore_loop', '0', '-t', str(GUIDE_SECONDS), '-i', str(copy),
               '-filter_complex', filters, '-map', '[out]', '-map', '0:a?', '-c:a', 'copy',
               '-pix_fmt', 'yuv420p', '-fps_mode', 'passthrough']
    if backend == 'cpu':
        command.extend(['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-threads', '4'])
    else:
        command.extend(['-c:v', 'h264_nvenc', '-preset', 'p4', '-rc', 'vbr', '-cq', '19', '-b:v', '0'])
    result = None
    route, reason, encoded, gaps = 'full', 'short', duration, 0
    if backend in ('cpu', 'gpu') and duration >= 35:
        reason = 'ineligible'
        try:
            split = _splice(probe, source, stream, duration, info['format']['start_time'])
            if split:
                check()
                reason = 'splice'
                _join_tail(source, stream, command, ffmpeg, probe, start, output, split, check)
                reason = 'tracks'
                candidate = _probe(probe, output)
                _check_tracks(info, candidate)
                result = candidate
                route = 'video-only' if split.outpoint is None else 'direct'
                encoded = duration-float(split.pts*split.tb)
                gaps = (split.pts-int(stream['start_pts']))//split.step-split.prefix_frames
                reason = ''
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, subprocess.SubprocessError) as exc:
            # An incompatible source/muxer must not change upload behavior.
            # Re-check the lease before attempting a full encode.
            check()
            reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith('guide ') else reason+'_'+type(exc).__name__
            logging.warning('youtube comment guide: full encode after %s', reason)
            output.unlink(missing_ok=True)
    if result is None:
        # _join_tail edits a copy. The original command retains NVENC, audio
        # mapping and the full input on GPU, including after a rejected mux.
        check()
        run_render(command + [str(output)], timeout=max(9000, duration * 3), progress_check=check, poll_seconds=1)
        result = _probe(probe, output)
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
    # The publish worker handles one render at a time. Join to its existing
    # source receipt by fingerprint, without changing the checkpoint schema.
    try:
        used = sum(os.times()[:4]) - sum(usage[:4])
        print(json.dumps(dict(event="youtube_guide_render", backend=backend, route=route,
                              reason=reason, gaps=gaps, encoded_s=round(encoded, 3),
                              render_s=round(time.monotonic()-started, 3),
                              cpu_s=round(used, 3), fingerprint=digest.hexdigest()[:16])),
              flush=True)
    except (OSError, ValueError):
        pass
    return output, dict(sha256=digest.hexdigest(), size=output.stat().st_size,
                        duration_ms=round(float(result['format']['duration']) * 1000))
