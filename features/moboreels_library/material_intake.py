"""Custom-material delivery for MoboBoost videos. Only submit() writes to the API."""
from contextlib import closing
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import re
import sqlite3

import requests

from .db import Database, DatabaseError, _json_expr, _literal
from .settings import read_env_file


ENDPOINT = "https://aa.yingliangads.com/api/material/source"
PRODUCT = "社媒moboreel"
PRODUCT_ID = 3642
DESIGNER = 248
CATEGORY = "dramawave_post"
# Match the operator-triggered custom-material workflow, including Portuguese.
MARKETS = {
    2: ("zh-tw", "TW"), 3: ("en", "US"), 4: ("es", "ES"), 5: ("pt", "PT"),
    6: ("fr", "FR"), 7: ("ru", "RU"), 8: ("it", "IT"), 9: ("ja", "JP"),
    10: ("ar", "SA"), 11: ("id", "ID"), 12: ("th", "TH"), 13: ("vi", "VN"),
    14: ("ko", "KR"), 15: ("tl", "PH"), 16: ("de", "DE"), 17: ("hi", "IN"),
    18: ("bn", "BD"), 21: ("ms", "MY"), 22: ("tr", "TR"),
}


class IntakeError(RuntimeError):
    """Safe to show in the operator's job details."""


def _positive(value):
    return re.fullmatch(r"[1-9][0-9]{0,19}", str(value or "")) is not None


def _signature(story, language, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
        raise IntakeError("下载文件摘要无效")
    binding = f"moboboost:v1:{PRODUCT_ID}:{story}:{language}:{digest}"
    return hashlib.sha256(binding.encode("utf-8")).hexdigest()


def _filename(name, signature):
    label = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name))
    label = re.sub(r"(?i)\.mp4(?:-\d+)?$", "", label).strip() or "MoboBoost"
    suffix = "_" + signature[:12] + ".mp4"
    # Upstream names can be long Chinese labels. Keep both ends (variant and
    # source number), leaving room for the suffix on UTF-8 filesystems.
    encoded = label.encode("utf-8")
    budget = 255 - len(suffix)
    if len(encoded) > budget:
        label = (encoded[:budget-72-1].decode("utf-8", "ignore") + "_"
                 + encoded[-72:].decode("utf-8", "ignore"))
    return label + suffix


class MaterialIntake:
    def __init__(self, settings, *, env=None, db=None, cos=None, http=None):
        if env is None:
            env = read_env_file(os.environ.get("MOBOREELS_BACKEND_ENV", "/root/drama_material_service/.env"))
            env.update(os.environ)
        self.settings = settings
        self.schema = env.get("ADMIN_MAPPING_MYSQL_DATABASE") or env.get("DRAMA_DB_NAME") or "kunlunads_dev"
        if not re.fullmatch(r"[a-zA-Z0-9_]+", self.schema):
            raise IntakeError("素材目录配置无效")
        if db is None:
            # Keep the drama service's FIFO gate, fixed read port and @@read_only check.
            read_settings = settings
            if env.get("ADMIN_MAPPING_MYSQL_USER") and env.get("ADMIN_MAPPING_MYSQL_PASSWORD"):
                read_settings = replace(settings, db_user=env["ADMIN_MAPPING_MYSQL_USER"],
                                        db_password=env["ADMIN_MAPPING_MYSQL_PASSWORD"])
            db = Database(read_settings)
        self.db, self.cos, self.http = db, cos, http
        self.bucket = env.get("COS_BUCKET", "")
        self.region = env.get("COS_REGION", "")
        self.secret_id = env.get("COS_SECRET_ID", "")
        self.secret_key = env.get("COS_SECRET_KEY", "")
        self.endpoint = env.get("AD_MATERIAL_SOURCE_API_URL") or ENDPOINT
        self.token = env.get("AD_MATERIAL_SOURCE_API_TOKEN", "").strip()

    def _read(self, query):
        try:
            return self.db._read(query + ";")
        except DatabaseError:
            raise IntakeError("素材目录查询失败，请稍后核对") from None

    def initiator(self, actor):
        """Resolve the authenticated clicker, never a supplied email or the Mobo account."""
        key = (actor.get("tenant_key"), actor.get("user_id"))
        if not all(key):
            raise IntakeError("缺少发起人身份")
        try:
            uri = Path(self.settings.job_db_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
                rows = conn.execute("SELECT email FROM drama_admin_user WHERE tenant_key=? AND user_id=? "
                                    "AND status='active' LIMIT 2", key).fetchall()
        except (sqlite3.Error, OSError):
            raise IntakeError("后台人员目录暂不可用") from None
        email = str(rows[0][0] or "").strip().lower() if len(rows) == 1 else ""
        if "@" not in email or len(email) > 255:
            raise IntakeError("发起人账号未启用或缺少唯一邮箱")
        matches = self._read(
            f"SELECT JSON_OBJECT('id',CAST(sub_user_id AS CHAR)) FROM `{self.schema}`.admin_user_group "
            f"WHERE status=0 AND BINARY LOWER(TRIM(email))=BINARY ({_literal(email)}) "
            "AND sub_user_id IS NOT NULL GROUP BY sub_user_id LIMIT 2")
        if len(matches) != 1 or not _positive(matches[0].get("id")):
            raise IntakeError("发起人邮箱未唯一对应素材库有效人员")
        return int(matches[0]["id"])

    def _destination(self, signature):
        if (not re.fullmatch(r"[a-z0-9-]+-[0-9]+", self.bucket) or self.region != "ap-hongkong"
                or not re.fullmatch(r"[0-9a-f]{64}", signature)):
            raise IntakeError("素材库存储配置或内容签名无效")
        key = f"drama-materials/social/moboreels/boost/v1/{signature}.mp4"
        url = f"https://{self.bucket}.cos.{self.region}.myqcloud.com/{key}"
        if len(url) > 255:
            raise IntakeError("素材库存储地址过长")
        return key, url

    def preview_url(self, drama, request):
        """Only play the exact public object recorded for the verified intake."""
        market = MARKETS.get(int(drama['lang_id']))
        if (not market or request.get('language') != market[0] or request.get('app_id') != PRODUCT_ID
                or str(request.get('content_id')) != str(drama['story_id'])):
            return ''
        try:
            _, url = self._destination(str(request.get('content_sign', '')))
        except IntakeError:
            return ''
        return url if request.get('url') == url else ''

    def request(self, drama, initiator, sha256, name):
        story = str(drama.get("story_id") or "")
        try:
            language, country = MARKETS[int(drama.get("lang_id"))]
        except (KeyError, ValueError, TypeError):
            raise IntakeError("当前剧目语种暂未配置素材库国家映射") from None
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", story) or not _positive(initiator):
            raise IntakeError("剧目或发起人身份无效")
        signature = _signature(story, language, sha256)
        _, url = self._destination(signature)
        return dict(app_id=PRODUCT_ID, content_id=story, language=language, country=country,
                    content_sign=signature, name=_filename(name or drama.get("story_name") or story, signature),
                    url=url,
                    category=CATEGORY, user_id=DESIGNER, initiator=int(initiator),
                    remark="MoboBoost 投放素材")

    def _client(self):
        if self.cos is not None:
            return self.cos
        if not self.secret_id or not self.secret_key:
            raise IntakeError("素材库存储未配置")
        from qcloud_cos import CosConfig, CosS3Client
        config = CosConfig(Region=self.region, SecretId=self.secret_id, SecretKey=self.secret_key,
                           Scheme="https", Timeout=120)
        return CosS3Client(config, retry=0)

    def _head(self, client, key, sha256, size):
        try:
            remote = client.head_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            if getattr(exc, "get_status_code", lambda: 0)() == 404:
                return False
            raise
        headers = {str(k).lower(): str(v) for k, v in remote.items()}
        if headers.get("content-length") != str(size) or headers.get("x-cos-meta-sha256") != sha256:
            raise IntakeError("同名存储文件与下载内容不符，已停止覆盖")
        return True

    def _http(self, method, url, **kwargs):
        if self.http is not None:
            return getattr(self.http, method)(url, allow_redirects=False, **kwargs)
        with requests.Session() as session:
            session.trust_env = False
            return getattr(session, method)(url, allow_redirects=False, **kwargs)

    def ensure_file(self, path, req, sha256, size):
        """Copy only to the custom-material destination under its object-level policy."""
        if self.endpoint != ENDPOINT or not self.token:
            raise IntakeError("自定义素材库接口未配置")
        signature = _signature(req["content_id"], req["language"], sha256)
        key, url = self._destination(signature)
        if req["content_sign"] != signature or req["url"] != url or size <= 0:
            raise IntakeError("视频与入库请求不匹配")
        try:
            client = self._client()
            if not self._head(client, key, sha256, size):
                path = Path(path)
                stamp = path.stat()
                if not path.is_file() or stamp.st_size != size:
                    raise IntakeError("待上传文件大小不符")
                digest = hashlib.sha256()
                with path.open("rb") as f:
                    for block in iter(lambda: f.read(2**20), b""):
                        digest.update(block)
                if digest.hexdigest() != sha256:
                    raise IntakeError("待上传文件摘要不符")
                client.upload_file(Bucket=self.bucket, Key=key, LocalFilePath=str(path),
                                   PartSize=16, MAXThread=3, EnableMD5=True, ContentType="video/mp4", ACL="public-read",
                                   Metadata={"x-cos-meta-sha256": sha256})
                after = path.stat()
                if (stamp.st_ino, stamp.st_mtime_ns, size) != (after.st_ino, after.st_mtime_ns, after.st_size):
                    raise IntakeError("上传期间文件发生变化")
                if not self._head(client, key, sha256, size):
                    raise IntakeError("视频上传后未找到对应文件")
            acl = client.get_object_acl(Bucket=self.bucket, Key=key)
            grants = acl.get("AccessControlList", {}).get("Grant", [])
            if isinstance(grants, dict):
                grants = [grants]
            if not any(str(g.get("Grantee", {}).get("Type", "")).lower() == "group"
                       and str(g.get("Grantee", {}).get("URI", "")).rstrip("/").endswith("/AllUsers")
                       and g.get("Permission") in ("READ", "FULL_CONTROL") for g in grants):
                raise IntakeError("素材库视频副本缺少读取权限")
            response = self._http("head", url, timeout=(5, 30))
            if response.status_code != 200 or int(response.headers.get("Content-Length", -1)) != size:
                raise IntakeError("素材库视频地址暂不可读取或大小不符")
        except IntakeError:
            raise
        except Exception:
            # SDK exceptions may contain credentials, signed requests or paths.
            raise IntakeError("视频上传或校验失败，请稍后重试") from None

    def submit(self, req):
        """One attempt only. The caller must durably mark the request unknown first."""
        if self.endpoint != ENDPOINT or not self.token:
            return "failed", "", "素材接口未配置"
        try:
            response = self._http("post", ENDPOINT, json=req, timeout=(5, 60),
                                  headers={"Authorization": "Bearer " + self.token})
            if response.status_code in (401, 403):
                return "failed", "", "素材接口认证失败"
            if not 200 <= response.status_code < 300:
                return "unknown", "", "素材接口响应异常，正在核对原回执"
            data = response.json()
        except (requests.RequestException, ValueError):
            return "unknown", "", "素材接口未返回有效响应，正在核对原回执"
        if isinstance(data, dict):
            code = str(data.get("code"))
            if code == "403":
                return "failed", "", "素材接口限制了该产品入库"
            if code == "-1":
                message = str(data.get("message") or data.get("msg") or "").lower()
                if any(s in message for s in ("已存在", "已经存在", "duplicate")):
                    return "duplicate", "", "接口提示素材已存在，正在核对原入库记录"
                return "failed", "", "素材接口拒绝了入库参数"
            rid = data["data"].get("id") if isinstance(data.get("data"), dict) else None
            if code in ("0", "1", "200", "None") and _positive(rid):
                return "accepted", str(rid), ""
        return "unknown", "", "未收到有效的入库回执，正在核对正式记录"

    def formal(self, req, receipt_id="", *, existing=False):
        """Return (material_id, receipt_id, issue). An empty read never authorizes re-POST."""
        sign = req["content_sign"]
        if not re.fullmatch(r"[0-9a-f]{64}", sign):
            raise IntakeError("入库签名无效")
        fields = ("id", "product", "type", "data_source", "data_source_id", "content_sign", "category",
                  "country", "language", "url", "name", "user_id", "initiator", "is_delete")
        # Hex only: use the column's own collation for the indexed lookup.
        rows = self._read(
            f"SELECT {_json_expr(fields)} FROM `{self.schema}`.ads_custom_source "
            f"WHERE content_sign='{sign}' LIMIT 2")
        if not rows:
            return "", "", ""
        expected = dict(product=PRODUCT, type=2, data_source=6, is_delete=0, data_source_id=req["content_id"],
                        content_sign=req["content_sign"], category=req["category"], user_id=req["user_id"],
                        url=req["url"])
        # A new click can legitimately discover the same file from another operator.
        # A write already submitted by this job must match the frozen attribution exactly.
        if not existing:
            expected.update(name=req["name"], initiator=req["initiator"])
        row = rows[0]
        # The Mobo custom library requires country on the request but can
        # store an empty string. A populated conflicting country is an error.
        if (len(rows) != 1 or not _positive(row.get("id")) or not _positive(row.get("initiator"))
                or any(str(row.get(k)) != str(v) for k, v in expected.items())
                or str(row.get("language")).lower().replace("_", "-") != req["language"]
                or str(row.get("country")).upper() not in ("", req["country"])):
            return "", "", "同签名素材的产品、剧目或归属不符，已停止重复提交"
        mid = str(row["id"])
        if receipt_id and not _positive(receipt_id):
            return "", "", "入库回执编号无效"
        condition = f"id={int(receipt_id)}" if receipt_id else f"source_id={mid} AND source_type=3"
        links = self._read(f"SELECT {_json_expr(('id','source_id','source_type'))} "
                           f"FROM `{self.schema}`.ads_source WHERE {condition} LIMIT 2")
        if (len(links) != 1 or not _positive(links[0].get("id"))
                or str(links[0].get("source_id")) != mid or str(links[0].get("source_type")) != "3"
                or receipt_id and str(links[0]["id"]) != str(receipt_id)):
            return "", "", "正式素材与入库回执尚未唯一匹配"
        return mid, str(links[0]["id"]), ""
