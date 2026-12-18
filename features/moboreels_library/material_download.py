"""Stream one MoboBoost asset to a private, resumable file on the data disk."""
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit

import requests

from .material_provider import RateLimited, retry_after

LOG = logging.getLogger(__name__)


class DownloadError(RuntimeError):
    """Operator-safe error. Never include URLs, headers or subprocess output."""


class _Retry(DownloadError):
    pass


class _Expired(_Retry):
    pass


class TransferInterrupted(DownloadError):
    """Transient transport failure. Keep the verified prefix for a later attempt."""


class _Changed(_Retry):
    pass


def _target(root, item):
    run, asset = item["run"], item["asset"]
    version = [run.get("institution"), run["story_id"], run["lang_id"], asset["id"],
               asset.get("asset_id"), asset.get("guid"), asset.get("name")]
    key = hashlib.sha256(json.dumps(version, ensure_ascii=False).encode()).hexdigest()
    return Path(root) / "downloads" / (key + ".mp4")


def cleanup(root, item):
    path = _target(root, item)
    for file in (path, path.with_suffix(".part"), path.with_suffix(".json"), path.with_suffix(".tmp")):
        file.unlink(missing_ok=True)


def _metadata(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("size"), int) and data["size"] > 0:
            return data
    except (FileNotFoundError, ValueError):
        pass
    return {}


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def _stop(stopping):
    if stopping():
        raise InterruptedError("下载已暂停")


def _digest(path, stopping):
    sha = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            _stop(stopping)
            sha.update(block)
    return sha.hexdigest()


def _probe(path):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
             "-select_streams", "V:0", "-count_packets", "-show_entries",
             "format=duration:stream=codec_name,width,height,nb_read_packets", "-of", "json", str(path)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise DownloadError("视频检查工具不可用或超时，请稍后重试") from None
    try:
        info = json.loads(result.stdout)
        stream = info["streams"][0]
        duration = float(info["format"]["duration"])
        if (not result.returncode and not result.stderr and math.isfinite(duration) and duration > 0
                and stream["codec_name"] not in ("", "unknown", None)
                and min(int(stream[k]) for k in ("width", "height", "nb_read_packets")) > 0):
            return
    except (KeyError, ValueError, TypeError, IndexError):
        pass
    path.unlink(missing_ok=True)
    raise DownloadError("文件不是完整有效的 MP4 视频，请重新下载")


def _url(value):
    try:
        u = urlsplit(value)
        if (u.scheme == "https" and u.netloc.lower() in ("asset-video.cdreader.com", "asset-video.cdreader.com:443")
                and not u.fragment and u.path and not re.search(r"[\x00-\x20\\]", value)):
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise DownloadError("素材地址不属于 MoboBoost 视频服务器")


def _transfer(session, resolve, part, meta, progress, stopping):
    # A signed URL may change on every lookup. Resume against the object itself.
    previous = _metadata(meta)
    pos = part.stat().st_size if part.exists() and previous else 0
    if pos > previous.get("size", 0):
        pos = 0
    if pos and pos == previous["size"]:
        return previous
    start = max(0, pos - 4096)
    headers = {"Accept-Encoding": "identity"}
    if pos:
        headers["Range"] = f"bytes={start}-"
        if previous.get("etag"):
            headers["If-Range"] = previous["etag"]
    url = _url(resolve())
    _stop(stopping)
    with session.get(url, headers=headers, stream=True, allow_redirects=False, timeout=(10, 90)) as response:
        code = response.status_code
        if code in (401, 403, 410):
            raise _Expired("素材下载地址已失效，请重新获取")
        if code == 429:
            delay = max(95, retry_after(response.headers.get("Retry-After")))
            LOG.warning("MoboBoost 429 operation=video_transfer retry_after=%ds", delay)
            raise RateLimited("视频服务器暂时限制传输频率，稍后自动继续", delay)
        if code == 408 or code >= 500:
            raise _Retry("素材下载服务暂不可用，请稍后重试")
        if pos and code in (412, 416):
            raise _Changed("素材版本已变化，请重新下载")
        if code not in (200, 206):
            raise DownloadError(f"素材服务器未返回视频（HTTP {code}）")
        h = response.headers
        if h.get("Content-Encoding", "identity").lower() != "identity":
            raise DownloadError("素材服务器返回了不支持的压缩格式")
        size = h.get("Content-Length", "")
        if not re.fullmatch(r"[1-9][0-9]{0,18}", size):
            raise DownloadError("无法确认素材文件大小")
        size = int(size)
        etag = h.get("ETag", "")
        if not re.fullmatch(r'"[\w.-]{1,128}"', etag):
            etag = ""
        if code == 206:
            total = start + size
            if (h.get("Content-Range") != f"bytes {start}-{total-1}/{total}"
                    or (pos and total != previous["size"])
                    or (pos and previous.get("etag") and etag and etag != previous["etag"])):
                raise _Changed("文件长度或版本变化，请重新下载")
        else:
            # The CDN ignored Range or the validator changed. Never append a 200 response.
            pos, start, total = 0, 0, size
        _stop(stopping)
        data = {"size": total, "etag": etag}
        with part.open("r+b" if pos else "w+b") as output:
            output.seek(start)
            overlap = output.read(pos - start)
            _save(meta, data)
            progress(pos, total)
            last = time.monotonic()
            for block in response.iter_content(16384):
                _stop(stopping)
                if overlap:
                    n = min(len(overlap), len(block))
                    if block[:n] != overlap[:n]:
                        raise _Changed("续传内容与已有文件不符，请重新下载")
                    overlap, block = overlap[n:], block[n:]
                    if not overlap:
                        LOG.info("Resumed verified prefix at byte %d", pos)
                if pos + len(block) > total:
                    raise _Changed("下载内容超出声明的文件大小")
                output.write(block)
                pos += len(block)
                now = time.monotonic()
                if now - last >= 1.5 and pos < total:
                    output.flush()
                    progress(pos, total)
                    last = now
            if pos != total or overlap:
                raise _Retry("素材未下载完整，请稍后继续")
        return data


def download(root, item, resolve, progress, stopping):
    """Return a verified path, SHA-256 and length. Caller cleans up after intake."""
    _stop(stopping)
    path = _target(root, item)
    part, meta = path.with_suffix(".part"), path.with_suffix(".json")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    cached = _metadata(meta)
    if path.is_file():
        if cached.get("size") == path.stat().st_size and _digest(path, stopping) == cached.get("sha256"):
            progress(cached["size"], cached["size"])
            return path, cached["sha256"], cached["size"]
        path.unlink()
    # Reconnecting to the CDN doesn't require asking the account for another
    # signed URL. Keep this link in memory for one file, refreshing on expiry.
    link = None

    def current_url():
        nonlocal link
        if not link:
            link = resolve()
        return link

    with requests.Session() as session:
        session.trust_env = False
        for attempt in range(3):
            _stop(stopping)
            try:
                data = _transfer(session, current_url, part, meta, progress, stopping)
                break
            except _Expired as exc:
                link = None
                reason = str(exc)
            except _Changed as exc:
                part.unlink(missing_ok=True)
                link = None
                reason = str(exc)
            except _Retry as exc:
                reason = str(exc)
            except requests.RequestException as exc:
                LOG.warning("CDN transfer interrupted item=%s attempt=%d type=%s",
                            item.get('id'), attempt + 1, type(exc).__name__)
                reason = "素材传输中断，已保留下载进度"
            if attempt == 2:
                raise TransferInterrupted(reason) from None
            _stop(stopping)
            time.sleep(3 * (attempt + 1))
    _stop(stopping)
    if part.stat().st_size != data["size"]:
        raise DownloadError("下载文件大小与服务器声明不符")
    _probe(part)
    data["sha256"] = _digest(part, stopping)
    _save(meta, data)
    part.replace(path)
    progress(data["size"], data["size"])
    return path, data["sha256"], data["size"]
