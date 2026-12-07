"""Compare monitor queries on one read-only production snapshot; no queue writes."""
import argparse
import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline-root', type=Path, required=True)
    parser.add_argument('--candidate-root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.baseline_root))
    from features.pipeline_dispatch import views as baseline
    path = args.candidate_root / 'features/pipeline_dispatch/views.py'
    spec = importlib.util.spec_from_file_location('features.pipeline_dispatch.candidate_views', path)
    candidate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(candidate)
    conn = sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True, timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    conn.execute('BEGIN')
    now = dt.datetime.now(dt.timezone.utc)
    admin = {'is_admin': True, 'allowed_channels': ['x', 'fb', 'tt', 'youtube']}
    cases = [('all_today', admin, 'today'), ('all_week', admin, 'week')]
    owner = conn.execute("SELECT owner_user_id,owner_tenant_key,channel,required_module FROM pipeline_job "
                         "WHERE owner_user_id<>'' AND owner_tenant_key<>'' AND channel='x' LIMIT 1").fetchone()
    if owner:
        actor = {'is_admin': False, 'user_id': owner['owner_user_id'], 'tenant_key': owner['owner_tenant_key'],
                 'allowed_channels': [owner['channel']], 'allowed_modules': [owner['required_module']]}
        cases.append(('owner_today', actor, 'today'))
    results = []
    try:
        for label, actor, window in cases:
            scope, parameters, channels = baseline._scope(actor, {})
            start, end = baseline._window({'window': window}, now)
            common, sources = baseline._common(conn, actor, channels, now)
            values, seconds, steps = {}, {}, {}
            for name, module in [('baseline', baseline), ('candidate', candidate)]:
                ticks = [0]
                began = time.monotonic()
                def progress():
                    ticks[0] += 1
                    return int(time.monotonic() - began > 20)
                conn.set_progress_handler(progress, 1000)
                values[name] = module._summary(conn, scope, parameters, copy.deepcopy(common),
                                               sources, channels, start, end, now)
                seconds[name] = round(time.monotonic() - began, 4)
                steps[name] = ticks[0] * 1000
            conn.set_progress_handler(None, 0)
            different = [key for key in values['baseline'] if values['baseline'][key] != values['candidate'].get(key)]
            results.append({'case': label, 'seconds': seconds, 'sqlite_steps': steps,
                            'exact_result_equal': values['baseline'] == values['candidate'], 'different_keys': different})
    finally:
        conn.close()
    report = {'at_utc': now.isoformat(), 'read_only': True, 'results': results}
    encoded = json.dumps(report, indent=2)
    print(encoded)
    if args.output:
        args.output.write_text(encoded + '\n')
    if not all(row['exact_result_equal'] for row in results):
        raise SystemExit('monitor_result_changed')


if __name__ == '__main__':
    main()
