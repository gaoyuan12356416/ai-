"""Campaign-ID-only attribution and aggregation shared by every report surface."""
import csv
import io
import math
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from features.youtube_analytics.report import ReportError, add as legacy_add
from features.youtube_analytics.titles import display_title
from .adapters import PLATFORMS, platform_metadata, source_key, source_site
from .tiktok_scope import site_tenant, unassigned_row, unassigned_visible, UNASSIGNED, UNASSIGNED_LABEL

from .publish_templates import template_row, shared_template
from . import publishing_costs

DIMENSIONS = ("date", "owner", "platform", "drama", "channel", "link_type", "language", "publish_template")
FIELDS = ("clicks", "views", "installs", "conversions", "revenue_cents", "refund_cents")
COUNTS = ("links", "published_count", "post_count", "repost_count")
METRICS = ("clicks", "views", "installs", "conversions", "revenue", "iap", "iaa", "refunds",
           "install_rate", "pay_rate") + COUNTS + publishing_costs.METRICS
LABELS = dict(date="统计日期（UTC）", owner="人员", platform="渠道", drama="剧名", channel="账号/频道",
              publish_template="细分发布模板", link_type="链接类型", language="语言", clicks="落地页点击", views="落地页访问",
              installs="激活（安装）数", conversions="付费转化数（充值人数）", revenue="总收入（USD）",
              iap="充值收入（USD）", iaa="IAA 广告收入（USD）",
              refunds="退款（USD）", install_rate="点击安装率（%）", pay_rate="安装付费率（%）",
              links="生成链接数", published_count="成功发布数", post_count="X Post 数", repost_count="X Repost 数",
              cost_per_publish="单次发布成本（USD，估算）", revenue_per_publish="单次发布收入（USD，期内均值）")
IDENTITY = ("platform", "site_id", "tenant", "owner", "drama", "channel", "language",
            "link_type", "excluded", "sub_user_id", "youtube_shorts")

SHORTS = "youtube_shorts"
SHORTS_LABEL = "YouTube Shorts"
YT_SOURCE = "youtube:2284"
SHORTS_SOURCE = SHORTS + ":2284"


def channel_metadata(split_shorts):
    # This is a reporting dimension. There is still only one 2284 collector.
    metadata = platform_metadata()
    if split_shorts:
        metadata[SHORTS] = dict(label=SHORTS_LABEL, sources=[dict(site_id="2284", label=SHORTS_LABEL)])
    return metadata


def report_row(row, params):
    if params.get("split_shorts") and row["platform"] == "youtube" and row.get("youtube_shorts"):
        return dict(row, platform=SHORTS, platform_label=SHORTS_LABEL)
    return row


def metric_applicability(platforms=PLATFORMS):
    return {metric: ["x"] if metric in {"post_count", "repost_count"} else list(platforms)
            for metric in METRICS}


def public_collector_metadata(value):
    """Only documented health fields may cross the authenticated API boundary."""
    return {key: value[key] for key in (
        "state", "freshness", "last_success_at", "last_attempt_at", "error", "conflict_count",
        "pending_count", "row_count", "generation", "age_seconds", "max_age_seconds")
            if key in value and isinstance(value[key], (str, int, float, bool, type(None)))}


def parameters(query, *, split_shorts=False):
    allowed = set(DIMENSIONS[1:]) | {
        "start", "end", "group_by", "search", "sort", "direction", "page", "page_size", "ranking_metric"}
    if set(query) - allowed:
        raise ReportError("存在不支持的筛选参数")

    def one(key, default):
        values = query.get(key, [default])
        if len(values) != 1:
            raise ReportError("重复的参数：" + key)
        return values[0]

    try:
        today = datetime.now(timezone.utc).date()
        end = date.fromisoformat(one("end", (today - timedelta(days=1)).isoformat()))
        start = date.fromisoformat(one("start", (end - timedelta(days=6)).isoformat()))
        if start > end or (end - start).days >= 93 or end > today or start.year < 2020:
            raise ValueError()
        page, size = int(one("page", "1")), int(one("page_size", "50"))
        if not 1 <= page <= 10000 or size not in (20, 50, 100):
            raise ValueError()
    except (ValueError, TypeError):
        raise ReportError("日期范围须为 1–93 天且不晚于今天，分页参数须有效") from None
    groups = one("group_by", "owner,platform").split(",")
    if not 1 <= len(groups) <= 3 or len(set(groups)) != len(groups) or set(groups) - set(DIMENSIONS):
        raise ReportError("请选择 1–3 个不同的分组维度")
    filters = {}
    for key in DIMENSIONS[1:]:
        values = query.get(key, [])
        if len(values) > 100 or any(not value or len(value) > 200 or any(ord(c) < 32 for c in value)
                                    for value in values):
            raise ReportError("筛选内容过长或无效")
        filters[key] = set(values)
    split_shorts = split_shorts or SHORTS in filters["platform"]
    channels = channel_metadata(split_shorts)
    if filters["platform"] - set(channels):
        raise ReportError("渠道尚未接入")
    if filters["link_type"] - {"auto", "manual", "auto_template", "system", "pool", "group_pool", "tt_post"}:
        raise ReportError("链接类型无效")
    search = one("search", "").strip()
    if len(search) > 200 or any(ord(c) < 32 for c in search):
        raise ReportError("搜索内容无效")
    sort, direction, ranking = one("sort", "revenue"), one("direction", "desc"), one("ranking_metric", "revenue")
    if sort not in METRICS + tuple(groups) or direction not in ("asc", "desc") or ranking not in METRICS:
        raise ReportError("排序参数无效")
    requested = [p for p in channels if not filters["platform"] or p in filters["platform"]]
    # Read the whole physical source, including possible cross-format conflicts,
    # even when just one YouTube format is selected.
    sources = [p for p in PLATFORMS if p in requested or (p == "youtube" and SHORTS in requested)]
    return dict(start=start.isoformat(), end=end.isoformat(), groups=groups, filters=filters,
                platforms=sources, report_platforms=requested, split_shorts=split_shorts,
                search=search.casefold(), sort=sort, direction=direction,
                page=page, page_size=size, ranking_metric=ranking)


def visible(row, actor):
    if row.get("platform") == "tiktok" and row.get("owner") == UNASSIGNED:
        return unassigned_visible(row, actor)
    if actor.get("_system_report") is True:
        return True
    return (bool(actor.get("tenant_key")) and bool(actor.get("user_id"))
            and row.get("tenant") == actor["tenant_key"]
            and (actor.get("role") == "admin" or row.get("owner") == actor["user_id"]))


def selected(row, actor, params):
    """One predicate for both indexed query planning and report rendering."""
    row = report_row(row, params)
    return visible(row, actor) and row["platform"] in params.get("report_platforms", params["platforms"]) and all(
        not values or row.get(key) in values for key, values in params["filters"].items()) and (
        not params["search"] or params["search"] in
        (str(row.get("drama_label") or "") + " " + row["drama"]).casefold())


def effect_sites(row):
    """Legacy FB ownership is unchanged when its short link moves to 2310."""
    if (row["platform"] == "facebook" and row["site_id"] == "2049"
            and row.get("link_type") == "auto_template"):
        return ("2049", "2310")
    return (row["site_id"],)



def campaign_index(catalog):
    result = defaultdict(list)
    for row in catalog:
        campaign_id = row["key"][0]
        if not campaign_id:
            continue
        alias_length = PLATFORMS[row["platform"]]["storage_alias_length"]
        for site in effect_sites(row):
            key = (row["platform"], site, campaign_id)
            result[key].append(row)
            if alias_length and len(campaign_id) > alias_length:
                result[(key[0], key[1], campaign_id[:alias_length])].append(row)
    return result


def identity(row):
    return tuple(row.get(key) for key in IDENTITY)


def resolve(candidates):
    if not candidates:
        return None
    if len(candidates) > 1 and (
            len({row["key"][0] for row in candidates}) != 1 or
            len({identity(row) for row in candidates}) != 1):
        return None
    row = shared_template(candidates)
    return row if row.get("tenant") and row.get("owner") and not row.get("excluded") else None


def options(catalog, actor, *, split_shorts=False, tiktok_languages=(), tiktok_titles=()):
    by_id = campaign_index(catalog)
    tt_tenant = site_tenant(catalog)
    values = {dimension: {} for dimension in DIMENSIONS[1:]}
    for candidates in by_id.values():
        row = resolve(candidates)
        if not row and candidates and candidates[0]["platform"] == "tiktok":
            row = unassigned_row(candidates, tt_tenant, "9999-12-31")
        if row and visible(row, actor):
            for dimension in values:
                if not row[dimension]:
                    continue
                values[dimension][row[dimension]] = row.get(dimension + "_label", row[dimension])
    if (tiktok_languages or tiktok_titles) and unassigned_visible({"tenant": tt_tenant}, actor):
        for language in tiktok_languages:
            values["language"].setdefault(language, language)
        for content, title in tiktok_titles:
            values["drama"].setdefault(content, title or content)
        values["owner"].setdefault(UNASSIGNED, UNASSIGNED_LABEL)
    # A selected channel may have no campaigns yet. It still needs a visible
    # unavailable state and must never disappear into a misleading total.
    metadata = channel_metadata(split_shorts)
    values["platform"] = {key: value["label"] for key, value in metadata.items()}
    return dict(options={
        dimension: [dict(value=key, label=value) for key, value in sorted(items.items(), key=lambda x: (x[1], x[0]))]
        for dimension, items in values.items()}, scope=scope(actor),
        platform_metadata=metadata, metric_applicability=metric_applicability(metadata))


def scope(actor):
    return "system" if actor.get("_system_report") is True else "tenant" if actor.get("role") == "admin" else "own"


def empty():
    return dict.fromkeys(FIELDS + COUNTS + ("iaa_cents",) + publishing_costs.FIELDS, 0)


def add(target, source):
    fields = FIELDS + COUNTS + ("iaa_cents",)
    # JSON warehouse facts are already integers. Preserve the legacy numeric
    # conversion path for strings/floats, including its strict validation.
    if all(type(source.get(field, 0)) is int for field in fields):
        for field in fields:
            value = source.get(field, 0)
            if value < 0 and field not in ('revenue_cents', 'refund_cents', 'iaa_cents'):
                raise ReportError('源数据指标异常，暂不能统计', 503)
            target[field] += value
        return
    legacy_add(target, source)
    ad = source.get("iaa_cents", 0)
    if type(ad) is not int:
        raise ReportError('IAA 金额精度异常', 503)
    target["iaa_cents"] += ad
    # Use the same strict integer validation for publication counts.
    for key in COUNTS[1:]:
        check = dict.fromkeys(FIELDS + ("links",), 0)
        legacy_add(check, {"links": source.get(key, 0)})
        target[key] += check["links"]


def dto(value, available=True, publications_available=True, iaa_available=False):
    result = dict(value)
    result["revenue"] = round(result["revenue_cents"] / 100, 2)
    ad = result.get("iaa_cents", 0)
    result["iap_cents"] = result["revenue_cents"] - ad if available else None
    result["iaa_cents"] = ad if available and iaa_available else None
    result["iap"] = round(result["iap_cents"] / 100, 2) if available else None
    result["iaa"] = round(ad / 100, 2) if result["iaa_cents"] is not None else None
    result["refunds"] = round(result["refund_cents"] / 100, 2)
    result["install_rate"] = round(100 * result["installs"] / result["clicks"], 2) if result["clicks"] else None
    result["pay_rate"] = round(100 * result["conversions"] / result["installs"], 2) if result["installs"] else None
    if not available:
        result.update({key: None for key in FIELDS + METRICS if key not in COUNTS})
    if not publications_available:
        result.update({key: None for key in COUNTS})
    return publishing_costs.display(result)


def validate_metrics(metrics, platform, days, site_id=None):
    seen = set()
    for metric in metrics:
        site = source_site(platform, metric.get("site_id") or site_id)
        if site_id is not None and site != source_site(platform, site_id):
            raise ReportError("源数据站点不一致，待核实", 503)
        key = (metric["date"], site, str(metric.get("campaign_id") or ""))
        if metric["date"] not in days or key in seen or any(metric.get(field) is None for field in FIELDS):
            raise ReportError("源数据日期、唯一性或指标不完整，本次不按零统计", 503)
        if metric.get("platform", platform) != platform:
            raise ReportError("源数据渠道不一致，待核实", 503)
        add(empty(), metric)
        seen.add(key)


def campaign_ownership(catalog):
    by_id = campaign_index(catalog)
    return by_id, {key: resolve(candidates) for key, candidates in by_id.items()}


def effect_values(metric):
    """Validate raw fields once before sharing immutable increments across views."""
    normalized = empty()
    add(normalized, metric)
    return (str(metric.get('campaign_id') or ''), str(metric.get('updated_at') or ''),
            {field: value for field, value in normalized.items() if value})


def unassigned_effects(group, increments, metric):
    """A verified landing target supplies a drama, never a personal owner."""
    content = metric.get("tiktok_landing_drama")
    if content and not group.get("drama"):
        group = dict(group, drama=content, drama_label=metric.get("tiktok_landing_title") or content)
    parts = metric.get("tiktok_language_parts")
    if group.get("language") or not parts:
        yield group, increments
        return
    for language, amounts in parts.items():
        row = dict(group, language=language, language_label=language) if language else group
        yield row, amounts


def table_view(output_rows, params):
    def sort_key(row, field):
        value = row.get(field + "_label", row.get(field))
        return value if value is not None else -math.inf

    output_rows.sort(key=lambda row: tuple(str(row.get(key, "")) for key in params["groups"]))
    output_rows.sort(key=lambda row: sort_key(row, params["sort"]), reverse=params["direction"] == "desc")
    ranking = sorted((row for row in output_rows if row.get(params["ranking_metric"]) is not None),
                     key=lambda row: sort_key(row, params["ranking_metric"]), reverse=True)[:10]
    ranking = [dict(row, label=" / ".join(str(row.get(key + "_label", row[key])) for key in params["groups"]))
               for row in ranking]
    total_rows = len(output_rows)
    pages = max(1, math.ceil(total_rows / params["page_size"]))
    page = min(params["page"], pages)
    offset = (page - 1) * params["page_size"]
    return dict(all_rows=output_rows, rows=output_rows[offset:offset + params["page_size"]], ranking=ranking,
                pagination=dict(page=page, page_size=params["page_size"], total=total_rows, pages=pages))


def summarize(catalog, metrics, actor, params, fetched_at, errors=None, catalog_errors=None,
              source_metadata=None, metric_coverage=None, iaa_coverage=None, *, ownership=None, cost_data=None,
              indexed=False):
    """Resolve globally before filtering; never join names or af_channel.

    _system_report is an internal collector capability. HTTP handlers must
    construct actors themselves and never deserialize that property.
    """
    errors, catalog_errors = errors or {}, catalog_errors or {}
    source_metadata = source_metadata or {}
    cost_data = publishing_costs.snapshot() if cost_data is None else cost_data
    start, end = date.fromisoformat(params["start"]), date.fromisoformat(params["end"])
    days = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    platforms = params.get("report_platforms", params["platforms"])
    metadata = channel_metadata(params.get("split_shorts"))
    tt_tenant = site_tenant(catalog)
    by_id, resolved = ownership if ownership is not None else campaign_ownership(catalog)
    specs = {platform + ":" + spec["site_id"]: dict(spec, platform=platform)
             for platform in platforms for spec in metadata[platform]["sources"]}
    physical = {key: YT_SOURCE if key == SHORTS_SOURCE else key for key in specs}
    # Scoped zero is valid only if the unfiltered source supplied that date.
    populated = {key: set((metric_coverage or {}).get(source, ())) for key, source in physical.items()}
    ad_dates = {key: set(days).intersection((iaa_coverage or {}).get(source, ())) for key, source in physical.items()}
    platform_values = {platform: empty() for platform in platforms}
    source_values = {key: empty() for key in specs}
    channel_quality = {key: dict(source=empty(), attributed=empty(), unmatched=empty(), excluded=empty(),
                                     unmatched_keys=set(), excluded_keys=set(), corrected_keys=set())
                       for key in specs}
    totals, groups, trend = empty(), {}, {day: empty() for day in days}
    template_days = {} if 'publish_template' in params['groups'] else None
    group_sources = defaultdict(set)
    source_updated = ""

    def failure(mapping, key):
        source = YT_SOURCE if key == SHORTS_SOURCE else key
        return mapping.get(source) or mapping.get(source.split(":", 1)[0], "")

    def collector_complete(key):
        value = source_metadata.get(physical[key], {})
        return (value.get("state", "complete") in {"complete", "available", "ok"}
                and value.get("freshness", "fresh") in {"fresh", "current"})

    def is_selected(row):
        return selected(row, actor, params)

    def accumulate(target, increments):
        for field, amount in increments.items():
            target[field] += amount

    def emit(row, increments):
        row = report_row(row, params)
        source = row["platform"] + ":" + row["site_id"]
        if template_days is not None:
            template = template_row(row)
            timeline_key = (row['platform'], template['publish_template'])
            item = template_days.get(timeline_key)
            if item is None:
                item = template_days[timeline_key] = dict(
                    platform=row['platform'], template=template['publish_template'],
                    label=template['publish_template_label'], days={day: empty() for day in days},
                    total=empty(), sources=set())
            item['sources'].add(source)
            accumulate(item['days'][row['date']], increments)
            accumulate(item['total'], increments)
        key = tuple(row[dimension] for dimension in params["groups"])
        if actor.get("_system_report") is True and "owner" in params["groups"]:
            key = (row["tenant"],) + key
        group_sources[key].add(source)
        if key not in groups:
            groups[key] = dict(empty(), **{
                name: row[name] for dimension in params["groups"]
                for name in (dimension, dimension + "_label") if name in row})
            if "owner" in params["groups"]:
                groups[key]["owner_tenant"] = row["tenant"]
        if row["platform"] == "tiktok" and row["owner"] == UNASSIGNED:
            groups[key]["tiktok_unassigned_cents"] = groups[key].get("tiktok_unassigned_cents", 0) + increments.get("revenue_cents", 0)
        if not increments:
            return
        for target in (groups[key], totals, trend[row["date"]], platform_values[row["platform"]],
                       source_values[source]):
            accumulate(target, increments)

    for metric in metrics:
        if indexed:
            platform, day, site, source_id, campaign, updated, increments, metric = metric
        else:
            platform, day = metric["platform"], metric["date"]
            if platform not in params["platforms"]:
                continue
            site = source_site(platform, metric.get("site_id"))
            source_id = source_key(platform, site)
            if failure(errors, source_id):
                continue
            campaign, updated, increments = effect_values(metric)
        if day not in trend:
            raise ReportError("源数据日期超出统计范围，待核实", 503)
        key = (platform, site, campaign)
        candidates, row = by_id.get(key, []), resolved.get(key)
        if platform == "youtube" and params.get("split_shorts"):
            # A 2284 day covers both formats. Attribute the actual increments
            # once, after resolving the original (possibly shortened) ID.
            for channel in (YT_SOURCE, SHORTS_SOURCE):
                if channel in populated:
                    populated[channel].add(day)
            if row and row.get("youtube_shorts"):
                source_id = SHORTS_SOURCE
            if source_id not in specs:
                continue
        else:
            populated[source_id].add(day)
        source_updated = max(source_updated, updated)
        if failure(catalog_errors, source_id):
            row = None
        quality = channel_quality[source_id]
        # Unknown campaigns cannot be safely attributed to a tenant. Only the
        # trusted scheduled collector may see the full-source reconciliation.
        quality_visible = actor.get("_system_report") is True or (
            actor.get("role") == "admin" and bool(candidates)
            and all(candidate.get("tenant") == actor.get("tenant_key") for candidate in candidates))
        if platform == "tiktok":
            if metric.get("tiktok_unassigned") or not row:
                group = unassigned_row(candidates, metric.get("tiktok_site_tenant", tt_tenant), day)
                if not failure(catalog_errors, source_id):
                    for item, amounts in unassigned_effects(group, increments, metric):
                        if is_selected(item):
                            accumulate(quality["source"], amounts)
                            accumulate(quality["unmatched"], amounts)
                            quality["unmatched_keys"].add(key[2])
                            emit(item, amounts)
                continue
            quality_visible = is_selected(row)
        if quality_visible:
            accumulate(quality["source"], increments)
        if row:
            if quality_visible:
                accumulate(quality["attributed"], increments)
            if is_selected(row):
                emit(dict(row, date=day, site_id=site), increments)
                if key[2] != row["key"][0]:
                    quality["corrected_keys"].add(key[2])
        elif quality_visible:
            excluded = bool(candidates) and all(candidate.get("excluded") for candidate in candidates)
            bucket = "excluded" if excluded else "unmatched"
            accumulate(quality[bucket], increments)
            quality[bucket + "_keys"].add(key[2])

    counted_links, publications = set(), defaultdict(list)
    for row in catalog:
        row = template_row(row)
        key = (row["platform"], row["site_id"], row["key"][0])
        if row["platform"] not in params["platforms"]:
            continue
        if failure(catalog_errors, source_key(row["platform"], row["site_id"])):
            continue
        for fact in row.get("publications", []):
            publications[fact["id"]].append((row, fact))
        if "date" in params["groups"] and row["date"] not in trend:
            continue
        if not resolved.get(key):
            if row["platform"] != "tiktok" or row.get("excluded"):
                continue
            group = unassigned_row([row], tt_tenant, "9999-12-31")
            row = {**row, **group, "date": row["date"]}
        if not is_selected(row):
            continue
        if row["link_id"] not in counted_links and row["date"] in trend:
            counted_links.add(row["link_id"])
            emit(row, {"links": 1})
        if "date" not in params["groups"]:
            emit(dict(row, date=days[0]), {})
    publication_conflicts = 0
    publication_conflicts_by_platform = defaultdict(int)
    publication_conflicts_by_source = defaultdict(int)
    for candidates in publications.values():
        first_row, first_fact = candidates[0]
        day, kind = first_fact["date"], first_fact["kind"]
        if (first_row["platform"] == "tiktok"
                and len({(fact["date"], fact["kind"]) for _, fact in candidates}) == 1
                and (any(not resolved.get((row["platform"], row["site_id"], row["key"][0])) for row, _ in candidates)
                     or len({identity(row) for row, _ in candidates}) != 1)):
            eligible = [row for row, _ in candidates if not row.get("excluded")]
            group = unassigned_row(eligible, tt_tenant, day)
            if eligible and day in trend and is_selected(group):
                emit(group, {"published_count": 1, **publishing_costs.increments(first_fact['id'], cost_data)})
            continue
        if ((len(candidates) > 1 and
             len({(identity(row), fact["date"], fact["kind"]) for row, fact in candidates}) != 1)
                or any(not resolved.get((row["platform"], row["site_id"], row["key"][0]))
                       for row, _ in candidates)):
            can_report = actor.get("_system_report") is True or (
                actor.get("role") == "admin" and all(row["tenant"] == actor.get("tenant_key") for row, _ in candidates))
            if can_report and not all(row.get("excluded") for row, _ in candidates):
                affected = {report_row(row, params)["platform"] + ":" + row["site_id"]
                            for row, _ in candidates}.intersection(specs)
                if not affected:
                    continue
                publication_conflicts += 1
                for platform in {specs[key]["platform"] for key in affected}:
                    publication_conflicts_by_platform[platform] += 1
                for source_id in affected:
                    publication_conflicts_by_source[source_id] += 1
            continue
        if len(candidates) > 1:
            first_row = shared_template([row for row, _ in candidates])
        if day in trend and is_selected(first_row):
            emit(dict(first_row, date=day), {
                "published_count": 1, "post_count": int(first_row["platform"] == "x" and kind == "post"),
                "repost_count": int(first_row["platform"] == "x" and kind == "repost"),
                **publishing_costs.increments(first_fact['id'], cost_data)})

    def availability(included, day=None, source_ids=None):
        needed = {day} if day else set(days)
        sources = list(source_ids) if source_ids is not None else [
            key for key, spec in specs.items() if spec["platform"] in included]
        available = any(populated[key] & needed and not failure(catalog_errors, key) for key in sources)
        complete = all(needed <= populated[key] and not failure(errors, key)
                       and not failure(catalog_errors, key) and collector_complete(key)
                       and not publication_conflicts_by_source[key] for key in sources)
        publications_available = any(not failure(catalog_errors, key) for key in sources)
        return available, complete, publications_available

    def formatted(value, included, day=None, source_ids=None):
        available, complete, publication_available = availability(included, day, source_ids)
        applicable = included if source_ids is None else [
            platform for platform in platforms if any(specs[key]["platform"] == platform for key in source_ids)]
        sources = source_ids if source_ids is not None else [k for k, spec in specs.items()
                                                              if spec["platform"] in included]
        iaa_available = any(day in ad_dates[k] if day else ad_dates[k] for k in sources)
        result = dict(dto(value, available, publication_available, iaa_available),
                      data_status="complete" if complete else "partial" if available else "unavailable")
        if source_ids is not None:
            result.update(source_keys=sorted(source_ids), platforms=applicable)
        if "x" not in applicable:
            result.update(post_count=None, repost_count=None)
        elif not any(not failure(catalog_errors, key) for key, spec in specs.items() if spec["platform"] == "x"):
            result.update(post_count=None, repost_count=None)
        return result

    output_rows = [formatted(row, [row["platform"]] if "platform" in row else platforms,
                             row.get("date"), group_sources[key]) for key, row in groups.items()]

    source_quality, unmatched_total, excluded_total = {}, empty(), empty()
    for key, quality in channel_quality.items():
        spec = specs[key]
        metric_available = bool(populated[key])
        ad_available = bool(ad_dates[key])
        publication_available = not failure(catalog_errors, key)
        available = metric_available and publication_available
        complete = (set(days) <= populated[key] and not failure(errors, key)
                    and publication_available and collector_complete(key)
                    and not publication_conflicts_by_source[key])
        add(unmatched_total, quality["unmatched"])
        add(excluded_total, quality["excluded"])
        # This equality is integer-exact and cannot be broken by report filters.
        if any(quality["source"][field] != quality["attributed"][field] + quality["unmatched"][field]
               + quality["excluded"][field] for field in FIELDS + ("iaa_cents",)):
            raise ReportError("归因金额或数量不守恒，待核实", 503)
        collector = public_collector_metadata(source_metadata.get(physical[key], {}))
        source_quality[key] = dict(
            label=spec["label"], site_id=spec["site_id"], source_key=key,
            state="complete" if complete else "partial" if available else "unavailable",
            # A failed read cannot establish that a date was never synced.
            missing_dates=[day for day in days if day not in populated[key]]
                          if not failure(errors, key) and not failure(catalog_errors, key) else [],
            unverified_dates=days if failure(errors, key) or failure(catalog_errors, key) else [],
            error=failure(errors, key) or failure(catalog_errors, key) or collector.get("error", ""),
            collector=collector,
            unmatched_campaigns=len(quality["unmatched_keys"]), excluded_campaigns=len(quality["excluded_keys"]),
            corrected_campaigns=len(quality["corrected_keys"]),
            source_totals=dto(quality["source"], metric_available, iaa_available=ad_available),
            attributed_totals=dto(quality["attributed"], available, iaa_available=ad_available),
            unmatched_totals=dto(quality["unmatched"], metric_available, iaa_available=ad_available),
            excluded_totals=dto(quality["excluded"], metric_available, iaa_available=ad_available),
            reconciliation="complete" if actor.get("_system_report") is True else "visible_candidates_only",
            publications_available=publication_available,
            publication_conflicts=publication_conflicts_by_source[key],
            publication_status=("unavailable" if not publication_available else
                                "pending" if publication_conflicts_by_source[key] or not collector_complete(key)
                                else "complete"),
            totals=dict(dto(source_values[key], available, publication_available, ad_available),
                        data_status="complete" if complete else "partial" if available else "unavailable"))
        if spec["platform"] != "x":
            source_quality[key]["totals"].update(post_count=None, repost_count=None)
    platform_quality = {}
    for platform in platforms:
        keys = [key for key, spec in specs.items() if spec["platform"] == platform]
        available, complete, publication_available = availability([platform])
        metric_available = any(populated[key] for key in keys)
        ad_available = any(ad_dates[key] for key in keys)
        buckets = {bucket: empty() for bucket in ("source", "attributed", "unmatched", "excluded")}
        for key in keys:
            for bucket in buckets:
                add(buckets[bucket], channel_quality[key][bucket])
        conflicts = publication_conflicts_by_platform[platform]
        platform_quality[platform] = dict(
            label=metadata[platform]["label"],
            state="complete" if complete else "partial" if available else "unavailable",
            sources={specs[key]["site_id"]: source_quality[key] for key in keys},
            missing_dates=[day for day in days if any(day in source_quality[key]["missing_dates"] for key in keys)],
            unverified_dates=[day for day in days if any(day in source_quality[key]["unverified_dates"] for key in keys)],
            error="；".join(dict.fromkeys(source_quality[key]["error"] for key in keys if source_quality[key]["error"])),
            unmatched_campaigns=sum(source_quality[key]["unmatched_campaigns"] for key in keys),
            excluded_campaigns=sum(source_quality[key]["excluded_campaigns"] for key in keys),
            corrected_campaigns=sum(source_quality[key]["corrected_campaigns"] for key in keys),
            source_totals=dto(buckets["source"], metric_available, iaa_available=ad_available),
            attributed_totals=dto(buckets["attributed"], available, iaa_available=ad_available),
            unmatched_totals=dto(buckets["unmatched"], metric_available, iaa_available=ad_available),
            excluded_totals=dto(buckets["excluded"], metric_available, iaa_available=ad_available),
            reconciliation="complete" if actor.get("_system_report") is True else "visible_candidates_only",
            publications_available=publication_available, publication_conflicts=conflicts,
            publication_status=("unavailable" if not publication_available else
                                "complete" if all(source_quality[key]["publication_status"] == "complete" for key in keys)
                                else "pending"))
    available, complete, _ = availability(platforms)
    metric_available = any(populated.values())
    missing_dates = [day for day in days if any(day in source_quality[key]["missing_dates"] for key in specs)]
    unverified_dates = [day for day in days if any(day in source_quality[key]["unverified_dates"] for key in specs)]
    warnings = [
        "效果按 UTC 自然日统计，覆盖全部历史链接；发布量按确认完成的 UTC 日期去重。",
        "按渠道站点内 campaign ID 关联发布账本。TikTok 还须匹配冻结短链上的完整活动名。",
        "转化数采用源表充值人数；跨日期累加每日人数，未做跨日用户去重。",
        "手动短链仅计效果及生成链接数；X 中转源 Post 不重复计入目标账号发布量。",
    ]
    if not complete:
        warnings.append("存在未同步日期或不可用渠道；合计仅含可用部分，不代表完整数据，不能将缺失值判为零。")
    if any(not collector_complete(key) for key in specs):
        warnings.append("部分发布归属采集未完成或已过期；当前仅展示已冻结的可信归属，请核对站点采集状态。")
    if any(q["unmatched_campaigns"] for q in platform_quality.values()):
        warnings.append("无法唯一归属的数据已单列待归属，不计入个人业绩。")
    if publication_conflicts:
        warnings.append("%s 个已确认发布对象的归属存在冲突或缺失，未计入个人发布量，发布数待核实。" % publication_conflicts)
    if params["end"] == datetime.now(timezone.utc).date().isoformat():
        warnings.append("今天的数据尚未完整，后续回传会更新。")
    timeline = {}
    if template_days is not None:
        def income(value, platform, day=None, sources=None):
            result = formatted(value, [platform], day, sources)
            return {key: result[key] for key in ('revenue_cents', 'revenue', 'revenue_per_publish', 'data_status')}

        timeline['template_timeline'] = dict(dates=days, rows=[dict(
            platform=item['platform'], template=item['template'], label=item['label'],
            sources=sorted(item['sources']), counts=[item['days'][day]['published_count'] for day in days],
            daily_metrics=[income(item['days'][day], item['platform'], day, item['sources']) for day in days],
            period_metrics=income(item['total'], item['platform'], sources=item['sources']))
            for item in template_days.values()],
            empty_metrics={platform: dict(period_metrics=income(empty(), platform),
                daily_metrics=[income(empty(), platform, day) for day in days]) for platform in platforms})
    return dict(
        **timeline,
        totals=formatted(totals, platforms), group_by=params["groups"], **table_view(output_rows, params),
        platform_totals={p: dict(formatted(v, [p]), platform=p, platform_label=metadata[p]["label"])
                         for p, v in platform_values.items()},
        trend=[dict(formatted(trend[day], platforms, day), date=day) for day in days],
        quality=dict(platforms=platform_quality, complete=complete, missing_dates=missing_dates,
                     unverified_dates=unverified_dates,
                     unmatched_campaigns=sum(q["unmatched_campaigns"] for q in platform_quality.values()),
                     unmatched_totals=dto(unmatched_total, metric_available, iaa_available=any(ad_dates.values())),
                     excluded_campaigns=sum(q["excluded_campaigns"] for q in platform_quality.values()),
                     excluded_totals=dto(excluded_total, metric_available, iaa_available=any(ad_dates.values())),
                     corrected_campaigns=sum(q["corrected_campaigns"] for q in platform_quality.values()),
                     publication_conflicts=publication_conflicts),
        meta=dict(start=params["start"], end=params["end"], timezone="UTC", currency="USD",
                  cost_snapshot_version=cost_data.get('version', 'unavailable'),
                  cost_updated_at=cost_data.get('generated_at'), cost_pricing=publishing_costs.PRICING,
                  platforms=platforms, fetched_at=fetched_at, source_updated_at=source_updated,
                  scope=scope(actor), conversion_label=LABELS["conversions"],
                  platform_metadata=metadata, metric_applicability=metric_applicability(metadata),
                  attribution="site_campaign_id_frozen_ledger_v4"),
        platform_metadata=metadata, metric_applicability=metric_applicability(metadata), warnings=warnings)


def csv_export(report):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    fields = []
    for dimension in report["group_by"]:
        if dimension != "date":
            fields.append((dimension, dimension + " ID"))
        fields.append((dimension if dimension == "date" else dimension + "_label", LABELS[dimension]))
        if dimension == "drama":
            fields.append(("drama_english_display", "英文剧名"))
    fields += [(metric, "收入（USD）" if metric == "revenue" else LABELS[metric])
               for metric in METRICS if metric not in ("iap", "iaa") + publishing_costs.METRICS]
    fields += [(metric, LABELS[metric]) for metric in ("iap", "iaa")]
    if any("tiktok_unassigned_cents" in row for row in report["all_rows"]):
        fields.append(("tiktok_unassigned_revenue", "其中 TikTok 待归属收入（USD）"))
    fields += [("period", "统计范围（UTC）"), ("data_status_label", "数据完整性"), ("conversion_note", "转化口径")]
    fields += [(metric, LABELS[metric]) for metric in publishing_costs.METRICS]
    fields += [('cost_status_label', '成本状态'), ('cost_note', '成本明细'),
               ('unit_metric_note', '单次指标口径')]

    def safe(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
            return "'" + value
        return "未同步" if value is None else value

    writer.writerow([label for _, label in fields])
    for row in report["all_rows"]:
        value = dict(row, drama_english_display=display_title(row),
                     period=report["meta"]["start"] + " 至 " + report["meta"]["end"],
                     data_status_label={"complete": "已有源数据", "partial": "不完整，仅含可用部分",
                                        "unavailable": "未同步／待核实"}[row["data_status"]],
                     conversion_note="源表充值人数，每日人数累加，未跨日去重",
                     unit_metric_note='单次收入＝期内总收入÷期内成功发布数，含历史帖子贡献，非逐帖生命周期收益。'
                                      + publishing_costs.PRICING['note'])
        for metric in publishing_costs.METRICS:
            if value.get(metric) is None:
                value[metric] = '—' if not row.get('published_count') else '无法估算' if metric == 'cost_per_publish' else '未同步'
        applicable = row.get("platforms", [row["platform"]] if "platform" in row else report["meta"]["platforms"])
        value["tiktok_unassigned_revenue"] = (
            round(row["tiktok_unassigned_cents"] / 100, 2)
            if "tiktok_unassigned_cents" in row and row.get("revenue") is not None else "")
        if row.get("iaa_pending"):
            value["data_status_label"] += "，TikTok IAA 待回传"
        writer.writerow(["不适用" if key in {"post_count", "repost_count"} and "x" not in applicable
                         else safe(value.get(key)) for key, _ in fields])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")
