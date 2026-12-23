"""Read-only monitor inputs. These records can never become dispatch offers."""
import base64
import contextlib
import datetime as dt
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import time

from .core import DispatchError, stamp

PROMOTION = "/mnt/data-disk/tt-promotion/promotion.sqlite3"
MOBO = {"moboreels", "moboshort", "社媒moboreel"}
BEIJING = dt.timezone(dt.timedelta(hours=8))


@contextlib.contextmanager
def reader(path):
    with contextlib.closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro",
                                           uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def facebook_products(db):
    # Frozen run material_products (not the performance-metric product) identifies
    # single-product pools, including tasks that never reached material selection.
    # The (run_id,page_id) index also covers id. Mixed pools need task evidence.
    keys = set()
    for run, config in db.execute("SELECT id,config_json FROM fb_auto_run"):
        products = {str(p).lower() for p in json.loads(config).get("material_products") or []}
        if not products.intersection(MOBO):
            continue
        where = "" if products <= MOBO else " AND length(moboreels_json)>2"
        keys.update("fb:auto:" + str(r[0]) for r in db.execute(
            "SELECT id FROM fb_auto_task WHERE run_id=?" + where, (run,)))
    for key, in db.execute(
            "SELECT task_id FROM fb_video_task WHERE json_valid(snapshot_json) AND "
            "(length(json_extract(snapshot_json,'$.moboreels'))>2 OR "
            "lower(json_extract(snapshot_json,'$.material.source_product')) IN ('moboreels','moboshort','社媒moboreel'))"):
        keys.add("fb:video:" + str(key))
    return frozenset(keys)


def youtube_products(db):
    keys = set()
    for prep, video in db.execute(
            "SELECT t.id,p.id FROM youtube_auto_preparation t "
            "LEFT JOIN drama_youtube_publish p ON p.preparation_id=t.id "
            "WHERE json_valid(t.body) AND (json_extract(t.body,'$.material.promotion_provider')='moboreels' "
            "OR json_type(t.body,'$.material.moboreels_promotion')='object')"):
        keys.add("youtube:preparation:" + str(prep))
        if video is not None:
            keys.add("youtube:publish:" + str(video))
    return frozenset(keys)


class MonitorSources:
    def __init__(self, paths):
        self.paths = dict(paths)
        self.lock = threading.Lock()
        self.cache = {}

    def products(self, channels, warnings):
        groups = {}
        for channel, loader in (("fb", facebook_products), ("youtube", youtube_products)):
            if channel not in channels or not self.paths.get(channel):
                continue
            with self.lock:
                last, keys = self.cache.get(channel, (float("-inf"), None))
                if time.monotonic() - last >= 8:
                    try:
                        with reader(self.paths[channel]) as db:
                            keys = loader(db)
                    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
                        print("pipeline_product_unavailable", channel, type(exc).__name__, flush=True)
                        keys = None
                    self.cache[channel] = time.monotonic(), keys
            groups[channel] = keys
            if keys is None:
                warnings.append(("Facebook" if channel == "fb" else "YouTube") +
                                " 产品归属读取失败，暂不参与分产品统计")
        return groups


def product_for(groups, key):
    keys = groups.get(key.partition(":")[0], ())
    if keys is None:
        return ""
    return "mobo" if key in keys else "dramawave"


def split_cursor(filters):
    token = filters.get("cursor")
    if not token:
        return filters, None
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii")).decode("ascii")
        if ":" not in raw:
            return filters, None
        dispatch, promo = (int(n) for n in raw.split(":"))
        if not (0 <= dispatch < 2**63 and 0 <= promo < 2**63):
            raise ValueError()
        return dict(filters, cursor=encode(dispatch) if dispatch else ""), promo or None
    except (TypeError, ValueError, UnicodeError):
        raise DispatchError("monitor_cursor_invalid", status=400) from None


def encode(value):
    return base64.urlsafe_b64encode(str(value).encode()).decode()


def merge_page(result, filters, promo, before):
    """Preserve both descending ID streams; order their heads by creation time.

    A TT promotion ID is much larger than any coordinator ID. One shared numeric
    cursor would put the entire promotion history ahead of all other channels.
    """
    native = result["items"]
    limit = filters.get("limit", 50)
    extra = [row for row in promo if not before or row["id"] < before]
    result["total"] += len(promo)
    if not extra and before is None:
        return
    previous = filters.get("cursor")
    d = int(base64.urlsafe_b64decode(previous).decode()) if previous else 0
    p = before or 0
    items = []
    i = k = 0
    while len(items) < limit and (i < len(native) or k < len(extra)):
        if k < len(extra) and (i == len(native) or extra[k]["created_at"] >= native[i]["created_at"]):
            items.append(extra[k])
            p = extra[k]["id"]
            k += 1
        else:
            items.append(native[i])
            d = native[i]["id"]
            i += 1
    more = i < len(native) or k < len(extra) or result["next_cursor"]
    result.update(items=items, next_cursor=encode(f"{d}:{p}") if more else "")


def _date(value):
    if not value:
        return ""
    try:
        return stamp(value)
    except (TypeError, ValueError, DispatchError):
        return ""


def promotion_rows(db, actor, start, end, hour):
    """One confirmed public receipt per publish ID. Preserve unresolved writes."""
    clause, args = "", ()
    if not actor.get("is_admin"):
        user, tenant = actor.get("user_id"), actor.get("tenant_key")
        if not user or not tenant or "tt_promotion_auto" not in (actor.get("allowed_modules") or []):
            return []
        clause = " AND v.template_tenant=? AND v.template_creator_user_id=?"
        args = (str(tenant), str(user))
    sql = """SELECT v.id,v.template_creator_user_id,v.account_username,v.account_display_name,
        v.scheduled_at_utc,v.published_at_utc,v.status,v.privacy_level,v.publish_id,v.unknown_outcome,
        v.error_code,t.created_at,t.updated_at,t.selected_at_utc,t.prepared_at_utc,t.finished_at_utc,
        t.claim_phase,t.publish_attempt_count
        FROM tt_promotion_report_task v JOIN tt_auto_task t ON t.id=v.id
        WHERE (t.status NOT IN ('published','failed','no_candidate','cancelled','skipped')
          OR t.prepared_at_utc>=? OR t.published_at_utc>=? OR t.finished_at_utc>=?)"""
    since = min(start, hour)[:10]
    seen, records = set(), []
    for r in db.execute(sql + clause + " ORDER BY v.id DESC", (since, since, since) + args):
        task = str(r["id"])
        created = _date(r["created_at"])
        scheduled = _date(r["scheduled_at_utc"]) or created
        prepared = _date(r["prepared_at_utc"])
        published = _date(r["published_at_utc"])
        finished = _date(r["finished_at_utc"]) or _date(r["updated_at"])
        state = r["status"]
        common = dict(source_key="tt:promotion:" + task, source_id=task, channel="tt",
                      source_family="promotion", product="dramawave", host_id="", worker_id="",
                      owner_name=str(r["template_creator_user_id"] or ""),
                      account_label=r["account_username"] or r["account_display_name"] or "",
                      created_at=created, updated_at=_date(r["updated_at"]), scheduled_at=scheduled,
                      wait_seconds=None, duration_seconds=None, detail_url="/tt-promotion-auto.html",
                      source_status=state)
        def emit(stage, status, at="", reason=""):
            if at and not min(start, hour) <= at <= end:
                return
            active = status in ("running", "queued", "ready")
            effective = ("executing" if status == "running" else
                         "scheduled" if scheduled > end else "waiting") if active else status
            records.append(dict(common, id=int(task)*2 + int(stage == "publish"), stage=stage,
                                status=status, effective_state=effective, finished_at=at,
                                published_at=at if status == "published" else "",
                                started_at=_date(r["selected_at_utc"]) if stage == "prepare" else "",
                                error_message="", error_code=reason))
        # Order two facts for the same task consistently for cursor pagination.
        if state == "published" and not r["unknown_outcome"] and r["publish_id"] and published:
            if r["privacy_level"] == "PUBLIC_TO_EVERYONE" and r["publish_id"] not in seen:
                emit("publish", "published", published)
                seen.add(r["publish_id"])
        elif state in ("no_candidate", "skipped", "cancelled") and not r["unknown_outcome"]:
            if finished:
                emit("prepare", "closed", finished)
        else:
            phase = "publish" if (prepared or r["publish_attempt_count"] or r["claim_phase"] in
                                    ("publish", "reconcile") or state in
                                    ("publishing", "reconciling", "published", "ready")) else "prepare"
            if r["unknown_outcome"] or state in ("published", "reconciling", "unknown"):
                emit(phase, "unknown", reason=r["error_code"] or "unknown")
            elif state in ("failed", "failed_without_retry"):
                emit(phase, "failed", finished, r["error_code"] or "failed")
            elif state in ("selecting", "preparing", "publishing", "running"):
                emit(phase, "running")
            else:
                emit(phase, "ready" if state == "ready" else "queued")
        if prepared:
            emit("prepare", "completed", prepared)
    return records


def _checkpoint_identity(path):
    # No outstanding side log can be ignored, even if the DB file itself
    # looks unchanged. Detect a checkpoint or file replacement during copy.
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        return None
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def read_promotions(path, actor, start, end, hour):
    # The publisher closes its last handle between batches. On a read-only
    # mount SQLite cannot create fresh WAL/SHM sidecars. Prefer a normal
    # transaction (including live WAL); only copy a stable, checkpointed DB.
    path = Path(path).resolve()
    for attempt in range(2):
        try:
            with reader(path) as db:
                return promotion_rows(db, actor, start, end, hour)
        except sqlite3.OperationalError as exc:
            if "unable to open database file" not in str(exc) or attempt:
                raise
        before = _checkpoint_identity(path)
        if before is None:
            continue
        with tempfile.TemporaryDirectory(prefix="tt-monitor-") as folder:
            frozen = Path(folder) / "snapshot.sqlite3"
            shutil.copyfile(path, frozen)
            if _checkpoint_identity(path) != before or frozen.stat().st_size != before[2]:
                continue
            with reader(frozen) as db:
                return promotion_rows(db, actor, start, end, hour)


def promotions(sources, actor, channels, filters, common, health, start, end, hour):
    if ("tt" not in channels or filters.get("product") == "mobo" or filters.get("host_id")
            or not (actor.get("is_admin") or "tt_promotion_auto" in (actor.get("allowed_modules") or []))):
        return []
    source = dict(channel="tt", family="promotion", state="healthy", collected_at=end, error_code="")
    health.append(source)
    try:
        return read_promotions(sources.paths.get("tt_promotion", PROMOTION), actor, start, end, hour)
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        print("pipeline_promotion_unavailable", type(exc).__name__, flush=True)
        source.update(state="unavailable", collected_at=None, error_code="promotion_unavailable")
        common["stale"] = True
        common["warnings"].append("TikTok 推广库暂不可用，当前仅展示其他来源的记录")
        return []


def promotion_tasks(records, filters, start):
    return [r for r in records if (not r["finished_at"] or r["finished_at"] >= start)
            and all(not filters.get(f) or filters[f] == r[f] for f in ("stage", "status"))]


def include_promotions(result, records, start, end, hour):
    from .queue_states import reason_label
    by = {row["stage"]: row for row in result["channels"] if row["channel"] == "tt"}
    totals = result["totals"]

    def add(target, key):
        if target.get(key) is not None:
            target[key] += 1

    for row in records:
        stage, status = row["stage"], row["status"]
        item = by[stage]
        at = row["finished_at"]
        if status in ("published", "completed"):
            if hour <= at <= end:
                add(item, "throughput_per_hour")
            if start <= at <= end:
                add(item, "completed")
                add(totals, "published" if stage == "publish" else "prepared")
                item["promotion_completed"] = item.get("promotion_completed", 0) + 1
            continue
        if status == "closed" or (at and at < start):
            continue
        add(item, status)
        add(totals, ("preparing" if stage == "prepare" else "publishing") if status == "running" else status)
        if status in ("unknown", "failed"):
            if status == "failed" and stage == "publish":
                add(item, "failed_without_publication")
            when = at or row["scheduled_at"] or row["created_at"]
            if start <= when <= end:
                add(item, "abnormal")
                add(totals, "abnormal")
                code = row["error_code"]
                item["abnormal_reasons"][code] = item["abnormal_reasons"].get(code, 0) + 1
                item.setdefault("reason_labels", {})[code] = reason_label(code)
        else:
            add(item, row["effective_state"])
            add(totals, row["effective_state"])
    for stage, item in by.items():
        ok = item["completed"] or 0
        failures = (item["failed_without_publication"] if stage == "publish" else item["failed"]) or 0
        item["success_rate"] = ok / (ok + failures) if ok + failures else None
