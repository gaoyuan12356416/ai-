"""Public YouTube routes. Only this offline exporter opens the application ledger."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlencode, quote

from features.social_analytics.warehouse_refresh import atomic_json
from features.tt_landing.collect import receipt_time, CONTENT, CODE

ROOT = Path('/mnt/data-disk/yt-landing')
DATABASE = Path('/root/drama_material_service/data/drama_material_jobs.sqlite3')
BASE = 'https://www.dramawavew2a.com/ads/101/2284/view'
CHANNEL = re.compile('UC[A-Za-z0-9_-]{22}')
PARAMS = {'c','af_c_id','af_adset','af_adset_id','af_ad','af_ad_id','af_channel','af_dp'}


def campaign_key(cid, name):
    return 'yt:' + hashlib.sha256(json.dumps([cid, name], ensure_ascii=False).encode()).hexdigest()


def generic(source):
    return 'yt_landing_' + source.lower(), 'YouTube' + source


def fields(url):
    parsed = urlsplit(url)
    if not url.startswith(BASE+'?') or parsed.fragment:
        raise ValueError('Invalid YouTube destination')
    data = parse_qs(parsed.query, strict_parsing=True, keep_blank_values=True)
    if set(data) != PARAMS or any(len(v)!=1 or not v[0] for v in data.values()):
        raise ValueError('Invalid attribution fields')
    return {k:v[0] for k,v in data.items()}


def export(path=DATABASE):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        tenants = [row[0] for row in db.execute('SELECT DISTINCT tenant FROM youtube_auto_preparation WHERE tenant<>"" LIMIT 2')]
        snapshot = dict(tenant=tenants[0] if len(tenants)==1 else '', codes={})
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='youtube_shorts_code'").fetchone():
            return snapshot
        for r in db.execute("""SELECT c.code,c.long_url,c.task_id,c.content_id,c.material_id,c.channel_id,
             c.template_id,c.ledger_id,l.video_id,l.video_published_at_utc,p.tenant,p.owner,
             json_extract(p.body,'$.material.language') AS language,
             json_extract(p.body,'$.material.macro_name') AS drama_name
             FROM youtube_shorts_code c JOIN drama_youtube_publish l
               ON l.id=c.ledger_id AND l.preparation_id=c.task_id AND l.channel_id=c.channel_id
               AND l.content_id=c.content_id AND CAST(l.source_material_id AS TEXT)=CAST(c.material_id AS TEXT)
             JOIN youtube_auto_preparation p ON p.id=c.task_id
             WHERE l.video_state='published' AND l.public_status='succeeded' AND l.privacy_status='public'
             AND length(l.video_id)=11 AND l.video_published_at_utc<>'' AND c.long_url<>''"""):
            try:
                data = fields(r['long_url'])
                code = r['code']
                if (not CODE.fullmatch(code) or code != code.upper() or not CONTENT.fullmatch(r['content_id'])
                        or not CHANNEL.fullmatch(r['channel_id']) or not re.fullmatch('[0-9a-f]{32}',r['task_id'])
                        or data['af_c_id']!=r['task_id'] or data['af_adset_id']!=r['channel_id']
                        or data['af_ad_id']!=str(r['material_id']) or data['af_dp']!=r['content_id']
                        or not re.fullmatch('[1-9][0-9]*', data['af_channel']) or not r['tenant'] or not r['owner']):
                    raise ValueError
                snapshot['codes'][code] = dict(r, publisher=data['af_channel'], channel_name=data['af_adset'],
                    route=campaign_key(data['af_c_id'], data['c']), published=receipt_time(r['video_published_at_utc']))
            except (ValueError, TypeError):
                print('Rejected invalid published YouTube route on ledger', r['ledger_id'])
    return snapshot


@lru_cache(maxsize=2)
def _read_snapshot(path, inode, stamp):
    return json.loads(path.read_text(encoding='utf8'))


def routes(root=ROOT):
    path = root/'routes.json'
    stat = path.stat()
    return _read_snapshot(path,stat.st_ino,stat.st_mtime_ns)


def resolve(query, source, entry, index, lookup):
    if source not in ('Search','Featured'):
        raise ValueError
    if CODE.fullmatch(query):
        if source!='Search':
            raise ValueError
        route = index.get(query.upper())
        if not route:
            return None
        cid = route['content_id']
        target = route['long_url']
        extra = dict(code=query.upper(), query_type='code', route_mode='code_exact')
    elif CONTENT.fullmatch(query):
        cid = query
        campaign, name = generic(source)
        args = dict(af_dp=cid, c=name, af_c_id=campaign, af_channel=source, af_adset='YT-'+source)
        if CHANNEL.fullmatch(entry):
            args['af_adset_id']=entry
        target = BASE+'?'+urlencode(args,quote_via=quote)
        extra = dict(query_type='content_id', route_mode='generic_fallback')
    else:
        raise ValueError
    item = lookup(cid)
    if not item or item.get('content_id')!=cid:
        return None
    return dict({k:item.get(k) or '' for k in ('content_id','title','description','cover_url','language')},
                target_url=target, **extra)


if __name__=='__main__':
    current = export()
    if not (ROOT/'routes.json').exists() or current != routes():
        atomic_json(ROOT/'routes.json',current)
        print('YouTube public routes:',len(current['codes']))
