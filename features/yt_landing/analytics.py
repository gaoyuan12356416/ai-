"""YouTube-only ingestion cursor, arm assignment, publication scope and 2284 receipts."""
from contextlib import closing
from datetime import datetime,timezone
from functools import partial
from pathlib import Path
import json
import sqlite3
import os
import re
import sys

from features.social_analytics.report import selected
from features.social_analytics.warehouse_refresh import Reader
from features.tt_landing import collect, report, outcomes
from .routes import ROOT, campaign_key, generic, routes

DB=ROOT/'events.sqlite3'
TARGETS=(b' /yt ',b' /yt?',b' /yt-code ',b' /yt-code?',b' /api/public/yt-code/resolve',b' /api/public/yt-landing/event')
ARM=re.compile(rb' "yt=(abc_[abc]):([0-9a-f]{32})" "eo=-"\s*$')
TAG=re.compile(r'-yl1-([0-9a-f]{24})\Z')
project=partial(collect.project,prefix='yt',arm_pattern=ARM)


def ingest():
    data=routes()
    index={k:(str(v['ledger_id']),v['content_id'],v['route'],v['published']) for k,v in data['codes'].items()}
    with closing(collect.database(DB)) as db:
        with db:
            if not db.execute('SELECT 1 FROM instrumentation').fetchone():
                db.execute('INSERT INTO instrumentation(start) VALUES (?)',(collect.utc_now(),))
            # The common report stores the start under its internal ABC key, in our own database.
            db.execute("INSERT OR IGNORE INTO tt_experiment SELECT 'tt-detail-abc-v1',start FROM instrumentation LIMIT 1")
        key=collect.salt(ROOT)
        for path in sorted(Path('/var/log/nginx').glob('yt-landing.log*')):
            if path.is_file():
                collect.ingest(db,path,key,index,targets=TARGETS,projector=project)
        if index:
            collect.recover_routes(db,index)


def match(index,event,route,channel):
    if event['mode']=='generic_fallback':
        return (channel==event['source'] and channel in ('Search','Featured') and
                route==campaign_key(*generic(channel)))
    row=index.get(event['code'])
    return bool(event['mode']=='code_exact' and row and channel==row['publisher']
                and route==event['route_key']==row['route'])


def refresh():
    with closing(sqlite3.connect(DB.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        since=db.execute('SELECT MIN(start) FROM instrumentation').fetchone()[0]
    return outcomes.refresh(Reader(os.environ),ROOT,datetime.now(timezone.utc).date(),since=since,
                            day_reader=partial(outcomes.read_day,site='2284',tag=TAG,identity_key=campaign_key),
                            match=partial(match,routes()['codes']))


def scoped(e,catalog,actor,params):
    # Align the top totals and breakdown with the three verified arms.
    if e['variant'] not in report.ABC_ARMS:
        return None
    index,_,tenant=catalog
    record=index.get(e['code'])
    cid=e['content']
    item=dict(platform='youtube',tenant=tenant,owner='',drama=cid,drama_label=cid)
    if (record and e['route_key']==record['route'] and e['route_queue']==str(record['ledger_id'])
            and cid==record['content_id'] and e['stamp']>=record['published']):
        item.update(tenant=record['tenant'],owner=record['owner'],channel='youtube:'+record['channel_id'],
                    channel_label=record['channel_name'],drama_label=record['drama_name'] or cid,
                    material=str(record['material_id']),publication=str(record['ledger_id']),
                    language=record['language'] or '',link_type='auto',link_type_label='自动发布',
                    publish_template='youtube_auto',publish_template_label='YouTube 自动发布',
                    template_id=str(record['template_id']))
    if not selected(item,actor,params):
        return None
    values=dict(e)
    labels={}
    for k in ('drama','channel','language','publish_template','link_type','owner','material','publication'):
        values[k]=item.get(k,'')
        labels[k]=item.get(k+'_label') or values[k]
    values.update(day=e['stamp'][:10],hour=e['stamp'][11:13]+':00',
                  attribution='已归属发布任务' if item.get('publication') else '仅站点 / 剧目')
    if item.get('template_id'):
        values['publish_template']=item['template_id']
        labels['publish_template']='Shorts · '+item['template_id']
    if cid and labels['drama']!=cid: labels['drama']+=' · '+cid
    return values,labels


def render(actor,query):
    data=routes()
    result=report.render(actor,query,path=DB,catalog=(data['codes'],{},data['tenant']),scope=scoped)
    result['dimensions']=dict(result['dimensions'],channel='YouTube 频道',entry_account='主页入口频道 ID')
    result['columns']=dict(result['columns'],matched='归属到视频的查找')
    result['sticky_experiment']=[]
    return result


if __name__=='__main__':
    if sys.argv[1]=='collect':ingest()
    elif sys.argv[1]=='outcomes':print(json.dumps(refresh()))
    else:raise ValueError('Expected collect or outcomes')
