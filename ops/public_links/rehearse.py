"""Rehearse the exact staged collectors on frozen real catalog records. No external writes."""
from contextlib import closing
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime,timezone
from integrate import ROOTS
from links import ROOT,DB,connect

WH=Path('/mnt/data-disk/social-analytics-warehouse')
TODAY=datetime.now(timezone.utc).date().isoformat()


class Staged(importlib.abc.MetaPathFinder):
    def __init__(self,new):self.new=new
    def find_spec(self,fullname,path=None,target=None):
        file=self.new/(fullname.replace('.','/')+'.py')
        if file.is_file():
            return importlib.util.spec_from_file_location(fullname,file)


def records():
    from features.social_analytics.tiktok import campaign_key
    catalog_path=WH/json.loads((WH/'current.json').read_text())['database']
    result={}
    with closing(sqlite3.connect(catalog_path.as_uri()+'?mode=ro',uri=True)) as wh, closing(connect()) as db:
        tt={campaign_key(r['original'],r['name']):r for r in db.execute("SELECT * FROM links WHERE site='2250'")}
        for (raw,) in wh.execute('SELECT payload FROM catalog'):
            item=json.loads(raw)
            if not item.get('owner') or not item.get('publications') or item.get('excluded'):continue
            p=item['platform']
            kind=(p,item['site_id'])
            if kind in result:continue
            cid=item['key'][0]
            if p=='tiktok':row=tt.get(cid)
            else:
                site='2310' if p=='facebook' else item['site_id']
                row=db.execute("SELECT * FROM links WHERE site=? AND original=?",(site,cid)).fetchone()
            if not row or (p in ('x','tiktok') or item['site_id']=='2049') and row['original']==row['public']:continue
            result[kind]=(item,dict(row))
            if len(result)==5:break
    assert len(result)==5,list(result)
    return list(result.values())


def fixture(kind,data):
    from features import public_link_ids as ids
    from features.social_analytics.tiktok import campaign_key
    catalog=[r for r,_ in data]
    before=[];after=[]
    for record,r in data:
        base=dict(platform=record['platform'],date=TODAY,site_id=r['site'],views=24,clicks=7,installs=3,conversions=1,
                  revenue_cents=181,iaa_cents=8,refund_cents=13,updated_at='now')
        before.append(dict(base,campaign_id=r['original'],campaign=r['name'],adset_id=r['page'],ad_id=r['material']))
        after.append(dict(base,campaign_id=r['public'],campaign='',adset_id='',ad_id=''))
    restored=ids.normalize(after)
    for a,b in zip(before,restored):
        assert a['campaign_id']==b['campaign_id']
        if a['site_id']=='2250':assert a['campaign']==b['campaign']
        if a['site_id']=='2310':assert (a['adset_id'],a['ad_id'])==(b['adset_id'],b['ad_id'])
    if kind in ('wh','day'):
        from features.social_analytics.backend_scope import restrict
        from features.social_analytics.tiktok_scope import keyed
        def facts(rows):
            return restrict(catalog,[keyed(r) if r['site_id']=='2250' else r for r in rows],TODAY)[1]
        def total(rows):
            return sorted((r['platform'],r['campaign_id'],*[r[k] for k in ('clicks','installs','conversions','revenue_cents','refund_cents')]) for r in facts(rows))
        a,b=total(before),total(restored)
        assert len(a)==5 and a==b and sum(r[-2] for r in total(before+restored))==1810,(len(a),len(b))
        assert all(not r.get('tiktok_unassigned') for r in facts(restored))
        if kind=='day':
            from features.social_daily_report.billing import aggregate,window
            def check(rows):
                bills=[dict(r,id=i,event_name='af_purchase',event_time=window(TODAY)[0],user_key='f'*64,revenue_cents=173) for i,r in enumerate(rows)]
                groups=[dict(r,purchase_events=1,ad_events=1,iap_cents=173,iaa_cents=8) for r in rows]
                f=aggregate(catalog,bills,TODAY,groups)
                assert not f['outside'] and f['total'].revenue_cents==181*len(rows)
                return {k:v.public() for k,v in f['owners'].items()}
            assert check(before)==check(after)
            check(before+after)
            from features.social_analytics import routes,backend_scope
            allowed={(r['campaign_id'],r['adset_id'],r['ad_id']) for r in before if r['site_id']=='2310'}
            def read(_app,sql,limit):
                if 'coverage_only' in sql:return []
                return sorted([r.copy() for r in (after if 'adset_id IS NULL' in sql else before) if r['site_id']=='2310'],
                              key=lambda r:(r['adset_id'],r['campaign_id'],r['ad_id']))
            routes.query_source_rows=read
            fb=backend_scope.facebook_source(dict(SOCIAL_DAILY_FB_SOURCES={'2310':allowed}),TODAY,TODAY,'2310')[0]
            assert len(fb)==4,len(fb)
        else:
            from features.social_analytics.warehouse_refresh import statements
            sql=statements(catalog,'facebook','2310',TODAY,TODAY)
            assert sum('adset_id IS NULL' in q for q in sql)==1
        print(kind,'5 source groups, owner and amount equality, mixed receipts OK')
    if kind in ('tt','yt'):
        from features.tt_landing import outcomes as o
        site='2250' if kind=='tt' else '2284'
        _,r=next(t for t in data if t[1]['site']==site)
        code='B123';tl='b'*24
        start=o.window(TODAY)[0]+100
        def read(query,timeout):
            return [dict(ts=start,installed=start,units=500,identity='receipt',t0=0,cid=r['public'],name='',
                    channel='',event=k,label='-'+kind[0]+('l2-')+tl) for k in ('install','af_purchase','ad_revenue')]
        reader=type('Reader',(),{'query':staticmethod(read)})()
        kwargs={};params={}
        if kind=='yt':
            from features.yt_landing import analytics as a
            from functools import partial
            campaign_key=a.campaign_key
            kwargs.update(site=site,tag=a.TAG,identity_key=campaign_key)
            params['match']=partial(a.match,{code:dict(publisher=r['channel'],route=campaign_key(r['original'],r['name']))})
        key=campaign_key(r['original'],r['name'])
        exit=dict(stamp=o.stamp(start-10),mode='code_exact',source='Search',code=code,route_key=key)
        days={TODAY:o.read_day(reader,TODAY,**kwargs)}
        counts=o.attribute(days,{tl:exit},**params)
        assert counts[tl]['activations']==1 and counts[tl]['orders']==1 and counts[tl]['iaa']==500
        assert not o.attribute(days,{tl:dict(exit,route_key='wrong')},**params)
        print(kind,'visit/install/revenue, mismatch controls OK')
    if kind=='fb':
        for _,r in data:
            if r['site']=='2310':
                t=dict(id=r['original'],page_id=r['page'],material_id=r['material'])
                def read(sql):
                    assert 'c_id_dt' in sql
                    return [dict(campaign_id=r['public'],amount=123)]
                assert ids.feedback(read,[t],TODAY,TODAY)[0]['material_id']==r['material']
        print('fb feedback OK')


def run(folder):
    with tempfile.TemporaryDirectory(dir=ROOT/'audit') as temp:
        isolated=Path(temp)/'ids.sqlite3'
        with closing(connect()) as db, closing(sqlite3.connect(str(isolated))) as out:
            db.backup(out)
            out.execute("INSERT OR REPLACE INTO meta VALUES('activate',1)")
            out.commit()
        env=dict(os.environ,AI_PUBLIC_ID_DATABASE=str(isolated))
        sys.path.insert(0,ROOTS['wh'])
        selected=Path(temp)/'fixtures.json'
        selected.write_text(json.dumps(records()))
        for name in ('wh','day','tt','yt','fb'):
            subprocess.run([sys.executable,'-B',__file__,str(folder),name,str(selected)],env=env,check=True)


if __name__=='__main__':
    folder=Path(sys.argv[1])
    if len(sys.argv)==2:run(folder)
    else:
        tag=sys.argv[2]
        sys.path.insert(0,ROOTS[tag])
        sys.meta_path.insert(0,Staged(folder/tag/'new'))
        if tag=='fb':sys.path.insert(0,ROOTS['wh'])
        fixture(tag,json.loads(Path(sys.argv[3]).read_text()))
