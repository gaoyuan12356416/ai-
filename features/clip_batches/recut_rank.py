"""Read one consistent social snapshot; picked and rejected rows contain no account identifiers."""
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from ai_video_editing.runtime import check

ROOT = Path('/mnt/data-disk/social-material-effects')
STYLE = "dw_recut"
PAID = "paid_top"
DEFAULT = dict(per_channel=1, time='11:30', schedule_mode='fixed', runs_per_day=1,
               source='facebook', window=7, mature=2, paid=3, pages=10, posts=3,
               floor=0, multiple=1, revenue=0, daily=3, trials=1, resource_days=14, parent_days=30,
               overlap=80, hook_score=80, channel='', template='')
LIMITS = {'window': (1, 30), 'mature': (0, 7), 'paid': (0, 100000), 'pages': (1, 100000),
          'posts': (1, 1000000), 'floor': (0, 10000000), 'multiple': (0, 1000), 'revenue': (0, 100000000),
          'daily': (1, 200), 'trials': (0, 200), 'resource_days': (0, 365), 'parent_days': (0, 365),
          'overlap': (1, 100), 'hook_score': (80, 100)}


def normalize(data, config):
    incoming = data.get('recut')
    check(isinstance(incoming, dict), 'recut_params', '请填写每日二剪参数')
    p = {k: incoming.get(k, v) for k, v in DEFAULT.items()}
    check(p['schedule_mode'] in ('fixed','random'), 'recut_time', '请选择执行方式')
    check(type(p['runs_per_day']) is int and 1 <= p['runs_per_day'] <= 1440,
          'recut_time', '每天执行次数请填写 1–1440 的整数')
    if p['schedule_mode']=='fixed':
        p['runs_per_day']=1
    paid = p['source'] == PAID
    if not paid:
        p['per_channel'] = 1
    if paid:
        check(type(p['per_channel']) is int and 0 < p['per_channel'] <= 9007199254740991,
              'recut_params', '每频道发布条数请填写正整数')
        check(p['channel']=='x', 'recut_channel', '按频道选投放 TOP 需要绑定 X 画像模板')
        for key in ('daily','trials','posts','paid','pages','floor','multiple','revenue','mature'):
            p[key] = DEFAULT[key]
        p['window'] = 3
        config['languages'] = []
        # A paid parent is already an edited video. Its actual length sets the
        # timeline, including clips shorter than a regular template's minimum.
        config.update(edit_mode='parent_v1', min_seconds=0)
    for k, (low, high) in LIMITS.items():
        types = (int, float) if k in ('floor', 'multiple', 'revenue') else (int,)
        check(type(p[k]) in types and low <= p[k] <= high, 'recut_params', f'{k} 范围为 {low}–{high}')
    check(isinstance(p['time'], str) and re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', p['time']),
          'recut_time', '请设置北京时间 HH:MM')
    check(p['source'] in ('facebook','x',PAID) and p['trials'] <= p['daily'],
          'recut_range', '请选择效果来源，探索数不得大于每日条数')
    check(p['channel'] in ('', 'fb','x','tt') and isinstance(p['template'], str) and
          ((p['channel'] and re.fullmatch('[1-9][0-9]{0,17}', p['template'])) or
           (not p['channel'] and not p['template'])), 'recut_channel', '请选择一个发布平台及其模板，或仅制作')
    check(config['mode']=='independent' and config['distribution']=='total' and
          config['catalog']=='dramawave' and (paid or len(config['languages'])==1) and
          config['intake']=='auto' and config['free_only'] is False, 'recut_mode', '请使用 DramaWave 独立剪辑和自动入库，普通模式需选择一个语种')
    check(config['product_id']==3214, 'recut_product',
          '每日二剪仅入 3214 社媒专用素材库')
    config.update(recut=p, default_count=1)


def select(rows, p, resources, cooling, generated):
    # Amounts stay in cents through aggregation. Missing income is never a zero.
    pool = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    identities, bad, titles = defaultdict(set), set(), {}
    total = n = missing = 0
    for mid, cid, pid, title, money in rows:
        mid, cid = str(mid or ''), str(cid or '')
        if mid in generated:
            continue
        if money is None or not pid or not re.fullmatch('[1-9][0-9]{0,18}', mid):
            bad.add(mid)
            missing += 1
            continue
        money = int(money)
        identities[mid].add(cid)
        titles[mid] = str(title or '')[:150]
        entry = pool[mid][str(pid)]
        entry[0] += 1
        entry[1] += money
        total += money
        n += 1
    avg = total / n if n else 0
    candidates = []
    for mid, pp in pool.items():
        if mid in bad or len(identities[mid]) != 1:
            continue
        cid = next(iter(identities[mid]))
        rid = str(resources.get(cid) or '')
        if not rid or mid in cooling['mid'] or rid in cooling['rid']:
            continue
        positive = sum(v[1] > 0 for v in pp.values())
        count, rev = (sum(v[i] for v in pp.values()) for i in (0,1))
        if positive < p['paid'] or count < p['posts'] or rev < p['revenue']*100:
            continue
        top = min(pp,key=lambda x: (-pp[x][1],x))
        remain, other = count-pp[top][0], rev-pp[top][1]
        if remain <= 0 and (p['multiple'] or p['floor']):
            continue
        robust = other / max(1,remain)
        if (p['multiple'] and robust <= avg*p['multiple']) or robust < p['floor']*100:
            continue
        score = (other+10*avg)/(remain+10)
        candidates.append(dict(mid=mid, cid=cid, rid=rid, title=titles[mid], posts=count,
                               pages=len(pp), paid=positive, revenue=rev/100, robust=round(robust/100,6),
                               score=round(score/100,8), trial=len(pp)<p['pages']))
    unique = {}
    for c in sorted(candidates, key=lambda r:(-r['score'],-r['paid'],-r['pages'],r['mid'])):
        unique.setdefault(c['rid'],c)
    main = [r for r in unique.values() if not r['trial']]
    explore = [r for r in unique.values() if r['trial']]
    boundary = p['daily']-p['trials']
    order = main[:boundary]+explore[:p['trials']]+main[boundary:]
    return dict(posts=n, materials=len(pool), missing=missing, average=round(avg/100,6), main=len(main),
                trials=len(explore), picks=order[:p['daily']], reserves=order[p['daily']:p['daily']+20])


def rank(config, day, cooling, generated, root=ROOT):
    p = config['recut']
    path = root / (p['source']+'.sqlite3')
    resources = json.loads((root/'drama-resources.json').read_bytes())['dramawave']
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        meta = json.loads(db.execute('select value from metadata').fetchone()[0])
        check(meta.get('revenue_through') and not meta.get('revenue_incomplete_sites'),
              'snapshot', '收入快照尚未完整，等待同步', 503)
        through = date.fromisoformat(meta['revenue_through'])
        check((day-through).days <= 2, 'snapshot', '收入快照已超过两天，待同步后再选材', 503)
        end = min(day-timedelta(days=1), through)-timedelta(days=p['mature'])
        start = end-timedelta(days=p['window']-1)
        source = 'auto_template' if p['source']=='facebook' else 'tag'
        rows = db.execute("""
          SELECT p.material_id, p.content_id,p.account_id,p.drama_name,
            CASE WHEN s.start<=date(p.published_at) AND s.end>=date(p.published_at,:offset)
                   AND p.revenue_cents IS NOT NULL AND NOT EXISTS
                    (SELECT 1 FROM json_each(s.missing) WHERE value BETWEEN date(p.published_at) AND date(p.published_at,:offset))
                 THEN coalesce((SELECT sum(i.revenue_cents) FROM income_day i
                    WHERE i.post_id=p.post_id AND i.day BETWEEN date(p.published_at) AND date(p.published_at,:offset)),0)
            END
          FROM posts p LEFT JOIN income_scope s ON p.post_id=s.post_id
          WHERE p.product='Dramawave' AND p.language=:lang AND p.catalog='dramawave' AND p.source=:source
            AND p.published_at>=:start AND p.published_at<:stop""",
            dict(lang=config['languages'][0], source=source, offset='+%d days'%p['mature'],
                 start=start.isoformat(), stop=(end+timedelta(days=1)).isoformat()))
        result = select(rows,p,resources,cooling,generated)
        result.update(start=start.isoformat(), end=end.isoformat(), version=meta['generated_at'])
        return result
