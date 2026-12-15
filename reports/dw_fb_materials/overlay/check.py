"""Run from a candidate root, never connected to production ledgers or Graph."""
from pathlib import Path
import io
import json
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0,str(Path.cwd()))
from features.fb_video_publish.core import DomainError, Store
from features.fb_video_publish.service import Service, PREFIX
from features.fb_video_publish.worker import Worker, GraphResult
from features.fb_video_publish import dw_assets
from features.fb_video_publish.sources import AI_SOURCE_HOST

MID='8140000000111'
LINK='https://'+AI_SOURCE_HOST+'/private/dw-fb-materials/'+'1'*32+'.mp4'
SIGNED=LINK+'?temporary-internal-delivery=1'
ACTOR=dict(tenant_key='fixture',user_id='editor',user_name='Editor',
           is_admin=False,business_owner_id='987',sub_user_id='987')
ROW=dict(material_id=MID,material_name='Sample.mp4',content_id='fixture0001',language='ro',
         media_url=LINK,source_app_id=1479,source_product='dramawave',video_duration=990.12,drama_name='Story')


class Stub:
    enabled=True

    def __init__(self,*a):
        self.data = {}

    def __enter__(self):
        return self

    def __exit__(self,*a):
        pass

    def settimeout(self,*a):
        pass

    def connect(self,path):
        assert path=='/run/dw-fb-materials/publish.sock'

    def sendall(self,data):
        obj=json.loads(data)
        assert obj['id']==MID
        if not self.enabled or obj['actor']['user_id']!='editor':
            self.data=dict(error=403)
            return
        self.data=dict(source=ROW)
        if obj.get('execute'):
            self.data['delivery']=SIGNED

    def makefile(self,mode):
        return io.BytesIO(json.dumps(self.data).encode()+b'\n')


def check(tmp,revoked):
    Stub.enabled=True
    store=Store(Path(tmp)/'isolated.sqlite')
    sources = Mock()
    sources.get_pages.return_value={'12345':dict(page_id='12345',page_name='Sample Page',language='ro')}
    service=Service(store,sources,uuid.uuid4().hex,live_enabled=True)
    req=dict(schema_version=2,operation_id=uuid.uuid4().hex,material_ids=[MID],page_ids=['12345'],
             pairs=[dict(material_id=MID,page_id='12345',config_instance_id='',config_version=0,
                         caption_template='Test {{name}}',title='Sample')],processing_mode='original',
             material_schedules={MID:None})
    for actor,body in [(dict(ACTOR,user_id='not-imported',is_admin=True),req),
                       (ACTOR,dict(req,processing_mode='random_overlay'))]:
        try:
            service.handle('POST',PREFIX+'/preflight',actor,body)
        except DomainError as exc:
            assert exc.code in ('dw_asset_denied','dw_original_only')
        else:
            raise AssertionError('private access')
    service.handle('POST',PREFIX+'/draft',ACTOR,dict(draft=dict(schema=2,materials=[ROW])))
    assert store.draft(ACTOR)['draft']['materials']==[dict(material_id=MID)]
    restored=service.handle('GET',PREFIX+'/draft',ACTOR)['draft']['materials'][0]
    assert restored['material_name']==ROW['material_name'] and 'media_url' not in restored
    plan=service.handle('POST',PREFIX+'/preflight',ACTOR,req)
    assert plan['ok'] and LINK not in str(plan)
    payload=dict(req,preview_token=plan['preview_token'],allow_repeat=False)
    Stub.enabled=False
    try:
        service.handle('POST',PREFIX+'/batches',ACTOR,payload)
    except DomainError as exc:
        assert exc.code=='dw_asset_denied'
    else:
        raise AssertionError('revoked submission')
    Stub.enabled=True
    reply=service.handle('POST',PREFIX+'/batches',ACTOR,payload)
    assert reply['ok'] and LINK not in str(reply)
    assert service.handle('POST',PREFIX+'/batches',ACTOR,payload)['idempotent']
    with store.connect() as conn:
        rows=conn.execute('SELECT * FROM fb_video_task').fetchall()
        assert len(rows)==1 and SIGNED not in str(dict(rows[0]))
        assert json.loads(rows[0]['prepared_json'])['media_url']==LINK
        conn.execute("UPDATE fb_video_task SET link_state='ready'")
        conn.commit()
    pages=Mock()
    pages.eligible_credentials.return_value=[SimpleNamespace(credential_id='11',fb_user_id='123')]
    graph=Mock()
    graph.publish_video.return_value=GraphResult('success',post_id='fixture')
    worker=Worker(store,pages,None,graph,sources=sources,live_enabled=True)
    Stub.enabled=not revoked
    result=worker.execute_next()
    if revoked:
        graph.publish_video.assert_not_called()
        assert result['status']=='failed'
    else:
        assert graph.publish_video.call_count==1, result
        assert graph.publish_video.call_args.args[2]==SIGNED
    sources.get_materials.assert_not_called()
    print('isolated publisher checks', 'revoked' if revoked else 'authorized', 'OK')


if __name__=='__main__':
    for revoked in [False,True]:
        with tempfile.TemporaryDirectory(dir='/dev/shm') as td, patch.object(dw_assets.socket,'socket',Stub):
            check(td,revoked)
