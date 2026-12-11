"""TikTok for Developers OAuth and Content Posting API client."""

import math
import re
from urllib.parse import urlencode, urlsplit

import requests


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class InitRejected(Problem):
    """TikTok explicitly rejected the initialization before any upload."""


class TikTok:
    def __init__(self, key, secret, callback):
        self.key = key
        self.secret = secret
        self.callback = callback

    @property
    def ready(self):
        return bool(self.key and self.secret)

    def authorize(self, state):
        if not self.ready:
            raise Problem("TikTok 授权尚未开放。你仍可预览视频和保存文案。", 503)
        fields = {
            "client_key": self.key,
            "scope": "video.publish",
            "response_type": "code",
            "redirect_uri": self.callback,
            "state": state,
            "disable_auto_auth": "1",
        }
        return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode(fields)

    def call(self, path, *, token=None, body=None, form=None):
        try:
            response = requests.post(
                "https://open.tiktokapis.com/v2/" + path,
                headers={"Authorization": "Bearer " + token} if token else {},
                json=body,
                data=form,
                timeout=(5, 20),
                allow_redirects=False,
            )
            data = response.json()
        except (requests.RequestException, ValueError):
            raise Problem("暂时无法确认 TikTok 的响应。请查看发布记录。", 502) from None
        if not isinstance(data, dict):
            raise Problem("TikTok 返回了无效响应。", 502)
        error = data.get("error")
        code = error.get("code") if isinstance(error, dict) else error
        if response.status_code != 200 or (
            code != "ok" if token else code not in (None, "", "ok")
        ):
            label = re.sub(r"[^a-zA-Z0-9_-]", "", str(code or response.status_code))[
                :80
            ]
            if (
                path == "post/publish/video/init/"
                and 400 <= response.status_code < 500
                and code
            ):
                raise InitRejected("TikTok 拒绝初始化：" + label, response.status_code)
            raise Problem(
                "TikTok 返回 " + label, 429 if response.status_code == 429 else 502
            )
        return data.get("data", {}) if token else data

    def grant(self, **fields):
        return self.call(
            "oauth/token/",
            form=dict(fields, client_key=self.key, client_secret=self.secret),
        )

    def creator(self, token):
        data = self.call("post/publish/creator_info/query/", token=token, body={})
        required = (
            "creator_username",
            "creator_nickname",
            "privacy_level_options",
            "max_video_post_duration_sec",
        )
        if (
            not isinstance(data, dict)
            or not all(data.get(k) for k in required)
            or not isinstance(data["privacy_level_options"], list)
            or not all(isinstance(v, str) for v in data["privacy_level_options"])
            or type(data["max_video_post_duration_sec"]) is not int
            or data["max_video_post_duration_sec"] <= 0
            or any(
                type(data.get(k + "_disabled")) is not bool
                for k in ("comment", "duet", "stitch")
            )
        ):
            raise Problem("TikTok 未返回完整的账号发布选项，请重新读取。", 502)
        keys = required + ("comment_disabled", "duet_disabled", "stitch_disabled")
        return {k: data[k] for k in keys}

    def revoke(self, token):
        self.call(
            "oauth/revoke/",
            form={"client_key": self.key, "client_secret": self.secret, "token": token},
        )


def post_settings(info, body, private_only):
    privacy = body.get("privacy")
    if privacy not in info["privacy_level_options"] or (
        private_only and privacy != "SELF_ONLY"
    ):
        raise Problem("请重新读取账号，并选择当前可用的观看范围。")
    duration = body.get("duration")
    if (
        type(duration) not in (int, float)
        or not math.isfinite(duration)
        or not 0 < duration <= info["max_video_post_duration_sec"]
    ):
        raise Problem("视频时长超过该账号当前上限，或无法读取时长。")
    size = body.get("size")
    if type(size) is not int or not 0 < size <= 4_000_000_000:
        raise Problem("请选择 4 GB 以内的视频。")
    if body.get("mime") not in ("video/mp4", "video/quicktime", "video/webm"):
        raise Problem("请选择 MP4、MOV 或 WebM 视频。")
    caption = body.get("caption")
    if (
        not isinstance(caption, str)
        or len(caption.encode("utf-16-le", errors="replace")) > 4400
    ):
        raise Problem("文案过长。")
    if body.get("consent") is not True:
        raise Problem("请确认所选视频、账号、发布设置和音乐使用声明。")
    toggles = ("comment", "duet", "stitch", "commercial", "own", "branded", "aigc")
    if any(type(body.get(k)) is not bool for k in toggles):
        raise Problem("发布设置不完整。")
    if body["commercial"] != (body["own"] or body["branded"]):
        raise Problem("请选择商业内容类型。")
    if body["branded"] and privacy not in (
        "PUBLIC_TO_EVERYONE",
        "MUTUAL_FOLLOW_FRIENDS",
    ):
        raise Problem("品牌合作内容只支持公开或互关好友可见。")
    fields = {
        "title": caption,
        "privacy_level": privacy,
        "brand_organic_toggle": body["own"],
        "brand_content_toggle": body["branded"],
        "is_aigc": body["aigc"],
    }
    for k in ("comment", "duet", "stitch"):
        if body[k] and info[k + "_disabled"]:
            raise Problem("TikTok 已禁用该账号的此项互动。")
        fields["disable_" + k] = not body[k]
    chunk = min(size, 6 * 1024 * 1024)
    return {
        "post_info": fields,
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": size,
            "chunk_size": chunk,
            "total_chunk_count": size // chunk,
        },
    }


def validate_upload_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    upload_host = host == "open-upload.tiktokapis.us" or re.fullmatch(
        r"(?:open-upload|upload)(?:[-.][a-z0-9-]+)*\.tiktokapis\.com", host
    )
    # TikTok supplies the complete signed path. Only send bytes to its upload hosts.
    if (
        parts.scheme != "https"
        or not upload_host
        or parts.username is not None
        or parts.password is not None
        or parts.port not in (443, None)
        or parts.fragment
        or not parts.path.startswith("/")
        or parts.path == "/"
    ):
        safe_host = host if re.fullmatch(r"[a-z0-9.-]{1,160}", host) else "unknown"
        raise Problem("TikTok 返回了无法验证的上传地址（" + safe_host + "）。", 502)
    return url
