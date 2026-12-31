"""Scheduled adult romance openings. The existing manual template still requires review."""
from collections import Counter, defaultdict
from datetime import timedelta
import sqlite3
import hashlib
import json
import re
import subprocess

from ai_video_editing.catalog import LANGUAGES, literal
from ai_video_editing.runtime import check, Fault
from . import automation, netshort, recut_publish as pub, romance_languages
from .sources import PRODUCTS

SOURCE = 'romance_catalog'
FREE_ONLY = {2373, netshort.PRODUCT}
SUPPORTED = {'en', 'ja', 'ko', 'de', 'es', 'pt', 'fr', 'zh-tw', 'zh-cn', 'zh', 'pl'}


def active(cfg):
    return cfg.get('style') == 'dw_romance' and isinstance(cfg.get('recut'),dict) and cfg['recut'].get('source') == SOURCE


def normalize(data, cfg):
    raw = data['recut']
    check(PRODUCTS.get(cfg['product_id']) == cfg['catalog'], 'product', '请使用与入库产品对应的剧库')
    check(cfg['product_id'] not in FREE_ONLY or cfg['free_only'], 'product', '该产品仅支持免费集')
    check(cfg['intake'] == 'auto' and cfg['mode'] == 'independent' and cfg['distribution'] == 'total'
          and cfg['max_seconds'] in range(60, 181),
          'config', '自动亲密戏使用独立剪辑，成片 60–180 秒，自动复核后入库')
    # The editor has one total per execution. Keep the stored cap and old daily field in sync.
    goal = cfg.get('max_materials', raw.get('daily'))
    copies = raw.get('copies', data.get('default_count', 1))
    check(all(type(n) is int and 0 < n <= 9007199254740991 for n in (goal, copies)),
          'count', '每次制作条数和每剧最多条数请填写正整数')
    check(all(lang in SUPPORTED for lang in cfg['languages']), 'language', '请选择自动选剧支持的语言')
    cfg.update(max_materials=goal, recut=dict(source=SOURCE, daily=goal, copies=copies))


def destination(cfg, target):
    bindings = cfg.get('destinations', {})
    return bindings.get(automation.key(target)) or bindings.get(target['channel']) or cfg.get('destination', {})


def preserve_runs(cfg, prior):
    """An edit never adds a destination to an existing batch or resurrects a revoked one."""
    if not (prior and active(cfg) and prior['enabled'] and cfg['enabled']
            and cfg['product_id'] == prior['product_id']):
        return
    cfg['review_since'] = prior.get('review_since', prior['version'])
    old = {automation.key(t): destination(prior,t)['version'] for t in automation.bindings(prior['recut'])}
    cfg['binding_since'] = {
        automation.key(t): prior.get('binding_since', {}).get(automation.key(t), prior['version'])
        for t in automation.bindings(cfg['recut'])
        if old.get(automation.key(t)) == destination(cfg,t)['version']
    }


def matches(current, frozen, target=None):
    if current['version'] == frozen['version']:
        return True
    if not (active(frozen) and active(current) and current['enabled']
            and current.get('review_since',current['version']) <= frozen['version'] < current['version']):
        return False
    if not target:
        return True
    return current.get('binding_since',{}).get(automation.key(target),current['version']) <= frozen['version']


def counts(cfg):
    """Aggregate same-platform accounts, then prefer languages shared by the selected platforms."""
    allowed = set(cfg.get('languages') or SUPPORTED) & SUPPORTED
    targets = automation.bindings(cfg['recut'])
    if not targets:
        return Counter({k:1 for k in sorted(allowed)}), {}
    groups = defaultdict(list)
    snapshots = {}
    for t in targets:
        lane = t['channel']
        extra = 't.scope_is_admin admin,t.owner_user_id uid,' if lane == 'fb' else ''
        try:
            rows = pub.read(pub.DB[lane], f"""SELECT {extra}v.config_json FROM {lane}_auto_template t
                JOIN {lane}_auto_template_version v ON t.id=v.template_id AND t.current_version=v.version
                WHERE t.id=? AND t.current_version=?""", (t['template'], destination(cfg,t)['version']))
            if not rows:
                continue
            row = rows[0]
            values = json.loads(row['config_json'])
            groups[lane].append([values['group_ids'],bool(row['admin']),str(row['uid'])]
                                if lane=='fb' else values['account_ids'])
        except (OSError,sqlite3.Error,ValueError,KeyError):
            continue
    for lane, selected in groups.items():
        try:
            pools = romance_languages.distribution(lane, selected)
        except (OSError,RuntimeError,ValueError,KeyError,subprocess.SubprocessError,Fault):
            continue
        counts = Counter()
        for pool in pools:
            counts.update({k:v for k,v in pool.items() if k in allowed and v > 0})
        if counts:
            snapshots[lane] = counts
    check(snapshots,'languages','暂未读到所选发布模板的可用语种',503)
    common = next(iter(snapshots.values())).copy()
    for c in snapshots.values():
        common &= c
    return common or sum(snapshots.values(),Counter()), snapshots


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
    if cfg['catalog'] == 'netshort':
        return [dict(cid=r['cid'], rid=r['series_code'], lang=r['language'], title=r['title'],
                     tags=r['tags'], intro=r['description'][:500])
                for r in netshort.library().recent(languages) if r['free'] >= 2]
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


def inventory(db, tid, day, at=None):
    # A pending render and any unresolved intake or post still reserve their places.
    return db.execute("""SELECT json_extract(t.target,'$.input_id') rid,json_extract(t.target,'$.language') lang,
        t.done,t.id,t.error, json_extract(t.target,'$.count') requested,
        CASE WHEN NOT t.done THEN json_extract(t.target,'$.count') ELSE
        (SELECT count(*) FROM outputs o WHERE o.target=t.id AND o.intake!='rejected'
           AND NOT (o.intake='' AND json_extract(o.output,'$.status')='failed')) END reserved
        FROM recut_run r JOIN targets t ON t.batch=r.bid WHERE r.template=? AND r.day=?
        AND (? IS NULL OR json_extract(r.info,'$.scheduled_at')=?)""",(tid,day,at,at)).fetchall()


def remaining(rows, goal):
    # Bound replacements to the same three attempts per requested cut as before.
    return max(0, min(3*goal-sum(r['requested'] for r in rows), goal-sum(r['reserved'] for r in rows)))


def slot(db,cfg,day):
    from .recut_schedule import times
    # Each Beijing clock time owns its budget. Slot remains a unique ledger number,
    # including when a replacement runs between two of the day's regular executions.
    p=cfg['recut']
    if not cfg['enabled'] or not p.get('scheduled') or day.isoweekday() not in p.get('weekdays',range(1,8)):
        return []
    date=day.isoformat()
    runs=db.execute("""SELECT slot,bid,version,json_extract(info,'$.scheduled_at') at
        FROM recut_run WHERE template=? AND day=? AND slot>0 ORDER BY slot""",(cfg['id'],date)).fetchall()
    latest={r['at']:r for r in runs}
    waiting=[at for _,at in times(cfg,day) if at not in latest]
    for at, run in latest.items():
        if at and run['bid'] and run['version']==cfg['version'] and remaining(inventory(db,cfg['id'],date,at),p['daily']):
            waiting.append(at)
    start=runs[-1]['slot']+1 if runs else 1
    return list(enumerate(sorted(waiting), start))


def choose(store, cfg, day, at):
    coverage,snapshots = counts(cfg)
    langs = set(coverage)
    with store.db() as db:
        current=inventory(db,cfg['id'],day.isoformat(),at)
        blocked={v[0] for v in db.execute("""SELECT DISTINCT json_extract(t.target,'$.input_id')
            FROM recut_run r JOIN targets t ON t.batch=r.bid WHERE r.template=? AND r.day>=?
            AND json_extract(t.target,'$.catalog')=?""",
            (cfg['id'],(day-timedelta(days=7)).isoformat(),cfg['catalog']))}
    left = remaining(current,cfg['recut']['daily'])
    copies = cfg['recut'].get('copies',1)
    needed = (left+copies-1)//copies
    taken=Counter()
    for r in current:
        taken[r['lang']] += r['reserved']
    pool=ranked(catalog_rows(store.sources,cfg,langs),day,set() if cfg['catalog']=='moboreels' else blocked)
    choices=[]
    for lang in langs:
        seen=set()
        for row in pool.get(lang,[]):
            if row['rid'] not in seen:
                choices.append(row)
                seen.add(row['rid'])
            if len(seen)>=max(needed+3,6)+(len(blocked) if cfg['catalog']=='moboreels' else 0):break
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
    while choices and left:
        choices.sort(key=lambda r:(taken[r['lang']],-coverage[r['lang']],r['lang']))
        r=choices.pop(0)
        if r['rid'] in blocked:continue
        rows=data.get(r['cid'],[])
        if cfg['catalog']=='netshort':
            rows=[v for v in rows if v['series_code']==r['rid']]
        versions=store.sources._versions(dict(cfg,languages=[r['lang']]),rows)
        pick=next((v for v in versions if not v['error'] and len(v['episodes'])>=2),None)
        if not pick or pick['language']!=r['lang']:continue
        pick['episodes']=pick['episodes'][:12]
        count=min(left,copies)
        store.sources._allocate([pick],r['rid'],count,False)
        items.append(pick)
        blocked.add(r['rid'])
        taken[r['lang']]+=count
        left-=count
    info['available']=len(items)
    return items, info


def scheduled(store, actor, cfg, day, slot, at):
    from . import recut_schedule
    if cfg['catalog']=='netshort':
        actor=netshort.authorize(store.sources,actor)
    view = store.preview(actor, {"template_id": cfg["id"], "version": cfg["version"], "scheduled_at": at}, scheduled=True)
    items = [dict(key=v["key"], count=v["count"]) for v in view["items"] if v["count"]]
    check(view["board_summary"]["day"] == day.isoformat(), "day", "选剧日期已变更", 503)
    info = dict(day=day.isoformat(), slot=slot, scheduled_at=at)
    if not items:
        recut_schedule.no_batch(store, cfg, dict(info, board=view["board_summary"]), "无合格候选",
                                "今日暂无新的合格剧目，未使用普通亲吻补量")
        return
    return store.create(actor, dict(operation_id=recut_schedule.operation_id(cfg["id"], info),
                                    token=view["token"], items=items), recut=info)
