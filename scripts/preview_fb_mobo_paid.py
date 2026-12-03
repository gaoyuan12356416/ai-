"""Read-only current Page selections; never create a run, link or reservation."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace


def preview(template_id, runtime=None):
    sys.dont_write_bytecode = True
    pid = subprocess.check_output(['systemctl','show','fb-auto-post-service.service','--property=MainPID','--value'], text=True).strip()
    active = Path('/proc',pid,'cwd').resolve()
    selected_runtime = Path(runtime).resolve() if runtime else active
    env = dict(x.split('=',1) for x in Path('/proc',pid,'environ').read_bytes().decode().split('\0') if '=' in x)
    sys.path.insert(0,str(selected_runtime))
    for key in ('MOBOREELS_MACRO_ENV_FILE','MOBOREELS_INSTITUTION_USER_ID'):
        if key in env:os.environ[key]=env[key]
    from features.fb_auto_posts.core import FBAutoPostStore, utc_iso
    from features.fb_auto_posts.repositories import MaterialRepository, PagePoolRepository, ReadOnlyMySQL
    from features.fb_auto_posts import page_caption
    from features.fb_auto_posts.languages import page_language
    from features.fb_auto_posts.mobo_paid_metrics import priority, dates_for
    from features.fb_auto_posts.profile_material import choose_profile_material
    from features.fb_auto_posts.strategy import cooldown_content_ids, in_slot
    from features.fb_video_publish.guards import automatic_block, manual_block
    import pymysql
    db = sqlite3.connect('file:/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3?mode=ro',uri=True,timeout=15)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    def state():
        row=dict(db.execute('SELECT t.*,v.config_json,v.config_sha256 FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE t.id=?',(template_id,)).fetchone())
        config=json.loads(row.pop('config_json'))
        public={k:row[k] for k in ('id','name','status','current_version','config_sha256')}
        public['config']={k:v for k,v in config.items() if k!='message_template'}
        counts={table:db.execute('SELECT COUNT(*) FROM '+table+' WHERE template_id=?',(template_id,)).fetchone()[0] for table in ('fb_auto_run','fb_auto_task')}
        counts['fb_auto_publish_ledger']=db.execute('SELECT COUNT(*) FROM fb_auto_publish_ledger l JOIN fb_auto_task t ON t.id=l.task_id WHERE t.template_id=?',(template_id,)).fetchone()[0]
        return {'template':public,'counts':counts},row,config
    before, template, config = state()
    assert priority(config), 'preview_requires_normal_mobo_paid_template'
    now=datetime.now(timezone.utc)
    assert env['FB_AUTO_MYSQL_HOST']=='101.32.56.53' and int(env.get('FB_AUTO_MYSQL_PORT',63350))==63350
    def connection():
        conn=pymysql.connect(host=env['FB_AUTO_MYSQL_HOST'],port=63350,user=env['FB_AUTO_MYSQL_USER'],password=env['FB_AUTO_MYSQL_PASSWORD'],database=env.get('FB_AUTO_MYSQL_DATABASE','kunlunads_dev'),charset='utf8mb4',autocommit=True,connect_timeout=5,read_timeout=20,cursorclass=pymysql.cursors.DictCursor)
        with conn.cursor() as cur:
            cur.execute('SELECT @@read_only AS ro')
            assert cur.fetchone()['ro']==1
            cur.execute('SET SESSION MAX_EXECUTION_TIME=15000')
        return conn
    mysql=ReadOnlyMySQL(connection, schema=env.get('FB_AUTO_MYSQL_DATABASE','kunlunads_dev'))
    page_repo=PagePoolRepository(mysql)
    assert not page_repo.legacy_conflicts(config['group_ids']), 'legacy_page_pool_conflict'
    pages=page_repo.list_pages(config['group_ids'],is_admin=bool(template['scope_is_admin']),owner_user_id=str(template['owner_user_id']))
    # Bind only the pure, read-only cooldown method. Do not initialize a live store.
    store=object.__new__(FBAutoPostStore)
    store.now_fn=lambda:now
    excluded={p.page_id:store._cooldown_material_ids(db,p.page_id,int(config['cooldown_days'])) for p in pages}
    limit=min(5000,max(1000 if config.get('drama_cooldown_hours') else 500,max(map(len,excluded.values()),default=0)+100))
    captions=page_caption.load(db,template['created_by'],[p.page_id for p in pages])
    materials=MaterialRepository(mysql,now_fn=lambda:now)
    source_config=dict(config,_candidate_limit=limit,_profile_selection=False,
                       _page_caption_description=page_caption.needs_description(captions))
    snapshots=page_caption.candidate_snapshots(source_config,pages,materials,captions)
    rows=[]
    slot='readonly-preview:'+utc_iso(now)
    for page in pages:
        lang=page_language(page.language)
        row=dict(page_id=page.page_id,page_name=page.page_name,language=lang,group_ids=list(page.group_ids),eligible_token_count=page.eligible_token_count)
        reason=automatic_block(db,page.page_id) or manual_block(db,page.page_id) or ('' if lang else 'fb_auto_page_language_missing')
        if not reason and not in_slot(config,page.page_id,slot,manual=True):reason='fb_auto_page_frequency_limit'
        if not reason and page.eligible_token_count<=0:reason='fb_page_missing_eligible_token'
        material=None
        if not reason:
            snapshot=snapshots[page.page_id]
            scoped=[m for m in snapshot.candidates if page_caption.material_eligible(config,page.page_id,m,captions)]
            blocked=cooldown_content_ids(db,page.page_id,utc_iso(now),int(config.get('drama_cooldown_hours',0)),utc_iso(now))
            candidates=[m for m in scoped if m.content_id not in blocked]
            material,audit=choose_profile_material(candidates,excluded[page.page_id],decision=SimpleNamespace(reason=''),snapshot=snapshot,candidate_limit=limit,materials=materials,config=config,page_id=page.page_id,slot_key=slot,scores={})
            row['candidate_counts']=dict(before_page_cooldown=len(scoped),after_drama_cooldown=len(candidates),excluded_materials=len(excluded[page.page_id]))
            if material is None:
                reason=('fb_auto_no_video_after_drama_cooldown' if scoped and not candidates else
                        'fb_auto_no_video_after_material_cooldown' if candidates and all(m.material_id in excluded[page.page_id] for m in candidates) else 'fb_auto_no_eligible_video')
            else:
                row.update(story_id=material.content_id,drama_name=material.drama_name,
                           drama_spend=str(material.drama_spend) if material.drama_spend is not None else None,
                           material_id=material.material_id,material_name=material.material_name,
                           material_spend=str(material.material_spend) if material.material_spend is not None else None,
                           material_duration_seconds=str(material.duration_seconds),metric_dates=list(snapshot.metric_dates),selection_audit=audit)
        row.update(ok=material is not None,skip_reason=reason)
        rows.append(row)
    after,_,_=state()
    assert before==after, 'template_or_ledger_changed_during_preview'
    end=datetime.now(timezone.utc)
    result=dict(template_id=template_id,runtime=str(selected_runtime),active_runtime=str(active),
                started_utc=utc_iso(now),finished_utc=utc_iso(end),elapsed_seconds=round((end-now).total_seconds(),2),
                before=before,after=after,config_and_ledger_unchanged=True,reserved=False,
                stage='native_candidate_and_page_guards_without_run_or_reservation',metric_dates=list(dates_for(config,now)),
                page_count=len(rows),selected=sum(r['ok'] for r in rows),skip_reasons=dict(Counter(r['skip_reason'] for r in rows if not r['ok'])),
                candidates_by_language={lang:len(snapshots[p.page_id].candidates) for p in pages if (lang:=page_language(p.language)) and p.page_id in snapshots},pages=rows)
    db.close()
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template-id',type=int,required=True)
    parser.add_argument('--runtime',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    result=preview(args.template_id,args.runtime)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('pages','before','after')},ensure_ascii=False),flush=True)
