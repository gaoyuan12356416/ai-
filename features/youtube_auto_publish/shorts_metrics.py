"""Read-only complete-day projections. Never import a live TT publisher or its credentials."""
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import json
import os
import sqlite3

from .templates import WorkflowError

BJ = timezone(timedelta(hours=8))
COUNTERS = ('views', 'likes', 'comments', 'shares')
SOCIAL = COUNTERS + ('revenue', 'visits')
ADS = '/mnt/data-disk/tt-auto-post-publisher/tt-auto-post.sqlite3'
MAIN = '/root/drama_material_service/data/drama_material_jobs.sqlite3'
EFFECTS = '/mnt/data-disk/social-material-effects'


def reader(path):
    return closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=3))


def advertising(start, end, db_path=ADS):
    """Use the activated platform-0 Dramawave day partitions, never TT post receipts."""
    with reader(db_path) as db:
        db.execute('BEGIN')
        generations = db.execute("""
            SELECT g.id FROM tt_auto_metric_active_pointer p
            JOIN tt_auto_metric_generation g ON g.id=p.generation_id AND g.status='ready'
              AND p.metric_date=g.metric_date AND p.product=g.product AND p.platform=g.platform
            WHERE p.platform=0 AND p.product='Dramawave' AND p.metric_date BETWEEN ? AND ?
            ORDER BY p.metric_date""", (start, end)).fetchall()
        if len(generations) != 1 + (date.fromisoformat(end) - date.fromisoformat(start)).days:
            raise WorkflowError('shorts_incomplete_metrics', '投放指标尚未覆盖所选完整日期，请稍后重试', 503)
        ids = [row[0] for row in generations]
        totals = defaultdict(lambda: [0, 0])
        materials = {}
        for cid, mid, spend, revenue in db.execute("""
            SELECT content_id, material_id, SUM(spend), SUM(af_revenue0)
            FROM tt_auto_metric_daily WHERE generation_id IN (%s)
            GROUP BY content_id,material_id""" % ','.join('?' for _ in ids), ids):
            totals[cid][0] += spend
            totals[cid][1] += revenue
            materials[cid, mid] = values(spend, revenue)
    return {cid: values(*v) for cid, v in totals.items()}, materials


def values(spend, revenue):
    return {'spend': round(spend, 8), 'roas': round(100 * revenue / spend, 8) if spend else None}


def youtube(start, end, actor, db_path=MAIN):
    """Resolve against all identities before applying ACLs. Views here are landing visits."""
    from features.social_analytics.backend_scope import eligible
    from features.social_analytics.report import campaign_index, resolve, visible
    from features.social_analytics.warehouse_reader import current, connect, DEFAULT_ROOT
    manifest, path = current(DEFAULT_ROOT)
    site = 'youtube:2284'
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    covered = {d for d in manifest.get('coverage', {}).get(site, ()) if start <= d <= end}
    if manifest.get('catalog_errors', {}).get(site) or len(covered) < days:
        raise WorkflowError('shorts_incomplete_youtube', '所选日期的 YouTube 效果数据尚未同步完成', 503)
    with reader(db_path) as db:
        mids = {str(link): (cid, str(mid)) for link, cid, mid in db.execute("""
            SELECT link_id,json_extract(context,'$.content_id'),json_extract(context,'$.material_id')
            FROM youtube_link_attribution""") if mid}
    with closing(connect(path)) as db:
        catalog = [json.loads(r[0]) for r in db.execute(
            "SELECT payload FROM catalog WHERE json_extract(payload,'$.platform')='youtube'")]
        index = campaign_index(catalog)
        result = defaultdict(lambda: [0, 0])
        for (payload,) in db.execute("SELECT payload FROM effects WHERE platform='youtube' AND dt BETWEEN ? AND ?", (start,end)):
            m = json.loads(payload)
            matches = index.get(('youtube',str(m['site_id']),str(m['campaign_id'])), [])
            row = resolve(matches)
            if not row or row['site_id'] != '2284' or not visible(row, actor) or not any(eligible(r,m['date']) for r in matches):
                continue
            cid = row['drama']
            keys = [cid]
            exact = {mids.get(str(r['link_id'])) for r in matches}
            if len(exact) == 1 and None not in exact and next(iter(exact))[0] == cid:
                keys.append(next(iter(exact)))
            for key in keys:
                result[key][0] += m.get('revenue_cents') or 0
                result[key][1] += m.get('views') or 0
    return {k:{'x_revenue':cents/100, 'x_visits':visits} for k,(cents,visits) in result.items()}


def _version(path):
    stat = path.stat()
    return stat.st_ino,stat.st_mtime_ns


def social(source, language, start, end, level):
    sources = ('x','facebook') if source == 'all' else (source,)
    if not set(sources) <= {'x','facebook'}:
        raise ValueError('invalid_effect_source')
    root = Path(os.environ.get('SOCIAL_MATERIAL_EFFECT_ROOT', EFFECTS))
    files = tuple((s, _version(root/(s+'.sqlite3'))) for s in sources)
    return _social(str(root), files, language, start, end, level)


@lru_cache(maxsize=16)
def _social(root, files, language, start, end, level):
    grouped = {}
    with closing(sqlite3.connect('file::memory:?cache=private', uri=True, timeout=3)) as db:
        for src, _ in files:
            path = Path(root,src+'.sqlite3').resolve().as_uri()+'?mode=ro&immutable=1'
            db.execute('ATTACH DATABASE ? AS '+src,(path,))
            lang = 'tl' if language == 'fil' else language
            for key, observations in totals(db,src,level,lang,['dramawave'],start,end).items():
                if key[0]!='dramawave' or (level=='material' and key[2]!='ads_custom_source'):
                    continue
                ident = key[1] if level=='drama' else (key[1],key[3])
                values = grouped.setdefault(ident, [0]+[None,0]*5)
                for i, val in enumerate(observations):
                    if val is not None:
                        values[i] = (values[i] or 0) + val
    result = {}
    for ident,values in grouped.items():
        facts = {}
        for i,metric in enumerate((*COUNTERS,'revenue')):
            known, count = values[1+2*i:3+2*i]
            if known is not None:
                facts['x_'+metric] = known/100 if metric=='revenue' else known
                if count != values[0]:
                    facts['partial_'+metric] = True
        result[ident] = facts
    return result


# Read-only window calculation shared with TT (social_material_effects/window.py).
# Kept local so this service never loads Python from a separate active deployment.
def instant(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def totals(db, source, level, language, products, start, end):
    """Return the same counted-evidence tuples as the cumulative selector."""
    aliases = {'ja':('ja','jp'),'tl':('tl','fil')}.get(language,(language,))
    where = 'lower(p.language) IN ('+','.join('?' for _ in aliases)+')'
    args = list(aliases)
    if products:
        where += ' AND p.product COLLATE NOCASE IN ('+','.join('?' for _ in products)+')'
        args.extend(products)
    end_at = datetime.combine(date.fromisoformat(end)+timedelta(days=1),datetime.min.time(),BJ).timestamp()
    start_at = datetime.combine(date.fromisoformat(start),datetime.min.time(),BJ).timestamp()
    where += " AND strftime('%s',p.published_at)+0<?"
    args.append(end_at)
    fields = 'p.catalog,p.content_id'+(',p.namespace,p.material_id' if level=='material' else '')
    rows = db.execute(f'SELECT p.post_id,{fields},p.published_at FROM {source}.posts p WHERE {where}',args).fetchall()
    count = len(fields.split(','))
    if not db.execute(f"SELECT 1 FROM {source}.sqlite_master WHERE name='counter_day'").fetchone():
        # Old snapshots can still identify candidates, but cannot supply window data.
        observed, income, scopes = {}, {}, {}
    else:
        baseline = (date.fromisoformat(start)-timedelta(days=1)).isoformat()
        observed = {(r[0],r[1],r[2]):r[3] for r in db.execute(
            f'SELECT c.post_id,c.metric,c.day,c.value FROM {source}.counter_day c JOIN {source}.posts p USING(post_id) '
            f'WHERE c.day IN (?,?) AND {where}',(baseline,end,*args))}
        income = dict(db.execute(f'SELECT c.post_id,SUM(c.revenue_cents) FROM {source}.income_day c JOIN {source}.posts p USING(post_id) '
            f'WHERE c.day BETWEEN ? AND ? AND {where} GROUP BY c.post_id',(start,end,*args)))
        scopes = {r[0]:r[1:] for r in db.execute(f'SELECT c.* FROM {source}.income_scope c JOIN {source}.posts p USING(post_id) WHERE {where}',args)}
    baseline = (date.fromisoformat(start)-timedelta(days=1)).isoformat()
    result = {}
    for row in rows:
        pid, key = row[0], tuple(row[1:1+count])
        target = result.setdefault(key,[0]+[None,0]*5)
        target[0] += 1
        published = instant(row[-1])
        new = published is not None and published.timestamp() >= start_at
        for i,metric in enumerate((*COUNTERS,'revenue')):
            if metric == 'revenue':
                scope = scopes.get(pid)
                value = None
                if scope:
                    first = max(start, published.astimezone(timezone.utc).date().isoformat()) if published else start
                    if scope[0]<=first and scope[1]>=end and not any(first<=d<=end for d in json.loads(scope[2])):
                        value = income.get(pid,0)
            else:
                before = 0 if new else observed.get((pid,metric,baseline))
                after = observed.get((pid,metric,end))
                value = after-before if before is not None and after is not None and after>=before else None
            if value is not None:
                target[1+2*i] = (target[1+2*i] or 0)+value
                target[2+2*i] += 1
    return result
