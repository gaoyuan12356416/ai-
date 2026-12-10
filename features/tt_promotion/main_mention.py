"""Resolve the opt-in TT caption mention against the publishing actor's channel directory."""

import re
from urllib.parse import urlsplit

from .pub_store import connection

MACRO = "{main_account}"
HANDLE = re.compile(r"[A-Za-z0-9._]+")


def expand(text, target):
    if MACRO not in text:
        return text
    handle = (target or {}).get("username", "")
    if not HANDLE.fullmatch(handle):
        raise ValueError("主号缺少已核验的 TikTok 用户名")

    # Direct Post tokenizes mentions on whitespace, including in CJK captions.
    def mention(match):
        before = " " if match.start() and not text[match.start() - 1].isspace() else ""
        after = " " if match.end() < len(text) and not text[match.end()].isspace() else ""
        return before + "@" + handle + after

    return re.sub(r"@?\{main_account\}", mention, text)


def candidates(channels):
    pool = []
    for ch in channels:
        bio = ch.get("homepage_bio") or {}
        handle = bio.get("username") or ""
        if not ch.get("enabled") or bio.get("status") != "ok" or not HANDLE.fullmatch(handle):
            continue
        profile = ch.get("profile") or {}
        audiences = profile.get("windows", {}).get("all", {}).get("audiences", [])
        tastes = {}
        for audience in audiences:
            if audience.get("matchable"):
                themes = {t["key"]: t.get("share_bp") or 0
                          for t in audience.get("children", []) if t.get("matchable")}
                tastes[audience["key"]] = (audience.get("share_bp") or 0, themes)
        link = urlsplit(bio.get("link") or "")
        watch = link.hostname == "ai.yingliangads.com" and link.path.rstrip("/") in ("/tt", "/tt-code")
        pool.append(dict(account_id=str(ch["account_id"]), username=handle, language=ch.get("drama_language"),
                         link=bool(link.hostname), watch=watch, followers=ch.get("followers") or 0,
                         dramas=profile.get("published_drama_ids") or [], tastes=tastes))
    return pool


def choose(path, tenant, channel, choice, pool, classification):
    cid = choice["content_id"]
    own = (channel.get("homepage_bio") or {}).get("username") or channel.get("backend_username") or ""
    others = [c for c in pool if c["account_id"] != str(channel["account_id"])
              and c["username"].casefold() != own.casefold()]
    if not others:
        return None
    with connection(path) as db:
        bound = db.execute("SELECT account_id FROM ttp_series WHERE tenant=? AND content_id=?", (tenant, cid)).fetchone()
        posted = {r[0] for r in db.execute("""
            SELECT DISTINCT t.account_id FROM tt_auto_task t JOIN ttp_slot s ON s.native_run_id=t.run_id
            JOIN ttp_job j ON j.id=s.job_id WHERE j.tenant=? AND t.content_id=?
            AND t.status='published' AND t.publish_id<>'' AND t.unknown_outcome=0
            AND json_extract(t.account_settings_json,'$.privacy_level')='PUBLIC_TO_EVERYONE'
        """, (tenant, cid))}
    decision = choice.get("decision") or {}
    audience = classification.get("audience") or decision.get("selected_audience")
    themes = classification.get("themes") or [decision.get("selected_theme")]

    def rank(c):
        share, weights = c["tastes"].get(audience, (0, {}))
        theme = max((weights.get(t, 0) for t in themes), default=0)
        return (c["link"], bool(bound and bound[0] == c["account_id"]),
                c["account_id"] in posted or cid in c["dramas"], c["language"] == channel.get("drama_language"),
                theme, share, c["watch"], c["followers"], c["username"].casefold())

    target = max(others, key=rank)
    linked, serial, same_drama, same_lang, theme, audience, *_ = rank(target)
    if serial:
        reason = "同剧连载主号"
    elif same_drama:
        reason = "发布过同剧"
    else:
        language_match = "同语种" if same_lang else "跨语种"
        affinity = "相近题材" if theme else "相近受众" if audience else "频道"
        reason = language_match + affinity
    return dict(account_id=target["account_id"], username=target["username"], reason=reason,
                has_link=linked, watch_link=target["watch"])
