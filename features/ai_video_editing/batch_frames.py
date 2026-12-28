"""Rebuildable, private contact sheets. Original identity always comes from the asset."""
import base64
import json
import math
from pathlib import Path
import time
import zlib

from . import smart_media


def sampling(duration):
    step = max(900, math.ceil(duration / 96 / 100) * 100)
    return step, math.ceil(duration / step)


def build(path, meta, tmp, digest):
    from . import story_long, story_scenes
    began = time.monotonic()
    duration = meta['duration_ms']
    frames, records, step = smart_media.decode(path, duration, meta['has_audio'])
    candidates = smart_media.candidate_windows(records, duration, step)
    generic = smart_media.sheets(tmp, frames, step, candidates)
    interval, count = sampling(duration)
    screen = story_scenes.sheet_files(path, duration, interval, count, tmp)
    start = max(0, duration - 5500)
    edges = [story_long.edge_images(path, 0, min(duration, 1400)),
             story_long.edge_images(path, start, duration-start)]

    def encode(data):
        return base64.b64encode(data).decode('ascii')

    return dict(sha256=digest, duration=duration, step=step, frames=len(records),
                candidates=candidates, generic=[[encode(p.read_bytes()), rows] for p, rows in generic],
                interval=interval, screen=[encode(p.read_bytes()) for p in screen],
                edges=[encode(zlib.compress(v, 2)) for v in edges]
                if all(len(v) >= 2 * story_long.SIZE and not len(v) % story_long.SIZE for v in edges) else [],
                preprocess_ms=round((time.monotonic()-began)*1000))


def cache_file(rt, aid):
    return rt.root / 'batch-frames' / (aid + '.json')


def load(rt, asset):
    if not asset.get('_cos'):
        return None
    try:
        data = json.loads(cache_file(rt, asset['id']).read_bytes())
        if (data['sha256'] == asset['sha256'] and data['duration'] == asset['duration_ms']
                and data['candidates'] and data['generic'] and data['screen']):
            return data
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def images(tmp, encoded):
    paths = []
    for i, value in enumerate(encoded):
        dest = Path(tmp) / f'board-{i}.jpg'
        dest.write_bytes(base64.b64decode(value, validate=True))
        paths.append(dest)
    return paths


def analyze(data, tmp, vision):
    generic = data['generic']
    paths = images(tmp, [item[0] for item in generic])
    sheets = [(p, item[1]) for p, item in zip(paths, generic)]
    result = smart_media.analyze_candidates(data['candidates'], data['step'], data['frames'],
                                            data['preprocess_ms'], vision, lambda: sheets)
    result['_timings']['gpu_sheets'] = 1
    return result
