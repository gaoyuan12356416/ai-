"""Native Page pool candidates and immutable promotion receipt."""
from decimal import Decimal
import json
from features import maiya_client as api
from features.fb_video_publish.moboreels import MoboreelsFBError
from features.drama_launch_window import bounds


def validate(config):
    from .repositories import RepositoryError
    if (config['drama_rule'].get('resource_type_v2') or config.get('feedback_selection',{}).get('enabled')
            or config.get('hit_drama_publish') or config.get('hit_material_publish')):
        raise RepositoryError('netshort_rules','麦芽不支持其他产品的剧目分类、爆剧或旧帖效果选材',409)
    from .mobo_paid_metrics import requested
    if requested(config):
        raise RepositoryError('netshort_metrics','麦芽尚无投放指标，请清空消耗和 ROAS 条件',409)


def snapshots(config,pages,repo):
    from .repositories import MaterialCandidate,CandidateSnapshot,RepositoryError,_https
    from .languages import page_language
    from features.social_material_effects.selection import facebook_rules
    from .drama_limit import PagePercentiles
    validate(config)
    try:
        rows=api.call('fb','catalog',uid=config['_template_uid'])
    except api.Unavailable as exc:
        raise RepositoryError('netshort_source',str(exc),503) from None
    current=repo.now_fn()
    window=config.get('drama_launch_window_days',0)
    start,end=bounds(window,int(current.timestamp()))
    by_lang={}
    r=config['material_rule']
    for lang in {page_language(p.language) for p in pages} - {''}:
        social=facebook_rules(config,lang,'netshort',now=current)
        candidates=[]
        population=set()
        for row in rows:
            if page_language(row['language'])!=lang or (window and not start<=row['published']<=end):
                continue
            mid,cid=row['material_id'],row['cid']
            duration=Decimal(row['duration_ms'])/1000
            if not r['duration_min_seconds']<=duration<=r['duration_max_seconds']:
                continue
            url=_https(row['url'])
            if not url or not social.matches('drama',cid) or not social.matches('material',cid,mid):
                continue
            population.add(cid)
            candidates.append(MaterialCandidate(mid,cid,url,row['name'],row['title'],lang,duration,
                None,None,None,None,'netshort',row['description'] or row['title'],'NetShort',
                row['published'],social.audit(cid,mid)))
        for level in ('material','drama'):
            if social.sorts(level):
                candidates.sort(key=lambda m:social.rank(level,m.content_id,m.material_id))
        ranks=None
        if social.percent_active and config.get('_drama_depths'):
            ranks=PagePercentiles(social,population,((m.content_id,m.material_id) for m in candidates))
        else:
            candidates=social.filter_candidates(candidates,population)
        by_lang[lang]=CandidateSnapshot(tuple(candidates),(),(),page_percentiles=ranks)
    return {p.page_id:by_lang[page_language(p.language)] for p in pages if page_language(p.language)}


def freeze(store, current, frozen):
    mat=frozen['material']
    if (str(mat['material_id'])!=current['material_id'] or str(mat['content_id'])!=current['content_id']
            or mat['media_url']!=current['source_media_url']):
        raise MoboreelsFBError('麦芽原片与任务不一致')
    uid=frozen['creator']['user_id']
    try:
        if frozen.get('link'):
            link=frozen['link']
            if (current['short_url']!=link['short_url'] or current['long_url']!=link['target_url']
                    or current['message_text']!=link['message'] or current['page_id']!=link['page_id']):
                raise MoboreelsFBError('麦芽 Page 文案或追剧短链已变化')
            api.call('fb','check',uid=uid,mid=current['material_id'],cid=current['content_id'],url=mat['media_url'])
            return current
        data=api.prepare('fb',uid,current['material_id'],current['content_id'],current['page_id'],
                       group=str(current['group_id']),operation='fb:'+str(current['id']),url=mat['media_url'])
    except api.Unavailable as exc:
        raise MoboreelsFBError(str(exc)) from None
    message=data['copy']['body']
    if not message or len(message)>5000:
        raise MoboreelsFBError('麦芽正文长度无效')
    frozen['link']=dict(short_url=data['short_url'],target_url=data['target_url'],link_id=data['link_id'],
                        page_id=current['page_id'],message=message,origin=data['origin'])
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        changed=conn.execute("""UPDATE fb_auto_task SET moboreels_json=?,message_text=?,short_url=?,long_url=?
          WHERE id=? AND status=? AND status IN ('planned','preparing','ready','running')
          AND moboreels_json=? AND lease_owner IS ? AND lease_expires_at_utc IS ? AND unknown_outcome=0""",
          (json.dumps(frozen,ensure_ascii=False),message,data['short_url'],data['target_url'],current['id'],
           current['status'],current['moboreels_json'],current['lease_owner'],current['lease_expires_at_utc'])).rowcount
        if changed!=1:
            raise MoboreelsFBError('麦芽任务或租约已变化，已保留原回执')
        conn.commit()
        return dict(conn.execute("SELECT * FROM fb_auto_task WHERE id=?",(current['id'],)).fetchone())
