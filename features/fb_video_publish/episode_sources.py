"""Resolve exact Dramawave episode resources for manual Excel publishing."""
from concurrent.futures import ThreadPoolExecutor

from features.fb_auto_posts.languages import page_language
from .episode_media import episode_url, video_duration
from .material_identity import is_episode_id, material_id_text


def resolve_selected(source, material_ids, *, need_desc=False, enforce_blacklist=False, moboreels=False):
    from .sources import SourceError, _thumbnail
    try:
        wanted = [material_id_text(mid) for mid in material_ids]
    except (ValueError, TypeError) as exc:
        raise SourceError("invalid_request", str(exc), 400) from None
    if len(wanted) != len(set(wanted)):
        raise SourceError("invalid_request", "素材或剧集ID不可重复", 400)
    numeric = [mid for mid in wanted if not is_episode_id(mid)]
    result = (source.resolve_materials(numeric, need_desc=need_desc, enforce_blacklist=enforce_blacklist,
                                      manual=True, moboreels=moboreels) if numeric else {"items": {}, "errors": {}})
    episodes = [mid for mid in wanted if is_episode_id(mid)]
    if moboreels:
        result["errors"].update({mid: {"code": "episode_product_mismatch", "message": "剧集ID仅支持Dramawave，请核对文案链接模板"} for mid in episodes})
        return result
    records = {}
    for offset in range(0, len(episodes), 100):
        chunk = episodes[offset:offset + 100]
        rows = source.mysql.select(f"""SELECT /*+ MAX_EXECUTION_TIME(8000) */
            CAST(r.id AS CHAR) material_id, r.app_id, r.type, r.content_id,
            COALESCE(r.name,'') drama_name, COALESCE(r.desc,'') drama_description,
            COALESCE(r.language,'') language, r.sub_number, COALESCE(r.sub_name,'') sub_name,
            COALESCE(r.sub_url,'') media_url, COALESCE(r.cover,'') thumbnail_url
            FROM `{source.mysql.schema}`.ads_drama_resource r
            WHERE r.id IN ({','.join('%s' for _ in chunk)}) LIMIT %s""", [*chunk, len(chunk) + 1])
        for row in rows:
            mid = str(row.get("material_id") or "").lower()
            if mid not in chunk or mid in records:
                raise SourceError("material_source_ambiguous", "剧集来源返回重复或非请求ID", 503)
            records[mid] = row

    def resolve(mid):
        row = records.get(mid)
        if row is None:
            return mid, None, {"code": "episode_not_found", "message": "剧集ID不存在，请填写完整的32位剧集资源ID"}
        try:
            if str(row.get("app_id")) != "1479" or str(row.get("type")) != "2":
                return mid, None, {"code": "episode_product_mismatch", "message": "该剧集ID不属于Dramawave视频"}
            number = int(row.get("sub_number") or 0)
            content = str(row.get("content_id") or "").strip()
            if number < 1 or not content or len(content) > 256:
                raise ValueError("invalid episode metadata")
            url = episode_url(row.get("media_url"))
            duration = video_duration(url)
        except Exception:
            return mid, None, {"code": "episode_media_unavailable", "message": "剧集缺少有效视频，或暂未读到视频时长（需在60分钟内），请核对后重试"}
        name = str(row.get("drama_name") or "").strip()
        return mid, {"material_id": mid, "material_name": f"{name or content} · 第{number}集",
                     "content_id": content, "language": page_language(row.get("language")) or "und",
                     "source_app_id": 1479, "source_product": "Dramawave", "source_kind": "episode",
                     "episode_number": number, "media_url": url, "duration_seconds": duration,
                     "thumbnail_url": _thumbnail(row.get("thumbnail_url")), "uploader_id": "0",
                     "material_tag": "", "drama_name": name,
                     "drama_description": str(row.get("drama_description") or "").strip()}, None

    with ThreadPoolExecutor(max_workers=2) as executor:
        for mid, item, error in executor.map(resolve, episodes):
            result["errors" if error else "items"][mid] = error or item
    return result
