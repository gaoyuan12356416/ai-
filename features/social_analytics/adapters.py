"""Bounded, read-only publication catalogs. Never import a publisher or create a DB."""
import json
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from features.youtube_analytics.report import ReportError


# Future channels must provide a separate catalog adapter and a verified site.
# Their presence here never means that their publishers are enabled.
PLATFORMS = {
    "youtube": {"label": "YouTube", "site_id": "2284", "storage_alias_length": 32,
                "sources": [{"site_id": "2284", "label": "YouTube"}]},
    "x": {"label": "X", "site_id": "2116", "storage_alias_length": None,
          "sources": [{"site_id": "2116", "label": "X"}]},
    "facebook": {"label": "Facebook", "storage_alias_length": None,
                 "sources": [{"site_id": "2049", "label": "2049 历史落地页"},
                             {"site_id": "2310", "label": "2310 落地页"}]},
    "tiktok": {"label": "TikTok", "site_id": "2250", "storage_alias_length": None,
               "sources": [{"site_id": "2250", "label": "TikTok 自营"}]},
}
MAX_CATALOG_ROWS = 100000


def source_site(platform, site_id=None):
    """Never infer a site for a platform with multiple publication ledgers."""
    if platform not in PLATFORMS:
        raise ReportError("渠道尚未接入")
    site = str(site_id or PLATFORMS[platform].get("site_id") or "")
    if site not in {item["site_id"] for item in PLATFORMS[platform]["sources"]}:
        raise ReportError("渠道站点不匹配，待核实", 503)
    return site


def source_key(platform, site_id=None):
    return platform + ":" + source_site(platform, site_id)


def platform_metadata():
    return {platform: {"label": value["label"],
                       "sources": [dict(item) for item in value["sources"]]}
            for platform, value in PLATFORMS.items()}


class CatalogErrors(dict):
    """Preserve the two-value catalog API while carrying collector health."""
    def __init__(self):
        super().__init__()
        self.source_metadata = {}


@contextmanager
def snapshot(path):
    deadline = time.monotonic() + 15
    connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.rollback()
        connection.close()


def rows(connection, statement):
    result = [dict(row) for row in connection.execute(statement + " LIMIT 100001")]
    if len(result) > MAX_CATALOG_ROWS:
        raise ReportError("归因记录超过在线报表容量，请联系管理员", 503)
    return result


def utc_day(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).date().isoformat()
    except (ValueError, TypeError):
        return ""


def link_key(url, site):
    parsed = urlsplit(str(url or ""))
    if (parsed.scheme != "https" or parsed.hostname != "www.dramawavew2a.com"
            or parsed.path != "/ads/101/%s/view" % site):
        return None
    try:
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=30)
    except ValueError:
        return None
    # Campaign names remain evidence only. They never determine ownership.
    if len(query.get("af_c_id", [])) != 1 or not query["af_c_id"][0]:
        return None
    return query["af_c_id"][0], query.get("c", [""])[0]


def normalized(platform, row):
    result = dict(row)
    site = source_site(platform, row.get("site_id"))
    result.update(platform=platform, platform_label=PLATFORMS[platform]["label"],
                  site_id=site)
    result["channel"] = platform + ":" + str(row.get("channel") or "")
    prefix = platform + ":" + (site + ":" if len(PLATFORMS[platform]["sources"]) > 1 else "")
    result["link_id"] = prefix + str(row["link_id"])
    result.setdefault("publications", [])
    return result


def _youtube_global_tasks(connection):
    # Older publication snapshots predate the global pool. The binding is
    # unique per preparation and survives pool setting and schedule changes.
    columns = {row[1] for row in connection.execute("PRAGMA table_info(youtube_channel_pool_item)")}
    if "global_pool" not in columns:
        return set()
    return {tuple(row) for row in connection.execute(
        "SELECT preparation_id,tenant,channel_id FROM youtube_channel_pool_item "
        "WHERE global_pool=1 AND preparation_id IS NOT NULL")}


def read_youtube(path):
    """Use the existing frozen YT identity rules, in one publication/link snapshot."""
    with snapshot(path) as connection:
        users = rows(connection, "SELECT user_id,tenant_key,name FROM drama_admin_user")
        links = rows(connection, "SELECT id,job_id,material_kind,content_id,long_url,"
                     "created_at_utc FROM drama_material_short_link WHERE publish_state='published'")
        automatic = rows(connection, "SELECT task_id,link_id,context FROM youtube_link_attribution")
        global_tasks = _youtube_global_tasks(connection)
        manual = rows(connection, "SELECT link_id,tenant,owner,operation_id,context_json FROM youtube_manual_short_link")
        publications = rows(connection, "SELECT id,job_id,source_kind,operator_user_id,operator_name,"
                            "channel_id,preparation_id,content_id,video_id,privacy_status,video_state,"
                            "video_published_at_utc,workflow,public_status FROM drama_youtube_publish")
        preparations = rows(connection, "SELECT id,tenant,owner,"
                            "json_extract(body,'$.shorts.task_id') AS shorts_task_id,"
                            "json_extract(body,'$.material.macro_name') AS drama_name,"
                            "json_extract(body,'$.material.language') AS language,"
                            "json_extract(body,'$.channel.name') AS channel_name FROM youtube_auto_preparation")
        jobs = rows(connection, "SELECT job_id,drama_name,language FROM drama_material_job")
    names = {(row["tenant_key"], row["user_id"]): row["name"] for row in users}
    tenants = defaultdict(set)
    for row in users:
        if row["tenant_key"]:
            tenants[row["user_id"]].add(row["tenant_key"])
    frozen = defaultdict(list)
    for row in automatic:
        context = json.loads(row["context"])
        if (context.get("version") != "youtube-attribution-v1" or not context.get("task_id")
                or context["task_id"] != row["task_id"]):
            raise ReportError("YouTube 自动链接冻结任务或版本不一致，待核实", 503)
        frozen[row["link_id"]].append(dict(context, link_type="auto", expected_campaign_id=context["task_id"]))
    for row in manual:
        context = json.loads(row["context_json"])
        version = context.get("version", "youtube-manual-link-v1")
        if (version not in {"youtube-manual-link-v1", "youtube-manual-link-v2"}
                or not context.get("operation_id") or context["operation_id"] != row["operation_id"]):
            raise ReportError("YouTube 手动短链冻结操作或版本不一致，待核实", 503)
        expected = ("yt_manual_" if version == "youtube-manual-link-v1" else "") + context["operation_id"]
        frozen[row["link_id"]].append(dict(context, tenant=row["tenant"], owner=row["owner"], link_type="manual",
                                         expected_campaign_id=expected))
    prep = {row["id"]: row for row in preparations}
    job = {row["job_id"]: row for row in jobs}
    published = defaultdict(list)
    for row in publications:
        published[(row["job_id"], row["source_kind"])].append(row)
    catalog = []
    for link in links:
        key = link_key(link["long_url"], "2284")
        if not key:
            continue
        ledger = published.get((link["job_id"], link["material_kind"]), [])
        contexts = list(frozen.get(link["id"], []))
        if not contexts:
            for publication in ledger:
                owner = publication["operator_user_id"]
                preparation = prep.get(publication["preparation_id"])
                tenant = (preparation["tenant"] if preparation and preparation["owner"] == owner
                          else next(iter(tenants[owner])) if len(tenants[owner]) == 1 else "")
                saved, original = preparation or {}, job.get(publication["job_id"], {})
                contexts.append(dict(
                    tenant=tenant, owner=owner, owner_name=publication["operator_name"],
                    excluded=publication["operator_name"] == "internal-deployment-canary",
                    channel_id=publication["channel_id"],
                    channel_name=saved.get("channel_name") or publication["channel_id"],
                    content_id=link["content_id"],
                    drama_name=saved.get("drama_name") or original.get("drama_name") or link["content_id"],
                    language=saved.get("language") or original.get("language") or "未记录", link_type="auto"))
        for context in contexts:
            if context.get("expected_campaign_id", str(link["job_id"])) != key[0]:
                raise ReportError("YouTube 冻结归因 ID 与链接不一致，待核实", 503)
            tenant, owner = str(context.get("tenant") or ""), str(context.get("owner") or "")
            excluded = bool(context.get("excluded")) or bool(ledger) and all(
                row["operator_name"] == "internal-deployment-canary" for row in ledger)
            channel = str(context.get("channel_id") or "")
            facts = []
            if context["link_type"] != "manual":
                for publication in ledger:
                    day = utc_day(publication["video_published_at_utc"])
                    # Comment failures do not undo a confirmed public video.
                    if (publication["video_state"] == "published"
                            and publication["privacy_status"] == "public"
                            and (publication["workflow"] != "reviewed_thumbnail"
                                 or publication["public_status"] == "succeeded")
                            and re.fullmatch(r"[A-Za-z0-9_-]{11}", publication["video_id"] or "")
                            and str(publication["channel_id"]) == channel and day):
                        facts.append({"id": "youtube:" + publication["video_id"], "date": day,
                                      "kind": "video"})
            item = normalized("youtube", dict(
                key=key, link_id=link["id"], tenant=tenant, owner=owner,
                owner_label=names.get((tenant, owner)) or context.get("owner_name") or owner or "待归属",
                drama=str(context.get("content_id") or link["content_id"]),
                drama_label=context.get("drama_name") or link["content_id"],
                channel=channel, channel_label=context.get("channel_name") or channel or "未记录",
                language=context.get("language") or "未记录", language_label=context.get("language") or "未记录",
                link_type=context["link_type"],
                link_type_label="手动短链" if context["link_type"] == "manual" else "自动发布",
                date=utc_day(link["created_at_utc"]), excluded=excluded, publications=facts))
            # The frozen Shorts task and automatic link carry the same ID.
            # Keep the physical site, campaign and video IDs for reconciliation.
            task = context.get("task_id")
            if context["link_type"] == "auto" and task:
                if prep.get(task, {}).get("shorts_task_id") == task:
                    item["youtube_shorts"] = True
                elif (task, tenant, channel) in global_tasks:
                    item["publish_template"] = "youtube_global_pool"
            catalog.append(item)
    return catalog


def _verified_x_netshort(connection, record, context):
    """NetShort auto posts share the X log but have no DramaWave 2116 campaign."""
    if (not re.fullmatch(r"https://dms\.netshortpay\.com/api/base/n/[\w-]+",
                         record["long_url"], re.ASCII)
            or context.get("tag") != "NetShort" or context.get("link_type") != "auto_template"
            or str(context.get("af_c_id")) != str(record["queue_id"])
            or not context.get("material_id") or not context.get("content_id")):
        return False
    # Match the publisher's frozen task and its original preparation receipt.
    # The hostname or a user-selected tag alone cannot establish the product.
    proof = connection.execute("""
        SELECT l.short_url,m.external_task_key
        FROM x_post_publish_log l
        JOIN x_post_queue q ON q.id=l.queue_id AND q.account_id=l.account_id
        JOIN x_post_manual_run m ON m.id=q.manual_run_id AND m.trigger_source='auto_template'
        JOIN story_copy_receipt r ON r.task_key='tag:auto:' || substr(m.external_task_key,length('x-auto-task-')+1)
            AND r.endpoint='x_tag_auto'
            AND r.reason IN ('netshort_ai','netshort_draft')
            AND r.short_url=l.short_url AND r.final_text=l.post_text
        WHERE l.id=? AND q.id=? AND q.tag='NetShort' AND q.material_id=? AND q.content_id=?
          AND instr(l.post_text,l.short_url)>0
        """, (record["log_id"], record["queue_id"], str(context["material_id"]),
              str(context["content_id"]))).fetchone()
    return bool(proof and re.fullmatch(r"x-auto-task-[0-9]+", proof["external_task_key"] or "")
                and re.fullmatch(r"https://ai\.yingliangads\.com/n/[a-zA-Z0-9_-]{16}",
                                 proof["short_url"] or ""))


def read_x(path, template_source="x"):
    with snapshot(path) as connection:
        columns = {r[1] for r in connection.execute("PRAGMA table_info(x_post_queue)")}
        pool_fields = ",".join("q." + name if name in columns else "NULL AS " + name
                               for name in ("pool_item_id", "drama_pool_item_id"))
        records = rows(connection, """
            SELECT a.log_id,a.queue_id,a.version,a.context_json,l.long_url,l.created_at,
                   l.status AS log_status,l.x_post_id,l.published_at,l.unknown_outcome,
                   q.status AS queue_status,q.account_id,""" + pool_fields + """,
                   r.status AS repost_status,r.target_account_id,r.source_post_id,
                   r.reposted_at,r.unknown_outcome AS repost_unknown
            FROM x_post_link_attribution a
            JOIN x_post_publish_log l ON l.id=a.log_id AND l.queue_id=a.queue_id
            JOIN x_post_queue q ON q.id=a.queue_id
            LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id
            """)
        missing = connection.execute("""
            SELECT COUNT(*) FROM x_post_publish_log l
            LEFT JOIN x_post_link_attribution a ON a.log_id=l.id AND a.queue_id=l.queue_id
            WHERE l.long_url<>'' AND a.log_id IS NULL
            """).fetchone()[0]
        if missing:
            raise ReportError("X 历史链接归属尚未迁移完整，本次不按零统计", 503)
        return _x_catalog(connection, records, template_source)


def _x_catalog(connection, records, template_source):
    catalog = []
    for record in records:
        context = json.loads(record["context_json"])
        if record["version"] != "x-attribution-v2" or context.get("version") != "x-attribution-v2":
            raise ReportError("X 冻结归因版本不支持，待核实", 503)
        if not record["long_url"]:
            # Freezing identity precedes first URL generation. No effect can
            # reach this unpublished URL yet.
            continue
        key = link_key(record["long_url"], "2116")
        if not key and _verified_x_netshort(connection, record, context):
            continue
        if not key or key[0] != str(context.get("af_c_id") or "") or key[0] != str(record["queue_id"]):
            raise ReportError("X 冻结归因与发布链接不一致，待核实", 503)
        facts = []
        if (record["log_status"] == record["queue_status"] == "published"
                and not record["unknown_outcome"]):
            if record["repost_status"] is not None:
                day = utc_day(record["reposted_at"])
                if (record["repost_status"] == "reposted" and not record["repost_unknown"]
                        and record["target_account_id"] == record["account_id"]
                        and record["source_post_id"] and day):
                    facts.append({"id": "x:repost:%s:%s" % (record["target_account_id"], record["source_post_id"]),
                                  "date": day, "kind": "repost"})
            else:
                day = utc_day(record["published_at"])
                if record["x_post_id"] and day:
                    facts.append({"id": "x:post:" + record["x_post_id"], "date": day, "kind": "post"})
        link_type = str(context.get("link_type") or "system")
        template = "unknown"
        if context.get("template_id") and link_type == "auto_template":
            template = "%s:%s" % (template_source, int(context["template_id"]))
        elif link_type == "manual":
            template = "manual"
        elif record["drama_pool_item_id"]:
            template = "drama_pool"
        elif record["pool_item_id"]:
            template = "material_pool"
        elif link_type == "system":
            template = "system"
        catalog.append(normalized("x", dict(publish_template=template,
            key=key, link_id=record["log_id"], tenant=str(context.get("tenant") or ""),
            owner=str(context.get("owner") or ""), owner_label=context.get("owner_name") or "待归属",
            sub_user_id=context.get("sub_user_id"), drama=str(context.get("content_id") or ""),
            drama_label=str(context.get("drama_name") or context.get("content_id") or "未记录"),
            channel=str(context.get("channel_id") or ""),
            channel_label=context.get("channel_name") or context.get("channel_id") or "未记录",
            language=context.get("language") or "未记录", language_label=context.get("language") or "未记录",
            link_type=link_type, link_type_label={"manual": "手动发布", "auto_template": "自动模板",
                                                "system": "系统自动发布"}.get(link_type, link_type),
            date=utc_day(record["created_at"]), excluded=bool(context.get("excluded")), publications=facts)))
    return catalog


def read_catalogs(app, platforms):
    catalog, errors = [], CatalogErrors()
    def x_catalog():
        result = read_x(app.get("SOCIAL_ANALYTICS_X_DB_PATH", "/var/lib/x-post-automation/accounts.sqlite3"))
        default_tag = "/mnt/data-disk/x-tag-publisher/posts.sqlite3"
        tag_path = app.get("SOCIAL_ANALYTICS_X_TAG_DB_PATH", default_tag if Path(default_tag).is_file() else "")
        if tag_path:
            extra = read_x(tag_path, "x_tag")
            for item in extra:
                item["publishing_workflow"] = "tag_profile"
                item["link_type_label"] = "画像发布"
            result.extend(extra)
        return result
    readers = {
        "youtube": lambda: read_youtube(app["JOB_DB_PATH"]),
        "x": x_catalog,
    }
    for platform in platforms:
        try:
            if platform == "tiktok":
                from .tiktok import read_tiktok
                from .tiktok_scope import stamp_site_tenant
                catalog.extend(stamp_site_tenant(read_tiktok(app), app))
                continue
            if platform == "facebook":
                from .facebook import read_facebook
                values, failures, metadata = read_facebook(app)
                catalog.extend(values)
                errors.update(failures)
                errors.source_metadata.update(metadata)
                continue
            if platform not in readers:
                raise ReportError("渠道尚未接入", 400)
            catalog.extend(readers[platform]())
        except Exception:
            # Never send SQLite paths, connection metadata or frozen contexts to HTTP.
            for spec in PLATFORMS[platform]["sources"]:
                errors[source_key(platform, spec["site_id"])] = "发布归因账本读取失败或迁移尚未完成，待核实"
    return catalog, errors
