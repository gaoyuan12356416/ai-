"""Repair only confirmed, published X post URLs. Never call the X publisher."""
from collections import Counter
from contextlib import closing
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from urllib.parse import urlsplit

from links import (DB, DISK, MOBO, PUBLIC, ROOT, connect, digest, locate,
                   mobo_routes, read_original, render)

AUDIT = ROOT/'audit'
BACKUP = AUDIT/'x-mobo-20261217'
X = Path('/var/lib/x-post-automation/accounts.sqlite3')
VENDOR = DISK/'moboreels-library/data'
SHORT = VENDOR/'short-links.sqlite3'
PROMO = VENDOR/'promotions.sqlite3'
BIND = ('story_id','user_id','tenant_key','task_id','account_id','platform','material_id','purpose')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ro(path):
    db = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def backup():
    BACKUP.mkdir(mode=0o700, exist_ok=True)
    for src in (SHORT, PROMO, DB):
        dst = BACKUP/src.name
        if dst.exists():
            continue
        tmp = dst.with_suffix('.backup')
        with closing(ro(src)) as source, closing(sqlite3.connect(tmp)) as dest:
            source.backup(dest, pages=512)
            require(dest.execute('PRAGMA quick_check').fetchone()[0]=='ok','backup check')
        os.replace(tmp,dst)


def source_case(x, db, case, materials):
    r = x.execute("""SELECT q.*,l.short_url,l.post_text,l.x_post_id,l.status result,
              l.unknown_outcome,l.published_at,l.account_id posted_by,a.context_json,
              r.body_template saved,r.trigger_source,r.actor_user_id,r.actor_tenant_key
          FROM x_post_queue q JOIN x_post_publish_log l ON q.id=l.queue_id
          JOIN x_post_manual_run r ON r.id=q.manual_run_id
          JOIN x_post_link_attribution a ON a.log_id=l.id WHERE l.id=? AND q.id=?""",
          (case['log'],case['queue'])).fetchone()
    require(r and r['result']==r['status']=='published' and not r['unknown_outcome']
            and r['x_post_id'] and r['account_id']==r['posted_by'], 'unconfirmed publication')
    require(r['trigger_source']=='manual' and r['body_template']==r['saved']
            and '{url}' in r['saved'] and '{{m_url}}' not in r['saved'], 'template')
    url = r['short_url']
    require(url==case['short_url'] and re.fullmatch(r'https://gy\.g2flow\.com/s/[1-9][0-9]*',url)
            and re.search(re.escape(url)+r'(?![A-Za-z0-9_/?#&=%-])',r['post_text']), 'post path')
    mid, story = str(r['material_id']), str(r['content_id'])
    mat = materials[mid]
    require(mat['product'].lower() in ('moboshort','moboreels') and not int(mat['removed'])
            and mat['story']==story==str(case['story']), 'product or story')
    ctx = json.loads(r['context_json'])
    require(str(ctx['source_owner'])==str(r['actor_user_id']) and
            str(ctx['source_tenant'])==str(r['actor_tenant_key']), 'owner')
    path = urlsplit(url).path
    src, site = locate(path)
    source, sha = read_original(src,site)
    row = db.execute('SELECT * FROM paths JOIN links USING(identity) WHERE path=?',(path,)).fetchone()
    key = '2116:'+str(r['id'])
    require(row and key==row['identity']==source.identity and row['dp']==story==source.dp
            and mid==row['material']==source.material and row['source_sha']==sha, 'frozen source')
    return dict(identity=key, path=path, source_sha=sha, public=row['public'], published=r['published_at'],
                queue=r['id'], log=case['log'], post_id=r['x_post_id'], title=r['drama_name'],
                product=mat['product'], story_id=story, user_id=str(r['actor_user_id']),
                tenant_key=str(r['actor_tenant_key']), task_id='x-queue:'+str(r['id']),
                account_id=str(r['account_id']), platform='x', purpose='post', material_id=mid)


def prepare(materials):
    from features.moboreels_library import macro_client
    cases = json.loads((AUDIT/'numeric-x-check.json').read_text())
    require(len(cases)==len(set(c['queue'] for c in cases))==27,'audit scope')
    with closing(ro(X)) as x, closing(ro(DB)) as db:
        rows = [source_case(x,db,c,materials) for c in cases]
    for sid in {r['story_id'] for r in rows}:
        meta = macro_client.lookup_story(sid)
        require(all(meta['name']==r['title'] for r in rows if sid==r['story_id']), 'story title')
    for uid,tenant in {(r['user_id'],r['tenant_key']) for r in rows}:
        actor = macro_client.resolve_actor(uid,tenant)
        require(str(actor['user_id'])==uid and str(actor['tenant_key'])==tenant, 'publisher')
    print('confirmed',len(rows),Counter(r['product'] for r in rows),'stories',len({r['story_id'] for r in rows}))
    backup()
    dest = BACKUP/'cases.json'
    if dest.exists():
        require(json.loads(dest.read_text())==rows,'different repair manifest')
    else:
        save(dest,json.dumps(rows,ensure_ascii=False).encode())
    for row in rows:
        dst = BACKUP/str(row['queue'])
        if not dst.exists():
            save(dst,(PUBLIC/row['path'][1:]).read_bytes())


def receipt(row):
    with closing(ro(SHORT)) as db:
        found = [json.loads(r[0]) for r in db.execute(
            "SELECT record_json FROM links WHERE json_extract(record_json,'$.task_id')=?",
            (row['task_id'],))]
    if not found:
        return None
    require(len(found)==1,'ambiguous vendor task')
    item = found[0]
    require(all(str(item[k])==row[k] for k in BIND),'vendor scope')
    require(item['status']=='succeeded' and MOBO.fullmatch(item['short_url'])
            and item['short_url'].endswith('/'+item['short_code']), 'incomplete vendor receipt')
    with closing(ro(PROMO)) as db:
        results = [json.loads(r[0]) for r in db.execute(
            "SELECT record_json FROM promotions WHERE json_extract(record_json,'$.request_id')=?",
            (item['promotion_request_id'],))]
    require(len(results)==1,'promotion request')
    p = results[0]
    require(all(str(p[k])==str(item[k]) for k in
                ('institution_user_id','story_id','tenant_key','user_id','koc_code','status'))
            and p['koc_code'] and p['deep_link']==item['target_url']
            and p['star_user_id']==item['provider_star_user_id']
            and p['owner_star_user_id']==item['star_user_id'], 'promotion receipt mismatch')
    parsed = urlsplit(p['deep_link'])
    require(parsed.scheme=='https' and (parsed.hostname=='moboreels.com'
            or (parsed.hostname or '').endswith('.moboreels.com'))
            and not (parsed.query or parsed.fragment or parsed.username or parsed.password)
            and parsed.port in (None,443) and parsed.path.strip('/'), 'provider destination')
    return item


def issue(row):
    from features.moboreels_library import macro_client
    existing = receipt(row)
    if existing:
        return existing
    actor = macro_client.resolve_actor(row['user_id'],row['tenant_key'])
    require(all(str(actor[k])==row[k] for k in ('user_id','tenant_key')),'publisher changed')
    marker = BACKUP/(str(row['queue'])+'.requested')
    # Leave unknown outcomes for read-only reconciliation. Do not repeat a remote write.
    with marker.open('x') as f:
        f.write(row['task_id'])
    result = macro_client.resolve_m_url(actor,**{k:row[k] for k in BIND if k not in ('user_id','tenant_key')})
    saved = receipt(row)
    require(saved and result['short_url']==saved['short_url'],'vendor readback')
    return saved


def project(db, row, item, mode):
    path, key = row['path'], row['identity']
    src, site = locate(path)
    source, sha = read_original(src,site)
    target = item['short_url']
    require(sha==row['source_sha'] and key==source.identity, 'source drift')
    dest = PUBLIC/path[1:]
    original = (BACKUP/str(row['queue'])).read_bytes()
    require(original==render(source,row['public'],{}),'backup mismatch')
    corrected = render(source,row['public'],{key:target})
    with db:
        db.execute('BEGIN IMMEDIATE')
        route = mobo_routes(db).get(key)
        require(route in (None,target),'unexpected prior route')
        stored = db.execute("SELECT body_sha FROM paths JOIN links USING(identity) WHERE path=? "
                            "AND identity=? AND source_sha=? AND public=?",
                            (path,key,sha,row['public'])).fetchone()
        require(stored and stored[0]==digest(corrected if route else original),'mapping drift')
        current = dest.read_bytes()
        require(current in (original,corrected),'public file drift')
        if mode=='verify':
            require(current==corrected and route==target,'route not active')
            return
        if mode=='rollback':
            db.execute('DELETE FROM meta WHERE key=?',('mobo:'+key,))
            body = original
        else:
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('mobo:'+key,target))
            body = corrected
        db.execute('UPDATE paths SET body_sha=? WHERE path=?',(digest(body),path))
        if current!=body:
            stat = dest.stat()
            with tempfile.NamedTemporaryFile(dir=dest.parent,prefix='.route-',delete=False) as f:
                f.write(body)
                os.fchown(f.fileno(),stat.st_uid,stat.st_gid)
                os.fchmod(f.fileno(),stat.st_mode & 0o777)
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name,dest)
    require(dest.read_bytes()==body,'readback')


def run(mode):
    sys.path.insert(0,'/opt/x-post-automation/current')
    if mode=='prepare':
        return prepare({str(r['id']):r for r in json.load(sys.stdin)})
    cases = json.loads((BACKUP/'cases.json').read_text())
    done, errors = [], []
    with closing(connect()) as db:
        for row in cases:
            try:
                item = issue(row) if mode=='issue' else receipt(row)
                require(item is not None,'receipt missing')
                if mode in ('apply','verify','rollback'):
                    project(db,row,item,mode)
                done.append(dict(row,short_url=item['short_url'],promotion=item['promotion_request_id'],
                                 host=urlsplit(item['target_url']).hostname))
                print(row['queue'],mode,'ok',flush=True)
            except Exception as exc:
                reason = str(exc) if isinstance(exc,ValueError) else type(exc).__name__
                errors.append((row['queue'],reason))
                print(row['queue'],mode,'failed',reason,flush=True)
    save(BACKUP/(mode+'.json'),json.dumps(dict(done=done,errors=errors),ensure_ascii=False).encode())
    print(mode,len(done),'distinct',len({r['short_url'] for r in done}),'errors',len(errors))
    require(not errors and len(done)==len({r['short_url'] for r in done}),'see private audit')


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=['prepare','issue','apply','verify','rollback'])
    run(parser.parse_args().mode)
