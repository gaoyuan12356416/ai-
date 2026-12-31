"""Bridge to each existing publisher. Submission is distinct from a verified post."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from . import dw_clip_pool

from ai_video_editing.runtime import check

ROOT = Path('/mnt/data-disk')
DB = {'fb': ROOT/'fb-auto-post-publisher/fb-auto-post.sqlite3',
      'tt': ROOT/'tt-auto-post-publisher/tt-auto-post.sqlite3',
      'x': ROOT/'x-tag-publisher/auto/x-auto-post.sqlite3'}
SUB = ROOT/'x-tag-publisher/submissions/queue.sqlite3'
NAV = {'fb':'fbAutoPublishTemplates','tt':'ttAutoPublishTemplates','x':'xTagAutoPublishTemplates'}


def read(path, sql, params=()):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, timeout=5)) as db:
        db.row_factory=sqlite3.Row
        return [dict(r) for r in db.execute(sql, params)]


def actor_for(platform, who, lane=''):
    tenant, uid=json.loads(who)
    rows=read(platform.JOB_DB_PATH, """SELECT user_id,tenant_key,name,email,role,status,permissions_json
              FROM drama_admin_user WHERE user_id=? AND tenant_key=?""",(uid,tenant))
    check(len(rows)==1 and rows[0]['status']=='active','owner','模板负责人不可用',403)
    a=rows[0]
    a['permissions']=platform.normalize_user_permissions(json.loads(a.pop('permissions_json') or '{}'), a['role'])
    a['admin']=platform.session_is_admin(a)
    check(platform.has_module_permission(a,'video_editing'),'owner','缺少剪辑权限',403)
    if lane:
        check(lane in NAV and platform.navigation_item_access(
            a,NAV[lane],platform.load_navigation_config()).get('allowed'),'access','没有此平台的自动发布模板权限',403)
        if lane=='x':
            check(platform.has_module_permission(a,'x_accounts'),'access','没有 X 账号权限',403)
    return a


def public_actor(a):
    return {k:a.get(k,'') for k in ('user_id','tenant_key','name','email','admin')}


def product_options(product):
    if product==3214:
        return {}
    return {'mobo':True} if product==3642 else {'product':product}


def templates(platform, who, lane, *, mobo=False, product=3214):
    from .automation import PRODUCTS, lanes
    if mobo:
        product=3642
    check(product in PRODUCTS and lane in lanes(product),'recut_channel','此产品不支持所选发布平台')
    mobo=product in (2373,3360,3642)
    check(lane in DB,'recut_channel','请选择 FB、TT 或 X')
    a=actor_for(platform,who,lane)
    args=()
    if lane=='fb':
        scope=platform.fb_auto_post_actor_scope(a)
        status="t.status='enabled'"
        where="t.status!='deleted'"
        if not scope['is_admin']:
            where+=" AND t.owner_user_id=?"
            args=(scope['owner_user_id'],)
    elif lane=='x':
        status='t.enabled'
        where="coalesce(t.deleted_at_utc,'')='' AND t.created_by_tenant_key=?"
        args=(a['tenant_key'],)
    else:
        status='t.enabled'
        where='1=1'
    result=[]
    for r in read(DB[lane],f"""select t.id,t.name,t.current_version version,{status} active,v.config_json
        from {lane}_auto_template t join {lane}_auto_template_version v
        on t.id=v.template_id and t.current_version=v.version where {where} order by t.id""",args):
        cfg=json.loads(r.pop('config_json'))
        products = {str(p).casefold() for p in cfg.get('material_products',
                    [cfg.get('material_product') or cfg.get('product') or 'Dramawave'])}
        if PRODUCTS[product].casefold() not in products:
            continue
        # X resolves {{url}} from the material product. Only Facebook uses
        # a dedicated Mobo macro. Do not treat the X link as a DramaWave URL.
        incompatible = '{{url}}' if mobo and lane == 'fb' else '{{m_url}}'
        if any(incompatible in str(cfg.get(k,'')) for k in ('message_template','body_template','caption_template')):
            continue
        rule=cfg.get('material_rule') or {}
        limits=[]
        for k, name in [('spend_min','消耗'),('roas_min','ROAS'),('x_revenue_min','收入'),
                        ('x_likes_min','点赞'),('x_views_min','播放'),('x_shares_min','分享'),('x_comments_min','评论')]:
            if rule.get(k) not in (None,'',0,'0'):
                limits.append(name+' ≥ '+str(rule[k]))
        if rule.get('social_top_percent'):
            top=rule['social_top_percent']
            percent=top.get('percent') if isinstance(top, dict) else top
            limits.append('社媒排名前 '+str(percent)+'%')
        r.update(id=str(r['id']), active=bool(r['active']), limits=limits,
                 minimum=rule.get('duration_min_seconds'),maximum=rule.get('duration_max_seconds'))
        if lane=='fb':
            r.update(capacity=int(cfg.get('max_pages_per_material') or 0))
        if lane=='x':
            r.update(accounts=len(set(map(str,cfg['account_ids']))),
                     capacity=int(cfg.get('batch_material_account_limit',1)),
                     metric_days=int(cfg.get('metric_window_days',7)))
        result.append(r)
    return result


def resolve(platform, who, cfg):
    p=cfg['recut']
    options = product_options(cfg.get('product_id',3214))
    t=next((t for t in templates(platform,who,p['channel'], **options) if t['id']==p['template']),None)
    check(t,'destination','当前发布模板已删除、产品不符或无权使用',409)
    if p.get('source')=='romance_catalog':
        check(t.get('capacity')==1, 'capacity', '自动亲密戏单条素材在各平台限一个账号', 409)
    check((cfg.get('edit_mode')=='parent_v1' or not t['minimum'] or cfg['max_seconds'] is None
           or int(t['minimum'])<=cfg['max_seconds']) and
          (not t['maximum'] or int(t['maximum'])>=(cfg['min_seconds'] or 0)),
          'duration','制作时长与发布模板没有交集，请调整时长或目标模板',409)
    return t


def transport(lane):
    # The same loopback client configuration as the authenticated admin gateway.
    pid=subprocess.check_output(['systemctl','show','drama-material-api','-p','MainPID','--value'],
                                text=True,timeout=10).strip()
    check(pid.isdigit() and int(pid)>0,'api','发布网关未就绪',503)
    prefix=lane.upper()+'_AUTO_POST_'
    pairs=(Path('/proc')/pid/'environ').read_bytes().decode('utf8','ignore').split(chr(0))
    return dict(v.split('=',1) for v in pairs if v.startswith(prefix) and '=' in v)


def authorize(lane,tid,uid,version,key,pairs):
    # Write only social IDs and a target digest; publisher accounts cannot create or replace files.
    dest=dw_clip_pool.ROOT
    dest.mkdir(mode=0o711,exist_ok=True)
    obj=dict(pairs=pairs,scope=dw_clip_pool.fingerprint(lane,tid,uid,version,pairs))
    with tempfile.NamedTemporaryFile(dir=dest,delete=False) as temp:
        temp.write(json.dumps(obj,separators=(',',':')).encode())
        temp.flush()
        os.fchmod(temp.fileno(),0o644)
        os.fsync(temp.fileno())
    try:
        os.link(temp.name,dest/key)
    except FileExistsError:
        check(json.loads((dest/key).read_bytes())==obj,'order','已有不同发布目标',409)
    finally:
        os.unlink(temp.name)


def register_durations(store, bid, pairs):
    """Share measured render lengths before several X accounts probe the same new ID.

    A fresh official row can have video_duration=0. Only the verified editor
    receipt can provide its fallback measurement. Never update the catalog.
    """
    expected = {str(m): (cid, proof['language']) for m,cid,proof in pairs}
    with store.db() as db:
        rows = db.execute("""SELECT m.material_id,m.receipt_id,m.sha256,m.snapshot FROM targets t
            JOIN outputs o ON o.target=t.id JOIN ai_youtube_final_material m ON m.task_id=o.id
            WHERE t.batch=? AND m.state='ready' AND o.intake='sent'""",(bid,)).fetchall()
    evidence = []
    for r in rows:
        mid=str(r['material_id'])
        if mid not in expected:
            continue
        snap=json.loads(r['snapshot'])
        request=snap['request']
        if (str(request['app_id'])=='3214' and r['receipt_id'] and r['sha256'] and
            (request['content_id'],snap['drama']['language'])==expected[mid] and
            request.get('url') and snap.get('duration_ms')):
            evidence.append([mid,request['url'],snap['duration_ms']/1000,r['sha256'],r['receipt_id']])
    if not evidence:
        return 0
    program="""import sys,json
from features.material_duration import remember
print(sum(remember(mid,url,seconds,sha=sha,receipt=rid) for mid,url,seconds,sha,rid in json.load(sys.stdin)))"""
    result=subprocess.run([sys.executable,'-B','-c',program],cwd='/opt/x-tag-publisher/current',
        env={'PATH':os.defpath,'LANG':'C.UTF-8'},input=json.dumps(evidence),text=True,
        capture_output=True,timeout=30,check=True)
    return int(result.stdout)


def submit(platform, actor, lane, tid, version, key, pairs):
    ids=[v[0] for v in pairs]
    # DramaWave uses a signed association with product 3214. The Mobo
    # publisher natively resolves exact material IDs under products 2373 and 3642.
    if key.startswith('dwcut_'):
        authorize(lane, tid, actor['user_id'], version, key, pairs)
    payload=dict(expected_version=version,candidate_pool={'kind':'material','ids':ids})
    if lane=='fb':
        from features.fb_auto_posts.client import FB_AUTO_ADMIN_PREFIX, request_admin
        return request_admin("POST",f"{FB_AUTO_ADMIN_PREFIX}/templates/{tid}/run-now",
                             payload=dict(payload,operation_id=key,_actor=platform.fb_auto_post_actor_scope(actor)),
                             environ=transport(lane))
    payload.update(idempotency_key=key,confirmed=True)
    if lane=='tt':
        from features.tt_auto_posts.client import TT_AUTO_ADMIN_PREFIX, request_admin
        return request_admin('POST',f'{TT_AUTO_ADMIN_PREFIX}/templates/{tid}/run-now',
            payload=dict(payload,_actor={k:actor[k] for k in ('user_id','name')}),environ=transport(lane))
    check(lane=='x' and SUB.is_file(),'x_queue','X 投稿队列暂不可用',503)
    # Keep the X gateway's imports isolated from the editing process.
    program="""import sys,json
from features.x_tag_publish.submissions import Submissions
path,tid,payload,actor=json.load(sys.stdin)
r=Submissions(path).accept(tid,payload,actor)
print(json.dumps(r))"""
    env={'PATH':os.environ.get('PATH','/usr/bin:/bin'),'LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1'}
    res=subprocess.run([sys.executable,'-B','-c',program],cwd='/opt/x-tag-publisher/current',
        input=json.dumps([str(SUB),int(tid),payload,public_actor(actor)]),text=True,
        capture_output=True,timeout=30,check=True,env=env)
    return json.loads(res.stdout)


def receipt(lane, tid, key, pairs, who):
    expected=[r[0] for r in pairs]
    tenant,uid=json.loads(who)
    if lane=='fb':
        rows=read(DB[lane],"""select id,status state,run_id,candidate_json,error_code from fb_auto_due_slot
            where template_id=? and slot_key=?""",(tid,'manual:candidate-pool:'+key))
        if not rows:return
        row=rows[0]
        data=json.loads(row['candidate_json'])
        request=data['request']
        check(data['actor']['user_id']==uid and request['operation_id']==key,'receipt','FB 发布身份冲突',409)
    elif lane=='x':
        rows=read(SUB,"select id,state,run_id,owner,tenant,request,message error_code from submission where template_id=? and operation=?",(tid,key))
        if not rows:return
        row=rows[0]
        request=json.loads(row['request'])
        check(row['tenant']==tenant and row['owner']==uid and request['idempotency_key']==key,'receipt','X 发布身份冲突',409)
    else:
        digest=hashlib.sha256(key.encode()).hexdigest()[:32]
        rows=read(DB[lane],"""select id,status state,id run_id,blacklist_snapshot_json,created_by_user_id from tt_auto_run
            where template_id=? and run_key=?""",(tid,'tt-auto:manual:v1:'+digest))
        if not rows:return
        row=rows[0]
        request=json.loads(row['blacklist_snapshot_json'])
        check(row['created_by_user_id']==uid,'receipt','TT 发布身份冲突',409)
    pool=request['candidate_pool']
    check(pool['kind']=='material' and pool['ids']==expected,'receipt','发布回执素材不一致',409)
    run=row['run_id']
    result=dict(plan=row['id'],run=run or '',state=row['state'],published=0,unknown=0,matched=0,
                error=row.get('error_code') or '')
    bindings={}
    if lane=='x' and len(pairs[0])==3:
        bindings={aid:(mid,cid) for mid,cid,details in pairs for aid in details['accounts']}
        result['targets']=len(bindings)
    if not run:
        return result
    if bindings:
        tasks_by_account=read(DB['x'],"""select account_id,material_id,content_id,status,unknown_outcome
                   from x_auto_task where run_id=? and template_id=?""",(run,tid))
        seen=set()
        for task in tasks_by_account:
            aid=str(task['account_id'])
            if (aid in seen or aid not in bindings or (task['material_id'] and
                    (str(task['material_id']),task['content_id'])!=bindings[aid])):
                return dict(result,unknown=1,state='attention_required',error='频道与指定成片不一致，需核对原任务')
            seen.add(aid)
        result['skipped']=sum(t['status'] in ('skipped','no_candidate','failed','canceled','cancelled') for t in tasks_by_account)
    k=lane
    table=k+'_auto_task'
    post='graph_post_id' if k=='fb' else 'publish_id'
    clauses=' OR (t.status=\'unknown\')'
    cond=f"t.status='published' AND coalesce(t.{post},'')<>'' AND t.unknown_outcome=0"
    if k=='tt':
        cond+=" AND coalesce(t.published_at_utc,'')<>''"
    if k=='fb':
        cond+=" AND EXISTS(SELECT 1 FROM fb_auto_publish_ledger l WHERE l.task_id=t.id AND l.page_id=t.page_id AND l.material_id=t.material_id AND l.status='published' AND l.unknown_outcome=0 AND l.graph_post_id=t.graph_post_id)"
    counts=read(DB[k],f"""select count(distinct case when {cond} then t.{post} end) published,
        count(distinct t.material_id) matched, count(case when t.unknown_outcome=1 {clauses} then 1 end) unknown
        from {table} t where t.run_id=? and t.template_id=? and t.material_id in ({','.join('?' for i in expected)})""",
        [run,tid]+expected)[0]
    if k=='x' and counts['published']:
        tasks=read(DB[k],f"""select t.execution_queue_id q,t.execution_log_id l,t.publish_id p,t.material_id m,t.account_id a
             from x_auto_task t where t.run_id=? and t.template_id=? and {cond}
             and t.material_id in ({','.join('?' for i in expected)})""",[run,tid]+expected)
        proof=set()
        for i in range(0,len(tasks),400):
            ids=[r['l'] for r in tasks[i:i+400]]
            ledger=read(ROOT/'x-tag-publisher/posts.sqlite3',f"""select l.queue_id q,l.id l,l.x_post_id p,q.material_id m,q.account_id a
                from x_post_publish_log l join x_post_queue q on l.queue_id=q.id where l.status='published'
                and l.unknown_outcome=0 and l.account_id=q.account_id and l.id in ({','.join('?' for n in ids)})""",ids)
            proof.update(tuple(str(v[k]) for k in 'qlpma') for v in ledger)
        verified=[r for r in tasks if tuple(str(r[k]) for k in 'qlpma') in proof]
        counts['published']=len({r['p'] for r in verified})
        if bindings:
            counts['published_materials']=len({r['m'] for r in verified})
            counts['published_accounts']=sorted({str(r['a']) for r in verified})
    progress=read(DB[k],f"select status from {k}_auto_run where id=? and template_id=?",(run,tid))
    if progress:result['state']=progress[0]['status']
    claimed=read(DB[k],f"""select count(distinct t.{post}) n from {table} t where t.run_id=? and t.template_id=?
          and t.status='published' and t.unknown_outcome=0 and t.material_id in ({','.join('?' for i in expected)})""",
          [run,tid]+expected)[0]['n']
    if bindings:
        counts['unknown'] = max(counts['unknown'],sum(bool(t['unknown_outcome']) or t['status']=='unknown' for t in tasks_by_account))
    counts['unknown']+=max(0,claimed-counts['published'])
    return dict(result,**counts)
