"""Additional CPU downloads for the closest-to-finished titles in one live batch."""
import argparse
import json
import logging
from pathlib import Path
import os
import signal
import shutil
import sqlite3
import threading
import time

from ai_video_editing import catalog_imports, runtime

LOG = logging.getLogger(__name__)
STOP = threading.Event()


def pick(rt, who, titles):
    """Only queued rows. Neither a retry nor a running job may be taken over."""
    with rt.db(True) as db:
        rows = db.execute("""SELECT * FROM catalog_imports WHERE owner=? AND status='queued'
            ORDER BY created,episode""", (who,)).fetchall()
        choices = [(titles[(r['product'],r['source_key'],r['episode'])], r['episode'], r['created'], r)
                   for r in rows if (r['product'],r['source_key'],r['episode']) in titles]
        if not choices:
            return
        job = min(choices,key=lambda v:v[:3])[3]
        now, lease = time.time(), runtime.ident('boost')
        db.execute("""UPDATE catalog_imports SET status='downloading',stage='resolving',lease=?,
            attempts=attempts+1,updated=?,started=?,expires=? WHERE id=? AND status='queued'""",
            (lease,now,now,now+120,job['id']))
        return dict(job,lease=lease)


def priorities(root, batch):
    with sqlite3.connect((root/'batches.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=20) as db:
        actor = json.loads(db.execute("SELECT actor FROM batches WHERE id=?",(batch,)).fetchone()[0])
        rows = db.execute("SELECT target,state FROM targets WHERE batch=? AND done=0 AND progress>0",
                          (batch,)).fetchall()
        if not rows and not db.execute("SELECT 1 FROM targets WHERE batch=? AND done=0",(batch,)).fetchone():
            STOP.set()
    who = runtime.owner(dict(tenant_key='clip-batches:'+str(actor['tenant_key']),user_id=str(actor['user_id'])))
    titles = {}
    for raw,state in rows:
        t,s = json.loads(raw),json.loads(state)
        left = len(t['episodes'])-len(s.get('jobs',{}))
        for n in t['episodes']:
            titles[t['catalog'],t['key'],n] = left
    return who,titles


def main():
    from ai_video_editing.catalog import Catalog
    from ai_video_editing.http_api import platform
    parser = argparse.ArgumentParser()
    parser.add_argument('batch')
    parser.add_argument('limit_file',type=Path)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    rt = runtime.Runtime(os.getenv('AI_VIDEO_EDITING_ROOT','/mnt/data-disk/ai-video-editing'))
    catalog = Catalog(platform,browse_cache_path=rt.root/'catalog-browse.sqlite3')
    root = Path(os.getenv('CLIP_BATCH_ROOT','/mnt/data-disk/clip-batches/state'))

    def worker(index):
        while not STOP.is_set():
            try:
                if index < int(args.limit_file.read_text()) and shutil.disk_usage(rt.root).free > 64*1024**3:
                    job = pick(rt,*priorities(root,args.batch))
                    if job:
                        catalog_imports.process(rt,catalog,job)
                        continue
            except Exception as exc:
                LOG.warning("Download delayed %s",type(exc).__name__)
            STOP.wait(6)

    threads = [threading.Thread(target=worker,args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == '__main__':
    main()
