"""Use completed analysis only where the analyzed moment is entirely in this edit."""
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import sqlite3

LOG = logging.getLogger("clip-batches")


def sample(rows,limit):
    if len(rows)<=limit:
        return rows
    return [rows[round(i*(len(rows)-1)/(limit-1))] for i in range(limit)]


def included(database, creator, task, sha, version, jobs):
    result=[]
    with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        row=db.execute("""SELECT unit_data,meta FROM tasks
                          WHERE id=? AND owner=? AND version=? AND status='completed'""",
                       (task,creator,version)).fetchone()
        if not row or json.loads(row[1]).get('sha256')!=sha:
            return []
        sources={j['asset_id']:j['id'] for j in jobs.values() if j.get('asset_id') and j.get('id')}
        seen=set()
        for clip in json.loads(row[0])['clips']:
            sid=clip['source_id']
            if sid not in sources:
                continue
            rec=db.execute("""SELECT j.result,j.snapshot,a.sha256 FROM editor_source_jobs j
                         JOIN assets a ON a.id=? AND a.owner=j.owner
                         WHERE j.id=? AND j.owner=? AND j.status='succeeded'""",
                         (sid,sources[sid],creator)).fetchone()
            if not rec or json.loads(rec[1]).get('_stamp')!=rec[2].lower():
                continue
            analysis=json.loads(rec[0])
            if analysis.get('engine')!='multimodal':
                continue
            moments=[]
            for point in analysis.get('candidates',[]):
                if point.get('engine')!='multimodal' or not (
                    clip['start_ms']<=point['start_ms']<point['end_ms']<=clip['end_ms']):
                    continue
                words=' '.join(str(point.get('transcript') or '').split())[:180]
                scene=' '.join(str(point.get('reason') or '').split())[:140]
                if not (words or scene) or (words,scene) in seen:
                    continue
                seen.add((words,scene))
                moments.append((point['start_ms'],dict(scene=scene,words=words)))
            moments.sort(key=lambda m:m[0])
            result.extend(sample([m[1] for m in moments],8))
    return sample(result,64)


def read(store, media):
    try:
        with store.db() as db:
            row=db.execute("""SELECT m.owner,m.version,t.state FROM ai_youtube_final_material m
                JOIN outputs o ON o.id=m.task_id JOIN targets t ON t.id=o.target
                WHERE m.task_id=? AND m.sha256=? AND m.material_id=? AND m.state='ready'""",
                (media['task'],media['sha256'],media['material_id'])).fetchone()
        if not row:
            return []
        root=Path(os.getenv('AI_VIDEO_EDITING_ROOT','/mnt/data-disk/ai-video-editing'))
        return included(root/'editor.sqlite3',row[0],media['task'],media['sha256'],
                        row[1],json.loads(row[2]).get('jobs',{}))
    except (sqlite3.Error,OSError,AttributeError,KeyError,TypeError,ValueError):
        LOG.warning("NetShort clip observations unavailable; using the series synopsis")
        return []
