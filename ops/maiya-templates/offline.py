"""Exercise only disposable stores. Block network and publishing before imports."""
import sys
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace as NS
import sqlite3
from contextlib import closing
import socket

def forbidden(*args,**kw):
    raise AssertionError('No live operations allowed in contract tests')

socket.socket.connect=forbidden
socket.socket.connect_ex=forbidden
host=sys.argv[1]
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root/'after'/host))
from features import maiya_client as api
r=json.loads((root/'fixture.json').read_text())
mid,cid,lang=r['material_id'],r['cid'],r['language']
url='https://ai.yingliangads.com/n/TESTONLY00000000'
now=datetime.now(timezone.utc)
actor=dict(tenant_key='test',user_id='test',name='Offline')
def call(lane,action,**data):
    if action=='catalog':
        return [r] if data.get('language',lang)==lang else []
    if action=='detail':
        assert data['mid']==mid
        return r
    assert data['mid']==mid and data['cid']==cid and data['url']==r['url']
    if action=='check':
        return dict(sha256=r['sha256'])
    assert action=='prepare'
    return dict(platform=lane,material_id=mid,content_id=cid,account_id=data['target'],
                external_id=data.get('external',data['target']),short_url=url,link_id='test',
                target_url='https://example.invalid/',origin='ai',
                copy=dict(title=r['title'],description=url+'\nReview',body=url+'\nTest',comment=url if data.get('comment') else ''))

api.call=call
if host=='x':
    from features.x_auto_posts.selector import SelectionRequest,SelectionRules,TwoStageSelector
    from features.x_auto_posts.execution_body import execution_body
    from features.x_posts.selector import DramawaveCandidateSelector
    from features.x_tag_publish.material_catalog import for_request
    from features.x_tag_publish.policy import catalog_labels
    from features.x_auto_posts.validation import _body_template
    assert _body_template(api.X_BODY)==api.X_BODY
    req=SelectionRequest(11,12,13,1,'22',lang,SelectionRules(material_products=[api.PRODUCT]),now)
    fake=NS(seen_material_ids=lambda ids:[],reserved_material_ids=lambda ids:[])
    selector=TwoStageSelector(fake,fake,fake,fake,material_validator=fake)
    s=for_request(selector,req)
    assert s is not selector and for_request(s,req) is s
    rows=s.source.list_drama_rows(language=lang)
    metrics=s.metrics.load(platform=0,metric_dates=[],content_ids=[cid])
    rejected={}
    dramas=s._eligible_dramas(req,rows,metrics,rejected)
    assert len(dramas)==1 and catalog_labels(s.source,dramas),rejected
    mats=s.source.list_material_rows(content_id=cid,language=lang,products=[api.PRODUCT])
    eligible=s._eligible_materials(req,dramas[0],mats,NS(material_data_source_ids=set()),metrics,rejected)
    assert eligible and eligible[0].source.material_id==mid,rejected
    strict=DramawaveCandidateSelector(None)
    strict._pool_material_rows=lambda *a,**k:[dict(product=api.PRODUCT,material_id=mid,material_type=2,material_is_deleted=0,
        content_id='',material_url=r['url'],material_language=lang,material_name=r['name'],video_duration=0)]
    ok,errors=strict.select_auto_template([mid],now.date().isoformat())
    assert not errors and ok[0]['content_id']==cid and ok[0]['source_provider']=='netshort',errors
    assert execution_body('old',ok[0])==api.X_BODY
    assert execution_body('{{url}}',{'source_provider':'moboreels'})=='{{m_url}}'
    print('X selected',mid,ok[0]['source_duration'],len(catalog_labels(s.source,dramas)))
elif host=='pub':
    from features.x_posts import service
    from features.story_copy.bridge import receipt
    from features.story_copy.sources import x_task
    assert service._normalize_post_template(api.X_BODY,'material')==api.X_BODY
    from features.pipeline_dispatch.x_native import XNativeBridge
    import features.x_posts.attribution as attr
    attr.load_frozen=lambda *args:dict(source_owner='test',source_tenant='test')
    def save_log(identity,long_url,short,body,**data):
        assert data['netshort']['origin']=='ai'
        return dict(id=identity,long_url=long_url,short_url=short,post_text=body)
    store=NS(prepare_log=save_log)
    bridge=NS(store=store,r=NS(POST_DB_PATH='test'))
    queue=dict(id=1,body_template=api.X_BODY,manual_run_id=1,material_id=mid,content_id=cid,account_id=22,
               material_url=r['url'])
    log=XNativeBridge._links(bridge,queue,dict(id=5))
    assert log['post_text'].startswith(url) and XNativeBridge._links(bridge,queue,log)==log
    print('X native body and link dispatch OK')
elif host=='f':
    from features.fb_auto_posts import maiya_fb as fb, core,moboreels,validation
    from features.fb_auto_posts.page_caption import candidate_snapshots
    from features.fb_auto_posts.repositories import PagePoolRepository,MaterialRepository
    from features.fb_auto_posts.service import Runtime
    rule=dict(spend_min=None,spend_max=None,roas_min=None,roas_max=None,sort_by='spend',sort_direction='desc')
    template=next(t for t in validation.VIDEO_TEMPLATES if t!='random_overlay')
    raw=dict(name='Test',material_products=[api.PRODUCT],message_template='',group_ids=['1'],video_template=template,
             drama_rule=rule,material_rule=dict(rule,duration_min_seconds=1,duration_max_seconds=14400),
             schedule=dict(mode='fixed',times=['13:00']))
    config=validation.normalize_template_payload(raw)
    assert config['app_id']=='3731' and config['message_template']==api.FB_BODY
    page=NS(page_id='1',language=lang)
    snap=candidate_snapshots(dict(config,_template_uid='fake'),[page,NS(page_id='2',language='es')],NS(now_fn=lambda:now),{})
    assert len(snap['1'].candidates)==1 and not snap['2'].candidates
    mat=snap['1'].candidates[0]
    intent=moboreels.intent(config,mat,dict(created_by='fake'))
    assert intent.get('provider')=='netshort'
    with TemporaryDirectory() as tmp:
        db=Path(tmp)/'fb.db'
        def connect():
            c=sqlite3.connect(db)
            c.row_factory=sqlite3.Row
            return c
        with connect() as conn:
            conn.execute("""CREATE TABLE fb_auto_task(id,status,material_id,content_id,source_media_url,moboreels_json,
             lease_owner,lease_expires_at_utc,unknown_outcome,page_id,group_id,message_text,short_url,long_url)""")
            conn.execute("INSERT INTO fb_auto_task VALUES(1,'preparing',?,?,?,?,'a','b',0,'1','1','','','')",(mid,cid,r['url'],json.dumps(intent)))
        store=NS(connect=connect)
        task=moboreels.ensure_link(store,dict(id=1,moboreels_json=json.dumps(intent)))
        assert task['short_url']==url and task['message_text'].startswith(url)
        assert moboreels.ensure_link(store,task)==task
        from features.pipeline_dispatch.fb_native import FBNativeBridge
        task.update(video_template='original',media_url=r['url'],prepared_media_url=r['url'])
        desc=FBNativeBridge._auto_preflight(NS(),task)
        assert desc['message'].startswith(url)
        print('FB selected, rechecked and preflighted',mid)
        from features.fb_auto_posts.repositories import PageTarget
        page=PageTarget('1',('1',),'100','200','UTC','en',1)
        pages=NS(legacy_conflicts=lambda *a,**k:[],list_pages=lambda *a,**k:[page])
        native=core.FBAutoPostStore(Path(tmp)/'native.sqlite3')
        admin=core.ActorScope('test','test',True,'200')
        tmpl=native.create_template(raw,admin)
        assert tmpl['status']=='disabled' and tmpl['config']['app_id']=='3731'
        result=native.create_run(tmpl['id'],'test','manual',admin,pages,MaterialRepository(NS(),now_fn=lambda:now))
        with native.connect() as db:
            record=dict(db.execute("SELECT * FROM fb_auto_task").fetchone())
            assert record['material_id']==mid and json.loads(record['moboreels_json'])['provider']=='netshort',record['skip_reason']
            print('FB isolated manual plan',record['status'])
elif host=='yt':
    from features.youtube_auto_publish.service import YouTubeWorkflow
    from features.youtube_auto_publish.pool_planner import PoolPlanner
    from features.youtube_auto_publish.eligibility import assert_body_publishable
    from features.youtube_auto_publish.templates import WorkflowError
    with TemporaryDirectory() as tmp:
        d=Path(tmp)
        key=('test','UC_TEST')
        channel=dict(channel_id=key[1],name='Test',id='123',eligible=True,comment_eligible=True)
        w=YouTubeWorkflow(d/'yt.db',d/'assets',NS(get=forbidden),lambda actor:[channel],forbidden,NS(),
            channel_directory=NS(validate=lambda *a,**k:channel))
        w._dto=lambda body,actor:body
        data=dict(channel_id=key[1],version=0,title_template='',comment_template='',description_template='',
                  language=lang,material_product=api.PRODUCT,cover_requirements_template='Original cast')
        saved=w.channel_templates.save(actor,key[1],data)
        assert w.channel_templates.get(*key)['material_product']==api.PRODUCT
        assert w.channel_templates.summary(saved)['material_product']==api.PRODUCT
        try:w.channel_templates.save(actor,key[1],data)
        except WorkflowError as exc: assert exc.code=='template_conflict'
        else:raise AssertionError('version')
        with w.db(True) as c:
            times=json.dumps([(now+timedelta(hours=9)).strftime('%H:%M')])
            c.execute("INSERT INTO youtube_channel_pool(tenant,channel_id,local_id,times) VALUES(?,?,'123',?)",(*key,times))
        planner=PoolPlanner(w,lambda item:actor)
        assert not planner.claim(key)
        with w.db(True) as c:
            c.execute('UPDATE youtube_channel_pool SET enabled=1')
        item=planner.claim(key)
        assert item and item['material_id']==mid and item['app_id']=='3731'
        result=w.create_task(actor,json.loads(item['request']),pool_claim=item)['task']
        assert result['status']=='queued_generation' and not result['versions'][0]['approved']
        assert result['title']==r['title'] and result['comment']==url and url in result['description']
        assert result['regular_media']['sha256']==r['sha256']
        assert_body_publishable(result)
        assert not planner.claim(key)
        assert w.create_task(actor,json.loads(item['request']),pool_claim=item)['task']['id']==result['id']
        print('YouTube selected',mid,'review required, repeat safe')
else:
    raise AssertionError(host)
