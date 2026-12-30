"""Verified DramaWave AI material receipts joined to the existing FB/X publication snapshots."""
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3

BJ = timezone(timedelta(hours=8))
SOURCE_PRODUCT = 'Drama-社媒专用素材'
METRICS = ('views','likes','comments')
SOURCE_ERRORS = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError)


def register(registry, mid, cid, batch, receipt, sha):
    # A conflicting formal ID never becomes a second attribution.
    mid = str(mid or '')
    if not (mid.isdigit() and cid and str(receipt or '').isdigit() and sha):
        return
    item = (str(cid),batch,str(receipt),sha)
    if registry.setdefault(mid,item) != item:
        registry[mid] = None


def read_batches(db, registry, editor=False):
    # Keep the final material ID, not the source of a recut or an unapproved preview.
    fields = """m.material_id,m.receipt_id,m.sha256,json_extract(m.snapshot,'$.drama.content_id')"""
    if editor:
        sql = "SELECT "+fields+",'DW_editor' FROM ai_youtube_final_material m WHERE 1"
    else:
        sql = """SELECT """+fields+""",'DW_'||replace(substr(b.created,1,10),'-','')||'_'||substr(b.id,4,8)
            FROM batches b JOIN targets t ON t.batch=b.id JOIN outputs o ON o.target=t.id
            JOIN ai_youtube_final_material m ON m.task_id=o.id
            WHERE o.intake='sent' AND json_extract(b.config,'$.catalog')='dramawave'
              AND json_extract(t.target,'$.content_id')=json_extract(m.snapshot,'$.drama.content_id')"""
    sql += """ AND m.state='ready' AND json_extract(m.snapshot,'$.drama.product')='dramawave'
        AND json_extract(m.snapshot,'$.request.app_id')=3214
        AND json_extract(m.snapshot,'$.request.content_id')=json_extract(m.snapshot,'$.drama.content_id')"""
    for mid, receipt, sha, cid, batch in db.execute(sql):
        register(registry,mid,cid,batch,receipt,sha)


def read_commission(folder, batch, registry, issues):
    # Older commissioned originals and short versions have separate formal receipts.
    manifest = folder/'pubset.json'
    if not manifest.is_file():
        return
    for item in json.loads(manifest.read_bytes()):
        try:
            key = item['key']
            if not isinstance(key,str) or not key.replace('-','').isdigit():
                continue
            record = json.loads((folder/'distribution'/(key+'.json')).read_bytes())
            if (record.get('state') != 'verified' or record['sha'] != item['sha']
                    or record['req']['app_id'] != 3214 or record['req']['content_id'] != item['cid']):
                continue
            register(registry,record['mid'],item['cid'],batch,record['receipt'],record['sha'])
        except SOURCE_ERRORS:
            issues.add('commission')


def x_owners(disk, reader, start, selected, issues):
    # X effect rows do not carry the promoter. Use the original manual operation or
    # the exact automation task/log with a matching template creator and tenant.
    candidates = {}
    for path in (disk/'x-tag-publisher/posts.sqlite3', '/var/lib/x-post-automation/accounts.sqlite3'):
        try:
            with reader(path) as db:
                rows = db.execute("""SELECT l.x_post_id,l.account_id,q.material_id,q.content_id,
                        l.queue_id,l.id,r.actor_user_id,r.actor_tenant_key
                    FROM x_post_publish_log l JOIN x_post_queue q ON q.id=l.queue_id AND q.account_id=l.account_id
                    JOIN x_post_manual_run r ON r.id=q.manual_run_id
                    WHERE l.status='published' AND l.unknown_outcome=0 AND l.published_at>=?""", (start,))
                for pid, account, mid, cid, queue, log, uid, tenant in rows:
                    p = selected.get(str(pid))
                    if not p or (str(account),str(mid),str(cid)) != (p['account'],p['mid'],p['story']):
                        continue
                    if uid and tenant:
                        p.update(owner=uid,tenant=tenant)
                    elif path == disk/'x-tag-publisher/posts.sqlite3':
                        candidates[queue,log,str(pid)] = p
        except SOURCE_ERRORS:
            issues.add('x_owner')
    if not candidates:
        return
    try:
        with reader(disk/'x-tag-publisher/auto/x-auto-post.sqlite3') as db:
            for (queue,log,pid),p in candidates.items():
                rows = db.execute("""SELECT r.created_by_user_id,f.created_by_tenant_key
                    FROM x_auto_task t JOIN x_auto_run r ON r.id=t.run_id AND r.template_id=t.template_id
                    JOIN x_auto_template f ON f.id=r.template_id AND f.created_by_user_id=r.created_by_user_id
                    WHERE t.status='published' AND t.unknown_outcome=0 AND t.publish_id=?
                      AND t.execution_queue_id=? AND t.execution_log_id=?
                      AND t.account_id=? AND t.material_id=? AND t.content_id=?""",
                    (pid,queue,log,p['account'],p['mid'],p['story'])).fetchall()
                if len(rows)==1 and all(rows[0]):
                    p.update(owner=rows[0][0],tenant=rows[0][1])
    except SOURCE_ERRORS:
        issues.add('x_owner')


def income(db, pid, published):
    # Social-material revenue is in USD cents by UTC source day. No recharge/ad split.
    scope = db.execute('SELECT start,end,missing FROM income_scope WHERE post_id=?',(pid,)).fetchone()
    if not scope or not scope[0] or not scope[1] or scope[0]>published or scope[1]<published:
        return {}
    missing = json.loads(scope[2])
    daily = dict(db.execute('SELECT day,revenue_cents FROM income_day WHERE post_id=? AND day>=?',
                            (pid,published)))
    values = {}
    for age in (0,1,3,7):
        last = str(date.fromisoformat(published)+timedelta(days=age-1)) if age else scope[1]
        if last<=scope[1] and not any(published<=d<=last for d in missing):
            values[str(age)] = sum(v for d,v in daily.items() if d<=last)
    return values


def channel_posts(db, platform, registry, start, end, issues):
    # Both projections already require a published, non-unknown platform receipt
    # and remove conflicting post identities. Join the exact formal material + drama.
    selected = {}
    first = str(date.fromisoformat(start)-timedelta(days=1))
    for mid,(cid,batch,_,_) in registry.items():
        for row in db.execute("""SELECT post_id,account_id,owner,tenant,drama_name,language,published_at,
                views,likes,comments FROM posts WHERE namespace='ads_custom_source' AND material_id=?
                AND content_id=? AND catalog='dramawave' AND product=? AND published_at>=?""",
                (mid,cid,SOURCE_PRODUCT,first)):
            pid = row['post_id']
            if not pid or not row['account_id']:
                continue
            try:
                stamp = datetime.fromisoformat(row['published_at'].replace('Z','+00:00'))
                if not stamp.tzinfo:
                    raise ValueError('publication without timezone')
                day = stamp.astimezone(BJ).date()
            except SOURCE_ERRORS:
                issues.add(platform)
                continue
            if not start<=str(day)<=end:
                continue
            p = dict(catalog='dramawave',product='DramaWave',platform=platform,account=row['account_id'],
                     mid=mid,story=cid,day=str(day),title=row['drama_name'] or cid,
                     lang=(row['language'] or '').strip().lower() or 'unknown',batch=batch,number=None,
                     owner=row['owner'] or '',tenant=row['tenant'] or '',shared=False,
                     samples={'0':[row[m] for m in METRICS]},revenue_cents={})
            selected[pid] = p
            try:
                for age in (1,3,7):
                    until = str(day+timedelta(days=age-1))
                    if until>=end:
                        continue
                    counters = dict(db.execute("""SELECT metric,value FROM counter_day
                        WHERE day=? AND metric IN ('views','likes','comments') AND post_id=?""",(until,pid)))
                    p['samples'][str(age)] = [counters.get(m) for m in METRICS]
            except SOURCE_ERRORS:
                issues.add('samples')
            try:
                p['revenue_cents'] = income(db,pid,str(stamp.astimezone(timezone.utc).date()))
            except SOURCE_ERRORS:
                issues.add('income')
    return selected


def collect(disk, reader, start, end):
    registry, issues = {}, set()
    for path, editor in [('clip-batches/state/batches.sqlite3',False),('ai-video-editing/editor.sqlite3',True)]:
        try:
            with reader(disk/path) as db:
                read_batches(db,registry,editor)
        except SOURCE_ERRORS:
            issues.add('editor' if editor else 'batches')
    for root in disk.glob('dw-cut-20??????-*'):
        for folder in (root,root/'shortlane'):
            try:
                read_commission(folder,'DW_'+root.name.split('-')[2],registry,issues)
            except SOURCE_ERRORS:
                issues.add('commission')
    if None in registry.values():
        issues.add('conflicts')
        registry = {mid:r for mid,r in registry.items() if r}
    posts, through, metrics = [], {}, {}
    for platform,name in [('x','x'),('fb','facebook')]:
        try:
            with reader(disk/'social-material-effects'/(name+'.sqlite3')) as db:
                meta = json.loads(db.execute('SELECT value FROM metadata').fetchone()[0])
                metrics[platform] = meta['generated_at']
                through[platform] = meta.get('revenue_through')
                selected = channel_posts(db,platform,registry,start,end,issues)
            if platform=='x' and selected:
                x_owners(disk,reader,str(date.fromisoformat(start)-timedelta(days=1)),selected,issues)
            posts.extend(selected.values())
        except SOURCE_ERRORS:
            issues.add(platform)
    return dict(posts=posts,editions={mid:r[1] for mid,r in registry.items()},
                issues=sorted(issues),through=through,metrics=metrics)
