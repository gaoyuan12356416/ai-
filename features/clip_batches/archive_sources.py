"""Backfill immutable storage for just the CPU imports of one frozen batch."""
import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import signal
import sqlite3
import threading
import time

import requests

from ai_video_editing import cloud_uploads, runtime
from .media_bridge import object_info

LOG = logging.getLogger(__name__)
STOP = threading.Event()


def targets(root, batch):
    with sqlite3.connect((root/'batches.sqlite3').as_uri()+'?mode=ro', uri=True, timeout=20) as db:
        actor = json.loads(db.execute("SELECT actor FROM batches WHERE id=?", (batch,)).fetchone()[0])
        rows = db.execute("SELECT target,done FROM targets WHERE batch=?", (batch,)).fetchall()
    who = runtime.owner(dict(tenant_key='clip-batches:'+str(actor['tenant_key']),user_id=str(actor['user_id'])))
    selected = set()
    for raw, _ in rows:
        t = json.loads(raw)
        selected.update((t['catalog'],t['key'],ep) for ep in t['episodes'])
    return who, selected, any(not r[1] for r in rows)


def local_rows(rt, who, selected):
    with rt.db() as db:
        rows = db.execute("""SELECT a.id,a.owner,a.sha256,a.meta,i.product,i.source_key,i.episode
            FROM catalog_imports i JOIN assets a ON i.asset_id=a.id AND i.owner=a.owner
            WHERE i.owner=? AND i.status='ready' AND instr(a.meta,'"_cos"')=0 ORDER BY i.updated""",
            (who,)).fetchall()
    return [row for row in rows if (row['product'],row['source_key'],row['episode']) in selected]


def archive(rt, row):
    aid = row['id']
    runtime.check(re.fullmatch('aa_[0-9a-f]{32}', aid), 'asset_id', '原片编号无效')
    path = rt.root/'uploads'/(aid+'.mp4')
    runtime.check(path.is_file() and not path.is_symlink(), 'asset_path', '原片不可读')
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024**2), b''):
            sha.update(block)
            md5.update(block)
        runtime.check(sha.hexdigest()==row['sha256'], 'digest', '原片内容变化')
        data = dict(md5=md5.hexdigest(),size=f.tell(),sha256=row['sha256'])
        signed = object_info(rt.cloud, row, data, sign=True)
        if not signed.get('stored'):
            f.seek(0)
            try:
                with requests.Session() as http:
                    http.trust_env = False
                    with http.put(signed['url'], headers=signed['headers'], data=f,
                                  allow_redirects=False, timeout=(10,120)) as response:
                        if response.status_code != 200:
                            LOG.warning("Storage returned HTTP %d for %s",response.status_code,aid)
            except requests.RequestException:
                LOG.warning("Checking ambiguous storage receipt %s",aid)
    obj = object_info(rt.cloud, row, data)
    meta = dict(json.loads(row['meta']),_cos=obj)
    with rt.db(True) as db:
        changed = db.execute("""UPDATE assets SET meta=? WHERE id=? AND owner=? AND sha256=? AND meta=?""",
            (runtime.packed(meta),aid,row['owner'],row['sha256'],row['meta'])).rowcount
    # Existing original files stay in place. New HK assets never get a permanent local copy here.
    if changed:
        LOG.info("Archived %s bytes=%d",aid,data['size'])
    return changed


def main():
    from ai_video_editing.http_api import platform
    parser = argparse.ArgumentParser()
    parser.add_argument('batch')
    parser.add_argument('--one', action='store_true')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    rt = runtime.Runtime(os.getenv('AI_VIDEO_EDITING_ROOT','/mnt/data-disk/ai-video-editing'))
    rt.cloud = cloud_uploads.CloudUploads(rt,platform.get_cos_client(timeout=20,retry=0),
                                          platform.COS_BUCKET,platform.COS_REGION)
    root = Path(os.getenv('CLIP_BATCH_ROOT','/mnt/data-disk/clip-batches/state'))
    while not STOP.is_set():
        who, selected, active = targets(root, args.batch)
        rows = local_rows(rt, who, selected)
        for row in rows:
            if STOP.is_set():
                return
            try:
                archive(rt,row)
            except Exception as exc:
                LOG.warning("Archive delayed %s %s %s",row['id'],type(exc).__name__,getattr(exc,'code',''))
                if args.one:
                    raise SystemExit(1)
                STOP.wait(3)
            if args.one:
                return
        if args.one or not active:
            return
        STOP.wait(45)


if __name__ == '__main__':
    main()
