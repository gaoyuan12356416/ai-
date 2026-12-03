"""Read a pinned TikTok report and enrich its resource families on the read replica."""
import json
import logging
import os
import re
import sqlite3
import subprocess
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from features.tt_drama_resources import ResourceNotFoundError, ResourceSourceError, W2AHTMLClient
from features.social_analytics.tiktok import (AUTO_QUEUE_ID_NAMESPACE, POST_DB, AUTO_DB,
    _legacy_sources, _auto_sources, _promotion_sources, _route_key)

WAREHOUSE = Path('/mnt/data-disk/social-analytics-warehouse')
CID = re.compile(r'[A-Za-z0-9_-]{10,32}')
CODE = re.compile(r'[A-Z0-9]{4}')
SERIES = re.compile(r'[A-Za-z0-9_-]{1,64}')
APPS = "('com.dramawave.app','6670430706')"
COVER_HOSTS = {'static-v10.mydramawave.com', 'static-v1.mydramawave.com', 'static-v2.mydramawave.com', 'static.mydramawave.com',
               'cdn.usrgrow.com', 'ads-cdn.yingliang.tech'}


def safe_cover(value):
    if not value:
        return ''
    try:
        url = urlsplit(value)
        if url.scheme == 'https' and url.netloc in COVER_HOSTS and not url.fragment:
            return value
    except ValueError:
        pass
    return ''


def evidence(now):
    manifest = json.loads((WAREHOUSE / 'current.json').read_text())
    end = now.date() - timedelta(days=1)
    days = [(end - timedelta(days=i)).isoformat() for i in (2, 1, 0)]
    if manifest.get('catalog_errors', {}).get('tiktok:2250') or not set(days) <= set(manifest['coverage'].get('tiktok:2250', [])):
        raise RuntimeError('Three complete UTC TikTok source days are unavailable')
    path = (WAREHOUSE / manifest['database']).resolve()
    if path.parent != (WAREHOUSE / 'snapshots').resolve():
        raise ValueError('Invalid warehouse snapshot path')
    routes, manual = _legacy_sources(POST_DB)
    published = defaultdict(dict)
    latest = {}
    sources = ((manual, 0, 'post'), (_auto_sources(AUTO_DB), AUTO_QUEUE_ID_NAMESPACE, 'auto'),
               (_promotion_sources({}), AUTO_QUEUE_ID_NAMESPACE, 'promotion'))
    for tasks, offset, kind in sources:
        for task in tasks:
            qid = task['id'] + offset
            route = routes.get(qid)
            if not task.get('publish_id') or not task.get('confirmed_at') or not _route_key(route,task):
                continue
            code, cid = route['code'], route['content_id']
            if not CODE.fullmatch(code) or not CID.fullmatch(cid):
                continue
            if kind in ('post','promotion') and code != task.get('code'):
                continue
            if kind == 'promotion' and task.get('route_queue_id') != qid:
                continue
            stamp = datetime.fromisoformat(task['confirmed_at'].replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            published[cid][code] = qid
            latest[cid] = max(stamp.astimezone(timezone.utc).isoformat(),latest.get(cid,''))
    attributable = defaultdict(list)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        sql = "SELECT payload FROM catalog WHERE json_extract(payload,'$.platform')='tiktok'"
        for (blob,) in db.execute(sql):
            row = json.loads(blob)
            if row.get('excluded') or not row['publications'] or row['site_id'] != '2250':
                continue
            cid = row['drama']
            kind, ident = row['link_id'].split(':')[-2:]
            if not CID.fullmatch(cid or '') or kind not in ('post','auto','promotion') or not ident.isdigit():
                continue
            key = row['key']
            first_day = min(p['date'] for p in row['publications'])
            frozen = (row.get('tt_frozen_route') or {}).get('key')
            attributable[key[0]].append((cid, first_day, key == frozen))
        revenue = defaultdict(int)
        for (blob,) in db.execute("SELECT payload FROM effects WHERE platform='tiktok' AND dt BETWEEN ? AND ?", (days[0], days[-1])):
            metric = json.loads(blob)
            matches = attributable.get(metric.get('campaign_id'), ())
            if metric.get('site_id') != '2250' or metric.get('tiktok_unassigned') or len(matches) != 1:
                continue
            cid, first_day, frozen = matches[0]
            if frozen and first_day <= metric['date']:
                revenue[cid] += int(metric.get('revenue_cents') or 0)
    if not published:
        raise ValueError('No confirmed coded titles in current source')
    return published, latest, revenue, days


def batch_select(sql):
    user = os.environ.get('DRAMA_DB_USER') or os.environ['ADMIN_MAPPING_MYSQL_USER']
    password = os.environ.get('DRAMA_DB_PASSWORD') or os.environ['ADMIN_MAPPING_MYSQL_PASSWORD']
    # The installed mysql wrapper acquires the shared FIFO permit before opening the connection.
    cmd = ['/usr/bin/mysql', '--host=101.32.56.53','--port=63350','--protocol=TCP',
           '--user='+user,'--database=kunlunads_dev','--connect-timeout=5',
           '--default-character-set=utf8mb4','--batch','--skip-column-names','--raw']
    run = subprocess.run(cmd, input='SELECT @@read_only;\nSET SESSION MAX_EXECUTION_TIME=8000;\n'+sql+';\n',
                         env=dict(os.environ, MYSQL_PWD=password), text=True, encoding='utf8',
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=100)
    lines = run.stdout.splitlines()
    if run.returncode or not lines or lines[0] != '1':
        msg = re.search(r'ERROR \d+ \([A-Z0-9]+\)', run.stderr)
        raise RuntimeError('Read replica query failed: '+(msg.group() if msg else str(run.returncode)))
    return [json.loads(line) for line in lines[1:] if line]


def batches(values, size):
    items = sorted(values)
    for start in range(0,len(items),size):
        yield ','.join("'"+v+"'" for v in items[start:start+size])


def resource_metadata(ids):
    mapping = defaultdict(set)
    for batch in batches(ids, 32):
        for cid, series in batch_select(f"""SELECT JSON_ARRAY(content_id,series_code) FROM ads_drama_info FORCE INDEX(ac)
                WHERE content_id IN ({batch}) AND app IN {APPS}"""):
            if SERIES.fullmatch(str(series or '')) and str(series) != '0':
                mapping[cid].add(str(series))
    families = {cid:next(iter(series)) for cid,series in mapping.items() if len(series)==1}
    versions = defaultdict(dict)
    public_covers = {}
    cover_source = W2AHTMLClient(timeout_seconds=4, allowed_cover_hosts=COVER_HOSTS)
    for batch in batches(set(families.values()), 8):
        rows = batch_select(f"""SELECT JSON_ARRAY(i.series_code,i.content_id,i.language,i.name,
            COALESCE(NULLIF(r.cover,''),NULLIF(i.cover_url,''),i.info_cover,''),COALESCE(r.labels,''),
            i.app,i.published_at) FROM ads_drama_info i FORCE INDEX(scoo)
            LEFT JOIN ads_drama_resource r ON r.id=(SELECT rr.id FROM ads_drama_resource rr FORCE INDEX(aacn)
                WHERE rr.app_id=i.app_id AND rr.app=i.app AND rr.content_id=i.content_id LIMIT 1)
            WHERE i.series_code IN ({batch}) AND i.app IN {APPS} AND i.drama_status=3 AND i.series_status=2""")
        for series,cid,lang,title,cover,labels,app,stamp in rows:
            lang = str(lang or '').lower().replace('_','-')
            if not CID.fullmatch(cid or '') or not title or not re.fullmatch('[a-z]{2,3}(-[a-z0-9]{2,8})?',lang):
                continue
            tags = list(dict.fromkeys(x.strip() for x in re.split('[,，]',labels or '') if x.strip()))
            cover = safe_cover(cover)
            if not cover:
                # A listed ID without artwork can also be absent from the public player.
                if cid not in public_covers:
                    try:
                        public_covers[cid] = safe_cover(cover_source.fetch(cid)['cover_url'])
                    except (ResourceNotFoundError, ResourceSourceError) as exc:
                        logging.info('No public artwork for %s (%s)', cid, type(exc).__name__)
                        public_covers[cid] = ''
                cover = public_covers[cid]
                if not cover:
                    continue
            item = dict(cid=cid,lang=lang,title=title,cover=cover,tags=tags)
            priority = (bool(item['cover']),bool(tags),app=='com.dramawave.app',str(stamp or ''),cid)
            key = (lang,cid)
            prev = versions[str(series)].get(key)
            if prev is None or priority > prev[0]:
                versions[str(series)][key]=(priority,item)
    return families, versions


def catalog(now):
    codes,latest,revenue,days = evidence(now)
    families, variants = resource_metadata(set(codes) | set(revenue))
    resources = {}
    for cid, posts in codes.items():
        series = families.get(cid)
        if not variants.get(series):
            continue
        resource = resources.setdefault(series, dict(series=series,codes={},published='',revenue=0))
        resource['codes'].update({code:cid for code in posts})
        resource['published'] = max(resource['published'],latest[cid])
    for cid,cents in revenue.items():
        series = families.get(cid)
        if series in resources:
            resources[series]['revenue'] += cents
    for series,r in resources.items():
        rows=sorted(variants[series].values(),key=lambda pair:(pair[1]['cid'] in codes,pair[0]),reverse=True)
        r['variants']=[item for _,item in rows]
    ranked=sorted(resources.values(),key=lambda r:r['series'])
    ranked.sort(key=lambda r:r['published'],reverse=True)
    ranked.sort(key=lambda r:max(0,r['revenue']),reverse=True)
    if not ranked:
        raise ValueError('No resource with a playable language version')
    return ranked,days
