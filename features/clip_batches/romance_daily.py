"""Scheduled adult romance openings. The existing manual template still requires review."""
from collections import Counter, defaultdict
from datetime import timedelta
import hashlib
import json
import re
import subprocess

from ai_video_editing.catalog import LANGUAGES, literal
from ai_video_editing.runtime import check, Fault
from . import automation, recut_publish as pub, romance_languages

SOURCE = 'romance_catalog'
PRODUCTS = {2373: 'moboreels', 3214: 'dramawave'}
SUPPORTED = {'en', 'ja', 'ko', 'de', 'es', 'pt', 'fr', 'zh-tw', 'zh-cn', 'zh', 'pl'}


def active(cfg):
    return cfg.get('style') == 'dw_romance' and isinstance(cfg.get('recut'),dict) and cfg['recut'].get('source') == SOURCE


def normalize(data, cfg):
    raw = data['recut']
    picks = raw.get('targets')
    check(PRODUCTS.get(cfg['product_id']) == cfg['catalog'] and
          (cfg['product_id'] != 2373 or cfg['free_only']), 'product', 'MoboShort 仅限免费集，DramaWave 使用社媒产品')
    check(cfg['intake'] == 'auto' and cfg['mode'] == 'independent' and cfg['distribution'] == 'total'
          and cfg['max_seconds'] in range(60, 181) and cfg.get('max_materials') == 3,
          'config', '自动亲密戏每天最多三条，独立剪辑，成片复核后入库')
    check(isinstance(picks,list) and len(picks)==2 and all(isinstance(t,dict) for t in picks)
          and sorted(str(t.get('channel')) for t in picks)==['fb','x'],
          'destination','须关联各自的 X 和 Facebook 发布模板')
    check(raw.get('scheduled') is True and raw.get('schedule_mode','fixed')=='fixed'
          and not raw.get('times') and not raw.get('weekdays'), 'time', '请选择每日固定时间')
    cfg['recut']=dict(source=SOURCE,daily=3)


def counts(cfg):
    """Resolve current inventory, not historic posting counts or the owner's display language."""
    snapshots = {}
    for t in cfg['recut']['targets']:
        lane = t['channel']
        extra = 't.scope_is_admin admin,t.owner_user_id uid,' if lane == 'fb' else ''
        row = pub.read(pub.DB[lane], f"""SELECT {extra}v.config_json FROM {lane}_auto_template t
            JOIN {lane}_auto_template_version v ON t.id=v.template_id AND t.current_version=v.version
            WHERE t.id=? AND t.current_version=?""", (t['template'],cfg['destinations'][automation.key(t)]['version']))
        if not row:
            continue
        row = row[0]
        values = json.loads(row['config_json'])
        group = values['account_ids'] if lane == 'x' else [values['group_ids'],bool(row['admin']),str(row['uid'])]
        try:
            current = romance_languages.distribution(lane,[group])[0]
        except (OSError,RuntimeError,ValueError,KeyError,subprocess.SubprocessError):
            continue
        snapshots[lane] = Counter({k:v for k,v in current.items() if k in SUPPORTED and v > 0})
    check(any(snapshots.values()),'languages','暂未读到可发布的频道语种',503)
    if len(snapshots) == 2:
        common = snapshots['x'] & snapshots['fb']
        check(common,'languages','两端暂无共同可发布语种',503)
    else:
        common = next(iter(snapshots.values()))
    return common, snapshots


# Text only builds a shortlist. It can never authorize an opening or a post.
ACTIONS = re.compile(r'一夜情|一夜缠绵|一夜荒唐|禁忌之恋|禁欲|欲望|诱惑|诱爱|撩拨|暧昧|'
                     r'one[- ]night|forbidden (?:love|romance|desire)|steamy|seduc|passionate|temptation|desire|'
                     r'una noche|prohibid|seducir|pasión|誘惑|禁断|一夜の|원나잇|유혹|금단|verführ|leidenschaft',re.I)
THEMES = re.compile(r'甜宠|先婚后爱|隐婚|黑手党|豪门|契约婚姻|假结婚|闪婚|霸总|追妻|破镜重圆|'
                    r'marriage|husband|wife|bride|billionaire|mafia|lover|romance|romántic|mafioso|夫婦|結婚|결혼|남편|ehefrau',re.I)
AVOID = re.compile(r'未成年|未满|高中生|校园|强迫|强暴|强奸|下药|迷奸|近亲|乱伦|'
                   r'\b(?:teen(?:age|ager)?|underage|minor|high[- ]school|schoolgirl|stepbrother|stepsister|incest|rape[ds]?|drugged|unconscious)\b|'
                   r'\b(?:1[0-7])[- ](?:year|yr)s?[- ]old\b|未成年|高校生|미성년',re.I)


def ranked(rows, day, blocked):
    pool = defaultdict(list)
    for r in rows:
        if not r['rid'] or r['rid'] in blocked or not r['cid']:
            continue
        text = ' '.join(str(r.get(k) or '') for k in ('title','tags','intro'))
        if AVOID.search(text):
            continue
        points = 6*len(set(ACTIONS.findall(text))) + min(4, len(set(THEMES.findall(text))))
        if points < 2:
            continue
        tie = hashlib.sha256((day.isoformat()+'/'+r['rid']).encode()).hexdigest()
        pool[r['lang']].append((-points, tie, r))
    return {lang:[e[2] for e in sorted(v,key=lambda x:x[:2])] for lang,v in pool.items()}


def catalog_rows(sources, cfg, languages):
    cat, schema = sources.cat, sources.db.database
    if cfg['catalog'] == 'moboreels':
        langs = [str(k) for k,v in LANGUAGES.items() if v in languages]
        if not langs:
            return []
        rows=cat.query(f"""SELECT HEX(JSON_OBJECT('cid',CAST(story_id AS CHAR),'title',story_name,'lang',lang_id,
            'tags',LEFT(c_name,150),'intro',LEFT(introduce,500),
            'rid',CAST(story_id AS CHAR)))
            FROM ads_ai.cdreader_koc_drama d WHERE {cat.mobo_scope}
            AND lang_id IN ({','.join(langs)}) AND payepisfrom>=3
            AND (source_publish_time IS NULL OR source_publish_time<=NOW())
            ORDER BY story_id DESC LIMIT 780""")
        for r in rows:
            r['lang'] = LANGUAGES.get(r['lang'])
        return rows
    langs=','.join(literal(k) for k in sorted(languages))
    return cat.query(f"""SELECT HEX(JSON_OBJECT('cid',CAST(i.content_id AS CHAR),'title',i.name,
            'lang',i.language,'rid',CAST(i.series_code AS CHAR),'tags',LEFT(r.labels,200),'intro',LEFT(r.`desc`,500)))
        FROM (SELECT app,content_id,country,name,language,series_code FROM {schema}.ads_drama_info FORCE INDEX(app_id)
              WHERE app_id=1479 AND release_status=1 AND language IN ({langs}) AND series_code IS NOT NULL
              AND (published_at IS NULL OR published_at<=NOW()) ORDER BY id DESC LIMIT 1600) i
        JOIN {cat.dw_table} r FORCE INDEX(actcld) ON r.app=i.app AND r.content_id=i.content_id AND r.type=2
        AND r.country=i.country AND r.language=i.language AND r.sub_number=1 AND r.app_id=1479
        WHERE r.sub_url<>'' LIMIT 1800""")


def inventory(db, tid, day):
    # One accepted cut, one reserved slot. Never free a slot for a slow, unknown or failed upload.
    return db.execute("""SELECT json_extract(t.target,'$.input_id') rid,json_extract(t.target,'$.language') lang,
        t.done,t.id,t.error,EXISTS(SELECT 1 FROM outputs o WHERE o.target=t.id AND o.intake!='rejected') reserved
        FROM recut_run r JOIN targets t ON t.batch=r.bid WHERE r.template=? AND r.day=?""",(tid,day)).fetchall()


def remaining(rows):
    return max(0, min(9-len(rows), 3-sum(1 for r in rows if not r['done'] or r['reserved'])))


def slot(db,cfg,day):
    date=day.isoformat()
    runs=db.execute('SELECT slot,bid,stage FROM recut_run WHERE template=? AND day=? ORDER BY slot',
                    (cfg['id'],date)).fetchall()
    if not cfg['enabled'] or cfg['updated_at'][:10] > date:
        return []
    if not runs:
        return [(1,cfg['recut']['time'])]
    if not runs[-1]['bid'] or runs[-1]['slot']>=9:
        return []
    rows=inventory(db,cfg['id'],date)
    if not remaining(rows):
        return []
    return [(runs[-1]['slot']+1,cfg['recut']['time'])]


def choose(store, cfg, day):
    coverage,snapshots = counts(cfg)
    langs = set(coverage)
    with store.db() as db:
        current=inventory(db,cfg['id'],day.isoformat())
        blocked={v[0] for v in db.execute("""SELECT DISTINCT json_extract(t.target,'$.input_id')
            FROM recut_run r JOIN targets t ON t.batch=r.bid WHERE r.template=? AND r.day>=?""",
            (cfg['id'],(day-timedelta(days=7)).isoformat()))}
    taken=Counter(r['lang'] for r in current if not r['done'] or r['reserved'])
    pool=ranked(catalog_rows(store.sources,cfg,langs),day,blocked if cfg['catalog']=='dramawave' else set())
    choices=[]
    for lang in langs:
        seen=set()
        for row in pool.get(lang,[]):
            if row['rid'] not in seen:
                choices.append(row)
                seen.add(row['rid'])
            if len(seen)>=(min(35, 8+len(blocked)) if cfg['catalog']=='moboreels' else 6):break
    ids=list(dict.fromkeys(r['cid'] for r in choices))
    info=dict(day=day.isoformat(),languages=snapshots,shortlist=len(ids),available=0)
    if not ids:
        return [],info
    if cfg['catalog']=='moboreels':
        keys=','.join(literal(v) for v in ids)
        info_rows=store.sources.cat.query(f"""SELECT HEX(JSON_OBJECT('cid',CAST(content_id AS CHAR),'rid',CAST(MAX(series_code) AS CHAR)))
           FROM {store.sources.db.database}.ads_drama_info FORCE INDEX(ac)
           WHERE app_id=2373 AND content_id IN ({keys}) AND release_status=1 GROUP BY content_id""")
        resources={v['cid']:v['rid'] for v in info_rows if v['rid']}
        choices=[dict(r,rid=resources[r['cid']]) for r in choices if r['cid'] in resources]
    data=store.sources._lookup(cfg['catalog'],'drama',ids)
    items=[]
    while choices and len(items)<remaining(current):
        choices.sort(key=lambda r:(taken[r['lang']],-coverage[r['lang']],r['lang']))
        r=choices.pop(0)
        if r['rid'] in blocked:continue
        versions=store.sources._versions(dict(cfg,languages=[r['lang']]),data.get(r['cid'],[]))
        pick=next((v for v in versions if not v['error'] and len(v['episodes'])>=2),None)
        if not pick or pick['language']!=r['lang']:continue
        pick['episodes']=pick['episodes'][:12]
        store.sources._allocate([pick],r['rid'],1,False)
        items.append(pick)
        blocked.add(r['rid'])
        taken[r['lang']]+=1
    info['available']=len(items)
    return items, info


def scheduled(store, actor, cfg, day, slot, at):
    from . import recut_schedule
    view = store.preview(actor, {"template_id": cfg["id"], "version": cfg["version"]}, scheduled=True)
    items = [dict(key=v["key"], count=1) for v in view["items"] if v["count"]]
    check(view["board_summary"]["day"] == day.isoformat(), "day", "选剧日期已变更", 503)
    info = dict(day=day.isoformat(), slot=slot, scheduled_at=at)
    if not items:
        recut_schedule.no_batch(store, cfg, dict(info, board=view["board_summary"]), "无合格候选",
                                "今日暂无新的合格剧目，未使用普通亲吻补量")
        return
    return store.create(actor, dict(operation_id=recut_schedule.operation_id(cfg["id"], info),
                                    token=view["token"], items=items), recut=info)
