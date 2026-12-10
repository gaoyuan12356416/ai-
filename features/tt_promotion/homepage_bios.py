"""Hourly snapshots of public TikTok bios, website links and follower counts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import logging
import re
import sqlite3
from urllib.parse import urljoin, urlsplit

import requests

from . import channels
from .profiles import _snapshot, _write_snapshot

FILENAME = "homepage-bios.json"
HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com",
         "vt.tiktok.com", "open-api.tiktok.com"}
HANDLE = re.compile(r"[A-Za-z0-9._]+")
STATE = re.compile(r'<script\b[^>]*\bid="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', re.S)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def web_url(value):
    if not isinstance(value, str) or not value or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme in ("http", "https") and bool(url.hostname) and url.username is None and url.password is None
    except ValueError:
        return False


def tiktok_url(value):
    return web_url(value) and value.startswith("https://") and urlsplit(value).netloc.lower() in HOSTS


def source(account, binding):
    link = (account.get("account_link") or "").strip()
    if tiktok_url(link):
        return link
    handle = ((binding or {}).get("username") or "").lstrip("@")
    if binding and binding.get("backend_authorized") and HANDLE.fullmatch(handle):
        return "https://www.tiktok.com/@" + handle
    return ""


def follower_measurement(info):
    # statsV2 carries the exact count; stats can contain a rounded count.
    for key in ("statsV2", "stats"):
        stats = info.get(key)
        value = stats.get("followerCount") if isinstance(stats, dict) else None
        if type(value) is int and value >= 0:
            return value, key
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            try:
                return int(value), key
            except ValueError:
                continue
    return None, None


def public_fields(detail, handle):
    code = detail.get("statusCode")
    if code in (10202, 10221):
        return {"status": "unavailable"}
    info = detail.get("userInfo") or {}
    user = info.get("user") or {}
    if str(user.get("uniqueId") or "").lower() != handle.lower():
        raise ValueError("profile identity not confirmed")
    if code not in (0, 10222):
        raise ValueError("profile unavailable")
    bio = user.get("signature")
    private = code == 10222 or user.get("privateAccount") is True
    if not isinstance(bio, str) and not private:
        raise ValueError("profile text missing")
    link = (user.get("bioLink") or {}).get("link")
    followers, followers_source = follower_measurement(info)
    return {"status": "private" if private else "ok", "username": user["uniqueId"], "text": bio or "",
            "link": link if web_url(link) else "", "followers": followers, "followers_source": followers_source}


def fetch(url):
    with requests.Session() as session:
        session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        for _ in range(6):
            if not tiktok_url(url):
                raise ValueError("unexpected profile redirect")
            match = re.fullmatch(r"/@([A-Za-z0-9._]+)/?", urlsplit(url).path)
            if match:
                url = "https://www.tiktok.com/@" + match[1]
            with session.get(url, allow_redirects=False, stream=True, timeout=(4, 10)) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                if not match:
                    raise ValueError("profile link did not resolve")
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > 4 * 1024 * 1024:
                        raise ValueError("unexpected profile page size")
                state = STATE.search(data.decode("utf-8"))
                if not state:
                    raise ValueError("profile response incomplete")
                detail = json.loads(state[1])["__DEFAULT_SCOPE__"]["webapp.user-detail"]
                return public_fields(detail, match[1])
    raise ValueError("profile redirect limit reached")


def snapshot(path):
    try:
        return _snapshot(path.parent, FILENAME) or {}
    except (ValueError, OSError):
        logging.getLogger(__name__).warning("Cannot read public profile snapshot")
        return {}


def save_results(path, results, previous=None):
    # Both writers share this short transaction. Network I/O happens before it.
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = dict(snapshot(path))
        if previous is not None:
            # Binding can complete just after the hourly job enumerates members.
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            for url in previous.keys() - results.keys():
                if previous[url].get("on_authorization") and previous[url].get("checked_at", "") >= cutoff:
                    continue
                if current.get(url) == previous[url]:
                    current.pop(url, None)
        for url, result in results.items():
            saved = current.get(url, {})
            if saved.get("checked_at", "") > result.get("checked_at", ""):
                continue
            current[url] = result
        _write_snapshot(path.parent, FILENAME, current)


def channel_profile(bios, url, authorization):
    saved = bios.get(url) or {}
    username = (authorization or {}).get("username") or ""
    direct = bios.get("https://www.tiktok.com/@" + username.lower()) or {}
    if (username and str(direct.get("username", "")).casefold() == username.casefold()
            and direct.get("checked_at", "") > saved.get("checked_at", "")):
        return direct
    return saved


def refresh_authorized(path, username):
    if not isinstance(username, str) or not HANDLE.fullmatch(username):
        return
    url = "https://www.tiktok.com/@" + username.lower()
    try:
        observed = datetime.now(timezone.utc).isoformat()
        result = fetch(url)
        if (str(result.get("username") or "").casefold() != username.casefold()
                or result.get("followers") is None):
            raise ValueError("profile has no confirmed follower count")
        save_results(path, {url: dict(result, checked_at=observed, on_authorization=True)})
    except (requests.RequestException, ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning("TT authorization followers deferred for @%s: %s", username, type(exc).__name__)


def refresh():
    path = channels.promotion_db()
    previous = snapshot(path)
    facts = channels.public_accounts()
    if facts.get("account_source_available") is False:
        raise RuntimeError("channel directory source unavailable")
    accounts = {str(r.get("source_account_id") or r.get("account_id")): r for r in facts["items"]}
    targets = set()
    with closing(channels.readonly(path)) as db:
        for tenant, members in db.execute("SELECT tenant,account_ids_json FROM promotion_channel_directory"):
            bindings = {}
            if channels._table(db, "ttp_backend_binding"):
                bindings = {aid: json.loads(raw) for aid, raw in db.execute(
                    "SELECT channel_id,payload FROM ttp_backend_binding WHERE tenant=?", (tenant,))}
            for aid in map(str, json.loads(members)):
                url = source(accounts.get(aid, {}), bindings.get(aid))
                if url:
                    targets.add(url)

    def check(url):
        try:
            observed = datetime.now(timezone.utc).isoformat()
            result = fetch(url)
            result["checked_at"] = observed
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            logging.getLogger(__name__).warning("Public profile lookup failed: %s", type(exc).__name__)
            result = dict(previous.get(url) or {"status": "unavailable"}, stale=True)
        return url, result

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(pool.map(check, sorted(targets)))
    save_results(path, results, previous)
    print("public profiles: %d targets, %d lookup failures" % (len(results), sum(bool(v.get("stale")) for v in results.values())))


if __name__ == "__main__":
    refresh()
