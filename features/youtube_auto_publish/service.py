"""Persistent preparation, human approval and notification state for YouTube."""
import base64
import hashlib
import io
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .images import decode_cover
from . import channel_removal, production
from .templates import DEFAULT_DESCRIPTION, WorkflowError, global_title_template, has_link_source, long_url, render
from features.moboreels_library.macro_client import contains_macro, resolve_m_url, MoboreelsLinkError
from .channel_pool import ChannelPool
from .channel_templates import ChannelTemplateStore
from .dispatch_cover import offer_if_queued
from .channel_languages import decorate as decorate_channel_languages
from .scheduling import normalize_publish_at, is_due

MAX_IMAGE = 2 * 1024 * 1024


def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')
def encode(value): return json.dumps(value,ensure_ascii=False,separators=(',',':'),sort_keys=True)
def uid(): return uuid.uuid4().hex


class YouTubeWorkflow:
    def __init__(self, db_path, asset_root, source, channels, short_link, engine_store, *, generate=None, notify=None, failure_status=None, fetch_reference_cover=None, channel_directory=None, attribution_links=None, player_cards=None, public_base='https://ai.yingliangads.com', enabled=True):
        self.db_path=str(db_path); self.root=Path(asset_root).resolve()
        self.source,self.channels,self.short_link,self.engine_store=source,channels,short_link,engine_store
        self.generate,self.notify,self.public_base,self.enabled=generate,notify,public_base.rstrip('/'),bool(enabled)
        self.fetch_reference_cover=fetch_reference_cover
        self.failure_status=failure_status
        self.channel_directory=channel_directory
        self.player_cards=player_cards
        self.attribution_links=attribution_links
        self.root.mkdir(parents=True,exist_ok=True)
        with self.db() as c:
            c.executescript('''
CREATE TABLE IF NOT EXISTS pipeline_canonical_hold(source_key TEXT PRIMARY KEY,cutoff TEXT NOT NULL,reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS youtube_auto_preparation(
 id TEXT PRIMARY KEY,tenant TEXT NOT NULL,owner TEXT NOT NULL,operation_id TEXT NOT NULL,
 request_sha TEXT NOT NULL,state TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 0,
 body TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
 lease_token TEXT NOT NULL DEFAULT '',lease_until REAL NOT NULL DEFAULT 0,
 UNIQUE(tenant,owner,operation_id));
CREATE INDEX IF NOT EXISTS youtube_auto_owner ON youtube_auto_preparation(tenant,owner,created_at);
CREATE INDEX IF NOT EXISTS youtube_auto_work ON youtube_auto_preparation(state,lease_until);
CREATE TABLE IF NOT EXISTS youtube_auto_asset(
 id TEXT PRIMARY KEY,tenant TEXT NOT NULL,owner TEXT NOT NULL,path TEXT NOT NULL,
 sha256 TEXT NOT NULL,mime TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS youtube_auto_setting(tenant TEXT PRIMARY KEY,description TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS youtube_auto_notification(
 task_id TEXT NOT NULL,version INTEGER NOT NULL,state TEXT NOT NULL,
 lease_until REAL NOT NULL DEFAULT 0,message TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(task_id,version));
''')
            c.executescript(channel_removal.SCHEMA)
            from . import shorts_store
            c.executescript(shorts_store.SCHEMA)
        self.channel_templates = ChannelTemplateStore(self.db)
        self.pools = ChannelPool(self)
        from .global_pool import GlobalPool
        self.global_pool = GlobalPool(self)

    @contextmanager
    def db(self, write=False):
        c=sqlite3.connect(self.db_path,timeout=20)
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA busy_timeout=20000')
        try:
            if write:c.execute('BEGIN IMMEDIATE')
            yield c
            c.commit()
        except BaseException:
            c.rollback();raise
        finally:c.close()

    def _actor(self, actor):
        tenant=str(actor.get('tenant_key') or '').strip(); owner=str(actor.get('user_id') or '').strip()
        if not tenant or not owner:raise WorkflowError('cookie_auth_required','请重新登录后台',401)
        return tenant,owner

    def _allowed(self, actor, row):
        tenant,owner=self._actor(actor)
        if row is None or row['tenant']!=tenant or (row['owner']!=owner and actor.get('role')!='admin'):
            raise WorkflowError('not_found','任务或封面不存在',404)

    def _row(self,c,task_id,actor=None):
        row=c.execute('SELECT * FROM youtube_auto_preparation WHERE id=?',(str(task_id),)).fetchone()
        if actor is not None:self._allowed(actor,row)
        if row is None:raise WorkflowError('not_found','任务不存在',404)
        return row,json.loads(row['body'])

    def _save(self,c,body,state=None):
        state=state or body['status'];body['status']=state;body['updated_at']=now()
        c.execute('UPDATE youtube_auto_preparation SET state=?,version=?,body=?,updated_at=? WHERE id=?',
                  (state,body['current_version'],encode(body),body['updated_at'],body['id']))

    def _asset(self,c,asset_id,actor):
        row=c.execute('SELECT * FROM youtube_auto_asset WHERE id=?',(str(asset_id),)).fetchone()
        self._allowed(actor,row)
        original=Path(row['path']);path=original.resolve()
        if self.root not in path.parents or not path.is_file() or original.is_symlink():
            raise WorkflowError('cover_unavailable','封面文件不可用',409)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:
            raise WorkflowError('cover_changed','封面文件已变化，请重新上传',409)
        return dict(row)

    def asset(self,actor,asset_id):
        with self.db() as c:return self._asset(c,asset_id,actor)

    @staticmethod
    def asset_url(asset_id):return '/api/youtube-auto-publish/covers/'+str(asset_id)

    def _store_image(self,actor,data,*,generated=False,reference=False):
        if not isinstance(data,bytes) or not data or len(data)>(8*1024*1024 if reference else 32*1024*1024 if generated else MAX_IMAGE):
            if reference:raise WorkflowError('reference_cover_size','原剧封面超过 8 MB，无法用作参考图',409)
            if generated:raise WorkflowError('generated_cover_size','AI 生图输出为空或超过 32 MB，请重新生成',503)
            raise WorkflowError('cover_size','封面图片不能超过 2 MB')
        background=decode_cover(data,generated=generated,reference=reference)
        if max(background.size)>3840:background.thumbnail((3840,2160))
        result=b''
        for quality in (90,82,72):
            out=io.BytesIO();background.save(out,format='JPEG',quality=quality,optimize=True)
            result=out.getvalue()
            if len(result)<=MAX_IMAGE:break
        if len(result)>MAX_IMAGE:
            raise WorkflowError('cover_size','封面转换后仍超过 2 MB，请减少图片尺寸或复杂度')
        tenant,owner=self._actor(actor);asset_id=uid();path=self.root/(asset_id+'.jpg')
        fd=os.open(str(path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as f:f.write(result)
        digest=hashlib.sha256(result).hexdigest()
        with self.db(True) as c:
            c.execute('INSERT INTO youtube_auto_asset VALUES(?,?,?,?,?,?,?)',(asset_id,tenant,owner,str(path),digest,'image/jpeg',now()))
        return {'id':asset_id,'url':self.asset_url(asset_id)}

    def upload_cover(self,actor,payload):
        self._actor(actor)
        raw=payload.get('data','')
        if not isinstance(raw,str) or len(raw)>MAX_IMAGE*4//3+8:raise WorkflowError('cover_size','封面图片不能超过 2 MB')
        try:data=base64.b64decode(raw,validate=True)
        except Exception:raise WorkflowError('cover_invalid','图片数据无效') from None
        return {'asset':self._store_image(actor,data)}

    @staticmethod
    def _check_reference(material):
        from .reference import normalize_reference_url
        status=material.get('drama_cover_status','missing')
        if status!='available' or not normalize_reference_url(material.get('drama_cover_url')):
            code='reference_cover_'+(status if status in ('missing','ambiguous','invalid') else 'missing')
            raise WorkflowError(code,material.get('drama_cover_message') or '未找到可用的原剧封面，请检查剧集资料或选择本地上传',409)

    def _prepare_reference(self,body):
        """Freeze an owner-scoped original once; every revision uses the same bytes."""
        reference=body.get('reference_cover') or {}
        if reference.get('asset_id'):
            with self.db() as c:asset=self._asset(c,reference['asset_id'],body['creator'])
            if asset['sha256']!=reference.get('sha256'):
                raise WorkflowError('reference_cover_changed','原剧参考图校验失败，不能继续生成',409)
            return reference,body['material']
        material=dict(body['material'])
        # Older pending/rejected tasks predate cover metadata. Resolve the same
        # material again, without changing frozen copy or its publishing identity.
        if 'drama_cover_status' not in material:
            fresh=self.source.get(str(material['id']), **({'moboreels':True} if material.get('promotion_provider')=='moboreels' else {}))
            if (str(fresh.get('content_id','')).strip(),str(fresh.get('language','')).strip().casefold())!=(str(material.get('content_id','')).strip(),str(material.get('language','')).strip().casefold()):
                raise WorkflowError('reference_drama_changed','素材所属剧集已变化，请重新创建发布任务',409)
            for field in ('drama_cover_url','drama_cover_status','drama_cover_message'):
                material[field]=fresh.get(field,'')
        self._check_reference(material)
        if self.fetch_reference_cover is None:
            raise WorkflowError('reference_loader_unconfigured','原剧封面读取服务尚未配置',503)
        data=self.fetch_reference_cover(material['drama_cover_url'])
        created=self._store_image(body['creator'],data,reference=True)
        with self.db() as c:asset=self._asset(c,created['id'],body['creator'])
        return {'asset_id':asset['id'],'sha256':asset['sha256'],'source_url':material['drama_cover_url'],
                'drama_name':material.get('macro_name',''),'content_id':material.get('content_id',''),
                'language':material.get('language','')},material

    def settings(self,actor):
        tenant,_=self._actor(actor)
        with self.db() as c:row=c.execute('SELECT description FROM youtube_auto_setting WHERE tenant=?',(tenant,)).fetchone()
        return {'default_description':row['description'] if row else DEFAULT_DESCRIPTION}

    def save_settings(self,actor,payload):
        tenant,_=self._actor(actor)
        if actor.get('role')!='admin':raise WorkflowError('forbidden','仅管理员可修改默认描述',403)
        text=payload.get('default_description','')
        render(text,{},'description',allow_unresolved=True)
        with self.db(True) as c:
            c.execute('INSERT INTO youtube_auto_setting VALUES(?,?,?) ON CONFLICT(tenant) DO UPDATE SET description=excluded.description,updated_at=excluded.updated_at',(tenant,text.strip(),now()))
        return {'settings':self.settings(actor)}

    def channel_options(self,actor,*,refresh=False):
        tenant, _ = self._actor(actor)
        _,state=self.source.configuration()
        if self.channel_directory is not None and state['configured']:
            result = self.channel_directory.options(actor,refresh=refresh)
        else:
            result = {'channels': self.channels(actor) if state['configured'] else []}
        with self.db() as c:
            removed = {ch for ch, s in channel_removal.removal_states(c, tenant).items() if s.removed}
        safe = [{k:v for k,v in row.items() if k not in ('scopes','youtube_account_id')}
                for row in result['channels'] if row['channel_id'] not in removed]
        return dict(result, channels=decorate_channel_languages(safe, self.channel_templates.all(tenant)))

    def change_channel_list(self, actor, payload, *, remove):
        return channel_removal.change(self, actor, payload, remove=remove)

    def channel_list(self, actor, *, refresh=False):
        tenant, _ = self._actor(actor)
        result = self.channel_directory.options(actor, refresh=refresh) if self.channel_directory else {'channels': self.channels(actor)}
        templates = self.channel_templates.all(tenant)
        pools = self.pools.summaries(tenant)
        from .pool_profiles import profile_meta, read_profiles, summary
        with self.db() as c:
            profiles = read_profiles(c,tenant)
            meta = profile_meta(c)
            states = channel_removal.removal_states(c, tenant)
        rows, deleted = [], []
        for item in result['channels']:
            row = {k: v for k, v in item.items() if k not in ('scopes', 'youtube_account_id')}
            real_id = str(row.get('channel_id') or '')
            state = states.get(real_id, channel_removal.State())
            row['removal_version'] = state.version
            row['channel_url'] = 'https://www.youtube.com/channel/' + real_id if re.fullmatch(r'UC[A-Za-z0-9_-]{22}', real_id) else ''
            row['profile'] = summary(profiles.get(real_id,{}))
            row['pool'] = pools.get(real_id) or self.pools.empty_summary()
            row['template'] = self.channel_templates.summary(templates.get(real_id) or self.channel_templates.empty(real_id))
            (deleted if state.removed else rows).append(row)
        return dict(result, channels=decorate_channel_languages(rows, templates),profile_meta=meta,
                    deleted_channels=decorate_channel_languages(deleted, templates))

    def _template_channel(self, actor, local_id):
        tenant, _ = self._actor(actor)
        if self.channel_directory:
            row = self.channel_directory.template_identity(local_id)
        else:
            row = next((r for r in self.channels(actor) if str(r['id']) == str(local_id)), None)
        if row is None or not row.get('channel_id'):
            raise WorkflowError('channel_unavailable', '频道不存在或已移除', 404)
        with self.db() as c:
            channel_removal.require_listed(c, tenant, row['channel_id'])
        return row

    def get_channel_template(self, actor, local_id):
        channel = self._template_channel(actor, local_id)
        return {'template': self.channel_templates.get(actor['tenant_key'], channel['channel_id'])}

    def save_channel_template(self, actor, local_id, payload):
        channel = self._template_channel(actor, local_id)
        return {'template': self.channel_templates.save(actor, channel['channel_id'], payload)}

    def bootstrap(self,actor,*,include_channels=True):
        self._actor(actor);_,state=self.source.configuration()
        channels=self.channel_options(actor)['channels'] if include_channels else []
        return {'settings':self.settings(actor),'source':state,'channels':channels,'channels_loaded':bool(include_channels),'can_manage_settings':actor.get('role')=='admin','enabled':self.enabled}

    def list_materials(self,actor,search='',*,refresh=False,uploader_id=''):
        self._actor(actor);return self.source.list(search,refresh=refresh,uploader_id=uploader_id)

    def verify_channel_thumbnail(self,actor,payload):
        self._actor(actor)
        if self.channel_directory is None:raise WorkflowError('channel_check_unavailable','频道鉴权暂不可用',503)
        return self.channel_directory.verify_thumbnail(actor,payload)

    def _dto(self,body,actor,*,summary=False):
        value=json.loads(encode(body))
        value.pop('creator',None);value.pop('request',None);value.pop('lease_token',None)
        value['channel']={k:v for k,v in value['channel'].items() if k not in ('scopes','youtube_account_id')}
        reference=body.get('reference_cover') or {}
        value['reference_cover']=({'url':self.asset_url(reference['asset_id']),'drama_name':reference.get('drama_name',''),'frozen':True}
                                  if reference.get('asset_id') else None)
        ledger=self._ledger(body)
        if ledger and ledger.get('reviewed_phase')=='attribution_pending':ledger=None
        phase=value.get('phase','cover');status=value['status'];error=value.get('error',{})
        if ledger:
            phase=ledger.get('reviewed_phase') or ledger.get('status')
            ls=ledger['status']
            if ls=='published':
                status='published' if ledger.get('comment_status') in ('published','skipped') else 'uploading'
                if status=='uploading':phase='comment'
            elif ls in ('failed','unknown','partial_failed','schedule_missed'):
                status='comment_failed' if phase=='comment' or ls=='partial_failed' else 'thumbnail_failed' if phase=='thumbnail' else 'publish_failed'
                error={'code':ledger.get('error_code') or ledger.get('video_error_code') or 'publish_failed','message':ledger.get('error_message') or ledger.get('video_error_message') or ledger.get('comment_error_message') or '发布未完成，请查看阶段状态'}
            else:status='queued' if ls=='queued' else 'uploading'
            value['video_id']=ledger.get('video_id','')
            value['unknown_outcome']=bool(ledger.get('unknown_outcome'))
            value['can_retry']=(ls in ('failed','partial_failed') and not value['unknown_outcome']) or (ls=='unknown' and phase=='public' and bool(ledger.get('video_id')) and ledger.get('comment_status')!='unknown')
        else:value['can_retry']=status in ('generation_failed','enqueue_failed')
        value.update(status=status,phase=phase,error=error)
        self._schedule_dto(value,body,ledger)
        status=value['status'];error=value['error']
        value['can_review']=(body['status']=='review' or (body['status']=='schedule_missed' and body.get('schedule_resume_state')=='review')) and not ledger
        owner_review = not body.get('regular_media') or self._actor(actor) == self._actor(body['creator'])
        value['can_review'] = value['can_review'] and owner_review
        if body.get('regular_media') and value['can_review']:
            from .regular import review_token
            value['review_token'] = review_token(body)
        value['can_upload_cover']=owner_review and not ledger and (value['can_review'] or body['status']=='generation_failed')
        value['versions']=[dict(v,url=self.asset_url(v['asset_id'])) for v in value.get('versions',[]) if v.get('asset_id')]
        current=next((v for v in value['versions'] if v['number']==body['current_version']),None)
        value['cover_url']=current['url'] if current else ''
        preview=current or max(value['versions'],key=lambda v:int(v['number']),default=None)
        value['cover_preview']=({'url':preview['url'],'version':preview['number'],'is_current':preview['number']==body['current_version']} if preview else None)
        value['thumbnail_url']=preview['url']+'/thumbnail' if preview else ''
        value['can_share_x']=bool(ledger and ledger.get('video_state')=='published' and re.fullmatch(r'[A-Za-z0-9_-]{11}',str(ledger.get('video_id') or '')))
        value['x_player_card']=self.player_cards.get(ledger) if self.player_cards and value['can_share_x'] else None
        if summary:
            # Keep the list independent of private copy, history and notification
            # projections. Full details and all write gates remain authoritative.
            row={key:value.get(key) for key in ('id','title','status','cover_source','created_at','publish_at','schedule_state','current_version','can_review','can_retry','thumbnail_url','cover_preview','can_share_x','video_id','x_player_card','production_template','production_language')}
            row['material']={'name':value['material'].get('name','')}
            if body.get('regular_media'):
                row['is_regular'] = True
            row['channel']={key:value['channel'].get(key,'') for key in ('name','language')}
            row['schedule_control']={'state':(value.get('schedule_control') or {}).get('state','')}
            return row
        value['failure_notification']=self.failure_status(body,ledger) if self.failure_status else None
        with self.db() as c:n=c.execute('SELECT state,message FROM youtube_auto_notification WHERE task_id=? AND version=?',(body['id'],body['current_version'])).fetchone()
        value['notification']={'status':n['state'],'message':n['message']} if n else {'status':'none','message':''}
        phases=['upload','thumbnail','processing','public','comment']
        current_index=phases.index(phase) if phase in phases else -1
        steps=[]
        for index,(key,label) in enumerate(zip(phases,['上传视频（私享）','设置已审核封面','视频处理','公开视频','首条评论'])):
            state='pending';message='等待前一步完成'
            if ledger:
                if key=='upload' and ledger.get('video_id'):state='complete';message='视频已上传'
                elif key=='thumbnail' and ledger.get('thumbnail_status') in ('succeeded','complete','set','published'):state='complete';message='封面设置成功'
                elif key=='processing' and ledger.get('processing_status') in ('succeeded','complete'):state='complete';message='视频处理完成'
                elif key=='public' and ledger.get('video_state')=='published':state='complete';message='视频已公开'
                elif key=='public' and status=='scheduled':state='active';message='YouTube 已确认预约，等待到点公开'
                elif key=='public' and status=='schedule_pending':state='active';message='正在核验发布安排'
                elif key=='public' and status=='schedule_missed':state='error';message=error.get('message') or '已错过预约时间'
                elif key=='comment' and ledger.get('comment_status')=='skipped':state='skipped';message='未填写，已跳过'
                elif key=='comment' and ledger.get('comment_status')=='published':state='complete';message='首评已发送'
                elif status=='published':state='complete';message='已完成'
                elif index<current_index:state='complete';message='已完成'
                elif index==current_index:
                    state='pending' if status=='queued' else 'error' if status.endswith('_failed') or value.get('unknown_outcome') else 'active'
                    message='等待调度上传' if status=='queued' else error.get('message','处理中') if state=='error' else '处理中'
            steps.append({'key':key,'label':label,'status':state,'message':message})
        value['steps']=steps
        return value

    def get_task(self,actor,task_id):
        with self.db() as c:_,body=self._row(c,task_id,actor)
        return {'task':self._dto(body,actor)}

    def _ledger(self,body,c=None):
        # Production shares this SQLite DB with the engine. Read in the current
        # transaction to avoid lock inversion and the enqueue handoff crash gap.
        if c is not None and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drama_youtube_publish'").fetchone():
            row=c.execute("SELECT * FROM drama_youtube_publish WHERE preparation_id=? AND workflow='reviewed_thumbnail'",(body['id'],)).fetchone()
            return dict(row) if row else None
        if body.get('publish_id'):
            return self.engine_store.youtube_task(int(body['publish_id']))
        lookup=getattr(self.engine_store,'get_reviewed_youtube_by_preparation',None)
        return lookup(body['id']) if callable(lookup) else None

    def _schedule_dto(self,value,body,ledger):
        value['publish_at']=body.get('publish_at','')
        value['schedule_version']=body.get('schedule_version',0)
        control=body.get('schedule_control') or {}
        value['schedule_control']={k:control[k] for k in ('action','state','message','publish_at') if k in control} or None
        value['schedule_state']=body.get('schedule_state','none')
        value['can_schedule']=body['status']!='cancelled'
        if ledger:
            ss=ledger.get('schedule_status','none')
            cs=ledger.get('schedule_command_status','')
            value['schedule_state']=ss
            value['schedule_version']=ledger.get('schedule_version',0)
            value['publish_at']=ledger.get('publish_at','')
            if cs in ('pending','running','unknown') or ss in ('arming','control_pending','control_running','reconciling'):
                value['publish_at']=ledger.get('schedule_confirmed_publish_at') or body.get('publish_at','')
                value['schedule_control']={'action':ledger.get('schedule_command') or 'reschedule', 'state':cs if cs in ('pending','running','unknown') else 'unknown',
                    'publish_at':ledger.get('publish_at',''),'message':'发布安排正在与 YouTube 核对，请勿重复提交'}
            elif cs:
                value['schedule_control']={'action':ledger.get('schedule_command',''),'state':cs,
                    'publish_at':ledger.get('publish_at',''),'message':'发布安排已确认' if cs=='confirmed' else '发布安排未完成，请查看错误原因'}
                if cs=='failed' and ledger.get('error_code'):
                    value['error']={'code':ledger['error_code'],'message':ledger.get('error_message') or '发布安排未完成'}
            value['can_schedule']=(ledger.get('video_state')!='published' and ledger.get('status')!='cancelled'
                and not ledger.get('unknown_outcome') and cs not in ('pending','running','unknown')
                and ss not in ('arming','control_pending','control_running','reconciling')
                and not ledger.get('lease_owner') and (ledger.get('status') not in ('failed','unknown','partial_failed') or ss=='missed'))
            confirmed=ledger.get('schedule_confirmed_publish_at')
            if confirmed and datetime.fromisoformat(confirmed.replace('Z','+00:00')).timestamp()<=time.time()+60:value['can_schedule']=False
            if ss=='armed':value['status']='scheduled'
            elif ss=='missed':value['status']='schedule_missed';value['can_retry']=False
            elif ss=='cancelled':value['status']='cancelled';value['can_retry']=False
            elif cs in ('pending','running','unknown') or ss in ('arming','control_pending','control_running','reconciling'):value['status']='schedule_pending';value['can_retry']=False
        elif body.get('schedule_state')=='missed':
            value['status']='schedule_missed';value['can_retry']=False
        if value['status']=='cancelled':value['can_review']=False;value['can_schedule']=False;value['can_retry']=False

    def list_tasks(self,actor,search='',status='all',*,compact=False,since=''):
        tenant,owner=self._actor(actor)
        with self.db() as c:
            rows=c.execute('SELECT body FROM youtube_auto_preparation WHERE tenant=?'+('' if actor.get('role')=='admin' else ' AND owner=?')+' ORDER BY created_at DESC LIMIT 200',(tenant,) if actor.get('role')=='admin' else (tenant,owner)).fetchall()
        items=[self._dto(json.loads(row['body']),actor,summary=compact) for row in rows]
        counts={'all':len(items),'review':0,'running':0,'published':0,'failed':0,'cancelled':0}
        for item in items:
            key='cancelled' if item['status']=='cancelled' else 'review' if item['status']=='review' else 'published' if item['status']=='published' else 'failed' if item['status'].endswith('_failed') or item['status']=='schedule_missed' else 'running'
            counts[key]+=1
            if item['status']=='comment_failed':counts['published']+=1
        search=str(search or '').casefold()[:200]
        selected=[]
        for item in items:
            if search and search not in (item['title']+' '+item['id']+' '+item['material']['name']).casefold():continue
            if status not in ('all','',item['status']) and not (status=='published' and item['status']=='comment_failed') and not (status=='running' and item['status'] in ('queued','generating','queued_generation','enqueue_pending','uploading','scheduled','schedule_pending')) and not (status=='failed' and (item['status'].endswith('_failed') or item['status']=='schedule_missed')):continue
            selected.append(item)
        result={'items':selected,'total':len(selected),'counts':counts,'limit':200,'bounded':len(items)==200}
        if compact:
            revision=hashlib.sha256(encode({'search':search,'status':status,'result':result}).encode()).hexdigest()
            if since==revision:return {'unchanged':True,'revision':revision}
            result['revision']=revision
        return result

    def create_task(self,actor,payload,*,regular_media=None,pool_claim=None,shorts=None):
        tenant,owner=self._actor(actor)
        if not self.enabled:raise WorkflowError('feature_disabled','YouTube 自动发布暂未启用',503)
        if not isinstance(payload,dict):raise WorkflowError('invalid_request','请求格式无效')
        op=str(payload.get('operation_id') or '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',op):raise WorkflowError('operation_id_required','缺少有效提交标识，请刷新页面')
        allowed=('material_id','channel_id','title_template','description_template','comment_template','cover_source','requirements','cover_asset_id')
        request={key:payload.get(key,'') for key in allowed}
        template = production.selection(payload.get('production_template', ''))
        if shorts:
            template = 'shorts_180_v1'
            request['shorts'] = {'code':shorts['code'],'task_id':shorts['task_id']}
        if template:
            request['production_template'] = template
        if regular_media is not None:
            request['regular_media'] = regular_media
        publish_at=normalize_publish_at(payload.get('publish_at',''))
        # Omitted and blank retain old idempotency hashes for existing clients.
        if publish_at:request['publish_at']=publish_at
        digest=hashlib.sha256(encode(request).encode()).hexdigest()
        with self.db() as c:
            previous=c.execute('SELECT * FROM youtube_auto_preparation WHERE tenant=? AND owner=? AND operation_id=?',(tenant,owner,op)).fetchone()
        if previous:
            if previous['request_sha']!=digest:raise WorkflowError('idempotency_conflict','同一提交标识的内容已变化，请重新提交',409)
            body=json.loads(previous['body'])
            offer_if_queued(body)
            return {'task':self._dto(body,actor)}
        normalize_publish_at(publish_at,future=True)
        copy_templates=[request[field+'_template'] for field in ('title','description','comment')]
        needs_mobo=contains_macro(*copy_templates) or any('{{m_code}}' in str(text) for text in copy_templates)
        material=self.source.get(str(request['material_id']), **({'moboreels':True} if needs_mobo else {}))
        if regular_media is None:
            from .regular_media import editor_object_sha
            if editor_object_sha(material.get('url') or ''):
                raise WorkflowError('regular_final_requires_review','这条是剪辑定稿，请在「普通视频发布」核对成片和封面后确认',409)
        else:
            from .regular import identity
            if tuple(regular_media['source_identity']) != identity(material):
                raise WorkflowError('regular_media_changed','正式素材已更新，请重新预览后准备发布',409)
        if self.channel_directory is not None:
            channel=self.channel_directory.validate(actor,str(request['channel_id']),comment=bool(request['comment_template']))
        else:
            channels=self.channels(actor)
            channel=next((x for x in channels if str(x['id'])==str(request['channel_id'])),None)
        if channel is None or not channel.get('eligible'):raise WorkflowError('channel_unavailable','请选择授权有效且支持封面设置的频道',409)
        if pool_claim:
            self.pools.check_source(pool_claim, channel, material)
        else:
            with self.db() as c:
                channel_removal.require_listed(c, tenant, channel['channel_id'])
        if shorts:
            if (channel['channel_id']!=shorts['channel_id'] or str(material['id'])!=shorts['material_id']
                or str(material['content_id'])!=shorts['content_id'] or str(material.get('app_id'))!='1479'
                or material['url']!=json.loads(shorts['candidate'])['source_url'] or needs_mobo):
                raise WorkflowError('shorts_mismatch','频道或素材信息变化，请重新核对',409)
        if request['comment_template'] and not channel.get('comment_eligible'):raise WorkflowError('comment_scope_required','该频道尚未获得首评权限',409)
        # Validate all syntax/required fields before allocating a short link.
        for field in ('title','description','comment'):render(request[field+'_template'],material,field,allow_unresolved=True)
        # Keep the submitted request and its idempotency digest intact. Only the
        # effective template frozen on this new global-pool preparation can change.
        effective = request
        if pool_claim and pool_claim['global_pool']:
            effective = dict(request, title_template=global_title_template(request['title_template'], material))
        cover_source=request['cover_source']; requirements=str(request['requirements'] or '').strip()
        automatic=bool(shorts and cover_source=='auto')
        if not automatic and cover_source not in ('local','ai'):raise WorkflowError('cover_source_required','请选择封面来源')
        if cover_source=='ai' and (not requirements or len(requirements)>2000):raise WorkflowError('cover_requirements_required','请填写 1–2000 字封面要求')
        if cover_source=='local':
            with self.db() as c:asset=self._asset(c,request['cover_asset_id'],actor)
        # Resolve required drama metadata before a short-link side effect.
        needs_url=bool(shorts) or any('{url}' in str(request[field+'_template']) for field in ('title','description','comment'))
        if needs_url and not has_link_source(material):raise WorkflowError('source_association_missing',material.get('drama_message') or '使用 {url} 需要有效的剧集关联',409)
        if cover_source=='ai':self._check_reference(material)
        # Stable per owner/operation, including retries before the preparation is saved.
        # This is the new publishing identity, never a fabricated synthesis job ID.
        task_id=hashlib.sha256(encode(['youtube-auto-preparation-v1',tenant,owner,op]).encode()).hexdigest()[:32]
        if shorts and (task_id!=shorts['task_id'] or self.attribution_links is None):
            raise WorkflowError('shorts_identity','追剧码任务身份无效',409)
        if needs_url:
            material['link_job_id']=material.get('source_job_id') or task_id
            material['long_url']=long_url(material)
        preflight=dict(material,macro_url='{url}',macro_m_url='https://ai.yingliangads.com/m/0000000000000000',macro_m_code='{{m_code}}')
        for field in ('title','description','comment'):
            render(effective[field+'_template'],preflight,field)
        if needs_url:
            if self.attribution_links is not None:
                material=self.attribution_links.prepare(material,channel,actor,task_id)
            else:material['macro_url']=str(self.short_link(material))
        if needs_mobo:
            try:
                link=resolve_m_url(actor, story_id=material['content_id'], platform='youtube',
                    account_id=channel['channel_id'], task_id=task_id, material_id=material['id'])
            except MoboreelsLinkError as exc:
                raise WorkflowError('moboreels_link_unavailable', str(exc), 409) from None
            material.update(macro_m_url=link['short_url'], macro_m_code=link.get('koc_code'), moboreels_promotion=link)
        resolved={field:render(effective[field+'_template'],material,field) for field in ('title','description','comment')}
        created=now()
        body=dict(resolved,id=task_id,operation_id=op,material=material,channel=channel,creator=dict(actor),request=request,
                  title_template=effective['title_template'],description_template=request['description_template'],comment_template=request['comment_template'],
                  cover_source=cover_source,requirements=requirements,reference_cover=None,created_at=created,updated_at=created,current_version=1,versions=[],publish_id=None,error={},phase='cover',notification={},
                  publish_at=publish_at,schedule_version=0,schedule_state='pending' if publish_at else 'none',schedule_control=None)
        if shorts:
            body['shorts']=request['shorts']
        if template:
            body['production_template'] = template
            fallback = self.channel_templates.get(tenant, channel['channel_id']).get('language')
            body['production_language'] = production.language(material.get('language'), fallback)
        state='queued_generation' if cover_source=='ai' else 'enqueue_pending'
        body['versions']=[{'number':1,'asset_id':asset['id'] if cover_source=='local' else '', 'feedback':'','created_at':created,'source':cover_source,'approved':cover_source=='local' or automatic}]
        if regular_media is not None:
            body['regular_media'] = regular_media
            body['versions'][0]['approved'] = False
            if cover_source == 'local':
                state = 'review'
        body['status']=state
        with self.db(True) as c:
            if pool_claim:
                # Removal already released every unbound claim under this same write lock.
                self.pools.bind(c, pool_claim, task_id)
            else:
                channel_removal.require_listed(c, tenant, channel['channel_id'])
            try:c.execute('INSERT INTO youtube_auto_preparation(id,tenant,owner,operation_id,request_sha,state,version,body,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(task_id,tenant,owner,op,digest,state,1,encode(body),created,created))
            except sqlite3.IntegrityError:
                previous=c.execute('SELECT * FROM youtube_auto_preparation WHERE tenant=? AND owner=? AND operation_id=?',(tenant,owner,op)).fetchone()
                if previous is None or previous['request_sha']!=digest:raise WorkflowError('idempotency_conflict','提交内容冲突',409) from None
                body=json.loads(previous['body'])
        offer_if_queued(body)
        return {'task':self._dto(body,actor)}

    def review(self,actor,task_id,payload):
        action=payload.get('action');feedback=str(payload.get('feedback') or '').strip()
        if action not in ('approve','reject','manual','edit_title'):raise WorkflowError('invalid_review','审核操作无效')
        if action=='reject' and (not feedback or len(feedback)>2000):raise WorkflowError('feedback_required','请填写 1–2000 字修改意见')
        with self.db(True) as c:
            row,body=self._row(c,task_id,actor)
            ordinary = bool(body.get('regular_media'))
            if ordinary:
                from .regular import review_token
                if self._actor(actor) != (row['tenant'], row['owner']):
                    raise WorkflowError('regular_owner_required','请由创建这条任务的运营完成最终确认',403)
                if action == 'edit_title':
                    raise WorkflowError('regular_review_required','请在普通视频确认页修改标题',409)
                if action == 'approve':
                    token = payload.get('review_token')
                    if token and token == body.get('regular_approval'):
                        return {'task':self._dto(body,actor)}
                    if not token or token != review_token(body):
                        raise WorkflowError('regular_review_changed','视频、标题、封面或发布安排已更新，请重新查看',409)
            try:version=int(payload.get('version'))
            except (TypeError,ValueError):raise WorkflowError('version_required','请刷新后审核当前版本') from None
            reviewable=row['state']=='review' or (row['state']=='schedule_missed' and body.get('schedule_resume_state')=='review')
            if not (reviewable or (action=='manual' and row['state']=='generation_failed')) or version!=row['version'] or self._ledger(body,c):
                raise WorkflowError('review_conflict','当前版本已处理或已更新，请刷新后查看',409)
            # Editing text keeps the cover version and its review link valid.
            # A stale window must not approve or replace a title it hasn't seen.
            revision = body.get('title_revision', 0)
            if not ordinary and payload.get('title_revision', 0) != revision:
                raise WorkflowError('title_conflict','视频标题已更改，请核对最新标题后再操作',409)
            current=body['versions'][-1]
            if action == 'edit_title':
                title = payload.get('title')
                value = render(title, body['material'], 'title')
                if body.get('shorts') and not value.startswith('【'+body['shorts']['code']+'】'):
                    raise WorkflowError('shorts_title_code','请保留标题开头的追剧码')
                if value != body['title']:
                    body.update(title=value, title_template=title.strip(), title_revision=revision + 1)
                    self._save(c, body)
            elif action=='reject':
                body['current_version']+=1
                body['versions'].append({'number':body['current_version'],'asset_id':'','feedback':feedback,'created_at':now(),'source':'ai','approved':False})
                state='queued_generation'
            else:
                if action=='manual':
                    asset=self._asset(c,payload.get('cover_asset_id'),actor)
                    # A tenant admin can review another user's task. The final
                    # immutable copy belongs to that task's creator as well.
                    if asset['owner']!=row['owner']:
                        new_id=uid();new_path=self.root/(new_id+'.jpg')
                        fd=os.open(str(new_path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                        with os.fdopen(fd,'wb') as f:f.write(Path(asset['path']).read_bytes())
                        c.execute('INSERT INTO youtube_auto_asset VALUES(?,?,?,?,?,?,?)',(new_id,row['tenant'],row['owner'],str(new_path),asset['sha256'],asset['mime'],now()))
                        asset=dict(asset,id=new_id,path=str(new_path),owner=row['owner'])
                    body['current_version']+=1
                    current={'number':body['current_version'],'asset_id':asset['id'],'feedback':'人工替换封面','created_at':now(),'source':'manual','approved':True}
                    body['versions'].append(current)
                else:self._asset(c,current['asset_id'],body['creator'])
                if ordinary and action == 'manual':
                    current['approved'] = False
                    state = 'review'
                else:
                    current.update(approved=True,reviewer_user_id=str(actor['user_id']),approved_at=now())
                    state='enqueue_pending'
                    if ordinary:
                        body['regular_approval'] = payload['review_token']
            if action != 'edit_title':
                if is_due(body.get('publish_at')):
                    self._mark_schedule_missed(c,body,state)
                else:
                    body['error']={};self._save(c,body,state)
        if action == 'reject':
            offer_if_queued(body)
        return {'task':self._dto(body,actor)}

    def schedule(self,actor,task_id,payload):
        action=payload.get('action')
        if action not in ('reschedule','immediate','cancel'):raise WorkflowError('invalid_schedule_action','发布安排操作无效')
        op=payload.get('operation_id','')
        if not isinstance(op,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',op):raise WorkflowError('operation_id_required','缺少有效提交标识')
        expected=payload.get('schedule_version')
        if not isinstance(expected,int) or isinstance(expected,bool) or expected<0:raise WorkflowError('schedule_version_required','请刷新后修改发布安排',409)
        at=normalize_publish_at(payload.get('publish_at','')) if action=='reschedule' else ''
        if action=='reschedule' and not at:raise WorkflowError('publish_at_required','请选择预约时间')
        digest=hashlib.sha256(encode([action,at]).encode()).hexdigest()
        with self.db(True) as c:
            row,body=self._row(c,task_id,actor)
            ledger=self._ledger(body,c)
            previous=body.get('schedule_control') or {}
            if previous.get('operation_id')==op:
                if previous.get('request_sha')!=digest:raise WorkflowError('idempotency_conflict','同一操作标识内容已变化',409)
                ledger_id=None
            elif ledger:
                # Release this preparation DB transaction before taking the store's writer lock.
                ledger_id=int(ledger['id'])
            else:
                if previous.get('operation_id')==op:
                    if previous.get('request_sha')!=digest:raise WorkflowError('idempotency_conflict','同一操作标识内容已变化',409)
                else:
                    if expected!=body.get('schedule_version',0):raise WorkflowError('schedule_conflict','发布安排已变化，请刷新后重试',409)
                    if row['state']=='cancelled':raise WorkflowError('schedule_unavailable','任务已取消',409)
                    if row['state']=='enqueue_pending' and row['lease_until']>time.time():raise WorkflowError('schedule_busy','正在提交视频，请稍后修改发布安排',409)
                    if action=='reschedule':normalize_publish_at(at,future=True)
                    if body.get('shorts'):
                        from .shorts_store import move_slot
                        move_slot(c,task_id,at,cancel=action=='cancel')
                    body['publish_at']=at;body['schedule_version']=expected+1
                    body['schedule_state']='cancelled' if action=='cancel' else 'pending' if at else 'none'
                    body['schedule_control']={'action':action,'state':'confirmed','publish_at':at,'operation_id':op,'request_sha':digest,'message':'发布安排已保存'}
                    state='cancelled' if action=='cancel' else body.get('schedule_resume_state',body['status']) if body['status']=='schedule_missed' else body['status']
                    if body.get('regular_media') and state != 'cancelled' and body.pop('regular_approval',None):
                        body['versions'][-1]['approved'] = False
                        state = 'review'
                    body.pop('schedule_resume_state',None)
                    if body.get('error',{}).get('code')=='schedule_missed':body['error']={}
                    self._save(c,body,state)
                    if action=='cancel':c.execute("UPDATE youtube_auto_preparation SET lease_token='',lease_until=0 WHERE id=?",(task_id,))
                ledger_id=None
        if ledger_id is not None:
            self.engine_store.request_reviewed_youtube_schedule(ledger_id,action=action,publish_at=at,expected_version=expected,operation_id=op)
        else:
            offer_if_queued(body)
        return self.get_task(actor,task_id)

    def _mark_schedule_missed(self,c,body,resume_state):
        previous=body.get('error') or {}
        body['schedule_state']='missed';body['schedule_resume_state']=resume_state
        body['error']={'code':'schedule_missed','message':'已错过预约时间，请重新定时或选择立即发布',
                       'missed_at':previous.get('missed_at') or now()}
        self._save(c,body,'schedule_missed')

    def retry(self,actor,task_id):
        with self.db(True) as c:
            _,body=self._row(c,task_id,actor)
            publish_id=body.get('publish_id')
            if not publish_id:
                if body['status'] not in ('generation_failed','enqueue_failed'):raise WorkflowError('retry_unavailable','当前阶段不能重试',409)
                if body['status']=='generation_failed':
                    # An explicit owner/admin retry is a new paid-generation
                    # intent. Automatic lease recovery never changes this ID.
                    body['generation_retry_id']=uid()
                body['error']={};self._save(c,body,'queued_generation' if body['status']=='generation_failed' else 'enqueue_pending')
        if publish_id:self.engine_store.retry_reviewed_youtube(int(publish_id))
        else:offer_if_queued(body)
        return self.get_task(actor,task_id)

    def _claim(self):
        # With distributed execution this process only turns approved covers
        # into canonical publication work. Nodes exclusively own generation;
        # do not expire or mutate their queued/review/generating records here.
        enqueue_only=os.environ.get('PIPELINE_YOUTUBE_DISPATCH_ENABLED','0')=='1'
        pending_states="state='enqueue_pending'" if enqueue_only else "state IN ('queued_generation','review','enqueue_pending')"
        claim_states="state='enqueue_pending'" if enqueue_only else "state IN ('queued_generation','enqueue_pending')"
        with self.db(True) as c:
            pending=c.execute("SELECT * FROM youtube_auto_preparation WHERE "+pending_states+" AND lease_until<? AND lease_token NOT LIKE 'pipeline:%' AND NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='youtube:preparation:'||youtube_auto_preparation.id)",(time.time(),)).fetchall()
            for row in pending:
                body=json.loads(row['body'])
                if is_due(body.get('publish_at')) and not self._ledger(body,c):self._mark_schedule_missed(c,body,row['state'])
            # A interrupted generator is made visible for explicit retry; never silently make another paid generation.
            expired=[] if enqueue_only else c.execute("SELECT * FROM youtube_auto_preparation WHERE state='generating' AND lease_until<? AND lease_token NOT LIKE 'pipeline:%' AND NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='youtube:preparation:'||youtube_auto_preparation.id)",(time.time(),)).fetchall()
            for row in expired:
                body=json.loads(row['body']);body['error']={'code':'generation_interrupted','message':'封面生成中断，请重试'}
                self._save(c,body,'generation_failed')
            c.execute("UPDATE youtube_auto_notification SET state='unknown',message='提醒发送结果待核查，可从任务列表审核' WHERE state='sending' AND lease_until<?",(time.time(),))
            row=c.execute("SELECT * FROM youtube_auto_preparation WHERE "+claim_states+" AND lease_until<? AND lease_token NOT LIKE 'pipeline:%' AND NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='youtube:preparation:'||youtube_auto_preparation.id) ORDER BY created_at LIMIT 1",(time.time(),)).fetchone()
            if not row:return None
            body=json.loads(row['body']);token=uid();generation=row['state']=='queued_generation'
            body['status']='generating' if generation else 'enqueue_pending'
            c.execute('UPDATE youtube_auto_preparation SET state=?,body=?,lease_token=?,lease_until=? WHERE id=?',(body['status'],encode(body),token,time.time()+1800,body['id']))
            return body,token,generation

    def run_once(self,worker_id='worker'):
        if not self.enabled:return {'claimed':False}
        notification=self._notify_once()
        if notification.get('claimed'):return notification
        claimed=self._claim()
        if claimed:
            body,token,generation=claimed;task_id=body['id'];version=body['current_version']
            try:
                if generation:
                    if self.generate is None:raise WorkflowError('generator_unconfigured','封面生图服务尚未配置',503)
                    reference,material=self._prepare_reference(body)
                    with self.db(True) as c:
                        row,current=self._row(c,task_id)
                        if row['lease_token']!=token or row['state']!='generating' or row['version']!=version:return {'claimed':True,'stale':True}
                        current['reference_cover']=reference;current['material']=material
                        self._save(c,current)
                        body=current
                    output=self.generate(body,body['versions'][-1])
                    data=output if isinstance(output,bytes) else Path(output).read_bytes()
                    asset=self._store_image(body['creator'],data,generated=True)
                    with self.db(True) as c:
                        row,current=self._row(c,task_id)
                        if row['lease_token']!=token or row['state']!='generating' or row['version']!=version:return {'claimed':True,'stale':True}
                        current['versions'][-1]['asset_id']=asset['id'];current['versions'][-1]['created_at']=now();current['error']={}
                        if is_due(current.get('publish_at')):self._mark_schedule_missed(c,current,'review')
                        else:self._save(c,current,'review')
                        c.execute('UPDATE youtube_auto_preparation SET lease_token=?,lease_until=0 WHERE id=?',('',task_id))
                        c.execute("INSERT OR IGNORE INTO youtube_auto_notification(task_id,version,state) VALUES(?,?,'pending')",(task_id,version))
                else:
                    approved=body['versions'][-1]
                    if not approved.get('approved'):raise WorkflowError('cover_not_approved','封面尚未审核',409)
                    regular = body.get('regular_media')
                    if regular:
                        from .regular import review_token
                        if body.get('regular_approval') != review_token(body):
                            raise WorkflowError('regular_confirmation_required','请先确认最终成片和发布安排',409)
                    from .eligibility import assert_body_publishable
                    assert_body_publishable(body)
                    if body.get('shorts') and body['cover_source']=='auto':
                        asset={'path':'','sha256':''}
                    else:
                        with self.db() as c:asset=self._asset(c,approved['asset_id'],body['creator'])
                    m=body['material'];ch=body['channel']
                    if self.channel_directory is not None:
                        ch=self.channel_directory.validate(body['creator'],str(ch['id']),comment=bool(body['comment']),expected=ch)
                    ledger=self._ledger(body)
                    if not ledger:
                        from .pool_history import ensure_free
                        with self.db() as c:
                            pool_item=c.execute("SELECT * FROM youtube_channel_pool_item WHERE preparation_id=?",(task_id,)).fetchone()
                            if pool_item:
                                ensure_free(c,pool_item,task_id)
                    ledger=ledger or self.engine_store.enqueue_reviewed_youtube(
                        **({key: body[key] for key in ('production_template', 'production_language')}
                           if body.get('production_template') else {}),
                        **({'expected_source_sha256':regular['sha256'],'expected_source_size':regular['size_bytes']} if regular else {}),
                        preparation_id=task_id,source_material_id=m['id'],approved_cover_path=asset['path'],approved_cover_sha256=asset['sha256'],
                        operation_id='youtube-auto-'+task_id,job_id=(task_id if m.get('attribution') else m.get('source_job_id') or m.get('link_job_id') or task_id),content_id=m.get('content_id') or ('custom_source:'+m['id']),app_id='1479',
                        channel_local_id=str(ch['id']),channel_id=ch['channel_id'],youtube_account_id=ch['youtube_account_id'],source_kind='custom_source',source_url=m['url'],title=body['title'],
                        description_template=body['description_template'],description_rendered=body['description'],comment_text=body['comment'],duplicate_confirmed=False,
                        scopes=ch['scopes'],operator_user_id=body['creator']['user_id'],operator_name=body['creator'].get('name',''),
                        publish_at=body.get('publish_at',''),schedule_version=body.get('schedule_version',0),
                        **({'attribution_pending':True} if m.get('attribution') else {}))
                    if m.get('attribution'):
                        if self.attribution_links is None:raise WorkflowError('attribution_unavailable','归因服务不可用',503)
                        m=self.attribution_links.finalize(dict(m),ledger)
                    with self.db(True) as c:
                        row,current=self._row(c,task_id)
                        if row['lease_token']!=token:return {'claimed':True,'stale':True}
                        if m.get('attribution'):
                            current['material']=m
                            if current.get('shorts'):
                                from .shorts_store import bind
                                bind(c,current,ledger,m['long_url'])
                            changed=c.execute("UPDATE drama_youtube_publish SET reviewed_phase='upload' WHERE id=? AND preparation_id=? AND reviewed_phase='attribution_pending' AND status='queued' AND video_attempt_count=0 AND unknown_outcome=0 AND video_id='' AND resumable_session_uri='' AND lease_owner=''",(ledger['id'],task_id)).rowcount
                            if not changed and ledger.get('reviewed_phase')=='attribution_pending':raise WorkflowError('attribution_conflict','发布记录状态已变化',409)
                        current['publish_id']=ledger['id'];current['phase']='upload';current['error']={};self._save(c,current,'uploading')
                        c.execute('UPDATE youtube_auto_preparation SET lease_token=?,lease_until=0 WHERE id=?',('',task_id))
            except Exception as exc:
                with self.db(True) as c:
                    row,current=self._row(c,task_id)
                    if row['lease_token']==token:
                        code=getattr(exc,'code','generation_failed' if generation else 'enqueue_failed')
                        safe_messages={'youtube_previous_outcome_unknown':'同频道同素材的原任务结果待核对，请先处理原任务，避免重复发布', 'youtube_previous_publish_in_progress':'同频道同素材的原任务仍在发布，请查看原任务进度', 'youtube_token_refresh_unavailable':'频道授权刷新暂时不可用，请稍后重试', 'youtube_channel_identity_unavailable':'频道身份核验暂时不可用，请稍后重试'}
                        current['error']={'code':code, 'message':safe_messages.get(code) or (str(exc) if isinstance(exc,WorkflowError) else ('封面生成失败，请重试或手动上传' if generation else '发布准备失败，请检查频道与素材后重试'))}
                        self._save(c,current,'generation_failed' if generation else 'enqueue_failed')
                        c.execute('UPDATE youtube_auto_preparation SET lease_token=?,lease_until=0 WHERE id=?',('',task_id))
            return {'claimed':True,'task_id':task_id}
        return self._notify_once()

    def _notify_once(self):
        with self.db(True) as c:
            row=c.execute("SELECT n.task_id,n.version,p.body FROM youtube_auto_notification n JOIN youtube_auto_preparation p ON p.id=n.task_id WHERE n.state='pending' ORDER BY p.created_at LIMIT 1").fetchone()
            if not row:return {'claimed':False}
            body=json.loads(row['body']);version=row['version']
            if body['status']!='review' or version!=body['current_version']:
                c.execute("UPDATE youtube_auto_notification SET state='superseded' WHERE task_id=? AND version=?",(body['id'],version));return {'claimed':True}
            c.execute("UPDATE youtube_auto_notification SET state='sending',lease_until=? WHERE task_id=? AND version=?",(time.time()+120,body['id'],version))
        state='sent';message='飞书审核提醒已发送'
        try:
            if self.notify is None:raise WorkflowError('notification_unconfigured','飞书提醒服务未配置',503)
            self.notify(body,version,self.public_base+'/youtube-publish.html?task_id='+body['id']+'&version='+str(version))
        except WorkflowError as exc:state='failed';message=str(exc)
        except Exception:state='unknown';message='提醒发送结果待核查，可从任务列表审核'
        with self.db(True) as c:c.execute('UPDATE youtube_auto_notification SET state=?,message=?,lease_until=0 WHERE task_id=? AND version=?',(state,message,body['id'],version))
        return {'claimed':True,'task_id':body['id'],'notification':state}
