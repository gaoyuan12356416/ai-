"""Short-lived, session-owner scoped handles for official material downloads."""
from collections import OrderedDict
import secrets
import threading
import time
from urllib.parse import urlsplit

import requests

from .insights import Download
from .provider import ProviderError


_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
          "video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm"}


class Materials:
    def __init__(self):
        self.items = OrderedDict()
        self.lock = threading.Lock()

    def expose(self, owner, story, rows):
        result = []
        for item in rows:
            row = dict(item)
            result.append(row)
            url = row.get("materialUrl") or ""
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc.lower() not in ("cover.netshort.com", "video.netshort.com"):
                continue
            key = secrets.token_urlsafe(24)
            with self.lock:
                self.items[key] = (owner, str(story), url, time.monotonic()+900)
                while len(self.items) > 4096:
                    self.items.popitem(last=False)
            row["downloadKey"] = key
        return result

    def open(self, owner, key, store):
        with self.lock:
            item = self.items.get(key)
        if not item or owner != item[0] or time.monotonic() >= item[3]:
            raise ProviderError("素材下载已失效，请重新打开素材。", code=400)
        _, story, url, _ = item
        record = store.get_story(story)
        if not record or record["status"] != 1:
            raise ProviderError("剧目已下架", code=400)
        try:
            response = requests.get(url, stream=True, allow_redirects=False, timeout=(8, 45),
                                    headers={"Accept-Encoding": "identity"})
        except requests.RequestException:
            raise ProviderError("下载连接失败，请刷新素材后重试") from None
        mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if response.status_code != 200 or mime not in _TYPES:
            response.close()
            raise ProviderError("素材暂不可下载，请尝试使用原地址。")
        length = response.headers.get("Content-Length", "")
        size = int(length) if length.isdigit() and not response.headers.get("Content-Encoding") else None
        clean = "".join(c for c in story if c in "0123456789")[:24]
        return Download(f"netshort-{clean}-{key[:8]}.{_TYPES[mime]}", mime,
                        response.iter_content(128*1024), response.close, size)
