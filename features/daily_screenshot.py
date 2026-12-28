"""Daily Popkon/Wowio admission. Actual rendering and ingestion stay in the native API."""
import datetime as dt
import http.client
import io
import os
from contextlib import closing
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from features import cover_material_source as material

BEIJING = dt.timezone(dt.timedelta(hours=8))


def today():
    return dt.datetime.now(BEIJING).date().isoformat()


def native_jobs(db_path, aid):
    # The task DB uses UTC. Failed/in-flight jobs are deliberately included.
    with closing(material.readonly(db_path)) as db:
        return dict(db.execute(
            "SELECT content_id, MAX(date(created_at,'+8 hours')) FROM drama_screenshot_job "
            "WHERE app_id=? GROUP BY content_id", (aid,)))


def previous_work(db_path, root, aid):
    seen = native_jobs(db_path, aid)
    # A job can be removed from the UI after its images have been ingested.
    with closing(material.readonly(root / "upload.sqlite3")) as db:
        for cid, day in db.execute("""
            SELECT json_extract(source_json,'$.content_id'),
                   MIN(date(json_extract(source_json,'$.generated_at'),'+8 hours'))
            FROM uploads WHERE json_extract(source_json,'$.app_id')=?
              AND json_extract(source_json,'$.source_kind')='screenshot'
            GROUP BY 1""", (int(aid),)):
            seen.setdefault(str(cid), day)
    return seen


def source_problem(row):
    import requests
    from PIL import Image
    try:
        material.country_language("", row["language"])
    except ValueError:
        return "unmapped_language"
    try:
        # Both native catalogues use signed URLs on this CDN, including expired
        # links that return HTTP 403. Never write the query string into cron logs.
        parts = urlsplit(row["cover"])
        if parts.scheme != "https" or parts.hostname != "img.popkondramacdn.com" or parts.username or parts.port:
            return "unexpected_cover_origin"
        with requests.get(row["cover"], timeout=(4, 10), allow_redirects=False) as resp:
            if resp.status_code != 200:
                return "cover_http_%s" % resp.status_code
            with Image.open(io.BytesIO(resp.content)) as image:
                image.load()
                if max(image.size) <= 320:
                    return "thumbnail"
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        return "cover_" + type(exc).__name__
    return ""


def order(row, last_slot):
    spend = float(row["spend"])
    try:
        roas = float(row["af_roas0"])
    except (ValueError, TypeError):
        # A missing AF value is not a measured zero. Keep spend eligibility.
        roas = float("-inf")
    if spend >= 1000 and roas >= 45:
        return (0, -spend, -roas, row["content_id"])
    if last_slot and roas > 0:
        # Prefer a meaningful spend sample in the ROAS slot, never a hard floor.
        return (1 if spend >= 50 else 2, -roas, -spend, row["content_id"])
    return (3, -spend, -roas, row["content_id"])


def pick(rows, seen, slots, skipped):
    eligible = {r["content_id"]: r for r in rows if r["content_id"] not in seen}
    thumbnails = {}
    selected = []
    while (eligible or thumbnails) and len(selected) < slots:
        last = len(selected) + 1 == slots
        pool = eligible if eligible else thumbnails
        for row in sorted(pool.values(), key=lambda r: order(r, last)):
            cid = row["content_id"]
            del pool[cid]
            problem = source_problem(row) if pool is eligible else ""
            if problem == "thumbnail":
                thumbnails[cid] = row
                continue
            if problem:
                skipped.append(dict(content_id=cid, reason=problem))
                continue
            rank = order(row, last)[0]
            selected.append(dict(content_id=cid, drama_name=row["drama_name"],
                                 spend=row["spend"], af_roas0=row["af_roas0"],
                                 thumbnail=pool is thumbnails,
                                 reason="both" if rank == 0 else "roas" if rank < 3 else "spend"))
            break
    skipped.extend(dict(content_id=cid, reason="prefer_larger_cover") for cid in thumbnails)
    return selected


def dispatch(db, args, day, item, token, submit):
    aid, cid = args.target_app_id, item["content_id"]
    # Commit the intent before the network call. A lost response or a crashed
    # runner must never turn into another automatic POST on the evening run.
    with db:
        db.execute("INSERT INTO submissions VALUES(?,?,?,'unknown','')", (aid, cid, day))
    try:
        code, data = submit(args.api_url, token, aid, cid, args.timeout)
    except (OSError, ValueError, http.client.HTTPException):
        return "unknown"
    with db:
        if 200 <= code < 300 and isinstance(data, dict) and data.get("job_id"):
            item["job_id"] = data["job_id"]
            db.execute("UPDATE submissions SET state='accepted',job_id=? WHERE app_id=? AND content_id=?",
                       (data["job_id"], aid, cid))
            return ""
        if code in (400, 401, 403, 404, 422):
            db.execute("DELETE FROM submissions WHERE app_id=? AND content_id=?", (aid, cid))
            return "rejected_http_%s" % code
    return "unknown"


def run_daily(args, fetch, get_token, submit):
    root = Path(os.environ.get("AI_COVER_SOURCE_ROOT", material.ROOT))
    if args.dry_run:
        return run_locked(args, root, fetch, get_token, submit)
    # The cron wrapper serializes scheduled runs. Also serialize direct CLI
    # calls per product so two callers cannot use the same remaining slot.
    with material.file_lock(root / ("daily-" + args.target_app_id + ".lock")):
        return run_locked(args, root, fetch, get_token, submit)


def run_locked(args, root, fetch, get_token, submit):
    aid, day = args.target_app_id, today()
    path = root / "daily-submissions.sqlite3"
    seen = previous_work(args.db_path, root, aid)
    result = dict(product=args.product, target_app_id=aid, date=args.date, quota_day=day,
                  daily_limit=args.daily_limit, mode="dry_run" if args.dry_run else "prod",
                  submitted=[], skipped=[], failed=[], failed_count=0, submitted_count=0)
    if args.dry_run:
        db = material.readonly(path) if path.exists() else None
    else:
        db = sqlite3.connect(str(path), timeout=15)
        db.execute("""CREATE TABLE IF NOT EXISTS submissions(
            app_id TEXT, content_id TEXT, day TEXT, state TEXT, job_id TEXT,
            PRIMARY KEY(app_id,content_id))""")
    try:
        if db is not None:
            for cid, created, state in db.execute(
                    "SELECT content_id,day,state FROM submissions WHERE app_id=?", (aid,)):
                if state == "unknown" and cid not in seen:
                    result.setdefault("unresolved_ids", []).append(cid)
                seen.setdefault(cid, created)
        used = sum(d == day for d in seen.values())
        slots = max(0, args.daily_limit - used)
        result.update(today_used=used, remaining_before=slots, selected_count=0)
        if not slots:
            return dict(result, reason="daily_limit_reached")
        rows = fetch(args)
        result["candidate_count"] = len(rows)
        result["skipped_existing_count"] = sum(r["content_id"] in seen for r in rows)
        selected = pick(rows, seen, slots, result["skipped"])
        result["selected_count"] = len(selected)
        if args.dry_run:
            result["preview"] = selected
            return result
        if not selected:
            return dict(result, reason="no_eligible_cover")
        token = get_token()
        if not token:
            raise RuntimeError("missing screenshot API token")
        for item in selected:
            if today() != day:
                result["failed"].append(dict(item, error="day_changed"))
                break
            # Manual tasks may have arrived while we were fetching the covers.
            seen.update(native_jobs(args.db_path, aid))
            if sum(d == day for d in seen.values()) >= args.daily_limit:
                break
            if item["content_id"] in seen:
                result["skipped"].append(dict(content_id=item["content_id"], reason="already_created"))
                continue
            error = dispatch(db, args, day, item, token, submit)
            if not error or error == "unknown":
                seen[item["content_id"]] = day
            if error:
                result["failed"].append(dict(item, error=error))
            else:
                result["submitted"].append(item)
        result.update(submitted_count=len(result["submitted"]), failed_count=len(result["failed"]))
        return result
    finally:
        if db is not None:
            db.close()
