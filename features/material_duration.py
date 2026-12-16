"""Trusted, on-host material measurements. Never replace a positive catalog value."""
import hashlib
import json
import math
import re
import socket
import threading
import time
from urllib.parse import urlsplit

SOCKET = "/run/social-material-duration/lookup.sock"
_LOCK = threading.Lock()
_MISS = {}
# A short negative guard only throttles probes. Always check the catalog and
# the durable store first, so new QA evidence takes effect immediately.
_MAX_BATCH = 200


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def missing(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    try:
        return not isinstance(value, bool) and float(value) == 0
    except (TypeError, ValueError, OverflowError):
        return False


def key(mid, url):
    mid, url = str(mid), str(url or "").strip()
    if not re.fullmatch("[1-9][0-9]{0,30}", mid) or len(url) > 4096:
        return None
    try:
        u = urlsplit(url)
        if (u.scheme not in ("http", "https") or not u.hostname or u.username is not None
                or u.password is not None or u.fragment):
            return None
    except ValueError:
        return None
    # Keep the original DB URL, never its signed redirects or presentation URL.
    return mid, hashlib.sha256(url.encode("utf-8")).hexdigest()


def request(payload):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
            stream.settimeout(1.2)
            stream.connect(SOCKET)
            stream.sendall(json.dumps(payload, separators=(",", ":")).encode() + b"\n")
            with stream.makefile("rb") as f:
                response = json.loads(f.readline(65537))
        return response if isinstance(response, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def remember(mid, url, seconds, *, sha="", receipt=""):
    identity = key(mid, url)
    n = number(seconds)
    if not identity or not n:
        return False
    response = request(dict(action="save", key=identity, seconds=n, sha=sha, receipt=str(receipt)))
    return response.get("saved") is True


def lookup(mid, url, *, sha="", receipt=""):
    identity = key(mid, url)
    if not identity:
        return None
    result = request(dict(action="lookup", key=identity))
    if sha and (result.get("sha") != sha or result.get("receipt") != str(receipt)):
        return None
    return number(result.get("seconds"))


def effective(mid, url, official, *, sha="", receipt=""):
    if not missing(official):
        return number(official)
    return lookup(mid, url, sha=sha, receipt=receipt)


def probe_once(mid, url, probe):
    """Use only a publisher's existing verified media reader, never a user-supplied duration."""
    identity = key(mid, url)
    if identity is None:
        return None
    duration = lookup(mid, url)
    if duration:
        return duration
    with _LOCK:
        clock = time.monotonic()
        if _MISS.get(identity, 0) > clock:
            return None
        if len(_MISS) >= 2048:
            _MISS.clear()
        _MISS[identity] = clock + 120
    try:
        n = number(probe(url))
    except Exception:
        return None
    if n:
        remember(mid, url, n)
        with _LOCK:
            _MISS.pop(identity, None)
    return n


def cached_rows(rows, *, mid="material_id", url="media_url", duration="video_duration"):
    """Fill only absent or zero durations. No network media access during catalog scans."""
    rows = list(rows)
    pending = []
    for i, row in enumerate(rows):
        if missing(row.get(duration)):
            identity = key(row.get(mid), row.get(url))
            if identity:
                pending.append((i, identity))
    filled = list(rows)
    for start in range(0, len(pending), _MAX_BATCH):
        subset = pending[start:start+_MAX_BATCH]
        response = request(dict(action="many", keys=[k for _, k in subset]))
        values = response.get("values")
        if not isinstance(values, list) or len(values) != len(subset):
            continue
        for (i, _), value in zip(subset, values):
            if number(value):
                filled[i] = dict(filled[i], **{duration: value})
    return filled
