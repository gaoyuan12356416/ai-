"""Align automatic X revenue percentiles to observable, closed UTC days."""
from datetime import date, timedelta, timezone
import json

from features.social_material_effects import data


def needs_income(request, inputs):
    if (not getattr(request, 'wait_for_availability', False) or set(inputs.values()) != {'x'}
            or {p.casefold() for p in getattr(request.rules, 'material_products', ())} != {'dramawave'}):
        return False
    return any((getattr(request.rules, level).social_top_percent or {}).get('metric') == 'revenue'
               for level in inputs)


def closed_window(request, requested):
    """Keep the configured length. Do not mix two dates in a two-stage rank.

    Social income is keyed by UTC date, unlike the interaction counters.
    Verify actual daily scope, not just the cumulative projection timestamp.
    Missing values on individual posts remain unknown in the ranking code.
    """
    wanted = date.fromisoformat(requested[1])
    end = min(wanted, request.now.astimezone(timezone.utc).date() - timedelta(days=1))
    days = int(request.rules.metric_window_days)
    with data.reading(('x',)) as (db, meta):
        if meta['x'].get('window_income_error'):
            raise ValueError('x_daily_income_not_ready')
        # A normal day-rollover needs at most yesterday or the day before.
        # Older outages should be retried, not silently ranked on stale data.
        scopes = db.execute('SELECT DISTINCT start,end,missing FROM x.income_scope').fetchall()
        while end >= wanted - timedelta(days=1):
            lo = (end-timedelta(days=days-1)).isoformat()
            hi = end.isoformat()
            baseline = (end - timedelta(days=days)).isoformat()
            metrics = {(rule.social_top_percent or {}).get('metric')
                       for rule in (request.rules.drama, request.rules.material)}
            counters_ready = all(db.execute(
                'SELECT 1 FROM x.counter_day WHERE day=? AND metric=? LIMIT 1', (day, metric)
            ).fetchone() for metric in metrics - {None, 'revenue'} for day in (baseline, hi))
            if counters_ready and any(first <= lo and last >= hi and
                   not any(lo <= day <= hi for day in json.loads(missing))
                   for first,last,missing in scopes):
                return (lo,hi), meta['x']['version']
            end -= timedelta(days=1)
    raise ValueError('x_daily_income_not_ready')
