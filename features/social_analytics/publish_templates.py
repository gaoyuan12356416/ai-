"""Publishing groups use frozen source IDs. Names are display metadata only."""
import logging
import sqlite3
from pathlib import Path

from .adapters import snapshot

LABELS = {
    "manual": "手动发布", "material_pool": "素材池", "drama_pool": "短剧池",
    "unknown": "未识别发布模板", "shared": "多模板共用",
    "youtube_auto": "YouTube 自动发布", "system": "系统自动发布",
    "youtube_global_pool": "YouTube 全局素材池",
}

NAMES = {
    "facebook": ("Facebook", "SOCIAL_ANALYTICS_FB_DB_PATH", "/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3", "fb_auto_template"),
    "x": ("X", "SOCIAL_ANALYTICS_X_AUTO_DB_PATH", "/mnt/data-disk/x-auto-post-publisher/x-auto-post.sqlite3", "x_auto_template"),
    "x_tag": ("X 画像", "SOCIAL_ANALYTICS_X_TAG_AUTO_DB_PATH", "/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3", "x_auto_template"),
    "tiktok": ("TikTok", "SOCIAL_ANALYTICS_TT_AUTO_DB_PATH", "/mnt/data-disk/tt-auto-post-publisher/tt-auto-post.sqlite3", "tt_auto_template"),
    "tt_promotion": ("TikTok 推广", "SOCIAL_ANALYTICS_TT_PROMOTION_DB_PATH", "/mnt/data-disk/tt-promotion/promotion.sqlite3", "tt_auto_template"),
}


def category(row):
    kind = row.get("link_type")
    if kind == "manual":
        return "manual"
    if kind in ("pool", "group_pool"):
        return "material_pool"
    if kind == "auto" and row.get("platform") == "youtube":
        return "youtube_auto"
    return "unknown"


def template_row(row):
    if row.get("publish_template_label"):
        return row
    key = row.get("publish_template") or category(row)
    return dict(row, publish_template=key, publish_template_label=LABELS.get(key, key))


def shared_template(rows):
    if not rows:
        return template_row({})
    first = template_row(rows[0])
    if len(rows) > 1 and any(template_row(row)["publish_template"] != first["publish_template"] for row in rows[1:]):
        return dict(first, publish_template="shared", publish_template_label=LABELS["shared"])
    return first


def freeze_labels(catalog, env):
    names = {}
    for source, (_, setting, default, table) in NAMES.items():
        path = env.get(setting) or default
        if not Path(path).is_file():
            continue
        try:
            with snapshot(path) as conn:
                names[source] = dict(conn.execute("SELECT id,name FROM " + table))
        except sqlite3.Error:
            logging.getLogger(__name__).warning("Template names unavailable for %s", source)
    for row in catalog:
        key = row.get("publish_template") or category(row)
        row["publish_template"] = key
        if key in LABELS:
            row["publish_template_label"] = LABELS[key]
        else:
            source, number = key.split(":")
            name = names.get(source, {}).get(int(number)) or ""
            row["publish_template_label"] = ("%s #%s %s" % (NAMES[source][0], number, name)).rstrip()
