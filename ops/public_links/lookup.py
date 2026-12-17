"""Internal reverse lookup. Index only opaque row pointers to a verified, permission-scoped catalog."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from urllib.parse import parse_qs
from links import DISK, STATE, ID, connect

WAREHOUSE=DISK/'social-analytics-warehouse'
INDEX=STATE/'catalog.sqlite3'
API='/api/social-analytics/short-link'


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True,timeout=4)


def snapshot():
    manifest=json.loads((WAREHOUSE/'current.json').read_text())
    path=(WAREHOUSE/manifest['database']).resolve()
    if path.parent!=(WAREHOUSE/'snapshots').resolve() or path.suffix!='.sqlite3':
        raise ValueError('invalid snapshot')
    return str(manifest['version']),path


def record_key(row):
    return ('2310' if row['platform']=='facebook' else str(row['site_id']),str(row['key'][0]))


def index_catalog():
    version,path=snapshot()
    if INDEX.is_file():
        with closing(readonly(INDEX)) as db:
            if db.execute('select version from generation').fetchone()==(version,):return
    fd,tmp=tempfile.mkstemp(dir=STATE,prefix='catalog-')
    os.close(fd)
    try:
        with closing(sqlite3.connect(tmp)) as db,closing(readonly(path)) as wh:
            db.executescript('''CREATE TABLE generation(version TEXT);
                CREATE TABLE ref(site TEXT NOT NULL, campaign TEXT NOT NULL, pointer TEXT NOT NULL);''')
            db.execute('insert into generation values(?)',(version,))
            db.executemany('insert into ref values(?,?,?)',((*record_key(json.loads(raw)),key)
                for key,raw in wh.execute('select row_key,payload from catalog')))
            db.execute('create index by_id on ref(site,campaign)')
            db.commit()
            if db.execute('pragma quick_check').fetchone()[0]!='ok':raise ValueError('index integrity')
        if snapshot()[0]==version:
            os.replace(tmp,INDEX)
            print('updated private catalog index',flush=True)
    finally:Path(tmp).unlink(missing_ok=True)


def lookup(cid,actor,visible):
    if not ID.fullmatch(cid):return 400,dict(error='invalid_id')
    with closing(connect()) as db:
        link=db.execute('select * from links where public=?',(cid,)).fetchone()
        if not link and len(cid)==32:
            link=db.execute("select * from links where alias=? and site='2284' and length(public)>32",(cid,)).fetchone()
    unavailable=(404,dict(error='not_found'))
    if not link:return unavailable
    site=link['site']
    campaign=link['original']
    if site=='2250':
        campaign='tt:'+hashlib.sha256(json.dumps([campaign,link['name']],separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    version,path=snapshot()
    with closing(readonly(INDEX)) as ix,closing(readonly(path)) as wh:
        if ix.execute('select version from generation').fetchone()!=(version,):
            return 503,dict(error='catalog_updating')
        keys=ix.execute('select pointer from ref where site=? and campaign=?',(site,campaign)).fetchall()
        if len(keys)!=1:return unavailable
        (raw,)=wh.execute('select payload from catalog where row_key=?',keys[0]).fetchone()
    item=json.loads(raw)
    if (record_key(item)!=(site,campaign) or item.get('excluded') or not item.get('owner')
            or item.get('drama')!=link['dp'] or not visible(item,actor)):
        return unavailable
    if site=='2310':
        expected=item.get('effect_source') or {}
        if (expected.get('adset_id'),expected.get('ad_id'))!=(link['page'],link['material']):
            return unavailable
    data={k:item.get(k) for k in ('platform','link_id','owner','owner_label','channel','channel_label',
            'drama','drama_label','publish_template','publish_template_label','link_type')}
    data.update(af_c_id=link['public'],original_id=link['original'],site_id=site,material_id=link['material'],
                task_id=item['link_id'] if site=='2250' else link['original'])
    return 200,dict(item=data)


def dispatch(cookie,query):
    # Reuse the report's actual session validation, module, navigation, tenant and owner ACL.
    for path in (DISK/'yt-landing/current',DISK/'tt-resource-discovery/vendor'):
        if str(path) not in sys.path:sys.path.append(str(path))
    from features.tt_landing.server import authorize,Denied
    from features.social_analytics.report import visible
    try:actor=authorize(cookie)
    except Denied as exc:return exc.status,dict(error=exc.code)
    args=parse_qs(query,keep_blank_values=True)
    if set(args)!={'af_c_id'} or len(args['af_c_id'])!=1:return 400,dict(error='invalid_id')
    return lookup(args['af_c_id'][0],actor,visible)


if __name__=='__main__':index_catalog()
