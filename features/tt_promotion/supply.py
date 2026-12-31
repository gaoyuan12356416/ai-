"""DramaWave promotion inputs shared between planning and the frozen executor."""
from dataclasses import replace
from urllib.parse import urlsplit

# The strict resolver independently upgrades the same COS object to HTTPS.
# Never send an HTTP URL or manufacture a new host, object key, or signature.
COS = 'advertising-1306474899.cos.ap-hongkong.myqcloud.com'
UNSUPPORTED = 'socialkit-ads-cdn.yingliang.tech'


def video_rows(rows, rejections):
    for row in rows:
        text = str(row.media_url or '').strip()
        try:
            parsed = urlsplit(text)
        except ValueError:
            yield row  # The existing hard gate rejects malformed media.
            continue
        if parsed.hostname == UNSUPPORTED:
            # This origin was rejected by both TT GPU routes. Keep scanning the pool.
            key = 'material_gpu_origin_unsupported'
            rejections[key] = rejections.get(key, 0) + 1
            continue
        if (parsed.scheme == 'http' and parsed.netloc.lower() == COS
                and text.lower().startswith('http://' + COS + '/custom/')
                and not any(c in text for c in ('?', '#', '\\'))
                and not any(c.isspace() or ord(c) < 32 for c in text)):
            row = replace(row, media_url='https:' + text[5:])
        yield row


def select_catalog(select, request):
    """Exact language first. Only the main DramaWave catalog uses pt for pt-br."""
    from features.tt_auto_posts.selector import NoEligibleMaterial
    if str(request.language).strip().lower().replace('_', '-') != 'pt-br':
        return select(request)
    try:
        return select(request)
    except NoEligibleMaterial:
        # Keep account language and tracking unchanged. Strict resolution and both
        # source reads must agree on pt, including revalidation of frozen material.
        return select(replace(request, language='pt'))


def release_language(task):
    language = task.drama_language
    if str(language).lower().replace('_', '-') == 'pt-br':
        snapshot = getattr(task, 'selection', {}) or {}
        if ((snapshot.get('material') or {}).get('language') == 'pt'
                and (snapshot.get('drama') or {}).get('language') == 'pt'):
            return 'pt'
    return language
