"""Local-only catalog, copy and link preparation. No platform publication API."""
from contextlib import closing
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import pwd
import signal
import socket
import socketserver
import sqlite3
import struct
import threading


from ai_video_editing.runtime import Fault, check, packed, owner
from ai_video_editing.catalog import Catalog
from clip_batches.server import platform
from clip_batches.store import Store, TZ
from clip_batches.sources import Sources
from clip_batches.recut_publish import read
from clip_batches import netshort_social as ns, netshort_redirect as redirect
from clip_batches import netshort, netshort_copy as copy
from maiya_client import SOCKET

STATE = Path('/mnt/data-disk/clip-batches/state')
AUTO = Path('/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3')
STORE=Store.__new__(Store)  # Open existing ledgers only, never perform startup recovery.
STORE.path=STATE/'batches.sqlite3'
STORE.sources=Sources(Catalog(platform))
LOCKS=[threading.Lock() for _ in range(64)]


def actor_for(q):
    uid,tenant=q.get('uid'),q.get('tenant')
    if q.get('template') and q['lane']=='x':
        rows=read(AUTO,"SELECT created_by_user_id uid,created_by_tenant_key tenant FROM x_auto_template WHERE id=?",
                  (q['template'],))
        check(len(rows)==1,'owner','X 模板不存在')
        uid,tenant=rows[0]['uid'],rows[0]['tenant']
    check(uid,'actor','麦芽模板缺少创建者')
    rows=read(platform.JOB_DB_PATH,"SELECT tenant_key,user_id FROM drama_admin_user WHERE user_id=? AND status='active'",(uid,))
    rows=[r for r in rows if not tenant or r['tenant_key']==tenant]
    check(len(rows)==1,'owner','请核对模板创建者和租户')
    user=ns.targets.check_access(platform,rows[0],q['lane'])
    user['netshort_library']=True
    STORE.sources.product(user,3731)
    return user


def catalog(language='', mid='', actor=None):
    with STORE.db() as db:
        rows=[dict(r) for r in db.execute("""SELECT b.*,m.snapshot,m.version FROM netshort_material_binding b
              JOIN ai_youtube_final_material m ON m.task_id=b.task_id
              WHERE (?='' OR b.language=?) AND (?='' OR b.material_id=?)
              ORDER BY CAST(b.material_id AS INTEGER) DESC""",(language,language,mid,mid))]
    if actor:
        rows=[r for r in rows if r['owner']==owner(actor) or
              (actor['admin'] and json.loads(r['owner'])[0]==actor['tenant_key'])]
    result=[]
    lib=netshort.library()
    with closing(sqlite3.connect(lib.path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        for start in range(0,len(rows),200):
            page=rows[start:start+200]
            ids=[r['material_id'] for r in page if r['material_id'].isdecimal()]
            if not ids:
                continue
            present=STORE.sources.db.query("""SELECT JSON_OBJECT('id',CAST(id AS CHAR),'sig',content_sign,
              'url',url,'lang',language,'cid',COALESCE(data_source_id,''),'at',FLOOR(UNIX_TIMESTAMP(created_at)))
              FROM """+STORE.sources.db.database+""".ads_custom_source WHERE type=2 AND is_delete=0
              AND product='麦芽社媒素材' AND id IN ("""+','.join(ids)+')')
            live={p['id']:p for p in present}
            for row in page:
                try:
                    item=dict(json.loads(row['snapshot']),version=row['version'])
                    material=row['material_id']
                    req=item['request']
                    current=live.get(material)
                    if (not current or current['url']!=req['url'] or current['sig']!=req['content_sign']
                            or str(current['cid']) not in ('',row['short_play_id'])
                            or not netshort.binding_matches(dict(item,sha256=row['sha256'],task_id=row['task_id']))):
                        continue
                    raw=db.execute("SELECT data FROM catalog WHERE status=1 AND story_id=?",(row['short_play_id'],)).fetchone()
                    if not raw:
                        continue
                    data=json.loads(raw[0])
                    info=netshort.project(data)
                    if not info or (info['cid'],info['language'],info['series_code'])!=(
                            row['short_play_id'],row['language'],row['series_code']):
                        continue
                    published=data.get('publishTime')
                    stamp=int(datetime.fromisoformat(published).replace(tzinfo=TZ).timestamp()) if published else 0
                    result.append(dict(info,material_id=material,task=row['task_id'],url=req['url'],name=req['name'],
                        duration_ms=row['duration_ms'],sha256=row['sha256'],size=item['size'],width=item['width'],height=item['height'],version=item['version'],
                        uploaded=int(current['at']),published=stamp))
                except (TypeError,ValueError,KeyError,Fault):
                    logging.warning('invalid NetShort material %s',row['material_id'])
    return result


def official(actor, payload):
    # Same service logic, owner identity, request IDs and transaction as /api/netshort/links.
    # The daemon imports the CPS package from its deployed version. Never initialize its sync worker.
    from netshort.service import Service, Store as LinkStore
    lib=netshort.library()
    service=Service.__new__(Service)
    service.store=LinkStore(lib.path,existing=True)
    service.configured=True
    service.channels=ns.channels()
    service.provider=lib.provider
    user=dict(actor,is_admin=bool(actor['admin']))
    result=service.handle(user,'links',{},payload)
    check(all(str(result.get(k,''))==str(v) for k,v in payload.items()),'mismatch','请核对麦芽原请求身份')
    check(result.get('state')=='succeeded' and result.get('linkId')
          and redirect.safe_target(result.get('shortLinkUrl')),'link','麦芽短链未成功，请核对原建链回执')
    return dict(id=str(result['linkId']),url=result['shortLinkUrl'],request=payload['requestId'])


def destination(actor, media, q):
    lane=q['lane']
    target=q['target']
    check(target,'destination','缺少麦芽目标账号')
    if lane=='x':
        rows=read('/var/lib/x-post-automation/accounts.sqlite3',"""SELECT x_user_id,username FROM x_authorized_account
             WHERE id=? AND owner_tenant_key=? AND status='active' AND publish_approved=1
             AND coalesce(deleted_at,'')=''""",(target,actor['tenant_key']))
        check(len(rows)==1 and rows[0]['x_user_id'],'x','X 账号已不可用')
        return dict(id=target,external=str(rows[0]['x_user_id']),name='@'+rows[0]['username'])
    if lane=='fb':
        pages=ns.targets.fb_targets(STORE.sources,actor,media)['items']
        page=next((d for d in pages if d['id']==target and d['group_id']==q['group']),None)
        check(page,'fb','主页授权、语种或 Page 池已变化')
        return page
    # Only the native YouTube workflow (root peer) can supply a validated channel.
    check(q.get('external') and q.get('language')==media['language'],'youtube','请核对频道语种')
    return dict(id=target,external=q['external'],name=q.get('name',''),comment=bool(q.get('comment')))


def generate(actor, media, dest, lane, op):
    # Keep automation snapshots separate from editable drafts. Reuse matching linked
    # copy only for the same creator, exact material and external account.
    channels=ns.channels()
    check(len(channels)==1,'channel','请核对麦芽自动推广渠道配置')
    payload=ns.parameters(media,lane,dest,channels[0])
    who=owner(actor)
    key=packed([who,payload['requestId'],op])
    with closing(sqlite3.connect(STATE/'netshort-auto.sqlite3',timeout=8)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS prepared(k TEXT PRIMARY KEY,creator TEXT,cid TEXT,
            lane TEXT,external TEXT,fields TEXT,origin TEXT,created TEXT)""")
        prev=db.execute('SELECT fields,origin FROM prepared WHERE k=?',(key,)).fetchone()
        if prev:
            fields,origin=json.loads(prev[0]),prev[1]
        else:
            drafts=ns.saved(STORE,actor,media,lane)
            edited=next((d for d in drafts if (d.get('link') or {}).get('request')==payload['requestId']
                       and d['target']['external']==dest['external'] and (lane!='youtube'
                       or bool(d['target'].get('comment'))==dest['comment'])),None)
            if edited:
                fields,origin=edited['fields'],'draft'
            else:
                history=[json.loads(r[0]) for r in db.execute("""SELECT fields FROM prepared WHERE
                       creator=? AND cid=? AND lane=? ORDER BY rowid DESC LIMIT 50""",(who,media['cid'],lane))]
                texts=[r.get('body') or r.get('title','') for r in history]
                if lane=='x':
                    with STORE.db() as c:
                        texts+=ns.previous_x(c,actor,media,'')
                source=dict(media,moments=ns.netshort_evidence.read(STORE,media))
                fields,_=copy.generate(ns.model_json,source,lane,dest,texts)
                origin='ai'
            db.execute('INSERT INTO prepared VALUES (?,?,?,?,?,?,?,?)',
                       (key,who,media['cid'],lane,dest['external'],packed(fields),origin,ns.now()))
    fields=copy.validate(lane,fields,dest)
    receipt=official(actor,payload)
    link=redirect.bind(STORE,who,media,lane,dest['external'],receipt)
    body=ns.compose(media,lane,dest,fields,'',link)
    return dict(body,short_url=link['url'],target_url=receipt['url'],origin=origin)


def dispatch(q):
    lane,act=q['lane'],q['action']
    if act=='catalog':
        return catalog(q.get('language',''),actor=actor_for(q))
    if act=='detail':
        rows=catalog(mid=q['mid'])
        check(len(rows)==1,'missing','麦芽正式素材或上架剧目已变化')
        return rows[0]
    check(act in ('prepare','check'),'action','不支持的动作')
    actor=actor_for(q)
    with STORE.db() as c:
        rows=c.execute("SELECT task_id FROM netshort_material_binding WHERE material_id=?",(q['mid'],)).fetchall()
    check(len(rows)==1,'binding','麦芽成片关联已变化')
    media=ns.material(STORE,actor,rows[0][0])
    check(media['cid']==q['cid'] and media['material_id']==q['mid'] and media['url']==q['url'],
          'source','麦芽素材与原剧身份变化')
    if act=='check':
        return dict(sha256=media['sha256'])
    dest=destination(actor,media,q)
    with LOCKS[hash((owner(actor),lane,media['cid'] if lane=='x' else dest['external']))%len(LOCKS)]:
        return generate(actor,media,dest,lane,q['operation'])


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            _,uid,_=struct.unpack('3i',self.request.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
            peer=pwd.getpwuid(uid).pw_name
            lanes={'root':ns.LANES,'x-post-daily':('x',),'x-post-automation':('x',),'fb-auto-post':('fb',)}
            check(peer in lanes,'peer','无权访问该服务')
            self.connection.settimeout(8)
            data=json.loads(self.rfile.readline(16384))
            check(data['lane'] in lanes[peer],'peer','无权访问该平台')
            reply=dict(ok=True,result=dispatch(data))
        except Fault as exc:
            reply=dict(ok=False,message=exc.message)
        except Exception as exc:
            logging.error('maiya prepare %s at %s',type(exc).__name__,
                          [(Path(x.filename).name,x.lineno) for x in __import__('traceback').extract_tb(exc.__traceback__)])
            reply=dict(ok=False,message='麦芽素材或文案准备失败，请核对原任务记录')
        self.wfile.write((packed(reply)+'\n').encode())


if __name__=='__main__':
    class Server(socketserver.ThreadingUnixStreamServer):
        request_queue_size=96
        daemon_threads=False
    Path(SOCKET).unlink(missing_ok=True)
    with Server(SOCKET,Handler) as service:
        os.chmod(SOCKET,0o666)  # SO_PEERCRED enforces the native service account and lane.
        signal.signal(signal.SIGTERM,lambda *_: threading.Thread(target=service.shutdown).start())
        service.serve_forever()
