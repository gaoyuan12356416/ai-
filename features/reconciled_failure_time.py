"""Keep a reconciled X failure on its original execution date.

This changes only reporting timestamps. It never changes outcome, attempts,
reservations, leases, or publication eligibility.
"""
from datetime import datetime, timezone
import json


CONCLUSIONS = {'media_failed_before_post', 'upload_interrupted_before_post'}


def instant(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result if result.tzinfo else None
    except ValueError:
        return None


def failure_event(db, job, schema='d'):
    if schema not in {'d', 'main'}:
        raise ValueError('invalid schema')
    started = instant(job['started_at'])
    if not started:
        return None
    # started_at can survive a new generation; use its claimed event too.
    latest_claim = None
    for claim in db.execute('SELECT created_at,details_json FROM ' + schema +
                            ".pipeline_event WHERE job_id=? AND event_type='claimed' ORDER BY id DESC", (job['id'],)):
        try:
            details = json.loads(claim['details_json'])
        except (ValueError, TypeError):
            continue
        if details.get('generation') == job['generation']:
            latest_claim = instant(claim['created_at'])
            break
    if latest_claim:
        started = max(started, latest_claim)
    elif job['generation'] > 1:
        return None
    # Events are indexed by job/type/id. Never borrow a prior generation's failure.
    for event in db.execute('SELECT id,created_at,details_json FROM ' + schema +
                            ".pipeline_event WHERE job_id=? AND event_type='failed' ORDER BY id DESC",
                            (job['id'],)):
        at = instant(event['created_at'])
        if not at or at < started:
            continue
        try:
            details = json.loads(event['details_json'])
        except (ValueError, TypeError):
            continue
        if details.get('code') == job['error_code']:
            return dict(id=event['id'], recorded_at=event['created_at'])
    return None


def annotate(db, job, proof, reconciled_at):
    if job['channel'] != 'x':
        return None
    event = failure_event(db, job)
    if event and instant(event['recorded_at']) <= instant(reconciled_at):
        proof.update(failure_recorded_at=event['recorded_at'], failure_event_id=event['id'],
                     reconciled_at=reconciled_at)
        return event['recorded_at']
    return None


def correct_settled(db, *, apply=False, limit=100):
    """Also handle outcomes projected by the independent X Tag receipt timer."""
    candidates = list(db.execute("SELECT id,source_key,generation,started_at,finished_at,error_code,canonical_receipt "
        "FROM pipeline_job WHERE channel='x' AND stage='publish' AND status='failed' AND canonical_receipt<>''"))
    result = dict(candidates=len(candidates), corrected=[], missing_evidence=[])
    for raw in candidates:
        job = dict(raw)
        try:
            proof = json.loads(job['canonical_receipt'])
        except (ValueError, TypeError):
            continue
        if (not isinstance(proof, dict) or proof.get('conclusion') not in CONCLUSIONS
                or proof.get('job_id') != job['id'] or proof.get('source_key') != job['source_key']
                or proof.get('generation') != job['generation'] or proof.get('create_post_operations') != 0):
            continue
        event = failure_event(db, job, 'main')
        if not event:
            result['missing_evidence'].append(job['id']); continue
        previous, occurred = instant(job['finished_at']), instant(event['recorded_at'])
        if not previous or previous <= occurred:
            continue
        change = dict(job_id=job['id'], generation=job['generation'], previous_finished_at=job['finished_at'],
                      finished_at=event['recorded_at'], failure_event_id=event['id'])
        if apply:
            # Evidence scans happen outside the writer transaction. A short CAS
            # protects a concurrent recovery or a new receipt without blocking it.
            db.execute('BEGIN IMMEDIATE')
            try:
                changed = db.execute("UPDATE pipeline_job SET finished_at=? WHERE id=? AND status='failed' "
                    "AND generation=? AND started_at=? AND finished_at=? AND canonical_receipt=?",
                    (event['recorded_at'], job['id'], job['generation'], job['started_at'],
                     job['finished_at'], job['canonical_receipt'])).rowcount
                if changed:
                    db.execute("INSERT INTO pipeline_event(job_id,event_type,details_json,created_at) "
                        "VALUES(?,'x_failure_occurrence_time_corrected',?,?)",
                        (job['id'], json.dumps(change, sort_keys=True), datetime.now(timezone.utc).isoformat()))
                db.commit()
                if not changed:
                    continue
            except BaseException:
                db.rollback(); raise
        result['corrected'].append(change)
        if len(result['corrected']) >= limit:
            break
    return result
