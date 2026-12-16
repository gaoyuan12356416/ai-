"""Scoped TT bridge funnel from observed HTTP requests and browser interactions."""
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

DIM = dict(day='日期（UTC）', variant='中间页版本', hour='小时（UTC）', entry='入口路径', entry_account='入口账号标记（af_adset_id）',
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
               click_rate='结果访客点击率', submitted='搜索提交', empty='无匹配结果', details='详情展示',
               previews='试看播放', saved='加入收藏', converted='出站访问数', visit_rate='访问出站率')
OUTCOMES = dict(tracked='带标识出站访问', eligible='可核对出站访问', activations='归因激活',
                activated_visits='已激活出站访问', activation_rate='出站激活率', orders='内购笔数',
                iap='内购收入（USD）', iaa='广告收入（USD）', revenue='归因收入（USD）')
METRICS.update(OUTCOMES)
SIGNALS = dict(nav_hidden='出站后切后台或离页', nav_stay='4 秒仍在本页', nav_return='离页后返回')
METRICS.update(SIGNALS)
ARMS = {'a':'A · 原版', 'b':'B · 新版'}
PREVIOUS_ARMS = {'random_' + key: label + '（按次分流）' for key, label in ARMS.items()}
ABC_ARMS = {'abc_a':'A · 原版', 'abc_b':'B · 详情页 → W2A', 'abc_c':'C · 详情页 → OneLink'}
DIRECT_ARMS = {'direct_a':'A · 原版', 'direct_b':'B · 推荐直达 W2A', 'direct_c':'C · 推荐直达 OneLink'}
VARIANTS = {**ARMS, **PREVIOUS_ARMS, **ABC_ARMS, **DIRECT_ARMS}
DISPLAY = dict(Search='手动搜索', Featured='推荐剧', code='四位追剧码', content_id='Content ID',
               invalid='无效输入', code_exact='追剧码精确匹配', published_clone='已发布剧目路由',
               generic_fallback='通用路由', dynamic='动态推荐', fallback='内置推荐', true='是', false='否')
BROWSER = set('converted visit_rate submitted empty details previews saved ready lists guide invalid attempts ui_errors shown continued opened outbound click_rate'.split())
BROWSER.update(OUTCOMES)
BROWSER.update(SIGNALS)
SITE = set('converted visit_rate submitted empty details previews saved pv uv page_error ready lists guide invalid attempts'.split())
BUSINESS = set('channel material publish_template owner language link_type publication'.split())
UNKNOWN = '未提供 / 不适用'
PAGE = {'pv','uv','page_error'}
RESOLVE = set('search featured other search_uv hit miss limited failed rate matched'.split())
LOOKUP_UI = set('submitted empty details previews saved attempts ui_errors shown continued opened outbound click_rate'.split())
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
        supported.update(SIGNALS)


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
        if e.get('variant') in VARIANTS and e.get('visit'):
            if k == 'page' and e['result'] == '成功':
                self.people['visits'].add(e['visit'])
                if e.get('later_exit'):
                    self.people['exits'].add(e['visit'])
            elif k in ('continue','featured_open'):
                self.people['exits'].add(e['visit'])
                if e.get('token'):
                    self.people['tracked'].add(e['visit'])
                    if e['variant'] in ('direct_b','direct_c'):
                        self.people['monitored'].add(e['visit'])
                        for name in e.get('signals',()):
                            if name in SIGNALS:
                                self.people[name].add(e['visit'])
                if 'outcome' in e:
                    self.people['eligible'].add(e['visit'])
                    outcome = e['outcome']
                    if outcome.get('activations'):
                        self.people['activated'].add(e['visit'])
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
            metric = {'query_submit':'submitted','search_empty':'empty','detail':'details','preview':'previews','save':'saved',
                      'page_ready':'ready','featured_list':'lists','guide':'guide','invalid':'invalid',
                      'attempt':'attempts','ui_error':'ui_errors','result':'shown','continue':'continued','featured_open':'opened'}[k]
            self.count[metric] += 1
            if k in ('result','continue'):
                self.people[k].add(visitor)

    def finish(self, history, browser, scoped_only, has_page=True, cohort_only=False):
        c = self.count
        result = {k:c[k] for k in METRICS}
        result.update(dict.fromkeys(OUTCOMES))
        for key in SIGNALS:
            result[key] = len(self.people[key]) if self.people['monitored'] else None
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


def options(query):
    q = dict(query)
    group = q.pop('by',['day'])
    if len(group) != 1 or group[0] not in DIM:
        raise ReportError('无效的中间页分组')
    cuts = {}
    for cut in q.pop('cut',[]):
        key,sep,value = cut.partition(':')
        if not sep or key not in DIM or key in cuts or len(value)>220:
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


def render(actor, query, *, path=DB, warehouse=DEFAULT_ROOT, catalog=None):
    params, group, cuts, term = options(query)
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
        # Split by the opening's time, including actions arriving after the switch.
        # Never move an existing visit between arms or rewrite the event ledger.
        periods = boundaries(db)
        first, since, sticky, abc = (periods[k] for k in ('first','ab','sticky','abc'))
        direct = periods['direct']
        navigation = defaultdict(set)
        if direct and end>=direct and db.execute("SELECT 1 FROM sqlite_master WHERE name='tt_navigation'").fetchone():
            # The original exit owns back/forward restores, even across midnight.
            for token,kind in db.execute("""SELECT n.token,n.kind FROM tt_navigation n
                    JOIN tt_outbound x USING(token) JOIN event e USING(file_key,offset)
                    WHERE e.stamp BETWEEN ? AND ? AND n.stamp>=strftime('%Y-%m-%dT%H:%M:%SZ',e.stamp,'-2 seconds')""",
                    (max(start,direct),end)):
                navigation[token].add(kind)
        start = max(start, first)
        in_range = bool(first and start<=end)
        arms = {k:Totals() for k in VARIANTS if 'variant' not in cuts or cuts['variant']==k}
        # The conversion denominator is openings, so a next-day exit also
        # converts the original opening. Do not move clicks or bills backwards.
        later_exits = set()
        if (in_range and not scoped_only and not term and not params['search']
                and not any(v for k,v in params['filters'].items() if k!='platform')
                and cuts.keys() <= {'day','variant'} and history and start[:10]<history[-1][1][:10]):
            later_exits = {r[0] for r in db.execute(f"""
                SELECT DISTINCT a.visit FROM event e {ORIGIN}
                WHERE e.stamp>=:tomorrow AND p.stamp BETWEEN :start AND :end
                AND e.kind IN ('continue','featured_open') AND substr(e.stamp,1,10)>substr(p.stamp,1,10)
                AND {IN_EXPERIMENT}""", dict(periods,start=start,end=end,
                    tomorrow=shifted(start[:10]+'T00:00:00Z',86400)))}
        # Origin assignments survive edge updates. Orphan actions are never bucketed by a client claim.
        sql = f"""SELECT e.*, a.visit, x.token, CASE
                   WHEN :direct<>'' AND p.stamp>=:direct AND a.arm IN ('abc_a','abc_b','abc_c')
                        THEN 'direct_' || substr(a.arm,5)
                   WHEN a.arm IN ('a','b') AND p.stamp<:sticky THEN 'random_' || a.arm
                   ELSE a.arm END AS variant
                 FROM event e {ORIGIN}
                 LEFT JOIN tt_outbound x ON x.file_key=e.file_key AND x.offset=e.offset
                 WHERE e.stamp>=:start AND e.stamp<=:end AND {IN_EXPERIMENT} ORDER BY e.stamp"""
        records = db.execute(sql,dict(periods,start=start,end=end)) if in_range else ()
        for raw in records:
            visible = scoped(raw, catalog, actor, params)
            if not visible:
                continue
            e, labels = visible
            if term and not any(term in str(v).casefold() for v in
                                (e['code'],e['drama'],labels['drama'],e['material'],e['publication'])):
                continue
            if any(e[dim] != value for dim,value in cuts.items()):
                continue
            if e['kind']=='page' and e['visit'] in later_exits:
                e['later_exit'] = True
            if e.get('token') and e['variant'] in ('direct_b','direct_c'):
                e['signals'] = navigation.get(e['token'],())
            # An install on a later UTC day is proof even when there were
            # no site installations on the exit day itself.
            if e.get('token') and (e['token'] in outcomes.get('totals', {}) or
                    (e['day'] in covered and e['stamp'] <= outcomes['through'])):
                e['outcome'] = outcomes['totals'].get(e['token'], {})
                e['iaa_available'] = e['day'] <= (outcomes.get('iaa_day') or '')
            key = e[group] or ''
            names[key] = labels.get(group) or DISPLAY.get(key) or key or UNKNOWN
            if group == 'variant':
                names[key] = VARIANTS[key] + ('（历史固定 A/B）' if abc and key in ARMS else '')
                if direct and key in ABC_ARMS:
                    names[key] += '（改版前）'
            if e['variant'] in arms:
                arms[e['variant']].add(e)
            grouped[key].add(e)
            total.add(e)
    def summary(stat, a, b, extra_scoped=False, page=True, cohort=False, grouped_field=''):
        h, t = (coverage(a,b,history), coverage(a,b,measured)) if in_range and a<=b else ('none','none')
        values = stat.finish(h,t,scoped_only or extra_scoped,page,cohort)
        fields = {k for k,v in cuts.items() if v} | {grouped_field}
        for field in fields & SUPPORT.keys():
            for metric in values.keys() - SUPPORT[field]:
                values[metric] = None
        # The denominator must only contain measured experiment page loads.
        if grouped_field not in ('','day','variant') and cuts.get('variant') not in VARIANTS:
            values['visit_rate'] = values['converted'] = None
        if fields & {'attribution','hour'}:
            values['visit_rate'] = values['converted'] = None
        if ((b<since and (cuts.get('variant') in VARIANTS or (grouped_field=='variant' and not stat.count)))
                or (b<sticky and cuts.get('variant') in ARMS)
                or (b<abc and cuts.get('variant') in ABC_ARMS)
                or (b<direct and cuts.get('variant') in DIRECT_ARMS)
                or (direct and a>=direct and cuts.get('variant') in ABC_ARMS and not stat.count)
                or (abc and a>=abc and cuts.get('variant') in ARMS and not stat.count)):
            values={k:None for k in values}
        return dict(metrics=values,history=h,telemetry=t)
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
    if group in ('day','hour'):
        rows.sort(key=lambda r:r['key'])
    else:
        rows.sort(key=lambda r:-(sum(r['metrics'][k] or 0 for k in ('pv','search','featured','outbound','attempts','ready'))))
    def comparison(labels, first):
        return [dict(key=k,label=label,**summary(arms[k],max(start,first),end,page=has_page,
                     cohort=cohort,grouped_field='variant')) for k,label in labels.items() if k in arms]
    def present(labels, lower, upper=''):
        return in_range and lower and end>=lower and (
            not upper or start<upper or any(arms[k].count for k in labels if k in arms))
    fixed = comparison(ARMS,sticky or since) if present(ARMS,sticky or since,abc) else []
    details = comparison(ABC_ARMS,abc) if present(ABC_ARMS,abc,direct) else []
    active = (comparison(DIRECT_ARMS,direct) if present(DIRECT_ARMS,direct) else []) if direct else (details if abc else fixed)
    previous = comparison(PREVIOUS_ARMS,since) if sticky and present(PREVIOUS_ARMS,since,sticky) else []
    return dict(by=group, dimensions=DIM, columns=METRICS, rows=rows, experiment=active,
                test_since=first or None, in_experiment_range=in_range,
                experiment_since=direct or abc or sticky or since or None, sticky=bool(sticky or abc),
                direct_since=direct or None, detail_experiment=details if direct else [],
                abc_since=abc or None, sticky_since=sticky or None, sticky_experiment=fixed if abc else [],
                previous_experiment=previous, previous_since=since or None,
                outcomes={k:outcomes.get(k) for k in ('through','refreshed','iaa_day','since')},
                total=summary(total,start,end,page=has_page,cohort=cohort),
                first=history[0][0] if history else None, through=history[-1][1] if history else None,
                tracking_since=telemetry[0][0] if telemetry else None, site_visible=admin_site, scoped=scoped_only,
                edge_delivery=edge_delivery)
