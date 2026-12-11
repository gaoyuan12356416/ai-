"""Authenticated personal media intake and manual publishing routes in the main API."""

import hashlib
import json
import math
import re
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import routes

ROOT = "/api/tt-accounts/manual/"
CDN = "https://socialkit-cdn.yingliang.tech/ads-ai/tt-post-prepared/"
PROMOTION = "/mnt/data-disk/tt-promotion/promotion.sqlite3"
UPLOAD_TMP = Path("/mnt/data-disk/tt-manual-incoming")
MAX_UPLOAD = 1024**3


def problem(message, status=400):
    return routes.ClientError(status, {"error": "manual_request", "message": message})


def personal_catalog(actor, task=None, term=""):
    where = """v.template_id=t.template_id AND v.version=t.template_version
         AND json_extract(v.config_json,'$.creator.tenant_key')=?
         AND json_extract(v.config_json,'$.creator.user_id')=?
         AND t.prepared_duration_sec>0 AND length(t.prepared_output_sha256)=64"""
    sql = (
        """SELECT t.id AS task,t.material_id,t.prepared_output_sha256 AS sha,t.prepared_duration_sec AS seconds,
        t.prepared_media_url AS url,coalesce(nullif(json_extract(t.selection_json,'$.material.material_name'),''),
        t.material_id) AS name FROM tt_auto_task t JOIN tt_auto_template_version v ON """
        + where
    )
    params = [actor["tenant_key"], actor["user_id"]]
    if task is not None:
        sql += " WHERE t.id=?"
        params.append(task)
    else:
        sql += " WHERE (instr(t.material_id,?)>0 OR instr(coalesce(json_extract(t.selection_json,'$.material.material_name'),''),?)>0) ORDER BY t.id DESC LIMIT 100"
        params.extend([term, term])
    with closing(sqlite3.connect("file:" + PROMOTION + "?mode=ro", uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(sql, params).fetchall()
    return [
        dict(row)
        for row in rows
        if re.fullmatch("[a-f0-9]{64}", row["sha"])
        and row["url"] == CDN + row["sha"][:2] + "/" + row["sha"] + ".mp4"
    ]


def probe(path):
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov",
                "-enable_drefs",
                "0",
                "-use_absolute_path",
                "0",
                "-show_entries",
                "format=duration:stream=codec_type,codec_name,duration",
                "-of",
                "json",
                str(path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=40,
            check=True,
        )
        info = json.loads(result.stdout)
        durations = [float(info["format"]["duration"])]
        streams = [s for s in info["streams"] if s.get("codec_type") == "video"]
        if not streams:
            raise ValueError()
        durations.extend(float(s["duration"]) for s in streams if s.get("duration") not in ("N/A", None))
        seconds = max(durations)
        if not all(math.isfinite(v) and v > 0 for v in durations):
            raise ValueError()
        return seconds
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        raise problem("无法读取 MP4 视频及其有效时长。") from None


def ingest(handler, app):
    if (
        handler.headers.get("X-TT-Manual-Upload") != "1"
        or handler.headers.get("Sec-Fetch-Site") == "cross-site"
    ):
        raise problem("请从手动发布页面选择文件。", 403)
    origin = urlsplit(handler.headers.get("Origin", ""))
    if origin.scheme != "https" or origin.netloc.lower() != handler.headers.get("Host", "").lower():
        raise problem("请求来源不匹配。", 403)
    if handler.headers.get("Content-Type", "").split(";")[0] != "video/mp4":
        raise problem("请选择 MP4 视频。", 415)
    size = int(handler.headers.get("Content-Length", "0"))
    if not 0 < size <= MAX_UPLOAD:
        raise problem("单个 MP4 须在 1 GB 以内。", 413)
    name = unquote(handler.headers.get("X-TT-File-Name", ""))[:240].strip()
    if not name or not name.lower().endswith(".mp4"):
        raise problem("请选择有文件名的 MP4 视频。")
    client = app["get_cos_client"]()
    if client is None or app.get("COS_BUCKET") != "ads-ai-1306474899":
        raise problem("视频存储暂不可用。", 503)
    UPLOAD_TMP.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=UPLOAD_TMP) as tmp:
        path = Path(tmp) / "input.mp4"
        remaining = size
        digest = hashlib.sha256()
        with path.open("wb") as out:
            while remaining:
                block = handler.rfile.read(min(1024 * 1024, remaining))
                if not block:
                    raise problem("文件上传中断，请重新选择文件。")
                out.write(block)
                digest.update(block)
                remaining -= len(block)
        seconds = probe(path)
        sha = digest.hexdigest()
        key = "ads-ai/tt-post-prepared/" + sha[:2] + "/" + sha + ".mp4"
        try:
            client.upload_file(
                Bucket=app["COS_BUCKET"], Key=key, LocalFilePath=str(path), ContentType="video/mp4"
            )
        except Exception:
            raise problem("视频存储失败，请重试。", 503) from None
    return {"sha": sha, "seconds": seconds, "name": name}


def dispatch(handler, parsed, app, session, actor):
    action = parsed.path[len(ROOT) :]
    respond = app["json_response"]
    params = parse_qs(parsed.query)
    try:
        payload = {}
        if handler.command == "GET" and action == "catalog":
            if not handler._require_cookie_navigation_item("ttPromotionAuto"):
                return
            rows = personal_catalog(actor, term=params.get("q", [""])[0][:160])
            return respond(
                handler,
                200,
                {"items": [{k: r[k] for k in ("task", "material_id", "name", "seconds")} for r in rows]},
                no_store=True,
            )
        if handler.command == "GET" and action == "detail":
            payload["batch"] = params.get("batch", [""])[0]
        elif handler.command == "GET" and action == "home":
            pass
        elif handler.command == "POST" and action == "upload":
            payload = ingest(handler, app)
            action = "add-media"
        elif handler.command == "POST" and action in ("import", "preview", "submit"):
            if not handler._require_same_origin_json():
                return
            if action == "import" and not handler._require_cookie_navigation_item("ttPromotionAuto"):
                return
            data = handler._read_json()
            if not isinstance(data, dict):
                raise problem("请求格式无效。")
            if action == "import":
                rows = personal_catalog(actor, task=int(data["task"]))
                if not rows:
                    raise problem("该素材不可用或不属于你的模板。", 404)
                payload = rows[0]
                action = "add-media"
            else:
                payload = {
                    k: data[k]
                    for k in ("media", "account", "accounts", "policy", "consent", "request_key")
                    if k in data
                }
                if not isinstance(payload.get("media"), str) or (
                    action == "preview" and not isinstance(payload.get("account"), str)
                ):
                    raise problem("请选择素材和账号。")
        else:
            raise problem("接口不存在。", 404)
        result = routes.call("manual/" + action, {"actor": actor, "data": payload})
        if action == "home":
            result["catalog_allowed"] = (
                app["navigation_item_access"](
                    session, "ttPromotionAuto", app["load_navigation_config"]()
                ).get("allowed")
                is True
            )
            for media in result["media"]:
                media["url"] = CDN + media["sha"][:2] + "/" + media.pop("sha") + ".mp4"
        if action == "submit":
            app["append_audit_log"](session, "tt_manual_confirm", "tt_manual_batch", result["id"], {})
        return respond(handler, 200, result, no_store=True)
    except routes.ClientError as exc:
        return respond(handler, exc.status, exc.payload, no_store=True)
    except (ValueError, TypeError, KeyError):
        return respond(
            handler,
            400,
            {"error": "invalid_request", "message": "选择的账号、素材或参数无效。"},
            no_store=True,
        )
    except (OSError, sqlite3.Error):
        return respond(
            handler, 503, {"error": "unavailable", "message": "暂时无法读取素材，请稍后重试。"}, no_store=True
        )
