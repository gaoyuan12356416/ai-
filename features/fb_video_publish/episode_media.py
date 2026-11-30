"""Read bounded MP4 metadata from the exact approved episode URL."""
import math
import re
import struct
import threading
import time
from collections import OrderedDict
from urllib.parse import urlsplit

import requests

HOSTS = {"img.tianmai.cn", "advertising-1306474899.cos.ap-hongkong.myqcloud.com",
         "socialkit-cdn.yingliang.tech", "ads-ai-1306474899.cos.ap-hongkong.myqcloud.com"}
_CACHE = OrderedDict()
_LOCK = threading.Lock()
_SLOTS = threading.BoundedSemaphore(2)


def episode_url(value):
    value = str(value or "").strip()
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.hostname not in HOSTS or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment or len(value) > 4096
            or any(ord(c) < 32 for c in value) or not parsed.path.lower().endswith(".mp4")):
        raise ValueError("invalid episode URL")
    return value


def _boxes(data):
    offset = 0
    while offset < len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, offset + 8)[0]
            header = 16
        if size < header or offset + size > len(data):
            raise ValueError("invalid MP4 box")
        yield kind, data[offset + header:offset + size]
        offset += size


def _duration(moov):
    boxes = list(_boxes(moov))
    if not any(kind == b"hdlr" and len(data) >= 12 and data[8:12] == b"vide"
               for name, trak in boxes if name == b"trak"
               for name, mdia in _boxes(trak) if name == b"mdia"
               for kind, data in _boxes(mdia)):
        raise ValueError("no video track")
    for kind, data in boxes:
        if kind != b"mvhd" or not data:
            continue
        if data[0] == 0:
            scale, ticks = struct.unpack_from(">II", data, 12)
            unknown = 0xffffffff
        elif data[0] == 1:
            scale, ticks = struct.unpack_from(">IQ", data, 20)
            unknown = 0xffffffffffffffff
        else:
            continue
        if scale > 0 and 0 < ticks < unknown:
            return ticks / scale
    raise ValueError("missing duration")


def _probe(url):
    deadline = time.monotonic() + 8
    total, validator, transferred = None, None, 0
    with requests.Session() as session:
        session.trust_env = False

        def read(start, length):
            nonlocal total, validator, transferred
            remaining = deadline - time.monotonic()
            if remaining <= 0 or transferred + length > 12 * 1024 * 1024:
                raise ValueError("metadata budget exceeded")
            headers = {"Range": f"bytes={start}-{start + length - 1}", "Accept-Encoding": "identity"}
            if validator:
                headers["If-Match"] = validator
            with session.get(url, headers=headers, stream=True, allow_redirects=False,
                             timeout=(min(3, remaining), min(5, remaining))) as response:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if response.status_code != 206 or not match:
                    raise ValueError("range unavailable")
                first, last, size = map(int, match.groups())
                etag = response.headers.get("ETag", "")
                if (first != start or last != min(start + length, size) - 1 or not 0 < size <= 2 * 1024**3
                        or total not in (None, size) or not etag or etag.startswith("W/")
                        or validator not in (None, etag)):
                    raise ValueError("unstable episode video")
                total, validator = size, etag
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > length or time.monotonic() >= deadline:
                        raise ValueError("metadata budget exceeded")
                if len(data) != last - first + 1:
                    raise ValueError("incomplete range")
                transferred += len(data)
                return bytes(data)

        offset = 0
        for _ in range(32):
            # Small front metadata often fits in one read; skip the media payload.
            data = read(offset, 65536)
            size, kind = struct.unpack_from(">I4s", data)
            header = 8
            if size == 1:
                size, header = struct.unpack_from(">Q", data, 8)[0], 16
            if size == 0:
                size = total - offset
            if size < header or offset + size > total:
                raise ValueError("invalid MP4 box")
            if kind == b"moov":
                if size > 8 * 1024 * 1024:
                    raise ValueError("metadata too large")
                return _duration(data[header:size] if size <= len(data) else read(offset + header, size - header))
            offset += size
            if offset >= total:
                break
    raise ValueError("missing video metadata")


def video_duration(url):
    url = episode_url(url)
    with _SLOTS:
        with _LOCK:
            old = _CACHE.get(url)
            if old and time.monotonic() - old[0] < 900:
                _CACHE.move_to_end(url)
                return old[1]
        value = _probe(url)
        if not math.isfinite(value) or not 0 < value <= 3600:
            raise ValueError("episode duration must be within 3600 seconds")
        with _LOCK:
            _CACHE[url] = (time.monotonic(), value)
            while len(_CACHE) > 512:
                _CACHE.popitem(last=False)
        return value
