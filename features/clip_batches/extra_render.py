"""Allow a second single-consumer renderer to take only this batch's queued cuts."""
import hmac
import json
import re
import time
import uuid

from ai_video_editing.runtime import check, owner
from .processing import editor_actor


def claim(rt, store, batch):
    with store.db() as db:
        row = db.execute("SELECT actor FROM batches WHERE id=?", (batch,)).fetchone()
        if not row:
            return None
        who = owner(editor_actor(json.loads(row[0])))
        ids = [r[0] for r in db.execute("""SELECT o.id FROM outputs o
            JOIN targets t ON t.id=o.target WHERE t.batch=? AND t.done=0""", (batch,))]
    if not ids:
        return None
    with rt.db(True) as db:
        # Do not reclaim stale sessions. Their original worker retains its
        # receipt recovery path. All renderers share the same write lock.
        selected = set(ids)
        task = next((r for r in db.execute("""SELECT id,unit_data FROM tasks
            WHERE owner=? AND status='queued' ORDER BY created""", (who,)) if r['id'] in selected), None)
        if not task:
            return None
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
                         WHERE t.batch=? AND o.id=?""",(batch,match[1])).fetchone(),
              'not_found','未找到该批次的成片',404)
    # The editor checks the lease, source membership, immutable object,
    # duration and audio. The node cannot migrate outputs or claim imports.
    return handler.internal('/internal'+path)
