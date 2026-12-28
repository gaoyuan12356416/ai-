"""Append-only effective-date history with revisions for reproducible workbook downloads."""
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import sqlite3

from source import ROOT, log

STATE=ROOT/'state'
NONE='未分组'
FIRST='1970-01-01'


def open_db():
    db=sqlite3.connect(STATE/'teams.db',timeout=8)
    db.row_factory=sqlite3.Row
    return db


def init():
    STATE.mkdir(exist_ok=True)
    with closing(open_db()) as db,db:
        db.executescript("""
        create table if not exists events (
          rev integer primary key, uid integer not null, effective text not null,
          team text not null, origin text not null, actor text not null, changed text not null,
          replaces integer, previous text);
        create table if not exists observations (
          day text primary key, recorded text not null, mapping text not null, missed integer not null);
        """)


def read_sheet():
    import requests
    config=json.loads(Path('/root/.codex/plugins/feishu/config.json').read_text())
    base='https://open.feishu.cn/open-apis'
    s=requests.Session()
    result=s.post(base+'/auth/v3/tenant_access_token/internal',
                  json=dict(app_id=config['appId'],app_secret=config['appSecret']),timeout=12).json()
    s.headers.update(Authorization='Bearer '+result['tenant_access_token'])
    def get(path,**params):
        reply=s.get(base+path,params=params,timeout=15).json()
        if reply['code']:
            raise ValueError('Feishu '+str(reply['code']))
        return reply['data']
    key=get('/wiki/v2/spaces/get_node',token=(ROOT/'staging/wiki').read_text().strip())['node']['obj_token']
    sheets=get('/sheets/v3/spreadsheets/'+key+'/sheets/query')['sheets']
    sheet=next((sh for sh in sheets if sh['sheet_id']==os.getenv('EDITOR_SHEET')),sheets[0])
    rows=[]
    for start in range(1,int(sheet['grid_properties']['row_count'])+1,4000):
        addr=sheet['sheet_id']+'!A%d:B%d'%(start,min(start+3999,sheet['grid_properties']['row_count']))
        rows.extend(get('/sheets/v2/spreadsheets/'+key+'/values/'+addr,valueRenderOption='ToString')['valueRange']['values'])
    if rows[0][:2]!=['剪辑师','运营']:
        raise ValueError('unexpected mapping header')
    return rows[1:]


def norm(name):
    return re.sub(r'\s+','',name or '').casefold()


def resolve(rows,users):
    people=defaultdict(list)
    for uid,uname in users:
        if uname:
            people[norm(uname)].append(uid)
    groups=defaultdict(set)
    for row in rows:
        a,b=(row+[None,None])[:2]
        if a and norm(a):
            groups[norm(a)].add((b or '').strip() or NONE)
    matched={}
    for name,values in groups.items():
        if len(people[name])==len(values)==1:
            matched[people[name][0]]=next(iter(values))
    if not matched or set(matched.values())=={NONE}:
        raise ValueError('empty mapping')
    return matched,len(groups)-len(matched)


def sync(rows,users,day=None):
    day=day or date.today().isoformat()
    now=datetime.now().isoformat(timespec='seconds')
    current,missed=resolve(rows,users)
    with closing(open_db()) as db,db:
        db.execute('begin immediate')
        previous=db.execute('select mapping from observations order by day desc limit 1').fetchone()
        old={int(k):v for k,v in json.loads(previous[0]).items()} if previous else {}
        for uid in sorted(set(old)|set(current)):
            team=current.get(uid,NONE)
            if uid in old and old[uid]==team:
                continue
            db.execute('insert into events(uid,effective,team,origin,actor,changed) values(?,?,?,?,?,?)',
                       (uid,day if previous else FIRST,team,'自动同步' if previous else '初始归属','飞书',now))
        db.execute('insert or replace into observations values(?,?,?,?)',
                   (day,now,json.dumps(current,ensure_ascii=False),missed))
    return dict(checked=now,unmatched=missed,matched=len(current),teams=len(set(current.values())))


def revision():
    with closing(open_db()) as db:
        return db.execute('select coalesce(max(rev),0) from events').fetchone()[0]


def records(rev,uid=None,audit=False):
    with closing(open_db()) as db:
        sql="""select e.*, (select max(r.rev) from events r where r.replaces=e.rev and r.rev<=?) replaced
               from events e where e.rev<=?"""
        args=[rev,rev]
        if uid is not None:
            sql+=' and e.uid=?'
            args.append(uid)
        return [dict(r) for r in db.execute(sql+' order by effective,rev',args) if audit or not r['replaced']]


def correct(uid,team,effective,actor,expected,replace_id=0):
    if not isinstance(team,str) or not team.strip() or len(team)>80:
        raise ValueError('请填写有效的运营组名')
    if date.fromisoformat(effective).isoformat()!=effective or effective<FIRST:
        raise ValueError('请检查生效日期')
    with closing(open_db()) as db,db:
        db.execute('begin immediate')
        if db.execute('select coalesce(max(rev),0) from events').fetchone()[0]!=expected:
            raise ValueError('分组记录已更新，请重新加载')
        old=None
        if replace_id:
            old=db.execute('select * from events where rev=? and uid=? and not exists(select 1 from events where replaces=?)',
                           (replace_id,uid,replace_id)).fetchone()
            if not old:
                raise ValueError('记录已更新，请重新加载')
        db.execute('insert into events(uid,effective,team,origin,actor,changed,replaces,previous) values(?,?,?,?,?,?,?,?)',
                   (uid,effective,team.strip(),'手工修正',actor,datetime.now().isoformat(timespec='seconds'),
                    replace_id or None,json.dumps(dict(old),ensure_ascii=False) if old else None))


def periods(db,rev):
    db.execute('create temp table changes(uid integer,effective date,team varchar,rev integer)')
    rows=records(rev)
    if rows:
        db.executemany('insert into changes values (?,?,?,?)',[(r['uid'],r['effective'],r['team'],r['rev']) for r in rows])
    db.execute("""create temp table membership as
      select uid,effective,lead(effective,1,date '9999-12-31') over(partition by uid order by effective) as until_day, team
      from (select uid,effective,arg_max(team,rev) team from changes group by all)""")
