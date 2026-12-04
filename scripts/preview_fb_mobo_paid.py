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


def preview(template_id, runtime=None, max_pages_per_material=None):
    sys.dont_write_bytecode = True
    pid = subprocess.check_output(['systemctl','show','fb-auto-post-service.service','--property=MainPID','--value'], text=True).strip()
    active = Path('/proc',pid,'cwd').resolve()
    selected_runtime = Path(runtime).resolve() if runtime else active
    env = dict(x.split('=',1) for x in Path('/proc',pid,'environ').read_bytes().decode().split('\0') if '=' in x)
    sys.path.insert(0,str(selected_runtime))
    for key in ('MOBOREELS_MACRO_ENV_FILE','MOBOREELS_INSTITUTION_USER_ID','FB_AUTO_PROFILE_ROOT'):
        if key in env:os.environ[key]=env[key]
    from features.fb_auto_posts.core import FBAutoPostStore, utc_iso
    from features.fb_auto_posts.repositories import MaterialRepository, PagePoolRepository, ReadOnlyMySQL
    from features.fb_auto_posts import mobo_allocation, page_caption, upcoming
    from features.fb_auto_posts.languages import page_language
    from features.fb_auto_posts.mobo_paid_metrics import priority, dates_for
    from features.fb_auto_posts.material_quota import effective_limit
    from features.fb_auto_posts.profile_selection import load_profiles
    from features.fb_auto_posts.strategy import in_slot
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
    if max_pages_per_material is not None:
        from features.fb_auto_posts.validation import _strict_int
        limit = _strict_int(max_pages_per_material, '每批每个原始素材的账号上限', 0, 2**53 - 1)
        config = dict(config, max_pages_per_material=limit)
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
    captions=page_caption.load(db,template['created_by'],[p.page_id for p in pages])
    materials=MaterialRepository(mysql,now_fn=lambda:now)
    plan = upcoming.discover(materials, config, now) if upcoming.enabled(config) else None
    reviews = upcoming.reviews(materials, plan, [page_language(p.language) for p in pages], now)
    source_config=dict(config, _profile_selection=True,
                       _page_caption_description=page_caption.needs_description(captions))
    if plan is not None:
        source_config['_mobo_reviews'] = reviews
    snapshots=page_caption.candidate_snapshots(source_config,pages,materials,captions)
    source_languages = {p.page_id: page_language(p.language) for p in pages}
    pages=page_repo.list_pages(config['group_ids'],is_admin=bool(template['scope_is_admin']),owner_user_id=str(template['owner_user_id']))
    assert not page_repo.legacy_conflicts(config['group_ids']), 'legacy_page_pool_conflict'
    assert all(not page_language(p.language) or source_languages.get(p.page_id) == page_language(p.language)
               for p in pages), 'page_scope_or_language_changed_during_preview'
    profiles = load_profiles([p.page_id for p in pages])
    rows=[]
    slot='readonly-preview:'+utc_iso(now)
    identity = [template_id, template['current_version'], slot]
    db.execute('BEGIN')
    for page in pages:
        lang=page_language(page.language)
        row=dict(page_id=page.page_id,page_name=page.page_name,language=lang,group_ids=list(page.group_ids),eligible_token_count=page.eligible_token_count)
        reason=automatic_block(db,page.page_id) or manual_block(db,page.page_id) or ('' if lang else 'fb_auto_page_language_missing')
        if not reason and not in_slot(config,page.page_id,slot,manual=True):reason='fb_auto_page_frequency_limit'
        if not reason and page.eligible_token_count<=0:reason='fb_page_missing_eligible_token'
        row.update(ok=False, skip_reason=reason)
        rows.append(row)
    times = {r['page_id']: utc_iso(now) for r in rows if not r['skip_reason']}
    picks = mobo_allocation.allocate(store, db, config, times, snapshots, captions, profiles, identity, utc_iso(now))
    for row in rows:
        pick = picks.get(row['page_id'])
        if pick is None:
            continue
        material = pick.material
        row.update(ok=material is not None, skip_reason=pick.reason, candidate_counts=pick.counts)
        review = reviews.get(row['language'])
        if material is None and review is not None and review.retry_at is not None and (
                pick.reason == 'fb_auto_no_eligible_video' or review.pending and pick.reason in {
                    'fb_auto_no_video_after_drama_cooldown', 'fb_auto_no_video_after_material_cooldown', mobo_allocation.EXHAUSTED}):
            row['skip_reason'] = upcoming.WAIT_REASON
        if material is not None:
            allocation = pick.selection['mobo_allocation']
            row.update(story_id=material.content_id, drama_name=material.drama_name,
                       drama_spend=allocation['drama_spend'], material_id=material.material_id,
                       material_name=material.material_name, material_spend=allocation['material_spend'],
                       material_duration_seconds=str(material.duration_seconds),
                       metric_dates=allocation['metric_dates'], selection_audit=pick.selection)
    db.rollback()
    selected_ids = [row['material_id'] for row in rows if row['ok']]
    limit = effective_limit(config)
    peak = max(Counter(selected_ids).values(), default=0)
    assert not limit or peak <= limit, 'cross_page_material_limit_exceeded'
    after,_,_=state()
    assert before==after, 'template_or_ledger_changed_during_preview'
    end=datetime.now(timezone.utc)
    result=dict(template_id=template_id,runtime=str(selected_runtime),active_runtime=str(active),
                started_utc=utc_iso(now),finished_utc=utc_iso(end),elapsed_seconds=round((end-now).total_seconds(),2),
                before=before,after=after,config_and_ledger_unchanged=True,reserved=False,
                stage='native_run_allocation_readonly',metric_dates=list(dates_for(config,now)),
                distinct_materials=len(set(selected_ids)), max_pages_per_material=limit, peak_pages_per_material=peak,
                limit_override=max_pages_per_material is not None,
                profile_version=profiles[1].get('version', ''),
                page_count=len(rows),selected=sum(r['ok'] for r in rows),skip_reasons=dict(Counter(r['skip_reason'] for r in rows if not r['ok'])),
                candidates_by_language={lang:len(snapshots[p.page_id].candidates) for p in pages if (lang:=page_language(p.language)) and p.page_id in snapshots},pages=rows)
    db.close()
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template-id',type=int,required=True)
    parser.add_argument('--runtime',type=Path)
    parser.add_argument('--max-pages-per-material', type=int, help='read-only override for this preview')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    result=preview(args.template_id,args.runtime,args.max_pages_per_material)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('pages','before','after')},ensure_ascii=False),flush=True)
