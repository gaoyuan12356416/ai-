"""Outbound-only T4 ingest. One lease, a private local workspace and one scoped PUT."""
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import tempfile
import threading
import time

import requests

from ai_video_editing import batch_frames, catalog_imports, cloud_media, runtime

LOG = logging.getLogger(__name__)
URL = 'https://ai.yingliangads.com/api/clip-batches/internal-media'
STOP = threading.Event()
TOKEN = ''
DECODERS = threading.BoundedSemaphore(max(1, min(6, int(os.getenv('CLIP_DECODERS', '2')))))


def call(http, action, job=None, **kwargs):
    auth = {'X-Clip-Node': os.environ['CLIP_NODE'], 'Authorization': 'Bearer '+TOKEN}
    if job:
        kwargs.update(id=job['id'], lease=job['lease'])
    with http.post(URL, json=dict(action=action, **kwargs), headers=auth,
                   timeout=(10, 65), allow_redirects=False) as r:
        runtime.check(r.status_code == 200, action+'_'+str(r.status_code), '节点通信失败', r.status_code)
        return r.json()


def ingest(http, job, tmp, state):
    start = time.monotonic()
    path = tmp / 'source.mp4'

    def progress(count, total):
        state['progress'] = (count, total)

    digest = catalog_imports.download(job['url'], path, progress, resume=True)
    elapsed = round((time.monotonic()-start)*1000)
    began = time.monotonic()
    md5 = hashlib.md5()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024**2), b''):
            md5.update(block)
    meta = runtime.probe(path)
    manifest = dict(sha256=digest, md5=md5.hexdigest(), size=path.stat().st_size)
    signed = call(http, 'sign', job, **manifest)
    if not signed.get('stored'):
        try:
            with path.open('rb') as f, http.put(cloud_media.validate_url(signed['url']), data=f,
                    headers=signed['headers'], timeout=(10, 100), allow_redirects=False) as response:
                if response.status_code not in (200, 201, 409, 412):
                    LOG.warning("PUT status=%d id=%s", response.status_code, job['id'])
        except requests.RequestException:
            LOG.warning("PUT receipt unknown id=%s, checking stored object", job['id'])
        # Never replay a PUT on an ambiguous result. The coordinator checks
        # the exact content identity and ACL with HEAD before committing.
    validate_ms = round((time.monotonic()-began)*1000)
    try:
        with DECODERS:
            data = batch_frames.build(path, meta, tmp, digest)
        encoded = json.dumps(data, ensure_ascii=True, separators=(',',':'))
        for offset in range(0, len(encoded), 800000):
            call(http, 'frames', job, offset=offset, chunk=encoded[offset:offset+800000])
    except Exception as exc:
        LOG.warning("Rebuild samples on demand id=%s reason=%s", job['id'], type(exc).__name__)
    call(http, 'finish', job, meta=meta, download_ms=elapsed, validate_ms=validate_ms, **manifest)
    LOG.info("ready id=%s size=%d download_ms=%d elapsed_s=%.1f", job['id'],manifest['size'],
             elapsed, time.monotonic()-start)


def run_one(http, job):
    state = {'progress': (0, 0)}
    done = threading.Event()

    def beat():
        with requests.Session() as monitor:
            monitor.trust_env = False
            while not done.wait(15):
                count, total = state['progress']
                try:
                    call(monitor, 'beat', job, count=count, total=total)
                except Exception as exc:
                    if getattr(exc, 'status', 0) == 409:
                        return
                    LOG.warning("Delayed heartbeat id=%s", job['id'])

    pulse = threading.Thread(target=beat, daemon=True)
    pulse.start()
    try:
        with tempfile.TemporaryDirectory(prefix='clip-source-') as tmp:
            ingest(http, job, Path(tmp), state)
    except Exception:
        try:
            call(http, 'release', job)
        except Exception:
            pass
        raise
    finally:
        done.set()
        pulse.join(1)


def worker(index):
    with requests.Session() as http:
        http.trust_env = False
        while not STOP.is_set():
            try:
                limit = int(Path(os.environ['CLIP_LIMIT_FILE']).read_text().strip())
                if index >= limit or shutil.disk_usage(tempfile.gettempdir()).free < 12*1024**3:
                    STOP.wait(4)
                    continue
                job = call(http, 'claim')
                if not job:
                    STOP.wait(4)
                    continue
                run_one(http, job)
            except Exception as exc:
                LOG.warning("Ingest delayed slot=%d reason=%s", index, getattr(exc,'code',type(exc).__name__))
                STOP.wait(8)


def main():
    logging.basicConfig(level=logging.INFO)
    # Do not pass the worker token to FFmpeg/ffprobe.
    global TOKEN
    TOKEN = os.environ.pop('CLIP_TOKEN')
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


if __name__ == '__main__':
    main()
