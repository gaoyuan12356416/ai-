#!/usr/bin/env python3
"""Collect X GET-only positive evidence as the existing OAuth service user."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.x_outcome_readback import snapshot, timeline_readback, instant


def save(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.chmod(temp, 0o600)
    temp.replace(path)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--state-root', default='/mnt/data-disk/x-outcome-readback')
    p.add_argument('--runtime', default='/opt/x-post-automation/current')
    p.add_argument('--x', default='/var/lib/x-post-automation/accounts.sqlite3')
    p.add_argument('--x-tag', default='/mnt/data-disk/x-tag-publisher/posts.sqlite3')
    p.add_argument('--limit', type=int, default=6)
    p.add_argument('--retry-seconds', type=int, default=900)
    p.add_argument('--force', action='store_true')
    args = p.parse_args()
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        raise SystemExit('Run as the existing OAuth service user; never refresh tokens as root.')
    import features
    # Use the running OAuth implementation and its shared file locks. Do not
    # initialize a native store, migrate its schema or start a publisher.
    features.__path__ = list(features.__path__) + [str(Path(args.runtime) / 'features')]
    from features.x_accounts import oauth_service as oauth
    root = Path(args.state_root)
    root.mkdir(parents=True, exist_ok=True)
    receipts = root / 'receipts'
    receipts.mkdir(exist_ok=True)
    state_path = root / 'latest.json'
    state = json.loads(state_path.read_text()) if state_path.exists() else {'items': {}}
    candidates = []
    for lane, path in [('x', args.x), ('x-tag', args.x_tag)]:
        db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            ids = [r[0] for r in db.execute("SELECT l.queue_id FROM x_post_publish_log l JOIN x_post_queue q ON q.id=l.queue_id WHERE l.unknown_outcome=1 AND q.delivery_mode='direct' AND l.status IN ('post_creating','failed') ORDER BY l.queue_id")]
            for queue_id in ids:
                key = lane + '-' + str(queue_id)
                old = state['items'].get(key, {})
                if (receipts / (key + '.json')).exists():
                    continue
                due = not old or (datetime.now(timezone.utc) - instant(old['checked_at'])).total_seconds() >= args.retry_seconds
                if args.force or due:
                    try:
                        q, log, operations, fingerprint = snapshot(db, queue_id)
                        candidates.append((old.get('checked_at', ''), key, lane, q, log, operations, fingerprint))
                    except (ValueError, sqlite3.Error) as exc:
                        state['items'][key] = dict(result='review', reason=str(exc)[:120], checked_at=datetime.now(timezone.utc).isoformat())
        finally:
            db.close()
    for _, key, lane, q, log, operations, fingerprint in sorted(candidates, key=lambda r: (r[0], r[1]))[:args.limit]:
        item = dict(lane=lane, queue_id=q['id'], log_id=log['id'], fingerprint=fingerprint,
                    checked_at=datetime.now(timezone.utc).isoformat())
        try:
            actor = oauth.AUTO_TEMPLATE_ACTOR
            oauth.verify_account(q['account_id'], actor, 'all', only_refresh_required=True,
                                 preserve_transient_status=True, require_publish_approved=True)
            with oauth.publish_credentials(q['account_id'], actor, 'all') as (account, token):
                def get_json(path, params):
                    url = 'https://api.x.com' + path + '?' + urllib.parse.urlencode(params)
                    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token}, method='GET')
                    with urllib.request.urlopen(request, timeout=20) as response:
                        return json.load(response)
                item.update(timeline_readback(log, operations, account, get_json))
            if item['result'] == 'confirmed':
                save(receipts / (key + '.json'), item)
        except urllib.error.HTTPError as exc:
            item.update(result='review', reason='x_get_http_' + str(exc.code))
        except Exception as exc:
            item.update(result='review', reason=str(getattr(exc, 'code', '') or type(exc).__name__)[:120])
        state['items'][key] = {k: v for k, v in item.items() if k != 'post'}
        save(state_path, state)
    state['checked_at'] = datetime.now(timezone.utc).isoformat()
    save(state_path, state)
    print(json.dumps(state, ensure_ascii=True))


if __name__ == '__main__':
    main()
