"""Narrow, reversible transforms for the different independently released reader copies."""
from pathlib import Path
import hashlib
import os
import json
import shutil
import sys
import tempfile

HERE=Path(__file__).resolve().parent
ROOTS={'wh':'/opt/social-analytics-warehouse/current','day':'/opt/youtube-publisher-daily-report/current',
       'tt':'/mnt/data-disk/tt-resource-discovery/code','yt':'/mnt/data-disk/yt-landing/current',
       'main':'/root/drama_material_service','fb':'/opt/fb-auto-post/current'}
TARGETS={
'wh':['social_analytics/warehouse_refresh'],
'day':['social_analytics/backend_scope','social_analytics/routes','social_daily_report/billing'],
'main':['x_account_stats/service','youtube_analytics/report'],
'fb':['fb_auto_posts/effect_collector'],
'tt':['tt_landing/outcomes'],
'yt':['tt_landing/outcomes','yt_landing/analytics'],
}
sha=lambda b:hashlib.sha256(b).hexdigest()


def once(s,a,b):
    if s.count(a)!=1:
        raise ValueError('source mismatch '+repr(a[:66])+' found '+str(s.count(a)))
    return s.replace(a,b)


def report(tag,name,s):
    imp='from features import public_link_ids as public_ids'
    if name.endswith('/warehouse_refresh'):
        s=once(s,'        return queries + [coverage]',f'''        if site=='2310':
            {imp}
            queries.extend(public_ids.missing_fb(sql,end))
        return queries + [coverage]''')
        s=once(s,"        if platform == 'tiktok':\n            source_rows = [keyed(row) for row in source_rows]",
                 f"""        # Normalize after bill/insight replacement, before the frozen-key eligibility join.
        {imp}
        source_rows = public_ids.normalize(source_rows)
        if platform == 'tiktok':
            source_rows = [keyed(row) for row in source_rows]""")
    elif name.endswith('/backend_scope'):
        s=once(s,'    after = query_source_rows(app, coverage, 93)',f"""    if "site_id='2310'" in coverage:
        {imp}
        for extra in public_ids.missing_fb(sql,app['_link_window_end']):
            rows.extend(query_source_rows(app,extra,MAX_ROWS))
    after = query_source_rows(app, coverage, 93)""")
        s=once(s,'rows = _daily_facebook_rows(app, sql, coverage, pages)',
               'rows = _daily_facebook_rows(dict(app,_link_window_end=end), sql, coverage, pages)')
        s=once(s,'    seen = set()\n    for row in rows:',f"""    {imp}
    if site=='2310' and allowed_sources is not None and not ('SOCIAL_DAILY_FB_SOURCES' in app and start==end):
        for extra in public_ids.missing_fb(unfiltered_sql,end):
            rows.extend(query_source_rows(app,extra,MAX_ROWS))
    seen = set()
    for row in rows:""")
        s=once(s,'    if allowed_sources is not None:\n        # Web ranges','    unfiltered_sql = sql\n    if allowed_sources is not None:\n        # Web ranges')
        s=once(s,'        row.update(platform="facebook", site_id=site)','        row.update(platform="facebook", site_id=site)\n    rows = public_ids.normalize(rows)')
    elif name.endswith('/routes'):
        s=once(s,'        result = [keyed(row) for row in result]','        raw_tt = result\n        result = [keyed(row) for row in result]')
        s=once(s,'    validate_metrics(result, platform, days, site_id=site)',f"""    validate_metrics(result, platform, days, site_id=site)
    {imp}
    if platform=='tiktok':
        result=[keyed(row) for row in public_ids.normalize(raw_tt)]
    else:
        result=public_ids.normalize(result)""")
    elif name.endswith('/billing'):
        s=once(s,'    for bill in [*bills, *ads]:',f"""    {imp}
    for bill in public_ids.normalize([*(dict(b,date=day) for b in bills), *ads]):""")
    elif name=='x_account_stats/service':
        s=once(s,'    return dict(metrics), exact_campaigns, campaign_evidence',f"""    {imp}
    for frozen, (public, _, _) in public_ids.by_original('2116',exact_campaigns).items():
        if public not in campaign_accounts:
            exact_campaigns[public]=exact_campaigns[frozen]
    return dict(metrics), exact_campaigns, campaign_evidence""")
    elif name=='youtube_analytics/report':
        s=once(s,'            result[campaign_id[:32]].append(row)\n    return result',f"""            result[campaign_id[:32]].append(row)
    {imp}
    for frozen, (public, _, _) in public_ids.by_original('2284',result).items():
        if public != frozen:
            result[public].extend(result[frozen])
    return result""")
    elif name.endswith('/effect_collector'):
        s=once(s,'        rows = self.query(sql)\n        if len(rows)>20000:',f"""        rows = self.query(sql)
        {imp}
        rows += public_ids.feedback(self.query,mature,start,end)
        if len(rows)>20000:""")
    elif name=='tt_landing/outcomes':
        tagname='tl' if tag=='tt' else 'yl'
        site='2250' if tag=='tt' else '2284'
        s=once(s,"    for item in rows:",f"""    {imp}
    for item in public_ids.outcome_records(rows,'{site}',day):""")
        s=once(s,"TAG.fullmatch(row['label'] or '')" if tag=='tt' else "tag.fullmatch(row['label'] or '')",
               f"""re.fullmatch(r'-{tagname}2-([0-9a-f]{{24}})',row['label'] or '') if row['channel']==public_ids.MARKER else """+
               ("TAG" if tag=='tt' else "tag")+".fullmatch(row['label'] or '')")
        if tag=='tt':
            s=once(s,"if channel != ('TT' if mode == 'code_exact' else event['source']):",
                   "if channel not in ('!public-v2', 'TT' if mode == 'code_exact' else event['source']):")
    elif name=='yt_landing/analytics':
        s=once(s,"def match(index,event,route,channel):",'''def match(index,event,route,channel):
    if channel=='!public-v2':
        channel=event['source'] if event['mode']=='generic_fallback' else (index.get(event['code']) or {}).get('publisher')''')
    else:
        raise ValueError(name)
    return s


def content(tag,name,raw):
    result=report(tag,name,raw.decode('utf8').replace('\r\n','\n'))
    compile(result,name,'exec')
    return result.encode('utf8')


def mappings(tag,root):
    for name in TARGETS[tag]:
        rel='features/'+name+'.py'
        yield rel, content(tag,name,(root/rel).read_bytes())
    yield 'features/public_link_ids.py',(HERE/'public_link_ids.py').read_bytes()


def replace(path,body,model=None):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.link-edit-')
    try:
        with os.fdopen(fd,'wb') as out:
            out.write(body)
            if model:
                os.fchown(out.fileno(),model.st_uid,model.st_gid)
                os.fchmod(out.fileno(),model.st_mode & 0o777)
            else:
                os.fchmod(out.fileno(),0o644)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def prepare(folder,tag,root,builder=mappings):
    candidates=list(builder(tag,root))
    manifest={}
    for rel,body in candidates:
        path=root/rel
        if path.is_symlink():
            raise ValueError('unexpected symlink '+str(path))
        old=path.read_bytes() if path.exists() else None
        if old==body:
            continue
        before=folder/tag/'old'/rel
        before.parent.mkdir(parents=True,exist_ok=True)
        if old is not None:
            shutil.copy2(path,before)
        after=folder/tag/'new'/rel
        after.parent.mkdir(parents=True,exist_ok=True)
        after.write_bytes(body)
        manifest[rel]=[sha(old) if old is not None else None,sha(body)]
    (folder/tag/'manifest.json').write_text(json.dumps(dict(root=str(root),files=manifest),indent=2))
    print('prepared',tag,len(manifest))


def install(folder,tag,root,rollback=False):
    manifest=json.loads((folder/tag/'manifest.json').read_text())
    if manifest['root']!=str(root):raise RuntimeError('different active release')
    work=[]
    for rel,(before,after) in manifest['files'].items():
        path=root/rel
        a,b=(after,before) if rollback else (before,after)
        current=sha(path.read_bytes()) if path.exists() else None
        if current==b:continue
        if current!=a:raise RuntimeError('live drift '+str(path))
        body=(folder/tag/('old' if rollback else 'new')/rel).read_bytes() if b else None
        if body is not None and sha(body)!=b:raise RuntimeError('candidate drift')
        work.append((path,body))
    if not rollback:work.reverse()
    for path,body in work:
        if body is None:path.unlink()
        else:replace(path,body,path.stat() if path.exists() else None)
    print('rolled back' if rollback else 'activated',tag,len(work))


if __name__=='__main__':
    mode,location,*tags=sys.argv[1:]
    folder=Path(location)
    for tag in tags or TARGETS:
        root=Path(ROOTS[tag]).resolve()
        if mode=='prepare':
            if (folder/tag/'manifest.json').exists():raise FileExistsError(tag)
            prepare(folder,tag,root)
        elif mode in ('activate','rollback'):
            install(folder,tag,root,mode=='rollback')
        else:raise ValueError(mode)
