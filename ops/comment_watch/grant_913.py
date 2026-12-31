"""One-off additive moderation grant. No posting, messaging, ad or admin tasks requested."""
import hashlib,json,os,sys,time,subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
import requests
from engine import BASE,env,source,atomic
from facebook import FIELDS,inventory
import fb_scope
from fb_targets import TARGETS

ROOT=BASE/'ops'/'fb-913-20261221'
BM='163392938074395'
USER='122149606988021303'
SNAPSHOT='2c39f6aad6780d6f887523ec31b0f75f62708b2d8b960d121a738b168387367e'
RECEIPTS=ROOT/'receipts'
class Failure(Exception):pass

def require(ok,why):
    if not ok:raise Failure(why)

def ts():return int(time.time())
def read(path):return json.loads(path.read_text())
def scope():
    raw=(ROOT/'scope.json').read_bytes()
    require(hashlib.sha256(raw).hexdigest()==SNAPSHOT,'scope_changed')
    s=json.loads(raw)
    require(s['user']==USER and s['operator']=='913' and len(set(s['pages']))==1878,'scope_invalid')
    return set(s['pages'])

def fetch(disabled=None,rotate=False,actors=None,writer_ids=()):
    require(env["FB_AUTO_MYSQL_HOST"]=="101.32.56.53" and env["FB_AUTO_MYSQL_PORT"]=="63350","source")
    q="""SET SESSION MAX_EXECUTION_TIME=8000;START TRANSACTION READ ONLY;SELECT @@read_only;
    SELECT id,user_id,facebookUserID,HEX(accessToken) FROM kunlunads_dev.ads_facebook_info
    WHERE id IN (1,76,379) AND trim(accessToken)<>'';"""
    if rotate:
        targets=[TARGETS[a] for a in (actors or TARGETS)]
        require(all(k.isdecimal() for k in writer_ids),'writer_id')
        auth_ids=sorted({'1','76'}|{t.info for t in targets}|set(writer_ids))
        q=q.replace("IN (1,76,379)","IN ("+",".join(auth_ids)+")")
        ids=",".join("'"+t.graph+"'" for t in targets)
        if writer_ids:
            ids="SELECT facebookUserID FROM kunlunads_dev.ads_facebook_info WHERE facebookUserID IN ("+ids+") OR id IN ("+",".join(writer_ids)+")"
        q+="SELECT DISTINCT 'disabled',page_id,fb_user_id,0 FROM kunlunads_dev.ads_facebook_page_post WHERE fb_user_id IN ("+ids+") AND status=1;"
    elif disabled is not None:
        q+="SELECT DISTINCT 'disabled',page_id,0,0 FROM kunlunads_dev.ads_facebook_page_post WHERE fb_user_id='"+USER+"' AND status=1;"
    q+="COMMIT;"
    p=subprocess.run(['/usr/bin/mysql','--protocol=tcp','-h',env['FB_AUTO_MYSQL_HOST'],'-P','63350','-u',
        env['FB_AUTO_MYSQL_USER'],'-N','-B','--connect-timeout=5'],input=q.encode(),capture_output=True,
        env={'MYSQL_PWD':env['FB_AUTO_MYSQL_PASSWORD']},timeout=45)
    rows=p.stdout.decode().splitlines()
    require(not p.returncode and rows[:1]==['1'],'readonly_source')
    credentials={}
    for line in rows[1:]:
        k,u,fb,h=line.split('\t')
        if k=='disabled' and disabled is not None:
            disabled.add((fb,u) if rotate else u)
        else:credentials[k]=(u,fb,bytes.fromhex(h).decode())
    if not rotate:
        require(credentials['379'][:2]==('913',USER) and len({credentials[k][1] for k in ('1','76','379')})==3,'identity')
    return credentials

class Graph:
    def __init__(self,token):
        self.c=requests.Session()
        self.c.trust_env=False
        self.c.headers['Authorization']='Bearer '+token

    def api(self,path,method='GET',**kw):
        try:
            response=self.c.request(method,'https://graph.facebook.com/v26.0/'+path,
              allow_redirects=False,timeout=(5,28),**({'params':kw} if method=='GET' else {'data':kw}))
            j=response.json()
            require(isinstance(j,dict),'invalid_response')
        except (ValueError,requests.RequestException) as exc:
            raise Failure('transport_'+type(exc).__name__) from None
        if not response.ok or j.get('error'):
            e=j.get('error') or {}
            code=e.get('code',0);sub=e.get('error_subcode',0)
            if method=='POST' and response.status_code>=500:raise Failure('unknown_http')
            failure=Failure('graph_%s_%s_%s'%(response.status_code,code,sub))
            failure.origin=getattr(self,'origin',None)
            delay=response.headers.get('Retry-After','').strip()
            if delay.isdecimal():failure.retry_after=int(delay)
            elif delay:
                try:
                    when=parsedate_to_datetime(delay)
                    if when.tzinfo is not None:failure.retry_after=max(0,int(when.timestamp())-ts())
                except (ValueError,TypeError,OverflowError,OSError):
                    pass  # A malformed header must not obscure the Graph refusal.
            raise failure
        return j

    def pages(self,edge,p):
        j=self.api(edge,fields='id,tasks' if edge.endswith('/assigned_pages') else 'id',
             business=BM,filtering=json.dumps([dict(field='id',operator='EQUAL',value=p)]),limit=2)
        rows=j.get('data')
        require(isinstance(rows,list) and len(rows)<=1 and not j.get('paging',{}).get('next')
                and all(str(r['id'])==p for r in rows),'invalid_readback')
        return rows

    def tasks(self,p,user=USER):
        rows=self.pages(user+'/assigned_pages',p)
        if not rows:return []
        require(isinstance(rows[0].get('tasks'),list) and rows[0]['tasks'],'unknown_existing_tasks')
        return sorted(set(rows[0]['tasks']))

def validate(row):
    key,(user,uid,token)=row
    g=Graph(token)
    require(g.api('me',fields='id')['id']==uid,'wrong_identity')
    if key=='379':
        perms=g.api('me/permissions',limit=200)['data']
        require({'pages_show_list','pages_read_user_content','pages_manage_engagement'}<=
                {v['permission'] for v in perms if v['status']=='granted'},'target_scopes')
    else:
        org=g.api('me/businesses',fields='id,permitted_roles',limit=200)['data']
        require(any(r['id']==BM and 'ADMIN' in r.get('permitted_roles',[]) for r in org),'not_admin')
        members=g.api(BM+'/system_users',fields='id,name,role',limit=300)['data']
        require(any(r['id']==USER and r['name']=='yingliang marketing api' for r in members),'not_member')
    return key,g

def connections(disabled=None):
    with ThreadPoolExecutor(3) as pool:return dict(pool.map(validate,fetch(disabled).items()))

def pair(gs,p,user=USER):
    with ThreadPoolExecutor(2) as pool:
        a,b=pool.map(lambda k:gs[k].tasks(p,user),getattr(gs,'readers',('1','76')))
    require(a==b,'disagreement')
    return a

def page_token(target,p):
    j=target.api(p,fields='id,access_token')
    require(j.get('id')==p and j.get('access_token'),'no_page_token')
    return j['access_token']

def comments(target,p,ids=None):
    # Probe only a live Page post resolved from an AI publishing receipt.
    ids=ids if ids is not None else inventory()[0].get(p)
    require(ids,'no_ai_receipts')
    g=Graph(page_token(target,p))
    try:
        require(g.api('me',fields='id').get('id')==p,'page_mismatch')
        # The grant service uses v26, where multi-ID lookups are unavailable.
        # A single live AI receipt suffices for this check. The worker scans the rest.
        def read(vids,fields):
            vid,=vids
            return {vid:g.api(vid,fields=fields)}
        for vid in ids:
            try:
                posts=fb_scope.post_ids(p,(vid,),read)
                if not posts:continue
                pid=posts[0]
                obj=g.api(pid,fields='id,is_published')
                if obj.get('id')!=pid or obj.get('is_published') is not True:continue
                result=g.api(pid+'/comments',fields=FIELDS,filter='stream',limit=5)
            except Failure as exc:
                if str(exc) in ('graph_400_100_33','graph_400_33_0'):continue
                raise
            items=result.get('data')
            require(isinstance(items,list),'no_comment_response')
            return dict(posts=1,comments=len(items),with_text=sum(bool(x.get('message')) for x in items),
                can_hide=sum(x.get('can_hide') is True for x in items),read_ok=True)
        raise Failure('no_live_ai_post')
    finally:g.c.close()

def tasks_for(existing):return sorted(set(existing)|{'MODERATE'})

def assign(admin,p,tasks,user=USER):
    require(user in {t.member for t in TARGETS.values()},'wrong_recipient')
    return admin.api(p+'/assigned_users','POST',business=BM,user=user,tasks=','.join(tasks)).get('success') is True

def verify(gs,p,receipt,path):
    tasks=pair(gs,p)
    receipt['observed']=tasks
    receipt['verified_at']=ts()
    receipt['confirmed']=set(receipt['desired'])<=set(tasks)
    atomic(path,receipt)
    if receipt['confirmed']:
        try:
            receipt['probe']=comments(gs['379'],p)
        except Failure as e:
            receipt['probe']={'read_ok':False,'error':str(e)}
        atomic(path,receipt)
    return receipt

def current(d,p):
    row=d.execute('select status from accounts where id=?',(p,)).fetchone()
    return bool(row and row[0]=='missing_pages_read_user_content')

def one(gs,p,d,live,allowed,dry,*,preferred=None,send=None):
    require(p in allowed and p in live,'out_of_scope')
    path=RECEIPTS/(p+'.json')
    if path.exists():
        return verify(gs,p,read(path),path)
    require(current(d,p),'status_changed')
    kinds=[preferred] if preferred else ('owned_pages','client_pages')
    kind=next((k for k in kinds if gs['1'].pages(BM+'/'+k,p)),None)
    require(kind,'not_in_business')
    before=pair(gs,p)
    desired=tasks_for(before)
    entry=dict(page=p,business=BM,system_user=USER,source=kind,at=ts(),before=before,desired=desired,
               result='existing' if desired==before else 'intent')
    if dry:return entry
    require(not (ROOT/'schedule.json').exists(),'scheduled_queue')
    require(not (ROOT/'restriction.json').exists() and not (ROOT/'pause').exists(),'paused')
    require(current(d,p),'status_changed')
    atomic(path,entry)
    if desired!=before:
        try:entry['result']='accepted' if (send or assign)(gs['1'],p,desired) else 'unknown'
        except Failure as e:entry['result']=str(e)
        atomic(path,entry)
        time.sleep(1)
    return verify(gs,p,entry,path)

def lock():
    import fcntl
    os.umask(0o077)
    f=open(BASE.parent/'meta-bm-authorization'/('bm_'+BM+'.lock'),'a')
    fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
    RECEIPTS.mkdir(exist_ok=True,mode=0o700)
    return f

if __name__=='__main__':
    try:
        require(sys.argv[1] in ('dry','apply'),'command')
        with lock(),source(BASE/'fb'/'events.sqlite3') as db:
            print(json.dumps(one(connections(),sys.argv[2],db,inventory()[0],scope(),sys.argv[1]=='dry')))
    except Failure as e:print('stopped',str(e));sys.exit(1)
    except Exception as e:print('stopped',type(e).__name__);sys.exit(1)
