#!/usr/bin/env python3
"""SQLite-only FB/X receipt convergence; preview unless --apply is explicit."""
import argparse
import json
import sqlite3
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.post_outcome_reconcile import connect, reconcile
from features.post_preflight_reconcile import reconcile as reconcile_preflight
from features.reconciled_failure_time import correct_settled
from features.x_outcome_readback import reconcile as reconcile_readback
from features.x_execution_review import reconcile as reconcile_execution


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--apply', action='store_true')
    p.add_argument('--state', required=True)
    p.add_argument('--limit', type=int, default=100)
    p.add_argument('--fb', default='/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3')
    p.add_argument('--x', default='/var/lib/x-post-automation/accounts.sqlite3')
    p.add_argument('--x-auto', default='/mnt/data-disk/x-auto-post-publisher/x-auto-post.sqlite3')
    p.add_argument('--x-tag', default='/mnt/data-disk/x-tag-publisher/posts.sqlite3')
    p.add_argument('--x-tag-auto', default='/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3')
    p.add_argument('--dispatch', default='/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3')
    p.add_argument('--x-readback', default='/mnt/data-disk/x-outcome-readback/receipts')
    args = p.parse_args()
    state = Path(args.state)
    previous = json.loads(state.read_text()) if state.exists() else {}
    result = {}
    for lane, native, auto in [('fb', args.fb, None), ('x', args.x, args.x_auto), ('x-tag', args.x_tag, args.x_tag_auto)]:
        try:
            db = connect(native, args.dispatch, auto, apply=args.apply)
            try:
                result[lane] = reconcile(db, lane, apply=args.apply, limit=args.limit,
                                         cursor=previous.get(lane, {}).get('cursor', 0),
                                         tag_readback_dir=args.x_readback if lane == 'x-tag' else None)
                if lane != 'fb':
                    result[lane]['preflight'] = reconcile_preflight(db, apply=args.apply, limit=args.limit)
                    if lane == 'x-tag':
                        db.execute('ATTACH DATABASE ? AS auth', (Path(args.x).resolve(strict=True).as_uri() + '?mode=ro',))
                    result[lane]['readback'] = reconcile_readback(db, lane, args.x_readback, apply=args.apply, limit=args.limit)
                    result[lane]['execution_review'] = reconcile_execution(db, apply=args.apply, limit=args.limit)
            finally:
                db.close()
        except Exception as exc:
            # A broken lane must not stop reconciliation in the others.
            result[lane] = {'error': type(exc).__name__}
    try:
        uri = Path(args.dispatch).resolve(strict=True).as_uri() + ('?mode=rw' if args.apply else '?mode=ro')
        db = sqlite3.connect(uri, uri=True, timeout=3, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            result['x_failure_times'] = correct_settled(db, apply=args.apply, limit=args.limit)
        finally:
            db.close()
    except Exception as exc:
        result['x_failure_times'] = {'error': type(exc).__name__}
    state.parent.mkdir(parents=True, exist_ok=True)
    temp = state.with_suffix('.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(state)
    print(json.dumps({k: {'resolved': len(v.get('resolved', [])), 'review': len(v.get('review', [])),
                          'preflight_excluded': len(v.get('preflight', {}).get('excluded', [])),
                          'preflight_review': len(v.get('preflight', {}).get('review', [])),
                          'readback_confirmed': len(v.get('readback', {}).get('confirmed', [])),
                          'readback_review': len(v.get('readback', {}).get('review', [])),
                          'execution_ended': len(v.get('execution_review', {}).get('ended', [])),
                          'candidates': v.get('candidates'), 'time_corrected': len(v.get('corrected', [])),
                          'error': v.get('error')} for k, v in result.items()}))
    return int(any(v.get('error') for v in result.values()))


if __name__ == '__main__':
    sys.exit(main())
