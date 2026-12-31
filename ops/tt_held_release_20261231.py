"""Close only the verified Dec 25/26 promotion holds. No platform calls or replay."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3

EVENT = 'promotion_hold_canceled_20261231'
WHY = '历史暂停任务已取消，未发且不补发，释放预选素材'
LO, HI = 4000000002248, 4000000003105
SQL = """
SELECT a.id, a.run_id, a.account_id, s.slot_key, s.material_id, a.scheduled_at_utc
FROM tt_auto_task a JOIN tt_auto_run r ON r.id=a.run_id
JOIN ttp_slot s ON s.native_run_id=r.id AND s.account_id=a.account_id
JOIN ttp_job j ON j.id=s.job_id JOIN ttp_copy c ON c.slot_key=s.slot_key
WHERE a.id BETWEEN ? AND ? AND a.run_id=a.id-4000000000000
 AND a.scheduled_at_utc >= '2026-12-24T16:00:00+00:00' AND a.scheduled_at_utc < '2026-12-26T16:00:00+00:00'
 AND s.scheduled_at=a.scheduled_at_utc AND s.state='enqueued' AND j.trigger_type='auto'
 AND r.status='queued' AND r.started_at_utc='' AND r.finished_at_utc=''
 AND c.state='final' AND c.lease='' AND s.material_id<>'' AND s.material_id=CAST(json_extract(s.choice,'$.material_id') AS TEXT)
 AND a.status='pending' AND a.selection_json='{}' AND a.material_id='' AND a.content_id=''
 AND a.preparation_attempt_count=0 AND a.publish_attempt_count=0 AND a.unknown_outcome=0
 AND a.claim_token='' AND a.claim_worker='' AND a.claim_phase='' AND a.lease_expires_at_utc=''
 AND a.source_media_url='' AND a.gpu_job_id='' AND a.prepared_media_url='' AND a.prepared_output_sha256=''
 AND a.publish_id='' AND a.publish_url='' AND a.published_at_utc='' AND a.finished_at_utc=''
 AND a.selected_at_utc='' AND a.reserved_at_utc='' AND a.prepared_at_utc='' AND a.error_code=''
 AND NOT EXISTS (SELECT 1 FROM tt_auto_task t WHERE t.run_id=a.run_id AND t.id<>a.id)
 AND NOT EXISTS (SELECT 1 FROM ttp_public_receipt p WHERE p.task_id=a.id)
 AND NOT EXISTS (SELECT 1 FROM tt_auto_material_ledger l WHERE l.material_id=s.material_id OR l.task_id=a.id)
 AND NOT EXISTS (SELECT 1 FROM tt_auto_event e WHERE e.task_id=a.id AND e.event_type<>'task_created')
ORDER BY a.id
"""


def plan(db):
    items = db.execute(SQL, (LO, HI)).fetchall()
    digest = hashlib.sha256(json.dumps(items, separators=(',', ':')).encode()).hexdigest()
    return items, digest


def backup(db, path):
    with path.open('xb'):
        pass
    with closing(sqlite3.connect(str(path))) as dest:
        db.backup(dest, pages=1024, sleep=.1)
        if dest.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise RuntimeError('backup integrity')


def close(db, expected):
    db.execute("BEGIN IMMEDIATE")
    try:
        items, digest = plan(db)
        if not items:
            db.rollback()
            return 0
        if digest != expected or len({row[0] for row in items}) != len(items):
            raise RuntimeError("eligible set changed, regenerate the read-only plan")
        at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        for task, run, acct, slot, mat, sched in items:
            for sql, args in [
                ("UPDATE tt_auto_task SET status='canceled',updated_at=?,finished_at_utc=?,error_code=?,error_message=? WHERE id=? AND status='pending'", (at,at,EVENT,WHY,task)),
                ("UPDATE tt_auto_run SET status='canceled',updated_at=?,finished_at_utc=?,error_code=?,error_message=? WHERE id=? AND status='queued'", (at,at,EVENT,WHY,run)),
                ("UPDATE ttp_slot SET state='skipped',reason=?,material_id=NULL,changed_at=? WHERE slot_key=? AND material_id=? AND state='enqueued'", (WHY,at,slot,mat)),
                ("""INSERT INTO tt_auto_event(run_id,task_id,event_type,from_status,to_status,message,details_json,created_at)
                    VALUES(?,?,?,'pending','canceled',?,?,?)""", (run,task,EVENT,WHY,json.dumps(dict(account=acct,slot=slot,material=mat,scheduled=sched)),at)),
            ]:
                if db.execute(sql,args).rowcount != 1:
                    raise RuntimeError("unexpected affected count")
        db.commit()
        return len(items)
    except BaseException:
        db.rollback()
        raise


def main():
    os.umask(0o077)
    p=argparse.ArgumentParser()
    p.add_argument("db",type=Path)
    p.add_argument("--apply")
    p.add_argument("--backup",type=Path)
    args=p.parse_args()
    uri=args.db.resolve(strict=True).as_uri()+("?mode=rw" if args.apply else "?mode=ro")
    with closing(sqlite3.connect(uri,uri=True,timeout=15)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        items,digest=plan(db)
        print("eligible",len(items),"digest",digest,flush=True)
        if args.backup:
            backup(db,args.backup)
        if args.apply and items:
            if not args.backup:
                raise ValueError("online backup required")
            print("released",close(db,args.apply))
        print("verified",db.execute("""SELECT count(*),count(DISTINCT json_extract(e.details_json,'$.material'))
            FROM tt_auto_task a JOIN tt_auto_run r ON r.id=a.run_id JOIN ttp_slot s ON s.native_run_id=a.run_id
            JOIN tt_auto_event e ON e.task_id=a.id AND e.event_type=?
            WHERE a.status='canceled' AND r.status='canceled' AND s.state='skipped' AND s.material_id IS NULL
            AND a.publish_attempt_count=0 AND a.unknown_outcome=0
            AND json_extract(e.details_json,'$.material')=CAST(json_extract(s.choice,'$.material_id') AS TEXT)""",(EVENT,)).fetchone())


if __name__=='__main__':
    main()
