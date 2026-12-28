"""Local-only startup index and manual reconciliation. No HTTP, no external mutations."""
import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from ledger import Ledger, account_key, digest


def history():
    # Only digests leave the CPU's primary Mobo ledger. Never export links or user records.
    root = Path(os.environ['MOBOREELS_DATA_DIR'])
    partner = os.environ['MOBOREELS_INSTITUTION_USER_ID']
    values = set()
    for db, query in [('promotions.sqlite3', 'SELECT record_json FROM promotions'),
                      ('media-accounts/registrations.sqlite3', 'SELECT payload FROM registrations')]:
        with closing(sqlite3.connect((root/db).as_uri()+'?mode=ro', uri=True, timeout=8)) as c:
            for raw, in c.execute(query):
                r = json.loads(raw)
                if r.get('institution_user_id') != partner:
                    continue
                if db == 'promotions.sqlite3':
                    if r['status'] == 'succeeded' and r.get('koc_code'):
                        values.add(digest('code', r['koc_code']))
                elif r['status'] not in ('failed','not_created'):
                    values.add(account_key(r['platform_type'], r['platform_link']))
    path = Path('/run/mobo-socialkite-history/index')
    path.parent.mkdir(mode=0o755, exist_ok=True)
    path.parent.chmod(0o755)
    temp = path.with_suffix('.new')
    temp.write_text('\n'.join(sorted(values)), encoding='ascii')
    temp.chmod(0o644)
    temp.replace(path)
    print('history digest entries', len(values))


def resolve(args):
    # Do not run startup recovery in the online operator. Only the selected unknown row is eligible.
    db = Ledger(Path(os.environ['GATEWAY_DATA']), os.environ['MOBOREELS_INSTITUTION_USER_ID'], online_operator=True)
    receipt = json.loads(Path(args.receipt).read_text()) if args.receipt else None
    if not args.confirmed_not_created and not isinstance(receipt, dict):
        raise ValueError('Original Mobo response required')
    db.reconcile(args.reqid, args.operator, args.evidence, receipt)
    print('Decision recorded for', args.reqid)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('history')
    r = sub.add_parser('resolve')
    r.add_argument('--reqid', required=True)
    r.add_argument('--operator', required=True)
    r.add_argument('--evidence', required=True)
    choice = r.add_mutually_exclusive_group(required=True)
    choice.add_argument('--confirmed-not-created', action='store_true')
    choice.add_argument('--receipt')
    args = p.parse_args()
    if args.cmd == 'history':
        history()
    else:
        resolve(args)
