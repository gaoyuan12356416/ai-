"""Read-only FB source adapters and a report-owned immutable identity ledger.

No publisher imports, source writes, Graph calls, or source-schema migrations.
The collector alone writes the ledger; HTTP readers use SQLite mode=ro.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import time
from . import facebook_changes as changes
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

DEFAULT_FB_DB = "/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3"
DEFAULT_USERS_DB = "/root/drama_material_service/data/drama_material_jobs.sqlite3"
DEFAULT_LEDGER = "/mnt/data-disk/social-analytics/attribution.sqlite3"
VERSION = "facebook-report-attribution-v1"
SITES = ("2049", "2310")
PARAMETERS = {"c", "af_adset", "af_adset_id", "af_ad", "af_ad_id", "af_channel", "af_c_id", "af_dp"}
CONTROL_CHAR = re.compile(r"[\x00-\x1f]")
logger = logging.getLogger(__name__)


class AttributionError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def timestamp(value=None):
    if value is None:
        value = datetime.now(timezone.utc)
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise AttributionError("timestamp_invalid") from None
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise AttributionError("timestamp_invalid")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def day(value):
    return timestamp(value)[:10]


def required(value):
    if isinstance(value, bool) or value is None:
        raise AttributionError("identity_field_invalid")
    result = str(value)
    if not result or result != result.strip() or len(result) > 4096 or CONTROL_CHAR.search(result):
        raise AttributionError("identity_field_invalid")
    return result


def obj(value):
    try:
        result = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        raise AttributionError("snapshot_json_invalid") from None
    if not isinstance(result, dict):
        raise AttributionError("snapshot_json_invalid")
    return result


def same(*values):
    values = [required(value) for value in values]
    if len(set(values)) != 1:
        raise AttributionError("source_identity_mismatch")
    return values[0]


def take(row, names):
    return {key: row.get(key) for key in names.split()}


@contextmanager
def readonly(path, *, budget_seconds=45):
    deadline = time.monotonic() + budget_seconds
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        conn.execute("BEGIN")
        yield conn
    finally:
        conn.rollback()
        conn.close()


def iter_rows(conn, table, columns, where=""):
    # The SQLite cursor streams fixed internal queries from one read transaction.
    query = "SELECT " + columns + " FROM " + table + (" WHERE " + where if where else "")
    return (dict(row) for row in conn.execute(query))


def rows(conn, table, columns, where=""):
    return list(iter_rows(conn, table, columns, where))


def index(records, key):
    result = {}
    for record in records:
        token = str(record[key])
        if token in result:
            raise AttributionError("source_duplicate_identity")
        result[token] = record
    return result


def users_snapshot(path):
    with readonly(path) as conn:
        records = rows(conn, "drama_admin_user", "user_id,tenant_key,name")
    result = defaultdict(list)
    for record in records:
        result[str(record["user_id"])].append(record)
    return result


def user_identity(users, user_id, tenant=None):
    user_id = required(user_id)
    matches = users.get(user_id, [])
    if tenant is not None:
        tenant = required(tenant)
        matches = [row for row in matches if row["tenant_key"] == tenant]
    if len(matches) != 1 or not matches[0].get("tenant_key"):
        raise AttributionError("owner_tenant_not_unique")
    row = matches[0]
    return dict(owner=user_id, tenant=required(row["tenant_key"]),
                owner_label=str(row.get("name") or user_id))


def parse_link(url, site, task_id):
    try:
        parsed = urlsplit(required(url))
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=30, strict_parsing=True)
        paths = (("/ads/0/2049/view", "/ads/101/2310/view") if site == "2049"
                 else ("/ads/101/2310/view",))
        if (parsed.scheme != "https" or parsed.hostname != "www.dramawavew2a.com"
                or parsed.port is not None or parsed.username or parsed.password or parsed.fragment
                or parsed.path not in paths or set(query) != PARAMETERS
                or any(len(value) != 1 or not value[0] for value in query.values())):
            raise ValueError()
        result = {key: value[0] for key, value in query.items()}
        same(result["af_c_id"], task_id)
        for value in result.values():
            required(value)
        return result
    except (ValueError, TypeError):
        raise AttributionError("link_identity_invalid") from None


def selected(conn, table, columns, where="", *, field=None, values=None):
    if values is None:
        return iter_rows(conn, table, columns, where)
    values = list(values)
    terms = ([where] if where else []) + [field + " IN (" + changes.placeholders(values) + ")"]
    sql = "SELECT " + columns + " FROM " + table + " WHERE " + " AND ".join(terms)
    return (dict(row) for row in conn.execute(sql, values))


def _read_old(conn, ids=None):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(fb_auto_task)")}
    product_column = ",moboreels_json" if "moboreels_json" in columns else ""
    tasks = selected(conn, "fb_auto_task",
        "id,run_id,template_id,template_version,page_id,material_id,content_id,status,long_url,"
        "short_url,graph_post_id,unknown_outcome,created_at_utc,completed_at_utc" + product_column,
        "(long_url <> '' OR status = 'published')", field="id", values=ids)
    templates_needed = runs_needed = None
    if ids is not None:
        tasks = list(tasks)
        templates_needed = {r["template_id"] for r in tasks}
        runs_needed = {r["run_id"] for r in tasks}
    templates = index(selected(conn, "fb_auto_template",
        "id,owner_user_id,created_by,created_name,created_at_utc", field="id", values=templates_needed), "id")
    versions = index(selected(conn, "fb_auto_template_version", "template_id,created_by,created_at_utc",
        "version=1", field="template_id", values=templates_needed), "template_id")
    runs = index(selected(conn, "fb_auto_run", "id,template_id,template_version,trigger_type",
        field="id", values=runs_needed), "id")
    ledgers = index(selected(conn, "fb_auto_publish_ledger",
        "task_id,page_id,material_id,status,graph_post_id,unknown_outcome,updated_at_utc",
        field="task_id", values=ids), "task_id")
    for task in tasks:
        if not task["long_url"]:
            # Not every legacy task generates a link (e.g. skipped/no-url
            # templates). A confirmed no-link publication is reported as a
            # source exception rather than disappearing into a false zero.
            if task["status"] == "published":
                raise AttributionError("published_task_without_link")
            continue
        evidence = dict(task=take(task, "id run_id template_id template_version page_id material_id "
                                  "content_id long_url short_url created_at_utc"),
                        template=templates.get(str(task["template_id"])),
                        version1=versions.get(str(task["template_id"])),
                        run=runs.get(str(task["run_id"])))
        # Product-specific proof belongs to the immutable publication snapshot.
        # Leave existing DramaWave evidence byte-for-byte compatible.
        raw = task.get("moboreels_json")
        if raw and raw != "{}":
            try:
                saved = obj(raw)
                if saved.get("provider") == "netshort":
                    # The FB publisher stores several products in moboreels_json.
                    # Freeze only NetShort's own receipt fields. Never change the
                    # evidence hash of a prior Mobo or DramaWave publication.
                    evidence["netshort"] = {
                        key: take(obj(saved.get(key)), fields) for key, fields in (
                            ("creator", "user_id tenant_key"),
                            ("material", "material_id content_id resource_type_v2"),
                            ("link", "link_id short_url target_url page_id"))}
                elif saved:
                    evidence["moboreels"] = {
                        key: take(obj(saved.get(key)), fields) for key, fields in (
                            ("creator", "user_id tenant_key"),
                            ("material", "material_id content_id resource_type_v2"),
                            ("link", "short_link_id short_url koc_code story_id target_url status"))}
            except AttributionError:
                evidence["moboreels"] = {"invalid_snapshot_hash": digest(raw)}
        facts = dict(task=take(task, "status graph_post_id unknown_outcome completed_at_utc"),
                     ledger=ledgers.get(str(task["id"])))
        yield dict(record_id=str(task["id"]), evidence=evidence, facts=facts)


def _read_new(conn, ids=None):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(fb_video_task)")}
    pool_columns = ",source_kind,pool_instance_id" if "source_kind" in columns else ""
    tasks = list(selected(conn, "fb_video_task", "task_id,batch_id,tenant_key,owner_user_id,page_id,material_id,"
                 "content_id,status,snapshot_json,ledger_id,long_url,short_url,graph_post_id,unknown_outcome,"
                 "created_at_utc,updated_at_utc" + pool_columns, field="task_id", values=ids))
    pool_owners = _read_pool_owners(conn, tasks)
    links = index(selected(conn, "fb_video_link", "id,task_id,long_url,short_url,created_at_utc",
                           field="task_id", values=ids), "id")
    batches = index(selected(conn, "fb_video_batch",
                         "batch_id,tenant_key,owner_user_id,owner_name,operation_id,created_at_utc",
                         field="batch_id", values={r["batch_id"] for r in tasks} if ids is not None else None), "batch_id")
    result = []
    for task in tasks:
        # Strip media URLs and unrelated source fields before hashing/storage.
        moboreels = None
        try:
            raw = obj(task["snapshot_json"])
            saved = {key: take(obj(raw.get(key)), fields) for key, fields in (
                ("actor", "tenant_key user_id user_name business_owner_id sub_user_id"),
                ("attribution", "task_id page_id page_name material_id material_name content_id "
                                "language drama_name tag sub_user_id"),
                ("page", "page_id page_name"),
                ("material", "material_id material_name content_id language drama_name"))}
            material = obj(raw.get("material"))
            if raw.get("moboreels") or material.get("source_product") == "moboreels":
                product = obj(raw.get("moboreels"))
                moboreels = dict(
                    creator=take(obj(product.get("creator")), "user_id tenant_key"),
                    material=dict(take(material, "material_id content_id"),
                                  resource_type_v2=material.get("source_product")),
                    link=take(obj(product.get("link")),
                              "short_link_id short_url koc_code story_id target_url status"))
        except AttributionError:
            saved = {"invalid_snapshot_hash": digest(task["snapshot_json"])}
        evidence = dict(task=take(task, "task_id batch_id tenant_key owner_user_id page_id material_id "
                                  "content_id ledger_id long_url short_url created_at_utc"),
                        snapshot=saved, link=links.get(str(task["ledger_id"])),
                        batch=batches.get(str(task["batch_id"])))
        if moboreels is not None:
            evidence["moboreels"] = moboreels
        facts = take(task, "status graph_post_id unknown_outcome updated_at_utc")
        record = dict(record_id=str(task["task_id"]), evidence=evidence, facts=facts)
        if task["task_id"] in pool_owners:
            record["pool_owner"] = pool_owners[task["task_id"]]
        result.append(record)
    if {str(task["ledger_id"]) for task in tasks} != set(links):
        raise AttributionError("orphan_link_ledger")
    return result


def _read_pool_owners(conn, tasks):
    """Bind contribution ownership to the exact reserved pool item, never a name.

    Publisher identity and URLs remain unchanged. Keep this evidence separate
    from the existing immutable publisher ledger so historical rows need no reset.
    """
    result = {}
    for kind, table in (("pool", "fb_video_pool_item"), ("group_pool", "fb_group_pool_item")):
        selected = [task for task in tasks if task.get("source_kind") == kind]
        if not selected:
            continue
        try:
            fields = "id,tenant_key,material_id,added_by,task_id,batch_id,created_at_utc"
            if kind == "pool":
                fields += ",page_id,config_instance_id"
            items = defaultdict(list)
            for item in rows(conn, table, fields):
                if item["task_id"]:
                    items[str(item["task_id"])].append(item)
            reservations = runs = None
            if kind == "group_pool":
                reservations = index(rows(conn, "fb_group_pool_reservation",
                    "tenant_key,material_id,item_id,run_id,task_id"), "task_id")
                runs = index(rows(conn, "fb_group_pool_run", "id,tenant_key,batch_id"), "id")
        except (sqlite3.Error, AttributionError):
            result.update({task["task_id"]: {"error": "pool_owner_source_unavailable"} for task in selected})
            continue
        for task in selected:
            try:
                matches = items[str(task["task_id"])]
                if len(matches) != 1:
                    raise AttributionError("pool_item_binding_not_unique")
                item = matches[0]
                same(item["task_id"], task["task_id"])
                same(item["tenant_key"], task["tenant_key"])
                same(item["material_id"], task["material_id"])
                same(item["batch_id"], task["batch_id"])
                required(item["added_by"])
                saved = obj(task["snapshot_json"])
                proof = dict(source_kind=kind, item=item)
                if kind == "pool":
                    frozen = obj(saved.get("pool"))
                    same(item["id"], frozen["item_id"])
                    same(item["page_id"], task["page_id"])
                    same(item["config_instance_id"], task["pool_instance_id"], frozen["config_instance_id"])
                else:
                    frozen = obj(saved.get("group_pool"))
                    reservation = reservations[str(task["task_id"])]
                    same(reservation["item_id"], item["id"])
                    same(reservation["task_id"], task["task_id"])
                    same(reservation["material_id"], task["material_id"])
                    same(reservation["tenant_key"], task["tenant_key"])
                    run_id = same(reservation["run_id"], frozen["run_id"])
                    run = runs[run_id]
                    same(run["tenant_key"], task["tenant_key"])
                    same(run["batch_id"], task["batch_id"])
                    proof.update(reservation=reservation, run=run)
                result[task["task_id"]] = proof
            except (AttributionError, KeyError, TypeError) as exc:
                result[task["task_id"]] = {"error": exc.code if isinstance(exc, AttributionError)
                                          else "pool_item_binding_invalid"}
    return result


def _freeze_pool_owner(conn, record, users, now):
    record_id = record["record_id"]
    previous = conn.execute("SELECT * FROM social_facebook_pool_owner WHERE record_id=?", (record_id,)).fetchone()
    proof = record.get("pool_owner")
    if proof is None and previous is None:
        return
    observed = digest(proof)
    if previous and previous["frozen_at"]:
        if previous["status"] == "conflict" or observed != previous["evidence_hash"]:
            conn.execute("UPDATE social_facebook_pool_owner SET status='conflict',"
                         "error_code='pool_owner_evidence_changed',observed_hash=?,observed_at=? WHERE record_id=?",
                         (observed, now, record_id))
        return
    identity, status, error, frozen_at = {}, "frozen", "", now
    try:
        if not proof or proof.get("error"):
            raise AttributionError((proof or {}).get("error", "pool_owner_source_missing"))
        item = proof["item"]
        identity = user_identity(users, item["added_by"], item["tenant_key"])
    except (AttributionError, KeyError, TypeError) as exc:
        status, frozen_at = "unresolved", ""
        error = exc.code if isinstance(exc, AttributionError) else "pool_owner_identity_invalid"
    conn.execute("""INSERT INTO social_facebook_pool_owner VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(record_id) DO UPDATE SET evidence_json=excluded.evidence_json,
        evidence_hash=excluded.evidence_hash,identity_json=excluded.identity_json,
        status=excluded.status,error_code=excluded.error_code,frozen_at=excluded.frozen_at,
        observed_hash=excluded.observed_hash,observed_at=excluded.observed_at""",
        (record_id, canonical(proof), observed, canonical(identity), status, error, frozen_at, observed, now))


def source_snapshot(path, *, include_record=None, ledger=None, plans=None, mode="full", directory_hash=None):
    """Independent failures: a missing/new schema must not erase legacy rows."""
    result, failures = {}, {}
    try:
        with readonly(path) as conn:
            position = changes.position(conn) if ledger is not None else None
            if position:
                stat = Path(path).stat()
                position = (f"{position[0]}:{stat.st_dev}:{stat.st_ino}", position[1])
            for site, reader in (("2049", _read_old), ("2310", _read_new)):
                try:
                    dirty, deferred = None, set()
                    if position and mode == "incremental":
                        cursor = ledger.execute("SELECT epoch,seq FROM social_fb_cursor WHERE site_id=?", (site,)).fetchone()
                        if cursor and cursor["epoch"] == position[0] and cursor["seq"] <= position[1]:
                            previous = ledger.execute("SELECT hash FROM social_fb_directory WHERE site_id=?", (site,)).fetchone()
                            discovered = changes.dirty_ids(conn, ledger, site, cursor["seq"],
                                                           not previous or previous[0] != directory_hash)
                            dirty = {r[0] for r in ledger.execute("SELECT record_id FROM social_fb_work WHERE site_id=? "
                                      "ORDER BY record_id LIMIT ?", (site, changes.TASKS_PER_RUN))}
                            available = changes.TASKS_PER_RUN - len(dirty)
                            dirty.update(sorted(discovered - dirty)[:available])
                            deferred = discovered - dirty
                    if plans is not None:
                        plans[site] = position, dirty, deferred
                    if dirty is None:
                        source = reader(conn)
                    else:
                        source = (r for batch in changes.chunks(dirty) for r in reader(conn, batch))
                    result[site] = [record for record in source
                                    if include_record is None or include_record(site, record)]
                except Exception as exc:
                    failures[site] = exc.code if isinstance(exc, AttributionError) else "source_read_failed"
    except Exception:
        failures = dict.fromkeys(SITES, "source_read_failed")
    return result, failures


def _base(site, record, fields, owner, link_type):
    task = record["evidence"]["task"]
    record_id = record["record_id"]
    created = task["created_at_utc"]
    return dict(platform="facebook", platform_label="Facebook", site_id=site,
                key=[fields["af_c_id"], fields["c"]], link_id="facebook:" + site + ":" + record_id,
                channel="facebook:" + fields["af_adset_id"], channel_label=fields["af_adset"],
                drama=fields["af_dp"], drama_label=fields.get("drama_name") or fields["af_dp"],
                language=fields.get("language") or "未记录", language_label=fields.get("language") or "未记录",
                link_type=link_type, link_type_label="手动发布" if site == "2310" else "自动模板",
                date=day(created), excluded=False, **owner)


def identity_old(record, users):
    evidence = record["evidence"]
    task, template, version, run = (obj(evidence[key]) for key in ("task", "template", "version1", "run"))
    same(task["template_id"], template["id"], version["template_id"], run["template_id"])
    same(task["template_version"], run["template_version"])
    same(task["run_id"], run["id"])
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(task["id"])):
        raise AttributionError("task_id_invalid")
    creator = same(template["created_by"], version["created_by"])
    same(template["created_at_utc"], version["created_at_utc"])
    if "netshort" in evidence:
        return identity_netshort(record, users, creator)
    if "moboreels" in evidence:
        return identity_moboreels(record, users, creator)
    fields = parse_link(task["long_url"], "2049", task["id"])
    same(fields["af_adset_id"], task["page_id"])
    same(fields["af_ad_id"], task["material_id"])
    same(fields["af_dp"], task["content_id"])
    # No parsing of campaign names to infer people/dramas/accounts. Display
    # labels may use the frozen campaign segments, after ID validation only.
    segments = fields["c"].split("*")
    if len(segments) == 5:
        fields["drama_name"] = segments[2]
        match = re.fullmatch(r"[1-9][0-9]*none(.+)", segments[1])
        if match:
            fields["language"] = match[1]
    owner = user_identity(users, creator)
    # business owner 248 is evidence attached to this original creator, never
    # a fallback that maps arbitrary unresolved FB traffic to 郜远.
    owner["sub_user_id"] = str(template.get("owner_user_id") or "")
    return _base("2049", record, fields, owner, "auto_template")


def identity_netshort(record, users, creator):
    """Check the native FB template receipt before excluding its non-DW link."""
    task, saved = record["evidence"]["task"], record["evidence"]["netshort"]
    actor, material, link = (obj(saved[key]) for key in ("creator", "material", "link"))
    same(actor["user_id"], creator)
    same(material["resource_type_v2"], "netshort")
    same(material["material_id"], task["material_id"])
    same(material["content_id"], task["content_id"])
    page = same(link["page_id"], task["page_id"])
    target = same(link["target_url"], task["long_url"])
    short = same(link["short_url"], task["short_url"])
    link_id = required(link["link_id"])
    if (not re.fullmatch(r"https://dms\.netshortpay\.com/api/base/n/[A-Za-z0-9_-]+", target)
            or not re.fullmatch(r"https://ai\.yingliangads\.com/n/[A-Za-z0-9_-]{16}", short)
            or not re.fullmatch(r"[1-9][0-9]*", link_id)):
        raise AttributionError("netshort_link_identity_invalid")
    owner = user_identity(users, creator, actor.get("tenant_key") or None)
    return dict(platform="facebook", site_id="2049", product="netshort",
                excluded=True, exclusion_reason="outside_dramawave_report_scope",
                key=["netshort:" + link_id, ""], link_id="facebook:netshort:" + record["record_id"],
                channel="facebook:" + page, drama=task["content_id"],
                date=day(task["created_at_utc"]), link_type="auto_template", **owner)


def identity_moboreels(record, users, creator, *, site="2049", link_type="auto_template"):
    """Freeze real Mobo ownership without inventing DramaWave campaign IDs.

    The current effect/billing sources cover DramaWave. A verified other-product
    publication is auditable outside that scope, not a broken DramaWave link.
    publications() still independently verifies every task and publish receipt.
    """
    evidence = record["evidence"]
    task, saved = evidence["task"], evidence["moboreels"]
    actor, material, link = (obj(saved[key]) for key in ("creator", "material", "link"))
    same(actor["user_id"], creator)
    if required(material["resource_type_v2"]).casefold() not in {"moboreels", "moboshort", "社媒moboreel"}:
        raise AttributionError("source_identity_mismatch")
    same(material["material_id"], task["material_id"])
    same(material["content_id"], task["content_id"], link["story_id"])
    same(link["status"], "succeeded")
    same(link["target_url"], task["long_url"])
    same(link["short_url"], task["short_url"])
    short_id, koc_code = required(link["short_link_id"]), required(link["koc_code"])
    try:
        parsed = urlsplit(task["long_url"])
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or not (host == "moboreels.com" or host.endswith(".moboreels.com"))
                or parsed.username or parsed.password or parsed.port is not None or parsed.fragment
                or parsed.path.rstrip("/").split("/")[-1] != koc_code):
            raise ValueError()
    except ValueError:
        raise AttributionError("moboreels_link_identity_invalid") from None
    owner = user_identity(users, creator, actor.get("tenant_key") or None)
    return dict(platform="facebook", site_id=site, product="moboreels",
                excluded=True, exclusion_reason="outside_dramawave_report_scope",
                key=["moboreels:" + short_id, koc_code],
                link_id="facebook:moboreels:" + record["record_id"],
                channel="facebook:" + required(task["page_id"]), drama=task["content_id"],
                date=day(task["created_at_utc"]), link_type=link_type, **owner)


def identity_new(record, users):
    evidence = record["evidence"]
    task, saved, link, batch = (obj(evidence[key]) for key in ("task", "snapshot", "link", "batch"))
    actor, context, page, material = (obj(saved.get(key)) for key in ("actor", "attribution", "page", "material"))
    task_id = same(task["task_id"], link["task_id"], context["task_id"])
    if not re.fullmatch(r"[a-f0-9]{32}", task_id):
        raise AttributionError("task_id_invalid")
    same(task["ledger_id"], link["id"])
    same(task["batch_id"], batch["batch_id"])
    owner_id = same(task["owner_user_id"], actor["user_id"], batch["owner_user_id"])
    tenant = same(task["tenant_key"], actor["tenant_key"], batch["tenant_key"])
    same(task["long_url"], link["long_url"])
    same(task["short_url"], link["short_url"])
    same(task["created_at_utc"], link["created_at_utc"], batch["created_at_utc"])
    same(task["page_id"], context["page_id"], page["page_id"])
    same(task["material_id"], context["material_id"], material["material_id"])
    same(task["content_id"], context["content_id"], material["content_id"])
    same(context["page_name"], page["page_name"])
    for field in ("material_name", "language"):
        same(context[field], material[field])
    # The raw material label can be enriched before the first collector run.
    # The attribution label is frozen in the URL and checked exactly below;
    # raw material.drama_name is display metadata, never ownership evidence.
    required(context["drama_name"])
    sub_user = same(actor["sub_user_id"], context["sub_user_id"])
    if not re.fullmatch(r"[1-9][0-9]*", sub_user):
        raise AttributionError("publisher_mapping_invalid")
    if "moboreels" in evidence:
        same(obj(evidence["moboreels"]["creator"])["tenant_key"], tenant)
        identity = identity_moboreels(record, users, owner_id, site="2310", link_type="manual")
        identity.update(owner_label=same(actor["user_name"], batch["owner_name"]), sub_user_id=sub_user)
        return identity
    fields = parse_link(task["long_url"], "2310", task_id)
    for parameter, source in (("af_adset_id", "page_id"), ("af_adset", "page_name"),
                              ("af_ad_id", "material_id"), ("af_dp", "content_id"),
                              ("af_channel", "sub_user_id")):
        same(fields[parameter], context[source])
    same(fields["af_ad"], context["material_name"] + "_contentid[" + context["content_id"] + "]")
    created = datetime.fromisoformat(timestamp(task["created_at_utc"]).replace("Z", "+00:00"))
    campaign = "yingliang_post_CLV_VL_facebook_%s*%snone%s*%s*%s*%s" % (
        context["page_id"], int(created.timestamp()), context["language"], context["drama_name"],
        context.get("tag") or "none", task["ledger_id"])
    same(fields["c"], campaign)
    owner = user_identity(users, owner_id, tenant)
    owner["owner_label"] = same(actor["user_name"], batch["owner_name"])
    owner["sub_user_id"] = sub_user
    fields.update(drama_name=context["drama_name"], language=context["language"])
    return _base("2310", record, fields, owner, "manual")


def publications(site, record):
    facts, evidence = record["facts"], record["evidence"]
    task = facts["task"] if site == "2049" else facts
    known_statuses = {"planned", "preparing", "ready", "queued", "running", "submitted", "unknown",
                      "published", "failed", "failed_without_retry", "skipped", "cancelled"}
    if task["status"] not in known_statuses or task["unknown_outcome"] not in (0, 1):
        raise AttributionError("publication_status_invalid")
    if task["status"] != "published":
        return []
    post_id = required(task["graph_post_id"])
    if task["unknown_outcome"] != 0 or not re.fullmatch(r"[0-9]+(?:_[0-9]+)?", post_id):
        raise AttributionError("publication_not_confirmed")
    if site == "2049":
        ledger = obj(facts["ledger"])
        same(ledger["task_id"], record["record_id"])
        same(ledger["page_id"], evidence["task"]["page_id"])
        same(ledger["material_id"], evidence["task"]["material_id"])
        same(ledger["graph_post_id"], post_id)
        if ledger["status"] != "published" or ledger["unknown_outcome"] != 0:
            raise AttributionError("publication_ledger_mismatch")
        # The ledger is updated when a receipt is reconciled, potentially days
        # after completion. Its update time is not a publication timestamp.
        # The matching confirmed task owns the completion date.
        published_day = day(required(task["completed_at_utc"]))
    else:
        # This schema has no published_at: terminal updated_at is the confirmed
        # reconciliation time; never substitute submission/creation time.
        published_day = day(task["updated_at_utc"])
    page_id = required(evidence["task"]["page_id"])
    # Graph may return either object ID or PageID_objectID. Normalize the same
    # Page/object across old/new sources, without collapsing two different Pages.
    object_id = post_id
    if "_" in post_id:
        post_page, object_id = post_id.split("_", 1)
        if post_page != page_id:
            raise AttributionError("publication_page_mismatch")
    return [dict(id="facebook:post:" + page_id + ":" + object_id, date=published_day, kind="post")]


def _private_open(path):
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise AttributionError("ledger_path_invalid")
        if os.name != "nt":
            # Only remove rights on an existing file, never broaden them.
            os.fchmod(descriptor, stat.S_IMODE(info.st_mode) & 0o600)
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _tighten_sidecar_mode(path):
    # Never open/close SQLite-owned WAL or SHM descriptors while its connection
    # is alive: POSIX close() releases this process's locks on that file.
    # The ledger directory is private and we reject symlinks/nonregular files.
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise AttributionError("ledger_path_invalid")
    mode = stat.S_IMODE(info.st_mode) & 0o600
    if os.chmod in os.supports_follow_symlinks:
        os.chmod(path, mode, follow_symlinks=False)
    else:
        # Some Linux Python builds lack nofollow chmod. A caller-owned directory
        # that is not writable by other users excludes untrusted path replacement.
        parent = os.stat(Path(path).parent, follow_symlinks=False)
        if parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) & 0o022:
            raise AttributionError("ledger_directory_not_private")
        os.chmod(path, mode)


@contextmanager
def collector_lock(path):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = os.fdopen(_private_open(path), "r+b")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise AttributionError("collector_busy") from None
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AttributionError("collector_busy") from None
        acquired = True
        yield
    finally:
        if acquired:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS social_facebook_schema(version TEXT NOT NULL PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS social_facebook_identity(
          site_id TEXT NOT NULL,record_id TEXT NOT NULL,version TEXT NOT NULL,
          identity_json TEXT NOT NULL,evidence_json TEXT NOT NULL,evidence_hash TEXT NOT NULL,
          source_hash TEXT NOT NULL,observed_hash TEXT NOT NULL,observed_campaign_id TEXT NOT NULL,
          publications_json TEXT NOT NULL,status TEXT NOT NULL,error_code TEXT NOT NULL,
          frozen_at TEXT NOT NULL,observed_at TEXT NOT NULL,status_at TEXT NOT NULL,
          PRIMARY KEY(site_id,record_id));
        CREATE TABLE IF NOT EXISTS social_facebook_source(
          site_id TEXT PRIMARY KEY,last_attempt_at TEXT NOT NULL,last_success_at TEXT NOT NULL,
          last_full_at TEXT NOT NULL,status TEXT NOT NULL,error_code TEXT NOT NULL,
          row_count INTEGER NOT NULL,conflict_count INTEGER NOT NULL,source_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS social_fb_cursor(site_id TEXT PRIMARY KEY, epoch TEXT NOT NULL, seq INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS social_fb_directory(site_id TEXT PRIMARY KEY, hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS social_fb_work(site_id TEXT NOT NULL, record_id TEXT NOT NULL,
          PRIMARY KEY(site_id,record_id)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS social_fb_members(site_id TEXT NOT NULL, record_id TEXT NOT NULL, hash TEXT NOT NULL,
          PRIMARY KEY(site_id,record_id)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS social_fb_pending ON social_facebook_identity(site_id,record_id) WHERE status<>'frozen';
        CREATE TABLE IF NOT EXISTS social_facebook_pool_owner(
          record_id TEXT PRIMARY KEY,evidence_json TEXT NOT NULL,evidence_hash TEXT NOT NULL,
          identity_json TEXT NOT NULL,status TEXT NOT NULL,error_code TEXT NOT NULL,
          frozen_at TEXT NOT NULL,observed_hash TEXT NOT NULL,observed_at TEXT NOT NULL);
    """)
    existing = [row[0] for row in conn.execute("SELECT version FROM social_facebook_schema")]
    if not existing:
        conn.execute("INSERT INTO social_facebook_schema VALUES(?)", (VERSION,))
        conn.commit()
    elif existing != [VERSION]:
        raise AttributionError("ledger_version_unsupported")


def _pending(site, record):
    """Retain exact campaign ID for global conflict/pending accounting."""
    task = record["evidence"]["task"]
    try:
        fields = parse_link(task.get("long_url"), site, record["record_id"])
        return _base(site, record, fields, dict(owner="", tenant="", owner_label="待归属"),
                     "manual" if site == "2310" else "auto_template")
    except (AttributionError, KeyError):
        return {}


def _display_title_refresh(site, previous, evidence):
    """A refreshed material label cannot invalidate an already frozen URL.

    Compare every other evidence field exactly. In particular the attribution
    title, creator, Page/material IDs and links remain immutable. This also
    repairs only conflicts produced by the old whole-snapshot comparison.
    """
    if (site != "2310" or not previous or not previous["frozen_at"]
            or previous["status"] not in {"frozen", "conflict"}
            or (previous["status"] == "conflict" and
                previous["error_code"] != "frozen_evidence_changed")):
        return False
    frozen = obj(previous["evidence_json"])
    current = json.loads(canonical(evidence))
    try:
        old_material = frozen["snapshot"]["material"]
        new_material = current["snapshot"]["material"]
        if old_material.get("drama_name") == new_material.get("drama_name"):
            return False
        new_material["drama_name"] = old_material["drama_name"]
    except (KeyError, TypeError):
        return False
    return current == frozen


def _upsert_record(conn, site, record, users, now):
    record_id = record["record_id"]
    previous = conn.execute("SELECT * FROM social_facebook_identity WHERE site_id=? AND record_id=?",
                            (site, record_id)).fetchone()
    if previous and previous["version"] != VERSION:
        raise AttributionError("ledger_version_unsupported")
    evidence_hash, source_hash = digest(record["evidence"]), digest(record)
    observed_campaign = _pending(site, record).get("key", [""])[0]
    if previous and previous["source_hash"] == source_hash and previous["status"] == "frozen":
        return "reused"
    identity, status, error, frozen_at = {}, "frozen", "", now
    facts = []
    frozen_evidence, frozen_hash = canonical(record["evidence"]), evidence_hash
    if previous and previous["frozen_at"]:
        identity = obj(previous["identity_json"])
        frozen_at = previous["frozen_at"]
        frozen_evidence, frozen_hash = previous["evidence_json"], previous["evidence_hash"]
        if _display_title_refresh(site, previous, record["evidence"]):
            # Keep the original validated identity/evidence, while publications()
            # below independently rechecks current publication facts.
            status, error = "frozen", ""
        elif previous["status"] == "conflict" or evidence_hash != frozen_hash:
            status, error = "conflict", "frozen_evidence_changed"
    else:
        try:
            identity = (identity_old if site == "2049" else identity_new)(record, users)
        except (AttributionError, KeyError, TypeError) as exc:
            identity, status, frozen_at = _pending(site, record), "unresolved", ""
            error = exc.code if isinstance(exc, AttributionError) else "source_identity_invalid"
    try:
        facts = publications(site, record)
    except (AttributionError, KeyError, TypeError) as exc:
        status = "conflict" if frozen_at else "unresolved"
        error = exc.code if isinstance(exc, AttributionError) else "publication_identity_invalid"
    if (site == "2049" and previous and previous["status"] == "conflict"
            and previous["error_code"] == "publication_time_mismatch"
            and previous["frozen_at"] and previous["publications_json"] == "[]"
            and previous["observed_hash"] == frozen_hash == evidence_hash and facts):
        # Repair only the obsolete timestamp comparison, after publications()
        # revalidates the exact task/Page/material/Post and confirmed states.
        # Frozen ownership evidence and all other conflict holds stay intact.
        status, error = "frozen", ""
    if previous and previous["frozen_at"] and previous["publications_json"] != "[]":
        if json.loads(previous["publications_json"]) != facts:
            status, error = "conflict", "confirmed_publication_changed"
            facts = json.loads(previous["publications_json"])
    conn.execute("""INSERT INTO social_facebook_identity VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(site_id,record_id) DO UPDATE SET
          identity_json=excluded.identity_json,evidence_json=excluded.evidence_json,
          evidence_hash=excluded.evidence_hash,source_hash=excluded.source_hash,
          observed_hash=excluded.observed_hash,observed_campaign_id=excluded.observed_campaign_id,
          publications_json=excluded.publications_json,status=excluded.status,error_code=excluded.error_code,
          frozen_at=excluded.frozen_at,observed_at=excluded.observed_at,status_at=excluded.status_at""",
                 (site, record_id, VERSION, canonical(identity), frozen_evidence, frozen_hash,
                  source_hash, evidence_hash, observed_campaign, canonical(facts), status, error,
                  frozen_at, now, now))
    return status


def update_members(conn, site, position, dirty, hashes, previous):
    """Maintain source membership and an order-independent fingerprint without scanning history."""
    if not position:
        conn.execute("DELETE FROM social_fb_cursor WHERE site_id=?", (site,))
        return len(hashes), digest(list(hashes.items()))
    count, checksum = 0, 0
    if dirty is None:
        conn.execute("DELETE FROM social_fb_members WHERE site_id=?", (site,))
        for key, value in hashes.items():
            checksum ^= int(digest([key, value]), 16)
        conn.executemany("INSERT INTO social_fb_members VALUES(?,?,?)", ((site,k,v) for k,v in hashes.items()))
        count = len(hashes)
    else:
        count, checksum = previous["row_count"], int(previous["source_hash"], 16)
        for key in dirty:
            row = conn.execute("SELECT hash FROM social_fb_members WHERE site_id=? AND record_id=?", (site,key)).fetchone()
            old, new = row[0] if row else None, hashes.get(key)
            if old == new:
                continue
            if old:
                checksum ^= int(digest([key, old]), 16)
                count -= 1
            if new:
                conn.execute("INSERT OR REPLACE INTO social_fb_members VALUES(?,?,?)", (site,key,new))
                checksum ^= int(digest([key, new]), 16)
                count += 1
            else:
                conn.execute("DELETE FROM social_fb_members WHERE site_id=? AND record_id=?", (site,key))
    conn.execute("INSERT OR REPLACE INTO social_fb_cursor VALUES(?,?,?)", (site,*position))
    return count, format(checksum, "064x")


def collect(fb_db=DEFAULT_FB_DB, users_db=DEFAULT_USERS_DB, ledger=DEFAULT_LEDGER, *,
            now=None, mode="incremental", lock_path=None):
    """Commit each successfully read site's changes and its source position atomically."""
    now = timestamp(now)
    if mode not in {"full", "incremental"}:
        raise AttributionError("collector_mode_invalid")
    ledger = Path(ledger).resolve()
    if ledger in {Path(fb_db).resolve(), Path(users_db).resolve()}:
        raise AttributionError("ledger_must_be_separate")
    lock_path = Path(lock_path).resolve() if lock_path else ledger.with_suffix(".collector.lock")
    if lock_path in {ledger, Path(fb_db).resolve(), Path(users_db).resolve()}:
        raise AttributionError("lock_must_be_separate")
    with collector_lock(lock_path):
        ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(_private_open(ledger))
        conn = sqlite3.connect(ledger, timeout=10)
        conn.row_factory = sqlite3.Row
        schema_ready = False
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            # SQLite inherits the DB mode for newly-created WAL/SHM files.
            # Tighten old sidecars too, without touching source/parent paths.
            if os.name != "nt":
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(ledger) + suffix)
                    _tighten_sidecar_mode(sidecar)
            schema(conn)
            schema_ready = True
            plans, observed, frozen = {}, {site: {} for site in SITES}, None

            def changed_record(site, record):
                nonlocal frozen
                key = record["record_id"]
                if key in observed[site]:
                    raise AttributionError("source_duplicate_identity")
                source_hash = digest(record)
                observed[site][key] = source_hash
                if site != "2049" or plans[site][1] is not None:
                    return True
                if frozen is None:
                    frozen = dict(conn.execute("SELECT record_id,source_hash FROM social_facebook_identity "
                                               "WHERE site_id='2049' AND status='frozen' AND version=?", (VERSION,)))
                return frozen.get(key) != source_hash

            try:
                users = users_snapshot(users_db)
                directory_hash = digest(users)
            except Exception:
                users = directory_hash = None
            captured, failures = source_snapshot(fb_db, include_record=changed_record, ledger=conn, plans=plans,
                                                 mode=mode, directory_hash=directory_hash)
            if users is None:
                failures.update(dict.fromkeys(SITES, "user_directory_read_failed"))
            conn.execute("BEGIN IMMEDIATE")
            summary = {}
            for site in SITES:
                old_state = conn.execute("SELECT * FROM social_facebook_source WHERE site_id=?", (site,)).fetchone()
                if site in failures:
                    count = old_state["row_count"] if old_state else 0
                    conflicts = old_state["conflict_count"] if old_state else 0
                    conn.execute("""INSERT INTO social_facebook_source VALUES(?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(site_id) DO UPDATE SET last_attempt_at=excluded.last_attempt_at,
                        status=excluded.status,error_code=excluded.error_code""",
                                 (site, now, old_state["last_success_at"] if old_state else "",
                                  old_state["last_full_at"] if old_state else "", "stale", failures[site],
                                  count, conflicts, old_state["source_hash"] if old_state else ""))
                    summary[site] = dict(status="stale", count=count, error=failures[site], changed=0)
                    continue
                records, changed = captured[site], 0
                hashes = observed[site]
                for record in records:
                    changed += _upsert_record(conn, site, record, users, now) != "reused"
                    if site == "2310":
                        _freeze_pool_owner(conn, record, users, now)
                position, dirty, deferred = plans[site]
                if dirty is None:
                    previous = conn.execute("SELECT record_id FROM social_facebook_identity WHERE site_id=?", (site,))
                    missing = {r[0] for r in previous}.difference(hashes)
                else:
                    missing = dirty.difference(hashes)
                for key in missing:
                    changed += conn.execute("UPDATE social_facebook_identity SET status='conflict',"
                        "error_code='source_record_missing',status_at=? WHERE site_id=? AND record_id=? AND status<>'conflict'",
                        (now, site, key)).rowcount
                conflicts = conn.execute("SELECT count(*) FROM social_facebook_identity WHERE site_id=? AND status<>'frozen'",
                                         (site,)).fetchone()[0]
                if site == "2310":
                    conflicts += conn.execute("SELECT count(*) FROM social_facebook_pool_owner p JOIN social_facebook_identity i "
                        "ON i.site_id='2310' AND i.record_id=p.record_id WHERE p.status<>'frozen' AND i.status='frozen'").fetchone()[0]
                count, snapshot_hash = update_members(conn, site, position, dirty, hashes, old_state)
                if dirty is None:
                    conn.execute("DELETE FROM social_fb_work WHERE site_id=?", (site,))
                else:
                    conn.executemany("DELETE FROM social_fb_work WHERE site_id=? AND record_id=?", ((site,k) for k in dirty))
                    conn.executemany("INSERT OR IGNORE INTO social_fb_work VALUES(?,?)", ((site,k) for k in deferred))
                pending = conn.execute("SELECT count(*) FROM social_fb_work WHERE site_id=?", (site,)).fetchone()[0]
                if position:
                    conn.execute("INSERT OR REPLACE INTO social_fb_directory VALUES(?,?)", (site,directory_hash))
                state = "partial" if conflicts else "complete"
                reason = "attribution_conflicts" if conflicts else ""
                success_at = now
                if pending:
                    state, reason = "stale", "incremental_catching_up"
                    success_at = old_state["last_success_at"]
                conn.execute("""INSERT INTO social_facebook_source VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(site_id) DO UPDATE SET last_attempt_at=excluded.last_attempt_at,
                    last_success_at=excluded.last_success_at,last_full_at=excluded.last_full_at,
                    status=excluded.status,error_code=excluded.error_code,row_count=excluded.row_count,
                    conflict_count=excluded.conflict_count,source_hash=excluded.source_hash""",
                             (site, now, success_at, now if dirty is None or old_state is None else old_state["last_full_at"],
                              state, reason, count, conflicts,
                              snapshot_hash))
                summary[site] = dict(status=state, count=count, conflicts=conflicts, changed=changed,
                                     scan="baseline" if dirty is None else "incremental", inspected=len(hashes), pending=pending)
            conn.commit()
            return dict(status="complete" if all(v["status"] == "complete" for v in summary.values()) else "partial",
                        mode=mode, collected_at=now, sources=summary)
        except Exception:
            conn.rollback()
            # A failed transaction must not leave the previous successful
            # snapshot looking freshly collected. Preserve all frozen rows,
            # and commit only the failed-attempt marker where storage permits.
            try:
                if not schema_ready:
                    raise sqlite3.OperationalError("schema not ready")
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""UPDATE social_facebook_source SET last_attempt_at=?,
                    status='stale',error_code='collection_transaction_failed'""", (now,))
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
            raise
        finally:
            conn.close()


def read_facebook(app):
    """Read safely frozen identities, with per-site completeness/freshness."""
    path = app.get("SOCIAL_ANALYTICS_FACEBOOK_ATTRIBUTION_DB",
                   app.get("SOCIAL_ANALYTICS_ATTRIBUTION_DB_PATH", DEFAULT_LEDGER))
    now = timestamp(app.get("SOCIAL_ANALYTICS_FACEBOOK_NOW"))
    try:
        max_age = int(app.get("SOCIAL_ANALYTICS_FACEBOOK_MAX_AGE_SECONDS", 300))
        if max_age <= 0:
            raise ValueError()
    except (TypeError, ValueError):
        max_age = 300
    catalog, errors, metadata = [], {}, {}
    started = time.monotonic()
    try:
        # The progress handler also counts Python's per-link validation between
        # SQLite steps. Keep both sites on one snapshot, with room for that work.
        with readonly(path, budget_seconds=120) as conn:
            if [row[0] for row in conn.execute("SELECT version FROM social_facebook_schema")] != [VERSION]:
                raise AttributionError("ledger_version_unsupported")
            pool_owners = index(rows(conn, "social_facebook_pool_owner", "*"), "record_id")
            for site in SITES:
                key = "facebook:" + site
                try:
                    state = conn.execute("SELECT * FROM social_facebook_source WHERE site_id=?", (site,)).fetchone()
                    if not state or not state["last_success_at"]:
                        raise AttributionError("source_never_collected")
                    age = (datetime.fromisoformat(now.replace("Z", "+00:00")) -
                           datetime.fromisoformat(timestamp(state["last_success_at"]).replace("Z", "+00:00"))).total_seconds()
                    fresh = 0 <= age <= max_age and state["status"] != "stale"
                    metadata[key] = dict(state="complete" if fresh and state["status"] == "complete" else "partial",
                                         freshness="fresh" if fresh else "stale",
                                         last_success_at=state["last_success_at"], last_attempt_at=state["last_attempt_at"],
                                         conflict_count=state["conflict_count"], row_count=state["row_count"],
                                         error=("归属证据存在冲突，已列待归属" if state["conflict_count"] else
                                                "归属采集过期或失败，使用上次安全快照" if not fresh else ""))
                    site_rows = []
                    columns = "record_id,version,status,identity_json,publications_json,evidence_json"
                    for record in iter_rows(conn, "social_facebook_identity", columns, "site_id='" + site + "'"):
                        if record["version"] != VERSION:
                            raise AttributionError("ledger_version_unsupported")
                        identity = obj(record["identity_json"])
                        if not identity:
                            continue
                        if identity["site_id"] != site or identity["platform"] != "facebook":
                            raise AttributionError("ledger_identity_invalid")
                        if identity.get("product") in ("moboreels", "netshort"):
                            # Other products retain their owners and receipts in
                            # the ledger but have no DramaWave campaign to join.
                            metadata[key]["outside_scope_count"] = metadata[key].get("outside_scope_count", 0) + 1
                            continue
                        identity["publications"] = json.loads(record["publications_json"])
                        identity["attribution_status"] = record["status"]
                        pool_owner = pool_owners.get(record["record_id"]) if site == "2310" else None
                        if pool_owner and record["status"] == "frozen":
                            identity["attribution_status"] = pool_owner["status"]
                            if pool_owner["status"] == "frozen":
                                identity.update(obj(pool_owner["identity_json"]))
                                identity["owner_source"] = "pool_item_added_by"
                                # Classification is a read-time view of the same
                                # frozen pool proof; retain historical identities.
                                kind = obj(pool_owner["evidence_json"])["source_kind"]
                                identity.update(link_type=kind, link_type_label={
                                    "pool": "Page 素材池", "group_pool": "组素材池"}[kind])
                        if record["status"] == "frozen":
                            # Use immutable evidence, never today's Page owner or
                            # campaign text, to separate reused legacy IDs.
                            evidence = obj(record["evidence_json"])
                            fields = parse_link(evidence["task"]["long_url"], site, record["record_id"])
                            identity["effect_source"] = {
                                "adset_id": fields["af_adset_id"], "ad_id": fields["af_ad_id"]}
                        if identity["attribution_status"] != "frozen":
                            # Keep confirmed facts so the common engine can
                            # expose publication conflicts instead of fake zero.
                            identity.update(owner="", owner_label="待归属")
                        site_rows.append(identity)
                    catalog.extend(site_rows)
                except Exception as exc:
                    logger.warning("facebook_catalog_read_failed site=%s error=%s seconds=%.2f", site,
                                   _catalog_error(exc), time.monotonic() - started)
                    metadata[key] = dict(state="unavailable", freshness="stale",
                                         error="归属账本未同步或读取失败，待核实")
                    errors[key] = metadata[key]["error"]
    except Exception as exc:
        logger.warning("facebook_catalog_read_failed site=all error=%s seconds=%.2f",
                       _catalog_error(exc), time.monotonic() - started)
        for site in SITES:
            key = "facebook:" + site
            errors[key] = "归属账本未同步或读取失败，待核实"
            metadata[key] = dict(state="unavailable", freshness="stale", error=errors[key])
    return catalog, errors, metadata


def _catalog_error(exc):
    # Never include a path, a URL, or the contents of a frozen identity.
    if isinstance(exc, sqlite3.OperationalError) and str(exc) == "interrupted":
        return "sqlite_interrupted"
    return type(exc).__name__
