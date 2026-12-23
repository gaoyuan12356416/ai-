"""Scoped TikTok and YouTube bridge funnels from observed HTTP requests and browser interactions."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import logging
import sqlite3

from features.social_analytics.report import parameters, selected, ReportError
from features.social_analytics.tiktok import AUTO_QUEUE_ID_NAMESPACE
from features.social_analytics.tiktok_scope import site_tenant, unassigned_visible, UNASSIGNED
from features.social_analytics.warehouse_reader import DEFAULT_ROOT, current, connect
from .collect import DB, utc_now
from .experiment import IN_EXPERIMENT, ORIGIN, boundaries

DIM = dict(day='日期（UTC）', hour='小时（UTC）', entry='入口路径', entry_account='入口账号标记（af_adset_id）',
           source='查找来源', input_type='输入类型', reason='页面查找错误原因',
           result='HTTP 结果', status='HTTP 状态码', mode='跳转路由', country='国家 / 地区', device='设备',
           os='操作系统', browser='浏览器 / 应用', traffic='流量类型', referrer='访问来源', ui='页面语言',
           rank='推荐位置', list_kind='推荐列表来源', list_lang='推荐列表语言', lang_fallback='推荐语言回退',
           attribution='发布归属', code='追剧码', drama='剧目 / Content ID', language='剧目语言',
           channel='TT 账号', material='素材 ID', publish_template='发布模板', owner='负责人',
           link_type='发布类型', publication='发布任务')
METRICS = dict(pv='访问 PV', uv='日访客 UV 合计', page_error='入口错误', search='手动搜索', featured='推荐查找',
               other='未知来源查找', search_uv='搜索日人数', hit='查找成功', miss='未找到', limited='限流',
               failed='其他查找失败', rate='搜索命中率', matched='归属到帖的查找', ready='页面加载完成',
               lists='推荐列表展示', guide='打开找码说明', invalid='输入格式错误', attempts='页面发起查找', ui_errors='页面查找失败',
               shown='搜索结果展示', continued='点继续观看', opened='推荐跳转', outbound='出站动作',
               click_rate='结果访客点击率', submitted='搜索提交', empty='无匹配结果',
               converted='出站访问数', visit_rate='访问出站率')
OUTCOMES = dict(tracked='带标识出站访问', eligible='可核对出站访问', activations='归因激活',
                activated_visits='已激活出站访问', activation_rate='出站激活率', orders='内购笔数',
                iap='内购收入（USD）', iaa='广告收入（USD）', revenue='归因收入（USD）')
METRICS.update(OUTCOMES)
CLIP_LABELS = {'clip1_a':'A · 原版 W2A', 'clip1_b':'B · OneLink 直跳 + 剪贴板'}
CLIP_METRICS = dict(visit_activation='访问激活率（已回传）', mature_pv='满 24h 可核对访问',
                    activated_24h='24h 激活访问', rate_24h='24h 访问激活率')
SITE_DAY = dict(site_installs='渠道安装', site_orders='渠道内购笔数', site_iap='渠道内购收入（USD）',
                site_iaa='渠道广告收入（USD）', site_revenue='渠道总收入（USD）', site_status='账单状态')
# The separate YouTube scope adapter validates the original visit marker.
# It is an internal log field, never a reporting dimension.
ABC_ARMS = frozenset(('abc_a', 'abc_b', 'abc_c'))
DISPLAY = dict(Search='手动搜索', Featured='推荐剧', code='四位追剧码', content_id='Content ID',
               invalid='无效输入', code_exact='追剧码精确匹配', published_clone='已发布剧目路由',
               generic_fallback='通用路由', dynamic='动态推荐', fallback='内置推荐', true='是', false='否')
BROWSER = set('converted visit_rate submitted empty ready lists guide invalid attempts ui_errors shown continued opened outbound click_rate'.split())
BROWSER.update(OUTCOMES)
SITE = set('converted visit_rate submitted empty pv uv page_error ready lists guide invalid attempts'.split())
BUSINESS = set('channel material publish_template owner language link_type publication'.split())
UNKNOWN = '未提供 / 不适用'
PAGE = {'pv','uv','page_error'}
RESOLVE = set('search featured other search_uv hit miss limited failed rate matched'.split())
LOOKUP_UI = set('submitted empty attempts ui_errors shown continued opened outbound click_rate'.split())
# A populated grouping value is valid only for stages that actually recorded it.
SUPPORT = {
    'referrer':PAGE, 'entry':PAGE|BROWSER, 'entry_account':PAGE|BROWSER, 'ui':BROWSER,
    'source':RESOLVE|LOOKUP_UI|{'lists','invalid'}, 'input_type':RESOLVE|LOOKUP_UI|{'invalid'},
    'code':RESOLVE|LOOKUP_UI, 'drama':RESOLVE|LOOKUP_UI, 'reason':{'ui_errors'},
    'result':PAGE|RESOLVE, 'status':PAGE|RESOLVE, 'mode':{'shown','continued','opened','outbound','click_rate'},
    'rank':{'attempts','ui_errors','opened','outbound'}, 'list_kind':{'lists','attempts','ui_errors','opened','outbound'},
    'list_lang':{'lists','attempts','ui_errors','opened','outbound'}, 'lang_fallback':{'lists'}
}
for supported in SUPPORT.values():
    if 'outbound' in supported:
        supported.update(OUTCOMES)


def outcome_snapshot(path):
    try:
        data = json.loads(path.with_name('outcomes.json').read_text(encoding='utf8'))
        if (not isinstance(data.get('totals'), dict) or not isinstance(data.get('covered'), list)
                or not data.get('through') or not data.get('refreshed')):
            raise ValueError('invalid outcome snapshot')
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError):
        logging.warning('TT outcome snapshot unavailable')
        return {}


@lru_cache(maxsize=1)
def load_catalog(path):
    with closing(connect(path)) as db:
        items = [json.loads(row[0]) for row in db.execute(
            "SELECT payload FROM catalog WHERE json_extract(payload,'$.platform')='tiktok'")]
    by_key = defaultdict(list)
    titles = defaultdict(set)
    for row in items:
        if row.get('excluded'):
            continue
        cid = row.get('drama') or ''
        if row.get('drama_label') not in (None, '', cid):
            titles[cid].add(row['drama_label'])
        frozen = row.get('tt_frozen_route', {}).get('key')
        if not frozen or frozen != row.get('key') or not row.get('publications'):
            continue
        kind, ident = row['link_id'].split(':')[-2:]
        if kind not in ('post','auto','promotion') or not ident.isdigit():
            continue
        queue = str(int(ident) + (0 if kind == 'post' else AUTO_QUEUE_ID_NAMESPACE))
        by_key[frozen[0]].append((queue, row))
    return by_key, titles, site_tenant(items)


def scoped(event, catalog, actor, params):
    by_key, titles, tenant = catalog
    cid = event['content']
    candidates = by_key.get(event['route_key'], ())
    record = None
    if len(candidates) == 1:
        queue, row = candidates[0]
        if (queue == event['route_queue'] and row['drama'] == cid
                and any(pub['date'] <= event['stamp'][:10] for pub in row['publications'])):
            record = row
    if record:
        row = dict(record)
        if row.get('platform_only'):
            row.update(owner=UNASSIGNED, owner_label='负责人待归属', tenant=tenant)
        if not selected(row, actor, params):
            return None
    else:
        name = next(iter(titles.get(cid, ()))) if len(titles.get(cid, ())) == 1 else cid
        row = dict(platform='tiktok', owner=UNASSIGNED, tenant=tenant, drama=cid, drama_label=name)
        if not selected(row, actor, params):
            return None
    values = dict(event)
    labels = {}
    for k in ('drama','channel','language','publish_template','link_type','owner'):
        values[k] = row.get(k, '') if record or k == 'drama' else ''
        labels[k] = row.get(k + '_label') or values[k]
    values.update(day=event['stamp'][:10], hour=event['stamp'][11:13] + ':00',
                  material=(row.get('tt_identity') or [None] * 6)[4] if record else '',
                  publication=row['link_id'] if record else '',
                  attribution='已归属发布任务' if record else '仅站点 / 剧目')
    if cid and labels['drama'] and labels['drama'] != cid:
        labels['drama'] += ' · ' + cid
    return values, labels


def spans(rows, *, grace=0):
    merged = []
    for a,b in sorted((first,last) for first,last in rows):
        if not a or not b or a > b:
            continue
        if merged and a <= shifted(merged[-1][1], grace):
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a,b))
    return merged


def shifted(value, seconds):
    return (datetime.strptime(value,'%Y-%m-%dT%H:%M:%SZ') + timedelta(seconds=seconds)).strftime('%Y-%m-%dT%H:%M:%SZ')


def coverage(start, end, periods):
    if not any(a <= end and b >= start for a,b in periods):
        return 'none'
    return 'full' if any(a <= start and b >= end for a,b in periods) else 'partial'


class Totals:
    def __init__(self):
        self.count = Counter()
        self.people = defaultdict(set)

    def add(self, e):
        k, visitor = e['kind'], e['visitor']
        if e.get('visit'):
            if k == 'page' and e['result'] == '成功':
                self.people['visits'].add(e['visit'])
                if e.get('mature'):
                    self.people['mature'].add(e['visit'])
                if e.get('later_exit'):
                    self.people['exits'].add(e['visit'])
            elif k in ('continue','featured_open'):
                self.people['exits'].add(e['visit'])
                if e.get('token'):
                    self.people['tracked'].add(e['visit'])
                if 'outcome' in e:
                    self.people['eligible'].add(e['visit'])
                    outcome = e['outcome']
                    if outcome.get('activations'):
                        self.people['activated'].add(e['visit'])
                        if outcome.get('activated_24h'):
                            self.people['activated_24h'].add(e['visit'])
                    for field in ('activations','orders','iap','iaa'):
                        self.count[field] += outcome.get(field, 0)
                    self.count['iaa_available'] += int(e['iaa_available'])
        if k == 'page':
            if e['result'] == '成功':
                self.count['pv'] += 1
                self.people['uv'].add(visitor)
            else:
                self.count['page_error'] += 1
        elif k == 'resolve':
            source = {'Search':'search','Featured':'featured'}.get(e['source'],'other')
            self.count[source] += 1
            bucket = {'成功':'hit','未找到':'miss','限流':'limited'}.get(e['result'],'failed')
            self.count[bucket] += 1
            if source == 'search':
                self.people['search_uv'].add(visitor)
                self.count['search_hit'] += int(bucket == 'hit')
            if e['attribution'] == '已归属发布任务':
                self.count['matched'] += 1
        else:
            metric = {'query_submit':'submitted','search_empty':'empty',
                      'page_ready':'ready','featured_list':'lists','guide':'guide','invalid':'invalid',
                      'attempt':'attempts','ui_error':'ui_errors','result':'shown','continue':'continued','featured_open':'opened'}[k]
            self.count[metric] += 1
            if k in ('result','continue'):
                self.people[k].add(visitor)

    def finish(self, history, browser, scoped_only, has_page=True, cohort_only=False):
        c = self.count
        result = {k:c[k] for k in METRICS}
        result.update(dict.fromkeys(OUTCOMES))
        tracked = len(self.people['tracked'])
        eligible = len(self.people['eligible'])
        if tracked:
            result.update(tracked=tracked, eligible=eligible)
        if eligible:
            activated = len(self.people['activated'])
            result.update(activations=c['activations'], activated_visits=activated,
                          activation_rate=round(100*activated/eligible, 2), orders=c['orders'],
                          iap=c['iap']/10000, iaa=c['iaa']/10000 if c['iaa_available'] else None,
                          revenue=(c['iap'] + c['iaa'])/10000)
        visits = self.people['visits']
        converted = len(visits & self.people['exits'])
        result.update(converted=converted if visits and has_page else None,
                      visit_rate=round(100*converted/len(visits),2) if visits and has_page else None)
        result.update(uv=len(self.people['uv']), search_uv=len(self.people['search_uv']),
                      outbound=c['continued']+c['opened'],
                      rate=round(100*c['search_hit']/c['search'],1) if c['search'] and not scoped_only and not cohort_only else None,
                      click_rate=round(100*len(self.people['result'] & self.people['continue'])/
                                       len(self.people['result']),1) if self.people['result'] else None)
        for k in result:
            if history == 'none' or (k in BROWSER and browser == 'none') or (scoped_only and k in SITE):
                result[k] = None
            if (not has_page and k in ('pv','uv','page_error')) or (scoped_only and k in ('miss','limited','failed','other','featured','opened','ui_errors')):
                result[k] = None
        return result


def channel_metrics(records):
    """Combine only selected UTC event days, in 1/10000 USD until display."""
    known = [day for day in records if day is not None]
    if not known:
        return dict(dict.fromkeys(SITE_DAY), site_status='待回传')
    installs = [d['installs'] for d in known if d['installs'] is not None]
    iap = sum(d['iap'] for d in known)
    ads = [d['iaa'] for d in known if d['iaa'] is not None]
    status = []
    if len(known) < len(records):
        status.append('部分日期待回传')
    if len(installs) < len(known):
        status.append('安装待回传')
    if any(d['provisional'] for d in known):
        status.append('暂估')
    if len(ads) < len(known):
        status.append('广告待回传')
    return dict(site_installs=sum(installs) if installs else None,
                site_orders=sum(d['orders'] for d in known), site_iap=iap/10000,
                site_iaa=sum(ads)/10000 if ads else None, site_revenue=(iap+sum(ads))/10000,
                site_status=' · '.join(status) or '已结算')


def options(query, dimensions=DIM):
    q = dict(query)
    group = q.pop('by',['day'])
    # Tabs opened before retirement may still request their former default.
    if group == ['variant']:
        group = ['day']
    if len(group) != 1 or group[0] not in dimensions:
        raise ReportError('无效的中间页分组')
    cuts = {}
    for cut in q.pop('cut',[]):
        key,sep,value = cut.partition(':')
        if (not sep or key not in dimensions or key in cuts or len(value)>220 or
                (key == 'clip_ab' and value not in CLIP_LABELS)):
            raise ReportError('无效的中间页筛选')
        if key == 'day':
            try:
                if datetime.fromisoformat(value).date().isoformat() != value:
                    raise ValueError
            except ValueError:
                raise ReportError('无效的中间页日期') from None
        cuts[key] = value
    term = q.pop('term',[''])
    if len(term) != 1 or len(term[0])>100:
        raise ReportError('查找内容过长')
    return parameters(q), group[0], cuts, term[0].strip().casefold()


def render(actor, query, *, path=DB, warehouse=DEFAULT_ROOT, catalog=None, scope=None):
    # yt_landing.analytics supplies its own publication/tenant scope and receipt rules.
    youtube = scope is not None
    select_event = scope if youtube else scoped
    dimensions = DIM if youtube else dict(DIM, clip_ab='本轮 A/B · 直跳与剪贴板')
    params, group, cuts, term = options(query, dimensions)
    compare = group=='clip_ab' or 'clip_ab' in cuts
    if catalog is None:
        _, snapshot = current(warehouse)
        catalog = load_catalog(snapshot)
    admin_site = unassigned_visible(dict(tenant=catalog[2]), actor)
    scoped_only = (not admin_site or any(params['filters'].get(k) for k in BUSINESS) or
                   any(k in cuts and cuts[k] for k in BUSINESS) or cuts.get('attribution') == '已归属发布任务')
    start = params['start']+'T00:00:00Z'
    end = params['end']+'T23:59:59Z'
    if cuts.get('day'):
        start = max(start,cuts['day']+'T00:00:00Z')
        end = min(end,cuts['day']+'T23:59:59Z')
    outcomes = outcome_snapshot(path)
    covered = set(outcomes.get('covered', ()))
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=6)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        history = spans(db.execute('SELECT first,last FROM cursor'),grace=90)
        now = utc_now()
        telemetry = spans([(r[0],r[1] or now) for r in db.execute('SELECT start,stop FROM instrumentation')])
        edge_delivery = (dict(db.execute('SELECT key,value FROM edge_delivery'))
                         if db.execute("SELECT 1 FROM sqlite_master WHERE name='edge_delivery'").fetchone() else {})
        measured = spans([(max(a,c),min(b,d)) for a,b in history for c,d in telemetry if max(a,c)<=min(b,d)])
        grouped, names, total = defaultdict(Totals), {}, Totals()
        # The assignment belongs to the original opening, including for delayed receipts.
        if youtube:
            periods = {}
            first = ''
            valid = "e.traffic<>'机器人或工具' AND p.traffic<>'机器人或工具' AND a.arm IN ('abc_a','abc_b','abc_c')"
        else:
            periods = boundaries(db)
            first = periods['first']
            valid = IN_EXPERIMENT
            start = max(start, first)
            if compare:
                first = periods['clip']
                start = max(start,first)
                valid += " AND a.arm IN ('clip1_a','clip1_b') AND p.result='成功'"
        in_range = (youtube or bool(first)) and start<=end
        # The conversion denominator is openings, so a next-day exit also
        # converts the original opening. Do not move clicks or bills backwards.
        later_exits = set()
        if (not youtube and not compare and in_range and not scoped_only and not term and not params['search']
                and not any(v for k,v in params['filters'].items() if k!='platform')
                and cuts.keys() <= {'day'} and history and start[:10]<history[-1][1][:10]):
            later_exits = {r[0] for r in db.execute(f"""
                SELECT DISTINCT a.visit FROM event e {ORIGIN}
                WHERE e.stamp>=:tomorrow AND p.stamp BETWEEN :start AND :end
                AND e.kind IN ('continue','featured_open') AND substr(e.stamp,1,10)>substr(p.stamp,1,10)
                AND {valid}""", dict(periods,start=start,end=end,
                    tomorrow=shifted(start[:10]+'T00:00:00Z',86400)))}
        window = ('p.stamp BETWEEN :start AND :end' if compare else 'e.stamp<=:end')
        watermark = min(outcomes.get('through') or '', history[-1][1] if history else '', now)
        mature_before = shifted(watermark,-86400) if compare and watermark else ''
        sql = f"""SELECT e.*, a.visit, x.token, a.arm AS variant, p.stamp AS opened_at
                 FROM event e {ORIGIN}
                 LEFT JOIN tt_outbound x ON x.file_key=e.file_key AND x.offset=e.offset
                 WHERE e.stamp>=:start AND {window} AND {valid}
                   AND e.kind NOT IN ('detail','preview','save') ORDER BY e.stamp"""
        records = db.execute(sql,dict(periods,start=start,end=end)) if in_range else ()
        for raw in records:
            visible = select_event(raw, catalog, actor, params)
            if not visible:
                continue
            e, labels = visible
            bill_day = e['day']
            if compare:
                e['clip_ab'] = e['variant']
                labels['clip_ab'] = CLIP_LABELS[e['clip_ab']]
                e['day'] = e['opened_at'][:10]
                if e['kind']=='page' and e['stamp']<=mature_before:
                    # Never count a partial install window as zero conversions.
                    end24 = shifted(e['stamp'],86400)
                    e['mature'] = (e['day'] in covered and end24[:10] in covered and
                                   coverage(e['stamp'],end24,measured)=='full')
            if term and not any(term in str(v).casefold() for v in
                                (e['code'],e['drama'],labels['drama'],e['material'],e['publication'])):
                continue
            if any(e[dim] != value for dim,value in cuts.items()):
                continue
            if e['kind']=='page' and e['visit'] in later_exits:
                e['later_exit'] = True
            # TikTok also accepts a verified later install without same-day
            # coverage. YouTube keeps its existing covered-day requirement.
            if e.get('token') and ((not youtube and e['token'] in outcomes.get('totals', {})) or
                    (bill_day in covered and e['stamp'] <= outcomes['through'])):
                e['outcome'] = outcomes['totals'].get(e['token'], {})
                e['iaa_available'] = bill_day <= (outcomes.get('iaa_day') or '')
            key = e[group] or ''
            names[key] = labels.get(group) or DISPLAY.get(key) or key or UNKNOWN
            grouped[key].add(e)
            total.add(e)
    def summary(stat, a, b, extra_scoped=False, page=True, cohort=False, grouped_field=''):
        h, t = (coverage(a,b,history), coverage(a,b,measured)) if in_range and a<=b else ('none','none')
        values = stat.finish(h,t,scoped_only or extra_scoped,page,cohort)
        fields = {k for k,v in cuts.items() if v} | {grouped_field}
        for field in fields & SUPPORT.keys():
            for metric in values.keys() - SUPPORT[field]:
                values[metric] = None
        # A split by e.g. source cannot attribute the opening denominator.
        # YouTube only exposed this denominator in its retired version split.
        if youtube or grouped_field not in ('','day','clip_ab') or fields & {'attribution','hour'}:
            values['visit_rate'] = values['converted'] = None
        if compare:
            values.update(dict.fromkeys(CLIP_METRICS))
            people = stat.people
            if values['pv'] and t!='none' and fields <= {'','day','clip_ab'}:
                if values['eligible']:
                    values['visit_activation'] = round(100*len(people['visits'] & people['activated'])/values['pv'],2)
                n = len(people['mature'])
                if n:
                    yes = len(people['mature'] & people['activated_24h'])
                    values.update(mature_pv=n,activated_24h=yes,rate_24h=round(100*yes/n,2))
        return dict(metrics=values,history=h,telemetry=t)
    if group=='clip_ab' and in_range and not cuts and not scoped_only and not term and not params['search']:
        for key,label in CLIP_LABELS.items():
            grouped[key]
            names[key] = label
    if group == 'day' and in_range:
        day = datetime.fromisoformat(start[:10])
        while day.date().isoformat() <= end[:10]:
            key = day.date().isoformat()
            if 'day' not in cuts or cuts['day'] == key:
                grouped[key]
                names[key] = key
            day += timedelta(days=1)
    rows = []
    no_page_fields = {'drama','code','source','input_type','mode','ui','rank','list_kind','list_lang','lang_fallback'}
    has_page = not (term or params['filters']['drama'] or params['search'] or
                    any(k in no_page_fields and v for k,v in cuts.items()))
    cohort = any(k in ('status','result') for k in cuts)
    for key, stat in grouped.items():
        a = max(start,key+'T00:00:00Z') if group == 'day' else start
        b = key+'T23:59:59Z' if group == 'day' else end
        restrict = bool(key and (group in BUSINESS or (group == 'attribution' and key == '已归属发布任务')))
        rows.append(dict(key=key,label=names[key],**summary(stat,a,b,restrict,has_page and not (key and group in no_page_fields),
                                                            cohort or group in ('status','result'),group if key else '')))
    if group in ('day','hour','clip_ab'):
        rows.sort(key=lambda r:r['key'])
    else:
        rows.sort(key=lambda r:-(sum(r['metrics'][k] or 0 for k in ('pv','search','featured','outbound','attempts','ready'))))
    columns = {**METRICS,**CLIP_METRICS} if compare else METRICS
    overall = summary(total,start,end,page=has_page,cohort=cohort)
    # Whole-site receipts have no reliable publisher or page dimensions.
    # Never serialize these totals for personal, filtered or YouTube reports.
    if (not youtube and admin_site and group == 'day' and 'tiktok' in params['platforms']
            and not (term or params['search']) and cuts.keys() <= {'day'}
            and not any(v for k,v in params['filters'].items() if k != 'platform')):
        site = outcomes.get('site_days', {})
        columns = {**METRICS, **SITE_DAY}
        for row in rows:
            row['metrics'].update(channel_metrics([site.get(row['key'])]))
        overall['metrics'].update(channel_metrics([site.get(row['key']) for row in rows]))
    return dict(by=group, dimensions=dimensions, columns=columns, rows=rows, clip_ab=compare,
                visits_since=first or None, in_range=in_range,
                outcomes={k:outcomes.get(k) for k in ('through','refreshed','iaa_day','since')},
                total=overall,
                first=history[0][0] if history else None, through=history[-1][1] if history else None,
                tracking_since=telemetry[0][0] if telemetry else None, site_visible=admin_site, scoped=scoped_only,
                edge_delivery=edge_delivery)
