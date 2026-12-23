"""Publisher read path. No model, remote DB, ad state or inventory counter."""

from __future__ import annotations

import asyncio
import json
import random
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from .library import HK, PLATFORMS, language, valid

ROUTE = b"/api/integrations/v2/drama-ad-copies"
WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ad-copy")


def result(item, platform, db, misses, cache):
    from .generator import template

    item = item if isinstance(item, dict) else {}
    cid = item.get("drama_id")
    lang = language(item.get("language")) if isinstance(item.get("language"), str) else ""
    entry = {
        "drama_id": cid if isinstance(cid, str) else "",
        "language": lang,
        "title": "DramaWave",
        "body": "DramaWave",
        "source": "default",
    }
    if not valid(cid, lang):
        return dict(
            entry,
            drama_id=cid if isinstance(cid, str) and cid.isprintable() and len(cid) <= 128 else "",
            language=lang if lang.isprintable() and len(lang) <= 40 else "",
            reason="invalid_item",
        )
    key = cid, lang
    if key not in cache:
        rec = db.execute(
            "SELECT name," + platform + " FROM local_pool WHERE drama_id=? AND language=?", key
        ).fetchone()
        try:
            pairs = json.loads(rec[1]) if rec else []
            if not isinstance(pairs, list):
                pairs = []
        except (ValueError, TypeError, RecursionError):
            pairs = []
        cache[key] = (rec[0] if rec else "", pairs)
    name, pool = cache[key]
    while pool:
        index = random.randrange(len(pool))
        pair = pool[index]
        if not isinstance(pair, dict) or not all(
            isinstance(pair.get(field), str) and pair[field].strip() and pair[field].isprintable()
            for field in ("title", "body")
        ):
            pool.pop(index)
            continue
        return dict(
            entry,
            title=pair["title"],
            body=pair["body"],
            source="ai",
            copy_id=f"1479-{cid}-{lang}-{platform}-{index + 1}",
        )
    misses.add(key)
    hint = item.get("drama_name")
    if not name and isinstance(hint, str) and hint.isprintable() and len(hint) <= 200:
        name = hint.strip()
    if name:
        pair = template(name, lang, platform)
        if pair:
            return dict(
                entry, title=pair["title"], body=pair["body"], source="template", reason="copy_pending"
            )
    return dict(entry, reason="no_ready_copy")


def select(raw, path=None):
    try:
        data = json.loads(bytes(raw).decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        return 400, {"error": "invalid_json"}
    if (
        not isinstance(data, dict)
        or type(data.get("product_id")) is not int
        or data.get("product_id") != 1479
    ):
        return 400, {"error": "unsupported_product"}
    platform = data.get("platform")
    if platform not in PLATFORMS:
        return 400, {"error": "unsupported_platform"}
    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        return 400, {"error": "items_must_be_1_to_100"}
    task = data.get("external_task_id")
    if task is not None and (
        not isinstance(task, str) or not 1 <= len(task) <= 128 or not task.isprintable()
    ):
        return 400, {"error": "invalid_external_task_id"}
    cache, misses = {}, set()
    path = path or HK
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.05)) as db:
        rows = [result(item, platform, db, misses, cache) for item in items]
        if misses:
            try:
                with db:
                    db.executemany(
                        "INSERT OR IGNORE INTO misses VALUES(?,?,?)",
                        ((cid, lang, int(time.time())) for cid, lang in misses),
                    )
            except sqlite3.Error as exc:
                print("drama_copy_background_hint_failure", type(exc).__name__, flush=True)
    response = {"results": rows}
    if task is not None:
        response["external_task_id"] = task
    return 200, response


async def submit(raw, deadline):
    try:
        return await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(WORKERS, select, raw),
            timeout=max(0.001, deadline - time.monotonic()),
        )
    except Exception as exc:
        print("drama_copy_unavailable", type(exc).__name__, flush=True)
        return 503, {"error": "ad_copy_unavailable"}
