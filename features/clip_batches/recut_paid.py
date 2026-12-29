"""Read-only X template inputs. Run in the X runtime so profile and filter code is shared."""
from collections import defaultdict
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

BJ = timezone(timedelta(hours=8))


def chunks(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def window(day, count):
    return [(day - timedelta(days=i)).isoformat() for i in range(count, 0, -1)]


def metrics(db, day, rules):
    """Rank over three full days. Keep the template's own window for spend/ROAS gates."""
    from features.x_auto_posts.repositories import MetricTotals
    dates = window(day, max(3, rules.metric_window_days))
    periods = {d: g for d, g in db.execute("""
        SELECT a.metric_date, a.generation_id FROM x_auto_metric_active_pointer a
        JOIN x_auto_metric_generation g ON g.id=a.generation_id AND g.metric_date=a.metric_date
         AND g.product=a.product AND g.platform=a.platform
        WHERE g.status='ready' AND a.product='Dramawave' AND a.platform=0
         AND a.metric_date BETWEEN ? AND ?""", (dates[0], dates[-1]))}
    if set(periods) != set(dates):
        return None
    ranks, amounts, shows = defaultdict(Decimal), {}, {}
    for day_key in dates:
        for cid, mid, spend, income in db.execute("""
            SELECT content_id,material_id,spend,af_revenue0 FROM x_auto_metric_daily
            WHERE generation_id=?""", (periods[day_key],)):
            key = (str(cid), str(mid))
            value = Decimal(income)
            if day_key >= dates[-3]:
                ranks[key] += value
            if day_key >= dates[-rules.metric_window_days]:
                cost = Decimal(spend)
                shows[cid] = shows.get(cid, MetricTotals()).plus(cost, value)
                amounts[key] = amounts.get(key, MetricTotals()).plus(cost, value)
    drama_income = defaultdict(Decimal)
    for (cid, _), amount in ranks.items():
        drama_income[cid] += amount
    def meets_income(rule, amount):
        threshold = rule.x_effect.get('revenue')
        return threshold is None or threshold.contains(amount)
    def passes(rule, total):
        return rule.spend.contains(total.spend) and rule.d0_roas.contains(total.d0_roas)
    valid = {key: (total, amounts.get(key, MetricTotals())) for key, total in ranks.items()
             if meets_income(rules.material, total) and meets_income(rules.drama, drama_income[key[0]])
             and passes(rules.material, amounts.get(key, MetricTotals()))
             and passes(rules.drama, shows.get(key[0], MetricTotals()))}
    return valid, len(ranks), periods


def views(day, path):
    """X view increments only break ties. Unknown boundaries are never counted as zero."""
    start, _, end = window(day, 3)
    with closing(sqlite3.connect(Path(path).as_uri()+'?mode=ro', uri=True, timeout=5)) as db:
        rows = db.execute("""
            WITH diffs AS (
              SELECT p.material_id, p.content_id, c.value -
                CASE WHEN datetime(p.published_at,'+8 hours')>=? THEN 0 ELSE b.value END AS delta
              FROM posts p LEFT JOIN counter_day c ON c.day=? AND c.metric='views' AND c.post_id=p.post_id
              LEFT JOIN counter_day b ON b.day=date(?,'-1 day') AND b.metric='views' AND b.post_id=p.post_id
              WHERE p.product='Dramawave' AND p.catalog='dramawave' AND p.namespace='ads_custom_source'
                AND datetime(p.published_at,'+8 hours')<date(?,'+1 day'))
            SELECT content_id, material_id, sum(delta) FROM diffs GROUP BY content_id, material_id
            HAVING min(delta)>=0 AND count(delta)=count(*)""", (start, end, start, end))
        return {(str(cid), str(mid)): n for cid, mid, n in rows}


def channel_language(account):
    from features.x_auto_posts.repositories import canonical_language, SourceDataError
    try:
        return canonical_language(account.get('drama_language'))
    except SourceDataError:
        return ''


def portraits(accounts):
    from features.x_tag_publish.policy import portrait_snapshot
    # The profile endpoint has a bounded request size. Do not treat an outage as an empty profile.
    for attempt in range(2):
        people, revision = {}, None
        ids = [a['x_user_id'] for a in accounts if a.get('publish_eligible') and a.get('x_user_id')]
        for group in chunks(ids, 80):
            data, meta = portrait_snapshot(group)
            if meta.get('unavailable') or meta.get('missing_dates'):
                return None
            if revision and meta['version'] != revision['version']:
                break
            revision = meta
            people.update(data['accounts'])
        else:
            return {'accounts': people}, revision or {}
    return None


def catalog(source, metrics_by_key, languages, rules, now):
    from features import material_upload_time, drama_launch_window
    from features.x_tag_publish.policy import catalog_labels
    from features.x_material_effects import selection as effects
    from features.x_auto_posts.selector import DramaCandidate, MaterialCandidate
    from features.x_auto_posts.repositories import MaterialSourceRow, MetricTotals
    earliest, latest = drama_launch_window.bounds(rules.drama.launch_window_days, int(now.timestamp()))
    uploads = material_upload_time.bounds(rules.material.upload_time, int(now.timestamp()))
    deny = source.blacklist_snapshot()
    # A single connection reused for indexed lookups, never a per-channel scan.
    with closing(source.connection_factory()) as conn:
        def query(sql, params):
            with closing(source._streaming_cursor(conn)) as c:
                c.execute(sql, tuple(params))
                yield from c
        raw = []
        for group in chunks(sorted({mid for _, mid in metrics_by_key}), 600):
            marks = ','.join(['%s']*len(group))
            for row in query(f"""SELECT CAST(id AS CHAR) mid,TRIM(data_source_id) cid,language,
                       UNIX_TIMESTAMP(created_at) uploaded FROM `{source.schema}`.ads_custom_source
                       WHERE id IN ({marks}) AND type=2 AND data_source=6 AND is_delete=0 AND product='Dramawave'""", group):
                lang = channel_language({'drama_language':row['language']})
                if (lang in languages and (row['cid'], row['mid']) in metrics_by_key
                    and row['cid'] not in deny.material_data_source_ids
                    and material_upload_time.matches(uploads, row['uploaded'])):
                    raw.append((row['cid'], row['mid'], lang))
        versions = defaultdict(set)
        for group in chunks(sorted({cid for cid, mid, lang in raw}), 300):
            marks = ','.join(['%s']*len(group))
            for row in query(f"""SELECT content_id cid,language,series_code rid,resource_type_v2 typ,
                        COALESCE(name,'') title FROM `{source.schema}`.ads_drama_info FORCE INDEX(ac)
                        WHERE app_id=1479 AND content_id IN ({marks}) AND drama_status IN (2,3)
                         AND release_status=1 AND deploy_time BETWEEN %s AND %s""", group+[earliest,latest]):
                rid, typ = str(row['rid'] or ''), str(row['typ'])
                if (rid and rid not in deny.drama_series_codes and row['language'] and
                        (not rules.drama.resource_types or typ in rules.drama.resource_types)):
                    versions[row['cid'],channel_language({'drama_language':row['language']})].add((rid,typ,row['title']))
        data = defaultdict(list)
        for cid, mid, lang in raw:
            if len(versions[cid,lang]) != 1:
                continue
            rid, typ, title = next(iter(versions[cid,lang]))
            income, gate = metrics_by_key[cid, mid]
            data[lang].append(dict(mid=mid,cid=cid,rid=rid,language=lang,title=title[:150],
                                   revenue=str(income),spend=str(gate.spend),d0=str(gate.af_revenue0)))
    # Non-default templates may additionally constrain organic data. Apply their
    # native predicates to the measured parent, never fabricate metrics for a new ID.
    from features.x_auto_posts.selector import SortRule
    def paid_order(rule):
        # Revenue bounds were applied to the three-day paid totals in metrics().
        return replace(rule,sort=SortRule(),x_effect={k:v for k,v in rule.x_effect.items() if k!='revenue'})
    rules = replace(rules,drama=paid_order(rules.drama),material=paid_order(rules.material))
    if effects.enabled(rules):
        for lang, rows in data.items():
            request = SimpleNamespace(rules=rules,language=lang,now=now)
            with effects.scope(request):
                dramas = {r['cid']: DramaCandidate(r['cid'],r['rid'],lang,'',0,r['title'],MetricTotals())
                          for r in rows}
                allowed = effects.apply(list(dramas.values()),rules.drama,'drama',{})
                allowed = {d.content_id for d in effects.retain_percent(allowed,rules.drama,'drama',lang)}
                items = [MaterialCandidate(MaterialSourceRow(r['mid'],r['cid'],lang,'Dramawave',2,0,
                            '','',Decimal(0),6),MetricTotals()) for r in rows if r['cid'] in allowed]
                kept = effects.apply(items,rules.material,'material',{})
                allowed = {m.source.material_id for m in effects.retain_percent(kept,rules.material,'material',lang)}
                data[lang] = [r for r in rows if r['mid'] in allowed]
    ids = sorted({r['cid'] for rows in data.values() for r in rows})
    labels = catalog_labels(source,[SimpleNamespace(content_id=cid) for cid in ids])
    return data, labels


def read_catalog(*args):
    """Discard any partial lookup and retry one dropped read on fresh connections."""
    from pymysql.err import OperationalError
    from features.x_auto_posts.repositories import SourceQueryError
    try:
        return catalog(*args)
    except (OperationalError, SourceQueryError) as exc:
        cause = exc.__context__ if isinstance(exc, SourceQueryError) else exc
        if not isinstance(cause, OperationalError) or not cause.args or cause.args[0] not in (2003,2006,2013,2055):
            raise
    return catalog(*args)


def get_inputs(request):
    import pymysql
    from features.x_auto_posts.publisher import selector_rules, account_duration_limit_seconds
    from features.x_auto_posts.repositories import ReadOnlyMySQLRepository, utc_iso
    from features.x_auto_posts.x_sidecar import XPostAutoBridgeClient
    from features.x_tag_publish.policy import Decision, language
    from features.x_tag_publish.hit_drama import match_reason
    if __package__:
        from .dw_clip_pool import no_profile
    else:
        from dw_clip_pool import no_profile
    day = date.fromisoformat(request['day'])
    now = datetime.now(timezone.utc)
    env = os.environ
    def connect():
        return pymysql.connect(host=env['X_AUTO_POST_MYSQL_HOST'],port=int(env['X_AUTO_POST_MYSQL_PORT']),
            user=env['X_AUTO_POST_MYSQL_USER'],password=env['X_AUTO_POST_MYSQL_PASSWORD'],
            database=env['X_AUTO_POST_MYSQL_DATABASE'],connect_timeout=5,read_timeout=25,charset='utf8mb4')
    source = ReadOnlyMySQLRepository(connect, schema=env['X_AUTO_POST_MYSQL_DATABASE'],
                                     blacklist_schema=env.get('X_AUTO_POST_BLACKLIST_DATABASE','ads_setting'))
    with closing(sqlite3.connect(Path(env['X_AUTO_POST_DB_PATH']).as_uri()+'?mode=ro',uri=True,timeout=8)) as db:
        db.execute('BEGIN')
        row = db.execute("""SELECT v.config_json FROM x_auto_template t JOIN x_auto_template_version v
          ON t.id=v.template_id AND t.current_version=v.version WHERE t.id=? AND t.current_version=?
          AND coalesce(t.deleted_at_utc,'')='' AND t.created_by_tenant_key=?""",
          (request['template'],request['version'],request['tenant'])).fetchone()
        if not row:
            return dict(error='目标 X 模板已变更，请刷新后重新选择')
        cfg = json.loads(row[0])
        rules = selector_rules(cfg)
        data = metrics(db,day,rules)
        if data is None:
            return dict(error='投放快照缺少完整统计日，请等待同步后重试')
        paid, total, periods = data
        blocked = set()
        if rules.drama.cooldown_days:
            since = utc_iso(now - timedelta(days=rules.drama.cooldown_days))
            blocked = {(str(a),c) for a,c in db.execute("""SELECT DISTINCT t.account_id,l.content_id
                FROM x_auto_material_ledger l JOIN x_auto_task t ON t.id=l.task_id
                WHERE l.template_id=? AND l.reserved_at_utc>=?""",(request['template'],since))}
    accounts = XPostAutoBridgeClient(env['X_POST_AUTOMATION_INTERNAL_URL'],env['X_POST_AUTO_INTERNAL_TOKEN']).accounts()
    people = {str(a['id']):a for a in accounts}
    ids = list(dict.fromkeys(str(a) for a in cfg['account_ids']))
    selected = [people[k] for k in ids if k in people]
    snapshot = portraits(selected)
    if snapshot is None:
        return dict(error='X 画像快照暂不可用，请稍后重试')
    langs = {channel_language(a) for a in selected} - {''}
    rows, labels = read_catalog(source,paid,langs,rules,now)
    try:
        counters = views(day,request['counters'])
        view_error = False
    except (sqlite3.Error,OSError):
        counters, view_error = {}, True
    for group in rows.values():
        for item in group:
            item['views'] = counters.get((item['cid'],item['mid']))
    channels = []
    for aid in ids:
        acct = people.get(aid) or {}
        lang = channel_language(acct)
        target = dict(id=aid,name=acct.get('username') or aid,language=lang,options=[],reason='')
        channels.append(target)
        if not acct.get('publish_eligible') or not lang:
            target['reason'] = '频道不可发布或缺少语言'
            continue
        target['maximum'] = account_duration_limit_seconds(acct)
        if target['maximum'] < request['min_seconds']:
            target['reason'] = '频道时长不足'
            continue
        decision = Decision(acct,['dw-paid',request['template'],request['day']],snapshot)
        fallback = target['fallback'] = no_profile(decision)
        if decision.reason and not fallback:
            target['reason'] = '画像数据异常'
            continue
        allowed = {cid for cid in {v['cid'] for v in rows[lang]}
                   if (aid,cid) not in blocked and (fallback or
                       not match_reason(decision,labels.get((cid,language(lang)))))}
        target['options'] = [v['mid'] for v in rows[lang] if v['cid'] in allowed]
        if not target['options']:
            target['reason'] = '无同语种合格素材' if not rows[lang] else ('同剧冷却' if fallback else '画像不匹配或同剧冷却')
    return dict(channels=channels, candidates=[v for group in rows.values() for v in group],
                profile_stale=bool(snapshot[1].get('stale')),profile_at=snapshot[1].get('generated_at'),
                capacity=int(cfg.get('batch_material_account_limit',1)),
                materials=total, paid_count=len(paid), start=window(day,3)[0], end=window(day,3)[-1],
                version=periods, metric_days=rules.metric_window_days, view_error=view_error)


if __name__ == '__main__':
    print(json.dumps(get_inputs(json.load(sys.stdin)), ensure_ascii=False, separators=(',',':')))
