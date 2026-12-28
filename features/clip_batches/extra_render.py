"""Lease queued batch cuts by creation time, retaining single-batch deployments."""
import hmac
import json
import re
import time
import uuid

from ai_video_editing.runtime import check, owner
from .processing import editor_actor


def claim(rt, store, batch):
    with store.db() as db:
        ids = {}
        for tid, actor in db.execute("""SELECT o.id,b.actor FROM outputs o
                JOIN targets t ON t.id=o.target JOIN batches b ON b.id=t.batch
                WHERE (?='fifo' OR b.id=?) AND t.done=0
                ORDER BY b.created,b.rowid,o.rowid""", (batch, batch)):
            ids[tid] = owner(editor_actor(json.loads(actor)))
    if not ids:
        return None
    with rt.db(True) as db:
        # Do not reclaim stale sessions. Their original worker retains its
        # receipt recovery path. All renderers share the same write lock.
        queued = {r['id']: r for r in db.execute("""SELECT id,owner,unit_data FROM tasks
            WHERE status='queued' AND owner LIKE ?""", ('["clip-batches:%',)) if ids.get(r['id']) == r['owner']}
        task = next((queued[tid] for tid in ids if tid in queued), None)
        if task is None:
            return None
        who = task['owner']
        unit = json.loads(task['unit_data'])
        lease = uuid.uuid4().hex
        db.execute("""UPDATE tasks SET status='running',lease=?,expires=?,attempts=attempts+1
            WHERE id=? AND owner=? AND status='queued'""",
            (lease,time.time()+180,task['id'],who))
        return dict(id=task['id'], lease=lease, unit=unit)


def dispatch(handler, path):
    server = handler.server
    token, batch = server.worker_token, server.render_batch
    check(token and batch and hmac.compare_digest(handler.headers.get('Authorization',''), 'Bearer '+token),
          'unauthorized','需要制作节点身份',401)
    coord = server.coordinator
    if path == '/claim' and handler.command == 'POST':
        handler.payload()
        return handler.reply(200, dict(item=None if coord.stop.is_set() else claim(server.runtime, coord.store, batch)))
    match = re.fullmatch(r'/tasks/(at_[a-f0-9]{32})/(?:heartbeat|fail|receipt|complete-object|sources/aa_[a-f0-9]{32}(?:/location)?|audio/ag_[a-f0-9]{32})', path)
    check(match, 'not_found', '接口不存在', 404)
    with coord.store.db() as db:
        check(db.execute("""SELECT 1 FROM outputs o JOIN targets t ON t.id=o.target
                         JOIN batches b ON b.id=t.batch
                         WHERE (?='fifo' OR t.batch=?) AND o.id=?""",(batch,batch,match[1])).fetchone(),
              'not_found','未找到该批次的成片',404)
    # The editor checks the lease, source membership, immutable object,
    # duration and audio. The node cannot migrate outputs or claim imports.
    return handler.internal('/internal'+path)
