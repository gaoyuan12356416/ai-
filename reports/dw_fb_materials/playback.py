"""Read an authorized report video on demand. Signed Meta URLs never leave the server."""
from collections import OrderedDict
import re
import secrets
import threading
import time

import requests

from assets import AssetError, owner, selection
from facebook import Reader
from preview import PreviewError, StopBatch, media_size, preview

# Keep a single rendition for all range requests from the same player.
# A handle identifies a source only; the HTTP layer rechecks membership on every read.
_sources = OrderedDict()
_lock = threading.Lock()
_TTL = 2 * 3600
_MAX_SOURCES = 512


def _prune():
    now = time.monotonic()
    while _sources and next(iter(_sources.values()))[0] <= now:
        _sources.popitem(last=False)


def open_preview(values, actor):
    who = owner(actor)
    _, _, ad, _, expected, *_ = selection(values)
    reader = Reader()
    try:
        reader.login()
        for _, quality, url, _ in preview(ad, expected, reader.token):
            try:
                size = media_size(url)
            except StopBatch:
                raise
            except (PreviewError, requests.RequestException, ValueError):
                continue
            handle = secrets.token_hex(16)
            with _lock:
                _prune()
                _sources[handle] = (time.monotonic()+_TTL, who, url, size)
                if len(_sources) > _MAX_SOURCES:
                    _sources.popitem(last=False)
            return dict(id=handle, quality=quality)
    except StopBatch:
        raise AssetError('Facebook 授权或额度暂不可用，请稍后重试。', 429) from None
    except PreviewError:
        pass
    except (requests.RequestException, ValueError, RuntimeError):
        raise AssetError('暂时无法读取视频，请稍后重试。', 502) from None
    raise AssetError('此广告暂无可核对的视频，可尝试打开 Facebook 广告预览。', 409)


def _bounds(header, size):
    if not header:
        return 0, size-1
    match = re.fullmatch(r'bytes=([0-9]{0,14})-([0-9]{0,14})', header)
    if match:
        start, end = match.groups()
        if start:
            first = int(start)
            last = min(int(end), size-1) if end else size-1
            if first <= last:
                return first, last
        elif end and int(end):
            return max(0, size-int(end)), size-1
    raise AssetError('视频范围无效', 416)


def stream(handler, handle, actor):
    who = owner(actor)
    with _lock:
        _prune()
        record = _sources.get(handle)
    if not record or record[1] != who:
        raise AssetError('请重新打开预览', 404)
    _, _, url, size = record
    requested = handler.headers.get('Range', '')
    first, last = _bounds(requested, size)
    headers = {'Accept-Encoding': 'identity'}
    if requested:
        headers['Range'] = f'bytes={first}-{last}'
    interval = f'bytes {first}-{last}/{size}'
    status = 206 if requested else 200
    length = last-first+1
    if handler.command == 'HEAD':
        return _headers(handler, status, length, interval)
    try:
        with requests.get(url, headers=headers, stream=True, timeout=(6, 30), allow_redirects=False) as src:
            if (src.status_code != status
                    or src.headers.get('Content-Type', '').split(';')[0] != 'video/mp4'
                    or src.headers.get('Content-Length') != str(length)
                    or (requested and src.headers.get('Content-Range') != interval)):
                raise AssetError('视频源已失效，请重新预览', 502)
            _headers(handler, status, length, interval)
            try:
                for chunk in src.iter_content(128 * 1024):
                    handler.wfile.write(chunk)
            except (requests.RequestException, OSError):
                # Headers have already been sent, including the expected length.
                handler.close_connection = True
    except requests.RequestException:
        raise AssetError('视频源暂不可用', 502) from None


def _headers(handler, status, length, interval):
    handler.send_response(status)
    handler.send_header('Content-Type', 'video/mp4')
    handler.send_header('Content-Disposition', 'inline')
    handler.send_header('Content-Length', str(length))
    handler.send_header('Accept-Ranges', 'bytes')
    if status == 206:
        handler.send_header('Content-Range', interval)
    handler.send_header('Cache-Control', 'private, no-store')
    handler.send_header('Vary', 'Cookie')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    handler.send_header('Cross-Origin-Resource-Policy', 'same-origin')
    handler.send_header('X-Accel-Buffering', 'no')
    handler.end_headers()
