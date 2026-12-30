"""Build a private reporting snapshot. Reads publisher receipts and the read replica only."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile

DISK = Path('/mnt/data-disk')
ROOT = DISK / 'ai-cut-effects'
PRODUCTION = DISK / 'mobo-ai-cut'
EFFECTS = DISK / 'social-material-effects'
BJ = timezone(timedelta(hours=8))
METRICS = ('views', 'likes', 'comments')
MONEY = ('order_recharge_usd', 'order_refund_usd', 'advertising_revenue_usd')
COUNTS = ('order_recharge_count', 'order_refund_count')


@contextmanager
def reader(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute('pragma query_only=on')
        db.execute('begin')
        yield db


def groups(items, n=450):
    for i in range(0, len(items), n):
        yield items[i:i+n]


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as out:
        json.dump(data, out, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def local_time(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if not stamp.tzinfo:
        raise ValueError('timestamp without zone')
    return stamp.astimezone(BJ)


def day_of(value):
    return local_time(value).date().isoformat()


def registry():
    # Backfilled A and subsequent daily batches use the same immutable formal IDs.
    with reader(DISK / 'social-material-duration/measurements.sqlite3') as db:
        recorded = {r[0]: (r[1], r[2]) for r in db.execute(
            "select material_id,receipt_id,media_sha256 from material_duration where source='edit_qa'")}
    found = {}
    if (PRODUCTION/'prior.json').exists():
        old = read(PRODUCTION/'prior.json')
        for i, r in enumerate(old['items'], 1):
            mid = str(r['id'])
            if mid in recorded:
                found[mid] = [str(r['sid']), old['date'] + '_A', i]
    for folder in (PRODUCTION/'days').glob('20??????'):
        for f in folder.glob('slot-[0-9]*.json'):
            r = read(f)
            if r.get('state') != 'verified':
                continue
            mid = str(r['material'])
            label = folder.name + '_D'
            index = int(r['number'])
            remark = 'creator=Codex | batch=CODEX_MOBO_%s | item=%02d' % (label, index)
            if (r['req']['remark'] == remark and str(r.get('receipt','')).isdigit()
                    and recorded.get(mid, (str(r['receipt']), r['qa']['sha'])) ==
                    (str(r['receipt']), r['qa']['sha'])):
                found[mid] = [str(r['row']['sid']), label, index]
    if not found:
        raise ValueError('missing AI material registry')
    return found


X_SQL = """select l.queue_id task,l.id log_id,l.account_id account,l.x_post_id post,l.published_at stamp,
 q.material_id mid,q.content_id story,q.material_language lang,q.drama_name title,
 q.material_name name,l.short_url,l.post_text
 from x_post_publish_log l join x_post_queue q on q.id=l.queue_id
 where l.status='published' and l.unknown_outcome=0 and l.queue_id in ({})"""
FB_SQL = """select t.id task,t.run_id,t.template_id,t.page_id account,t.graph_post_id post,t.completed_at_utc stamp,
 t.material_id mid,t.content_id story,p.language lang,t.short_url,t.message_text post_text,
 json_extract(t.moboreels_json,'$.material.drama_name') title,
 json_extract(t.moboreels_json,'$.material.material_name') name
 from fb_auto_task t join fb_auto_run_page p using(run_id,page_id)
 join fb_auto_publish_ledger l on l.task_id=t.id and l.page_id=t.page_id and l.material_id=t.material_id
 and l.graph_post_id=t.graph_post_id and l.status='published' and l.unknown_outcome=0
 where t.status='published' and t.unknown_outcome=0 and t.id in ({})"""


def confirmed(links, start, end, paths=None):
    if paths is None:
        paths = [('x', '/var/lib/x-post-automation/accounts.sqlite3'),
                 ('x', DISK/'x-tag-publisher/posts.sqlite3'),
                 ('fb', DISK/'fb-auto-post-publisher/fb-auto-post.sqlite3')]
    candidates = defaultdict(list)
    for idx, link in enumerate(links):
        plat = link['platform']
        prefix = {'x': 'x-queue:', 'fb': 'fb:auto:'}.get(plat)
        task = link.get('task_id') or ''
        if prefix and link.get('purpose') == 'post' and re.fullmatch(prefix + r'\d{1,18}', task):
            candidates[plat, int(task[len(prefix):])].append(idx)
    receipts, conflicts = {}, set()
    for plat, path in paths:
        sql = X_SQL if plat == 'x' else FB_SQL
        with reader(path) as db:
            for part in groups([k for p, k in candidates if p == plat]):
                for raw in db.execute(sql.format(','.join('?'*len(part))), part):
                    r = dict(raw)
                    post, acc = str(r['post']), str(r['account'])
                    if not r['stamp'] or not acc.isdigit() or not re.fullmatch(r'\d+(?:_\d+)?', post):
                        continue
                    if plat == 'fb' and '_' not in post:
                        post = acc + '_' + post
                    if plat == 'fb' and not post.startswith(acc+'_'):
                        continue
                    published = local_time(r['stamp'])
                    day = published.date().isoformat()
                    if not start <= day <= end:
                        continue
                    for idx in candidates[plat, int(r['task'])]:
                        link = links[idx]
                        if any(str(r[field]) != str(link.get(attr) or '') for field,attr in
                               [('mid','material_id'),('account','account_id'),('story','story_id')]):
                            continue
                        url = link.get('short_url')
                        if not url or not (r['short_url'] == url or re.search(
                                re.escape(url)+r'(?![A-Za-z0-9_/?#&=%-])', r.get('post_text') or '')):
                            continue
                        key = plat, post
                        if key in receipts and receipts[key]['idx'] != idx:
                            conflicts.add(key)
                            continue
                        receipts[key] = dict(idx=idx, day=day, task=r['task'],
                                             log_id=r.get('log_id') if Path(path)==DISK/'x-tag-publisher/posts.sqlite3' else None,
                                             run=r.get('run_id'), template=r.get('template_id'), second=published.hour*3600+published.minute*60+published.second,
                                             platform=plat, post=post, account=acc,
                                             mid=str(r['mid']), story=str(r['story']), title=r['title'] or '',
                                             name=r['name'] or '', lang=(r['lang'] or '').lower())
    return [row for k,row in receipts.items() if k not in conflicts], len(conflicts)


def board(settings, day):
    # Same tenant, project and Beijing date as the recommendations page. The
    # cutter also keeps the union of valid intraday additions after a refresh.
    scope = hashlib.sha256(settings.institution_user_id.encode()).hexdigest()[:16]
    path = settings.data_dir/'recommendations'/scope/('2-'+day+'.json')
    meta = PRODUCTION/'days'/day.replace('-', '')/'meta.json'
    resources = set()
    if meta.is_file():
        batch = read(meta)
        if batch.get('board_day') == day:
            resources.update(batch['resources'])
    stories = set()
    if path.is_file():
        stories = {str(r['story_id']) for r in read(path)['list']}
    elif not resources:
        raise FileNotFoundError('daily board missing')
    return stories, resources


def hit_stories(frozen, stories, resources):
    """A drama pool may mix recommendations and unrelated titles. Bind each target separately."""
    pool = frozen.get('pool', {})
    if pool.get('kind') != 'drama':
        return set()
    requested = set(map(str, pool['ids']))
    matched = set()
    for target in frozen['targets']:
        if target.get('catalog') != 'moboreels':
            continue
        ids = set(map(str, target['content_ids']))
        code = target.get('series_code')
        if pool['id_type'] == 'resource_id' and code in requested and (ids & stories or code in resources):
            # One recommended resource can have several language versions.
            matched.update(ids)
        elif pool['id_type'] == 'content_id':
            matched.update(ids & requested & stories)
    return matched


def mark_controls(posts, settings, paths=None):
    if paths is None:
        paths = {'x': DISK/'x-tag-publisher/auto/x-auto-post.sqlite3',
                 'fb': DISK/'fb-auto-post-publisher/fb-auto-post.sqlite3'}
    boards = {}
    warnings = set()
    for lane, path in paths.items():
        by_run = defaultdict(list)
        try:
            with reader(path) as db:
                if lane == 'x':
                    candidates = {p['task']: p for p in posts if p['platform']=='x' and p['log_id']}
                    for part in groups(list(candidates)):
                        sql = """select execution_queue_id,execution_log_id,account_id,content_id,material_id,
                            publish_id,run_id,template_id from x_auto_task
                            where status='published' and unknown_outcome=0 and execution_queue_id in ({})"""
                        for row in db.execute(sql.format(','.join('?'*len(part))), part):
                            queue, log, account, story, mid, post, run, template = row
                            p = candidates[queue]
                            if (log, str(account), str(story), str(mid), str(post)) == (
                                    p['log_id'], p['account'], p['story'], p['mid'], p['post']):
                                by_run[run,template].append(p)
                    sql = """select id,template_id,created_at,blacklist_snapshot_json
                             from x_auto_run where trigger_type='manual' and id in ({})"""
                else:
                    for p in posts:
                        if p['platform']=='fb':
                            by_run[p['run'],p['template']].append(p)
                    sql = """select id,template_id,created_at_utc,config_json
                             from fb_auto_run where trigger_type='manual' and id in ({})"""
                for part in groups([k[0] for k in by_run]):
                    for run, template, stamp, raw in db.execute(sql.format(','.join('?'*len(part))), part):
                        try:
                            config = json.loads(raw)
                            if lane=='fb':
                                config = config.get('hit_drama_publish') or {}
                            frozen = config.get('candidate_pool') or {}
                            if frozen.get('pool',{}).get('kind') != 'drama':
                                continue
                            day = day_of(stamp)
                            if day not in boards:
                                boards[day] = board(settings, day)
                            matched = hit_stories(frozen, *boards[day])
                            for p in by_run[run,template]:
                                if p['story'] in matched:
                                    p['board_hit'] = day
                        except (OSError, ValueError, AttributeError, TypeError, KeyError):
                            warnings.update(p['idx'] for p in by_run[run,template])
        except sqlite3.Error as exc:
            print('Control receipts unavailable', lane, type(exc).__name__, flush=True)
            warnings.update(p['idx'] for p in posts if p['platform']==lane)
    for p in posts:
        if p['idx'] in warnings:
            p['unresolved_hit'] = True
        for k in ('task','log_id','run','template'):
            p.pop(k, None)


def add_engagement(rows, start):
    generated = {}
    for code, name in [('x','x'),('fb','facebook')]:
        selected = {p['post']: p for p in rows if p['platform'] == code}
        targets = defaultdict(list)
        with reader(EFFECTS/(name+'.sqlite3')) as db:
            generated[code] = json.loads(db.execute('select value from metadata').fetchone()[0])['generated_at']
            # A post ID alone is insufficient if a publisher catalog has been rebuilt.
            sql = """select post_id,account_id,material_id,content_id,product,language,drama_name,material_name,
                     views,likes,comments from posts where published_at>=?"""
            for r in db.execute(sql, (str(date.fromisoformat(start)-timedelta(days=1)),)):
                p = selected.get(str(r['post_id']))
                if not p or any(str(r[k]) != p[a] for k,a in [('account_id','account'),
                                                              ('material_id','mid'),('content_id','story')]):
                    continue
                # Use the verified material product, not the shared Mobo catalog or the AI batch.
                p['product'] = (r['product'] or '').strip()
                for new, old in [('lang','language'),('name','material_name'),('title','drama_name')]:
                    p[new] = p[new] or r[old] or ''
                p['samples'] = {'0': [r[m] for m in METRICS]}
                for age in (1,3,7):
                    until = str(date.fromisoformat(p['day']) + timedelta(days=age-1))
                    targets[until, str(age)].append(p['post'])
            # Day-end cumulative counters include the publication day. Never substitute later views.
            for (until, age), ids in targets.items():
                for part in groups(ids):
                    for r in db.execute("""select post_id,metric,value from counter_day
                         where day=? and metric in ('views','likes','comments') and post_id in ("""
                                        + ','.join('?'*len(part))+')', [until]+part):
                        selected[r[0]]['samples'].setdefault(age,[None]*3)[METRICS.index(r[1])] = r[2]
    return generated


def finances(settings, links, start, end):
    from collector import ReadOnlyReports
    from features.moboreels_library.orders import _query_report
    reports = ReadOnlyReports(settings)
    jobs = reports._jobs()
    days = [str(date.fromisoformat(start)+timedelta(days=i)) for i in range(31)]
    ranges = [(j['date_from'],j['date_to']) for j in jobs
              if any(p.get('kind') == 'orders' and p.get('status') == 'succeeded'
                     for p in j.get('parts',()))]
    orders = [d for d in days if any(a <= d <= b for a,b in ranges)]
    src = _query_report(reports.store, dict(date_from=start,date_to=end,group_by='promotion'),
                        None, facts=True, story_ids=tuple(sorted({l['story_id'] for l in links})))
    facts = [[r['date'], r['koc_code'], r['story_id'], r['real_star_user_id'],
              r['attribution_status'] == 'matched' and not r['undated_order_count']
              and not r['unclassified_order_count'],
              *[int(r[m]) for m in COUNTS], *[str(r[m]) for m in MONEY]] for r in src['list']]
    return dict(start=start, end=end, created=datetime.now(BJ).isoformat(), orders=orders,
                ads=sorted(src['ad_dates']), facts=facts,
                sync=next((j.get('finished_at') for j in jobs if j.get('status') == 'succeeded'),None))


def allocate(links, posts, finance):
    # Resolve ownership over *all* publication links, before any date, user, channel or batch filter.
    mapping = defaultdict(list)
    for i, link in enumerate(links):
        mapping[link.get('koc_code'),link['story_id'],
                link.get('provider_star_user_id') or link.get('star_user_id')].append(i)
    financial, shared, incomplete = defaultdict(dict), [], set()
    for day,code,story,star,matched,*values in finance['facts']:
        candidates = mapping.get((code,story,star),())
        if not matched or not day:
            incomplete.update(candidates)
            continue
        if len(candidates) == 1:
            idx = candidates[0]
            if day in financial[idx]:
                raise ValueError('duplicate promotion day')
            financial[idx][day] = values
        elif len(candidates)>1:
            shared.append([day,candidates,values])
    occurrences = Counter(p['idx'] for p in posts)
    for p in posts:
        link = links[p['idx']]
        key = (link['koc_code'],link['story_id'],link.get('provider_star_user_id') or link.get('star_user_id'))
        p['shared'] = len(mapping[key]) != 1 or occurrences[p['idx']] != 1
        p['known'] = bool(all(key) and not p['shared'] and p['idx'] not in incomplete)
        p['income'] = financial.get(p['idx'],{}) if p['known'] else {}
    return shared


def collect(directory):
    # Use the same settings and read-only reporting adapter as the Mobo social daily.
    sys.path[:0] = ['/opt/moboreels-library/current','/root/drama_material_service',
                    '/opt/moboreels-social-daily-report/current/features/moboreels_daily_report']
    from features.moboreels_library.settings import Settings
    from features.moboreels_library.clicks import publication
    settings = Settings.from_env()
    if not settings.institution_user_id or settings.read_port != 63350:
        raise ValueError('report reader not configured')
    today = datetime.now(BJ).date()
    start, end = str(today-timedelta(days=30)), str(today)
    directory.mkdir(exist_ok=True, parents=True)
    editions = registry()
    with reader(settings.data_dir/'short-links.sqlite3') as db:
        links = [r for row in db.execute('select record_json from links') for r in [json.loads(row[0])]
                 if r['institution_user_id'] == settings.institution_user_id and r.get('project_type') == 2
                 and r['status']=='succeeded' and publication(r)]
    if not links:
        raise ValueError('links unavailable')
    posts, conflicts = confirmed(links,start,end)
    if not posts:
        raise ValueError('receipt feed empty')
    mark_controls(posts, settings)
    generated = add_engagement(posts,start)
    clicks = defaultdict(dict)
    with reader(settings.data_dir/'clicks.sqlite3') as db:
        coverage = db.execute("select value from metadata where key='coverage_from'").fetchone()[0]
        for code,day,num in db.execute("""select short_code,day,sum(clicks) from daily
             where day between ? and ? group by short_code,day""", (start,end)):
            clicks[code][day] = int(num)
    fpath = directory/'income.json'
    cached = read(fpath) if fpath.exists() else {}
    degraded = False
    if cached.get('start') != start or (datetime.now(BJ)-datetime.fromisoformat(cached['created'])).total_seconds()>1500:
        try:
            cached = finances(settings,links,start,end)
            write(fpath, cached)
        except Exception as exc:
            print('Income source delay', type(exc).__name__, flush=True)
            degraded = True
            if not cached or cached.get('end','') < start:
                cached = dict(orders=[],ads=[],facts=[],created=None,sync=None)
    shared = allocate(links, posts, cached)
    short_counts = Counter(links[p['idx']]['short_code'] for p in posts)
    selected = []
    for p in posts:
        info = editions.get(p['mid'])
        name = p.pop('name')
        if info and info[0]==p['story']:
            p['batch'],p['number'] = info[1:]
        elif info or name.upper().startswith('CODEX_MOBO_'):
            conflicts += 1
            continue
        else:
            p['batch'],p['number'] = '',0
        link = links[p['idx']]
        code = link['short_code']
        p['clicks'] = clicks.get(code,{}) if code and short_counts[code]==1 else None
        p['tenant'],p['owner'] = link.get('tenant_key'),link.get('user_id')
        p.setdefault('product', '')  # A new receipt can precede the platform snapshot.
        p['lang'] = p['lang'].lower().strip() or 'unknown'
        p['title'] = p['title'] or p['story']
        del p['post']
        selected.append(p)
    try:
        if __package__:
            from . import ai_dramawave
        else:
            import ai_dramawave
        dw = ai_dramawave.collect(DISK,reader,start,end)
    except Exception as exc:
        print('DramaWave report unavailable',type(exc).__name__,flush=True)
        dw = dict(posts=[],editions={},issues=['unavailable'],through={},metrics={})
    print('DramaWave AI',len(dw['posts']),'posts,',len(dw['editions']),'materials, issues',dw['issues'],flush=True)
    snapshot = dict(version=1, control_scope="recommended_drama_hit", start=start,end=end,created=datetime.now(BJ).isoformat(),
                    metrics=generated, coverage=coverage, orders=cached['orders'],ads=cached['ads'],
                    financial=cached['created'], sync=cached['sync'],degraded=degraded,
                    posts=selected, shared=shared, conflicts=conflicts, dramawave=dw,
                    editions={mid:v[1] for mid,v in editions.items()})
    write(directory/'report.json',snapshot)
    print('AI comparison',snapshot['created'],len(selected),'posts,',len(editions),'creative IDs,',
          Counter((p['platform'],bool(p['batch'])) for p in selected),'ambiguous receipts',conflicts,flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    collect(ROOT)
