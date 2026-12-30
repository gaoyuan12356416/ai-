"""Aggregate selected publication cohorts. No request can refresh upstream sources."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
import json
from pathlib import Path

SNAPSHOT = Path('/mnt/data-disk/ai-cut-effects/report.json')
BJ = timezone(timedelta(hours=8))


@lru_cache(maxsize=2)
def load_snapshot(path, ino, size, mtime):
    data = json.loads(path.read_bytes())
    if data.get('version') != 1:
        raise RuntimeError('unrecognized reporting snapshot')
    return data


def authorize(actor):
    if actor.get('role') != 'admin':
        permissions = actor.get('permissions') or {}
        if (not actor.get('user_id') or not actor.get('tenant_key')
                or not permissions.get('x_material_effects') or not permissions.get('moboreels_report')):
            raise PermissionError(403)


def dates(start, end):
    return [(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]


def money(value):
    return format(value, 'f') if value is not None else None


def div(num, den):
    return round(float(num)/den, 6) if num is not None and den else None


def project(row, length, last_order, last_ad, last_joint, click_start):
    view, likes, comments = row.get('samples',{}).get(str(length), (None,)*3)
    if row.get('catalog')=='dramawave':
        cents = row.get('revenue_cents',{}).get(str(length))
        return dict(views=view,likes=likes,comments=comments,clicks=None,orders=None,refunds=None,
                    net=None,ads=None,revenue=Decimal(cents).scaleb(-2) if cents is not None else None)
    start = row['day']
    cutoff = str(date.fromisoformat(start)+timedelta(days=length-1)) if length else '9999-12-31'
    clicks = row.get('clicks')
    data = dict(views=view,likes=likes,comments=comments,
                clicks=sum(n for d,n in clicks.items() if start<=d<=cutoff)
                if clicks is not None and start>=click_start else None)
    order_ok = row['known'] and (cutoff if length else start)<=last_order
    ad_ok = row['known'] and (cutoff if length else start)<=last_ad
    total_ok = row['known'] and (cutoff if length else start)<=last_joint
    orders = refunds = 0
    net = ads = revenue = Decimal(0)
    for day, (sales, returns, gross, refund, ad) in row['income'].items():
        if not start<=day<=cutoff:
            continue
        principal = Decimal(gross)-Decimal(refund)
        if day<=last_order:
            orders += sales
            refunds += returns
            net += principal
        if day<=last_ad:
            ads += Decimal(ad)
        if day<=last_joint:
            revenue += principal+Decimal(ad)
    data.update(orders=orders if order_ok else None, refunds=refunds if order_ok else None,
                net=net if order_ok else None, ads=ads if ad_ok else None,
                revenue=revenue if total_ok else None)
    return data


def summarize(items):
    accounts = {(p['platform'],p['account']) for p,v in items}
    def material(p):
        return (p.get('catalog','moboreels'),p['mid'])
    result = dict(posts=len(items), materials=len({material(p) for p,v in items}),accounts=len(accounts),
                  shared=sum(p['shared'] for p,v in items), coverage={})
    totals = {}
    for name in ('views','likes','comments','clicks','orders','refunds','net','ads','revenue'):
        known = [vals[name] for p,vals in items if vals[name] is not None]
        result['coverage'][name] = len(known)
        value = totals[name] = sum(known) if known else None
        result[name] = money(value) if name in ('net','ads','revenue') else value
    covered = [(p,vals) for p,vals in items if vals['revenue'] is not None]
    result['earning_materials'] = len({material(p) for p,v in covered})
    result['views_per_post'] = div(totals['views'],result['coverage']['views'])
    result['revenue_per_post'] = div(totals['revenue'],len(covered))
    result['revenue_per_material'] = div(totals['revenue'],result['earning_materials'])
    return result


def latest_contiguous(start, end, available):
    latest = ''
    for day in dates(start,end):
        if day not in available:
            break
        latest = day
    return latest


def query(params, actor, path=SNAPSHOT, now=None):
    authorize(actor)
    st = path.stat()
    data = load_snapshot(path, st.st_ino, st.st_size, st.st_mtime_ns)
    return report(data, params, actor, now)


def report(data, params, actor, now=None):
    authorize(actor)
    admin = actor.get('role') == 'admin'
    def get(key, default=''):
        raw = params.get(key, [default])
        if len(raw)!=1 or len(raw[0])>64:
            raise ValueError('invalid filter')
        return raw[0]
    asof = date.fromisoformat(data['end'])
    start = date.fromisoformat(get('start',str(asof-timedelta(days=6))))
    end = date.fromisoformat(get('end',data['end']))
    quality = get('mode') == 'quality'
    catalog = 'moboreels' if quality else get('catalog','all')
    scope, channel = get('match','near' if quality else 'period'), get('platform','all')
    dimension, age = get('group','material'), int(get('age','1' if quality else '0'))
    language, batch = get('lang'),get('batch')
    if (not date.fromisoformat(data['start'])<=start<=end<=asof
            or scope not in (('near','account','story') if quality else ('period','matched','story'))
            or channel not in ('all','x','fb')
            or catalog not in ('all','moboreels','dramawave')
            or dimension not in ('material','product','day','product_day','platform','lang','batch','story')
            or age not in ((1,3,7) if quality else (0,1,3,7))):
        raise ValueError('invalid selection')
    def can_view(row):
        return admin or (row['owner']==actor['user_id'] and row['tenant']==actor['tenant_key'])
    dw = data.get('dramawave') or {}
    show_dw = catalog!='moboreels'
    show_mobo = catalog!='dramawave'
    visible = [r for r in data['posts'] if can_view(r)] if show_mobo else []
    unresolved = sum(1 for p in visible if not p['batch'] and p.get('unresolved_hit')
                     and str(start)<=p['day']<=str(end) and (channel=='all' or p['platform']==channel)
                     and (not language or p['lang']==language))
    # Filter only after global promotion attribution. An AI cut selected by a
    # drama pool stays on the AI side and can never be its own control.
    visible = [p for p in visible if p['batch'] or p.get('board_hit')]
    editions = list(data['editions'].values()) if show_mobo else []
    dw_batches = set()
    if show_dw:
        visible.extend(p for p in dw.get('posts',()) if p['batch'] and can_view(p))
        dw_batches = set(dw.get('editions',{}).values())
        editions.extend(dw.get('editions',{}).values())
    batches = set(editions) if admin else {p['batch'] for p in visible if p['batch']}
    if batch and batch not in batches:
        raise ValueError('invalid edition')
    if batch:
        show_dw = batch in dw_batches
        show_mobo = not show_dw
    langs = sorted({p['lang'] for p in visible})
    if language and language not in langs:
        raise ValueError('invalid language')
    first, last = str(start), str(end)
    order_day = latest_contiguous(start,asof,set(data['orders']))
    ad_day = latest_contiguous(start,asof,set(data['ads']))
    joint = min(order_day,ad_day,str(asof-timedelta(days=1)))
    base = [p for p in visible if first<=p['day']<=last and (channel=='all' or p['platform']==channel)
            and (not language or p['lang']==language)
            and (not batch or p['batch']==batch or (show_mobo and not p['batch']))]
    released = {(p.get('catalog','moboreels'),p['mid']) for p in base if p['batch']}
    batch_size = editions.count(batch) if admin and batch else None
    yesterday = str(asof-timedelta(days=1))
    pool = [p for p in base if not age or
            str(date.fromisoformat(p['day'])+timedelta(days=age-1))<=
            (yesterday if p.get('catalog')=='dramawave' else joint)]
    clock = now or datetime.now(BJ)
    context = dict(ok=True,group=dimension,age=age,match=scope,catalog=catalog,
                   control_scope=data.get('control_scope'), unresolved_controls=unresolved if show_mobo else 0,
                   start=first,end=last,platform=channel,batch=batch,lang=language,
                   released=len(released),batch_size=batch_size,
                   minimum=data['start'],maximum=data['end'],languages=langs,batches=sorted(batches,reverse=True),
                   created=data['created'],metrics=data['metrics'],financial=data['financial'],
                   sync=data['sync'],scope='institution' if admin else 'self',
                   stale=(clock-datetime.fromisoformat(data['created'])).total_seconds()>1500,
                   delayed=show_mobo and (data['degraded'] or not data['financial'] or
                       (clock-datetime.fromisoformat(data['financial'])).total_seconds()>5400),
                   pending=len(base)-len(pool),orders_through=order_day or None,
                   ads_through=ad_day or None,joint_through=joint or None,
                   ambiguous=data['conflicts'] if admin and show_mobo else None)
    if quality:
        from .ai_quality import diagnose
        # Ownership, batch, dates and complete observation windows apply on both sides.
        observed = [(p, project(p,age,order_day,ad_day,joint,data['coverage'])) for p in pool]
        return dict(context, quality=diagnose(base, observed, channel, scope))
    # DramaWave has no recommended-drama cohort. Match Mobo rows only, and
    # never let a DramaWave publication make a Mobo control eligible.
    dw_pool = [p for p in pool if p.get('catalog')=='dramawave']
    pool = [p for p in pool if p.get('catalog')!='dramawave']
    context.update(show_dw=show_dw,show_mobo=show_mobo,
                   dw_metrics=dw.get('metrics',{}) if show_dw else {},
                   dw_through=dw.get('through',{}) if show_dw else {},
                   dw_issues=dw.get('issues',['unavailable']) if show_dw else [])
    def key(row):
        return (row['day'],row['platform'],row['lang'],row['story'] if scope=='story' else '')
    if scope!='period':
        common = ({key(p) for p in pool if p['batch']} & {key(p) for p in pool if not p['batch']})
        common = {k for k in common if k[2] != 'unknown'}
        chosen = [p for p in pool if key(p) in common]
    else:
        chosen = pool
    by_type = {'ai': [], 'other': [], 'dw': []}
    buckets = defaultdict(list)
    selected_days = {}
    for p in chosen+dw_pool:
        kind = 'dw' if p.get('catalog')=='dramawave' else 'ai' if p['batch'] else 'other'
        entry = (p,project(p,age,order_day,ad_day,joint,data['coverage']))
        by_type[kind].append(entry)
        if dimension in ('product','product_day'):
            product = p.get('product') or ''
            idx = (p['day'], product) if dimension=='product_day' else product
        else:
            idx = p['mid'] if dimension=='material' else p[dimension]
        buckets[kind,idx].append(entry)
        if kind!='dw':
            selected_days[p['idx']] = p['day']
    summary = {kind:summarize(group) for kind,group in by_type.items() if kind!='dw' or show_dw}
    if show_dw:
        summary['dw']['catalog'] = 'dramawave'
    context['total_ai'] = summarize(by_type['ai']+by_type['dw']) if by_type['dw'] else summary['ai']
    items = []
    for (kind,idx), group in sorted(buckets.items()):
        attr = dict(kind='ai' if kind=='dw' else kind,key=idx,
                    catalog='dramawave' if kind=='dw' else 'moboreels')
        sample = group[0][0]
        if dimension=='product_day':
            day, product = idx
            attr.update(day=day, product=product, key=day+' · '+product)
        elif dimension in ('day','product'):
            attr[dimension] = idx
        if dimension in ('material','story'):
            attr.update(story=sample['story'],title=sample['title'],lang=sample['lang'])
        if dimension=='material':
            attr.update(batch=sample['batch'],number=sample['number'])
        attr['platforms'] = sorted({p['platform'] for p,v in group})
        attr.update(summarize(group))
        items.append(attr)
    shared_amount = Decimal(0)
    shared_count = 0
    if admin:
        for day, indices, values in data['shared']:
            if day and day<=joint and any(i in selected_days and selected_days[i]<=day and
                    (not age or (date.fromisoformat(day)-date.fromisoformat(selected_days[i])).days<age)
                    for i in indices):
                shared_amount += Decimal(values[2])-Decimal(values[3])+Decimal(values[4])
                shared_count += 1
    return dict(context,summary=summary,items=items,unpaired=len(pool)-len(chosen),
                shared_amount=money(shared_amount) if shared_count else None,shared_days=shared_count)
