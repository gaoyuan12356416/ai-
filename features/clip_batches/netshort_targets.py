"""Destination discovery only. No target is reserved or sent to a publisher."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from contextlib import closing
from http.client import HTTPConnection

from ai_video_editing.runtime import check, Fault, owner, packed
from http.client import HTTPException
from .recut_publish import actor_for, read


def local_api(cookie, path, payload=None):
    # Use the original session and the owning service's ACL and link ledger.
    routes = {'/api/netshort/links': (19091, 'POST'),
              '/api/youtube-auto-publish/channels': (8787, 'GET')}
    port, method = routes[path]
    check(cookie, 'auth', '请登录后台后操作', 401)
    headers={'Cookie':cookie, 'Origin':'https://ai.yingliangads.com', 'Content-Type':'application/json'}
    try:
        with closing(HTTPConnection('127.0.0.1', port, timeout=45)) as http:
            http.request(method,path,body=packed(payload).encode() if payload is not None else None,
                         headers=headers)
            response=http.getresponse()
            obj=json.loads(response.read())
            check(response.status==200 and isinstance(obj,dict), 'provider',
                  '请检查登录权限、渠道配置或原请求记录', 403 if response.status==403 else 503)
            return obj
    except (OSError,ValueError,HTTPException):
        raise Fault('readback','服务未返回结果，请核对原请求',503) from None


def check_access(app, actor, lane):
    check(lane in ('x','fb','youtube'), 'lane','请选择 X、Facebook 或 YouTube')
    user=actor_for(app,owner(actor),lane if lane!='youtube' else '')
    check(app.has_module_permission(user,'netshort_library'),'library','没有麦芽剧库权限',403)
    if lane=='youtube':
        check(app.has_module_permission(user,'youtube_auto_publish') and app.navigation_item_access(
            user,'youtubeAutoPublish',app.load_navigation_config()).get('allowed'),
            'access','没有 YouTube 发布权限',403)
    return user


def x_targets(user, media):
    pid=subprocess.check_output(['systemctl','show','x-tag-auto','-p','MainPID','--value'],
                                text=True,timeout=6).strip()
    check(pid.isdigit() and int(pid)>0,'x_status','X 画像服务不可用',503)
    proc=Path('/proc')/pid
    root=(proc/'cwd').resolve(strict=True)
    env=dict(PATH=os.defpath,LANG='C.UTF-8',PYTHONPATH=str(root))
    for line in (proc/'environ').read_bytes().decode('utf8','ignore').split(chr(0)):
        k,_,v=line.partition('=')
        if k in ('X_POST_AUTOMATION_INTERNAL_URL','X_AUTO_POST_INTERNAL_TOKEN','X_POST_AUTO_INTERNAL_TOKEN'):
            env[k]=v
    ids=read('/var/lib/x-post-automation/accounts.sqlite3',"""SELECT id FROM x_authorized_account
             WHERE owner_tenant_key=? AND status='active' AND publish_approved=1
             AND coalesce(deleted_at,'')=''""",(user['tenant_key'],))
    request=dict(language=media['language'],ms=media['duration_ms'],material_id=media['material_id'],
                 tags=media['tags'],allowed=[str(v['id']) for v in ids])
    job=subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('netshort_x.py'))],
        cwd=root,env=env,input=packed(request),text=True,capture_output=True,timeout=90)
    check(job.returncode==0,'x_read','X 账号或画像暂不可用，请稍后再试',503)
    return json.loads(job.stdout)


def fb_targets(sources, user, media):
    scope=sources.cat.platform.fb_auto_post_actor_scope(user)
    condition=''
    if not scope['is_admin']:
        ident=str(scope['owner_user_id'])
        check(re.fullmatch('[1-9][0-9]*',ident),'fb_scope','请先关联 Page 池负责人',403)
        condition=' AND g.user_id='+ident
    lang=media['language']
    check(re.fullmatch('[a-z]{2,3}(-[a-z]{2})?',lang),'language','语种无效')
    codes={'ja':"'ja','jp'",'ko':"'ko','kr'",'zh-tw':"'zh-tw','zh-hant'",
           'zh-cn':"'zh-cn','zh-hans'"}.get(lang, "'"+lang+"'")
    schema=sources.db.database
    # Same group, deletion, language and local authorization tests as PagePoolRepository.
    rows=sources.db.query(f"""SELECT JSON_OBJECT(
       'id',CAST(i.page_id AS CHAR),'external',CAST(i.page_id AS CHAR),
       'group_id',CAST(g.id AS CHAR),'group_name',COALESCE(g.name,''),
       'name',COALESCE(NULLIF(MAX(TRIM(p.page_name)),''),CAST(i.page_id AS CHAR)),
       'timezone',COALESCE(MAX(i.timezone),''),'reason','同语种 · 主页授权记录可用')
       FROM {schema}.ads_facebook_page_group g
       JOIN {schema}.ads_facebook_page_group_ins i ON i.group_id=g.id
       JOIN {schema}.ads_facebook_page_post p ON p.page_id=i.page_id AND p.status<>1
             AND TRIM(p.page_access_token)<>''
       WHERE g.is_delete=0 AND g.type IN (0,1) AND i.deleted_at=0 AND TRIM(i.page_id)<>''
         AND LOWER(REPLACE(TRIM(i.language),'_','-')) IN ({codes}){condition}
       GROUP BY g.id,g.name,i.page_id ORDER BY g.id,i.page_id""")
    return dict(items=rows,labels=[])


def youtube_targets(app, user, media, cookie):
    # The authenticated picker handles removed channels, current OAuth state and thumbnail bans.
    if cookie:
        result=local_api(cookie,'/api/youtube-auto-publish/channels')
        channels=result.get('channels',[])
        items=[dict(id=str(v['id']),external=str(v['channel_id']),name=v.get('name') or v['channel_id'],
                    comment=bool(v.get('comment_eligible')),reason='同语种 · 频道授权已核验')
               for v in channels if v.get('language')==media['language'] and v.get('eligible') is True]
        return dict(items=items,labels=[],checking=bool(result.get('checking') or
                    any(v.get('auth_status')=='checking' for v in channels)))
    raise Fault('auth','请通过后台登录态核验 YouTube 频道',401)


def discover(sources, actor, media, lane, cookie):
    app=sources.cat.platform
    user=check_access(app,actor,lane)
    if lane=='x':
        return x_targets(user,media)
    if lane=='fb':
        return fb_targets(sources,user,media)
    return youtube_targets(app,user,media,cookie)
