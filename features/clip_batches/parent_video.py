"""Import the exact paid creative under the batch owner. Never substitute episodes."""
import hashlib
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit

from ai_video_editing.runtime import MAX_BYTES, check, Fault
from .sources import code


HOST = "advertising-1306474899.cos.ap-hongkong.myqcloud.com"


def url_for(sources, actor, target):
    mid = target["input_id"]
    check(target["catalog"] == "dramawave" and re.fullmatch("[1-9][0-9]{0,18}", mid),
          "parent", "投放母素材编号无效")
    product = sources.product(actor, 1479)
    check(product["name"] == "Dramawave", "parent", "投放母素材产品已变更", 409)
    rows = sources.cat.query(
        "SELECT HEX(JSON_OBJECT('cid',TRIM(data_source_id),'lang',language,'url',url)) "
        f"FROM {sources.db.database}.ads_custom_source WHERE id={mid} AND product='Dramawave' "
        "AND data_source=6 AND type=2 AND is_delete=0")
    check(len(rows) == 1 and rows[0]["cid"] == target["content_id"]
          and code(rows[0]["lang"]) == target["language"], "parent", "母片已失效或剧目、语言已变化", 409)
    loc = urlsplit(rows[0]["url"] or "")
    check(loc.scheme in ("http", "https") and loc.netloc == HOST and not loc.fragment
          and loc.path.lower().endswith(".mp4"), "parent", "母片存储位置不可用", 409)
    return loc._replace(scheme="https").geturl()


def get_source(rt, sources, actor, private, target):
    import requests
    url = url_for(sources, actor, target)
    mid = target["input_id"]
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=rt.root, prefix="parent-") as tmp:
        dest = Path(tmp) / "original.mp4"
        try:
            with requests.get(url, stream=True, timeout=(8, 60), allow_redirects=False) as response:
                check(response.status_code == 200, "parent_download", "无法读取投放母片", 503)
                size = int(response.headers.get("Content-Length", 0))
                check(0 < size <= MAX_BYTES and shutil.disk_usage(tmp).free > size + 128*1024**2,
                      "parent_size", "母片超出素材容量或媒体盘空间不足", 422)
                with dest.open("wb") as out:
                    for block in response.iter_content(1024**2):
                        check(out.tell()+len(block) <= size, "parent_size", "母片大小发生变化", 503)
                        out.write(block)
                        digest.update(block)
                check(dest.stat().st_size == size, "parent_size", "母片读取不完整", 503)
        except requests.RequestException:
            raise Fault("parent_download", "投放母片下载暂未完成", 503) from None
        asset = rt.import_asset(dest, digest.hexdigest(), f"dw-parent-{mid}.mp4", "dw-ad-"+mid, private)
    return dict(id=asset["id"], sha256=asset["sha256"], mid=mid, duration_ms=asset["duration_ms"],
                source_key=target["key"], location=hashlib.sha256(url.encode()).hexdigest())


def association(rt, sources, actor, private, target, unit):
    ref = target["parent"]
    asset = rt.asset(ref["id"], private)
    url = url_for(sources, actor, target)
    clips = unit["clips"]
    check(target["input_id"] == ref["mid"] and asset["series_code"] == "dw-ad-"+ref["mid"]
          and asset["sha256"] == ref["sha256"] and ref["location"] == hashlib.sha256(url.encode()).hexdigest()
          and all(c["source_id"] == ref["id"] and not c["mute"] for c in clips)
          and len(clips) > 1 and clips[0]["start_ms"] == 0
          # Shot-specific framing splits a continuous span into adjacent
          # pieces. Still require a real internal trim and forbid any replay.
          and all(a["end_ms"] <= b["start_ms"] for a,b in zip(clips, clips[1:]))
          and any(a["end_ms"] < b["start_ms"] for a,b in zip(clips, clips[1:])),
          "parent", "母片归属或重剪顺序与提交时不符", 409)
    return dict(product="dramawave", source_key=ref["source_key"])
