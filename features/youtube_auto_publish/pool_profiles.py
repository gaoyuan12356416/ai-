"""YouTube attribution only. Reuse the social report's identity rules and the X taxonomy."""
import json
import logging
import re
import time
from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from .channel_pool import utc, iso
from .production import ALIASES

LOG = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS youtube_pool_profile(
 tenant TEXT NOT NULL,channel_id TEXT NOT NULL,body TEXT NOT NULL,
 PRIMARY KEY(tenant,channel_id));
CREATE TABLE IF NOT EXISTS youtube_pool_profile_meta(
 id INTEGER PRIMARY KEY CHECK(id=1),start TEXT,end TEXT,updated_at TEXT,source TEXT);
CREATE TABLE IF NOT EXISTS youtube_pool_classification(
 content_id TEXT,language TEXT,body TEXT,checked_at REAL,PRIMARY KEY(content_id,language));
"""


def language(code):
    raw = str(code or '').strip().lower().replace('_','-')
    return ALIASES.get(raw, {'jp':'ja','pt-br':'pt','pt-pt':'pt'}.get(raw,raw))


def read_profiles(c, tenant):
    return {r[0]:json.loads(r[1]) for r in c.execute(
        'SELECT channel_id,body FROM youtube_pool_profile WHERE tenant=?',(tenant,))}


def profile_meta(c):
    row = c.execute('SELECT start,end,updated_at FROM youtube_pool_profile_meta').fetchone()
    return dict(row) if row else {}


def summary(profile):
    audiences = profile.get('audiences',[])
    main = next((a for a in audiences if a['matchable'] and a['share_bp']), None)
    def node(r):
        return dict(name=r['name'], share_bp=r['share_bp'])
    return dict(available=bool(main), audiences=[node(a) for a in audiences[:3]],
                direction=main['name'] if main else '',
                themes=[node(t) for t in main['children'][:3]] if main else [])


def details(workflow, actor, local_id):
    row = workflow._template_channel(actor,local_id)
    with workflow.db() as c:
        data = c.execute('SELECT body FROM youtube_pool_profile WHERE tenant=? AND channel_id=?',
                         (actor['tenant_key'],row['channel_id'])).fetchone()
        profile = json.loads(data[0]) if data else {}
        if actor.get('role') != 'admin':
            profile.pop('revenue_cents',None)
            for audience in profile.get('audiences',[]):
                for theme in audience['children']:
                    for drama in theme['dramas']:
                        drama.pop('allocated_cents',None)
        return dict(profile=profile,meta=profile_meta(c),channel_id=row['channel_id'])


def attribution(catalog, metrics, campaign_index, resolve, eligible):
    # Resolve aliases against the full catalog before filtering by tenant.
    index = campaign_index(catalog)
    resolved = {k:resolve(v) for k,v in index.items()}
    channels = defaultdict(dict)
    for metric in metrics:
        key = ('youtube',str(metric['site_id']),str(metric['campaign_id']))
        row = resolved.get(key)
        if not row or not any(eligible(r,metric['date']) for r in index[key]):
            continue
        channel = (row.get('channel') or '').removeprefix('youtube:')
        if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',channel):
            continue
        cid,lang = row.get('drama') or '',language(row.get('language'))
        drama = channels[(row['tenant'],channel)].setdefault((cid,lang), dict(
            content_id=cid, language=lang, name=row.get('drama_label') or cid or '未关联剧目',
            revenue_cents=0, posts=set()))
        drama['revenue_cents'] += metric['revenue_cents']
    # Zero-revenue records cannot contribute to a revenue profile. Keep negative
    # adjustments and collapse offsets before reading any resource labels.
    return {channel:{key:d for key,d in dramas.items() if d['revenue_cents']}
            for channel,dramas in channels.items() if any(d['revenue_cents'] for d in dramas.values())}


def warehouse(now):
    from features.social_analytics.warehouse_reader import current, connect, DEFAULT_ROOT
    from features.social_analytics.report import campaign_index, resolve
    from features.social_analytics.backend_scope import eligible
    manifest,path = current(DEFAULT_ROOT)
    site = 'youtube:2284'
    end = min(manifest['end'], (now.date()-timedelta(days=1)).isoformat())
    coverage = set(manifest['coverage'].get(site,[]))
    if end not in coverage or manifest.get('catalog_errors',{}).get(site):
        raise ValueError('incomplete_youtube_snapshot')
    with closing(connect(path)) as db:
        catalog = [json.loads(r[0]) for r in db.execute(
            "SELECT payload FROM catalog WHERE json_extract(payload,'$.platform')='youtube'")]
        metrics = (json.loads(r[0]) for r in db.execute(
            "SELECT payload FROM effects WHERE platform='youtube' AND dt<=?",(end,)))
        channels = attribution(catalog,metrics,campaign_index,resolve,eligible)
    if not channels:
        raise ValueError('empty_youtube_snapshot')
    return channels,(min(coverage),end,iso(now),manifest['version'])


def classifications(keys):
    """Only request the indexed resource label projection, never publication metadata."""
    from features.x_tag_revenue.taxonomy import classification_index, UNKNOWN
    from features.x_tag_revenue.core import language as tag_language
    ids = sorted({key[0] for key in keys if key[0]})
    from features.x_tag_revenue.metadata_cache import load_cache
    from features.x_tag_revenue.refresh import DEFAULT_ROOT, collect_labels
    from features.social_analytics.warehouse_refresh import Reader, environment
    # Share only source labels, never channel counts or X attribution. The
    # existing gated reader splits slow 25-ID ranges and rejects partial reads.
    cache = load_cache(Path(DEFAULT_ROOT)/'drama-metadata-v1.json')
    entries = cache['entries'] if 0 <= time.time()-cache['watermark'] <= 7200 else {}
    rows = [row for cid in ids if cid in entries for row in entries[cid]['labels']]
    missing = [cid for cid in ids if cid not in entries]
    if missing:
        reader = Reader(environment('/root/drama_material_service/.env'))
        rows.extend(collect_labels(reader,missing))
    index = classification_index(rows, [], ids)
    tags = {}
    for cid,lang in keys:
        data = index.get((cid,tag_language(lang)),{})
        tags[(cid,lang)] = dict(audience=data.get('audience',UNKNOWN), audience_basis=data.get('audience_basis','missing'),
            themes=data.get('themes') or [UNKNOWN], matchable=data.get('audience',UNKNOWN)!=UNKNOWN,
            audience_name=data.get('audience_name','未标注'), theme_names=data.get('theme_names',[]))
    return tags


def portrait(dramas,tags):
    from features.x_tag_revenue.hierarchy import build_tree
    tree = build_tree(dramas,tags)
    audiences = tree['audiences']
    for a in audiences:
        a.pop('revenue_cents')
        for child in a['children']:
            child.pop('revenue_cents')
            child['dramas'] = [{k:d[k] for k in ('name','language','content_id','allocated_cents')}
                               for d in child['dramas'] if d['allocated_cents']]
    return dict(audiences=audiences,revenue_cents=sum(d['revenue_cents'] for d in dramas.values()))


def refresh(workflow, *, full=True):
    now = utc()
    channels,meta = warehouse(now) if full else ({},())
    keys = {k for dramas in channels.values() for k in dramas}
    with workflow.db() as c:
        missing = c.execute("""SELECT DISTINCT content_id,language FROM youtube_channel_pool_item
                   WHERE global_pool=1 AND state='pending' AND app_id='1479'""").fetchall()
        pending = {(cid,language(lang)) for cid,lang in missing}
        if not full:
            pending -= set(map(tuple,c.execute("""SELECT content_id,language FROM youtube_pool_classification
                                                WHERE checked_at>?""",(time.time()-3600,))))
    keys.update(pending)
    if not keys:
        return 0
    tags = classifications(keys)
    if full and len(tags)>100 and not any(t['matchable'] for t in tags.values()):
        raise ValueError('audience_snapshot_unavailable')

    def dump(obj):
        return json.dumps(obj,ensure_ascii=False,separators=(',',':'))
    rows = [(*key,dump(portrait(dramas,tags))) for key,dramas in channels.items()]
    with workflow.db(True) as c:
        if full:
            c.execute("DELETE FROM youtube_pool_profile")
            c.executemany("INSERT INTO youtube_pool_profile VALUES(?,?,?)",rows)
            c.execute("INSERT OR REPLACE INTO youtube_pool_profile_meta VALUES(1,?,?,?,?)",meta)
        c.executemany("INSERT OR REPLACE INTO youtube_pool_classification VALUES(?,?,?,?)",
                      [(*key,dump(item),time.time()) for key,item in tags.items()])
    return len(rows)


def refresh_loop(workflow,stop):
    next_run = 0
    while not stop.is_set():
        try:
            full = time.monotonic() >= next_run
            count = refresh(workflow,full=full)
            if full:
                LOG.info('YouTube profiles updated channels=%s',count)
                next_run = time.monotonic()+3600
        except Exception as exc:
            LOG.warning('YouTube profile refresh failed, keeping previous data: %s',type(exc).__name__)
            if full:
                next_run = time.monotonic()+300
        stop.wait(60)
