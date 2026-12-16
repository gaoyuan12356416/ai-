"""Read-only Page-pool, token and X-compatible material source adapters."""

from __future__ import annotations

import json
import random
import re
import subprocess
import time
from functools import cmp_to_key
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, Iterable, List, Mapping, Sequence
from urllib.parse import urlsplit


UTC = timezone.utc


class RepositoryError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 503):
        self.code, self.status = code, status
        super().__init__(message)


@dataclass(frozen=True)
class PageGroup:
    group_id: str
    owner_user_id: str
    group_type: int
    name: str
    app_id: str
    product: str
    total_pages: int
    publishable_pages: int


@dataclass(frozen=True)
class PageTarget:
    group_id: str
    group_ids: tuple[str, ...]
    page_id: str
    owner_user_id: str
    timezone: str
    language: str
    eligible_token_count: int
    page_name: str = ""

    def __post_init__(self):
        # An unset Page language means English. Material/drama language remains
        # strict, and an explicitly supplied invalid Page language is not guessed.
        if not str(self.language or "").strip():
            object.__setattr__(self, "language", "en")


@dataclass(frozen=True)
class PageCredential:
    page_id: str
    fb_user_id: str
    credential_id: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class MaterialCandidate:
    material_id: str
    content_id: str
    media_url: str
    material_name: str
    drama_name: str
    language: str
    duration_seconds: Decimal
    material_spend: Decimal
    material_roas: Decimal | None
    drama_spend: Decimal
    drama_roas: Decimal | None
    resource_type_v2: str
    drama_description: str = ""
    material_tag: str = ""
    deploy_time: int = 0
    social_effect: Mapping = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class CandidateSnapshot:
    candidates: tuple[MaterialCandidate, ...]
    metric_generation_ids: tuple[int, ...]
    metric_dates: tuple[str, ...]
    profile_classifications: Mapping = field(default_factory=dict)
    profile_error: str = ""
    page_percentiles: Any = field(default=None, compare=False, repr=False)


def _decimal(value: Any) -> Decimal:
    try:
        result = Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError):
        raise RepositoryError("fb_auto_source_data_invalid", "素材指标数据无效") from None
    if not result.is_finite() or result < 0:
        raise RepositoryError("fb_auto_source_data_invalid", "素材指标数据无效")
    return result


def _roas(spend: Decimal, revenue: Decimal) -> Decimal | None:
    return None if spend <= 0 else revenue / spend * Decimal("100")


def _https(value: Any) -> str:
    text = str(value or "").strip()
    try:
        parsed = urlsplit(text)
        # Historical rows in this owned COS bucket use HTTP, while the same
        # objects are available over verified TLS. Never fetch via HTTP or
        # upgrade arbitrary hosts, credentials, ports or fragments.
        if (parsed.scheme == "http"
                and parsed.hostname == "advertising-1306474899.cos.ap-hongkong.myqcloud.com"
                and parsed.port is None and parsed.username is None
                and parsed.password is None and parsed.fragment == ""):
            parsed = parsed._replace(scheme="https")
            text = parsed.geturl()
        valid = parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None and parsed.password is None and parsed.fragment == ""
    except ValueError:
        valid = False
    return text if valid else ""


def _description(value: Any) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return ""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if any(ord(char) < 32 for char in text):
        return ""
    return text[:4096].rstrip()


def with_measured_durations(repo, rows, hit):
    """Existing rows are already scoped by source, product and language."""
    from features.material_duration import cached_rows, missing, probe_once
    rows = cached_rows(rows)
    selected = set(map(str, hit.get('material_ids') or ()))
    if not selected:
        return rows
    from .manual_batch import prepare_source_url
    for i, row in enumerate(rows):
        mid = str(row.get('material_id') or '')
        if mid in selected and missing(row.get('video_duration')):
            n = probe_once(mid, row.get('media_url'),
                           lambda u: repo.duration_probe(prepare_source_url(u)))
            if n:
                rows[i] = dict(row, video_duration=n)
    return rows


def _probe_exact_material_duration(source_url: str) -> Decimal:
    """Bounded read-only metadata probe; the caller first validates the owned COS URL."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-rw_timeout", "10000000", "-show_entries", "format=duration",
             "-of", "json", source_url], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RepositoryError("fb_auto_material_probe_failed", "素材库缺少视频时长，媒体时长探测失败或超时，请稍后重试", 503) from None
    if result.returncode != 0 or len(result.stdout) > 8192:
        raise RepositoryError("fb_auto_material_probe_failed", "素材库缺少视频时长，未能读取实际媒体时长", 409)
    try:
        return Decimal(str(json.loads(result.stdout)["format"]["duration"]))
    except (ValueError, TypeError, KeyError, InvalidOperation):
        raise RepositoryError("fb_auto_material_probe_failed", "实际媒体未返回有效视频时长", 409) from None


class ReadOnlyMySQL:
    def __init__(self, connection_factory: Callable[[], Any], schema: str = "kunlunads_dev", blacklist_schema: str = "ads_setting"):
        if not callable(connection_factory) or not re.fullmatch(r"[A-Za-z0-9_]+", schema) or not re.fullmatch(r"[A-Za-z0-9_]+", blacklist_schema):
            raise ValueError("invalid MySQL repository configuration")
        self.connection_factory, self.schema, self.blacklist_schema = connection_factory, schema, blacklist_schema

    def select(self, sql: str, params: Sequence[Any]) -> List[Dict[str, Any]]:
        if not re.match(r"(?is)^\s*SELECT\b", str(sql or "")):
            raise RepositoryError("fb_auto_read_only_query_denied", "只读仓库拒绝了非SELECT语句", 500)
        connection = cursor = None
        try:
            connection = self.connection_factory()
            try:
                import pymysql
                cursor = connection.cursor(pymysql.cursors.DictCursor)
            except (ImportError, TypeError):
                cursor = connection.cursor()
            cursor.execute(sql, tuple(params))
            rows = cursor.fetchall()
            if not all(isinstance(row, Mapping) for row in rows):
                raise RepositoryError("fb_auto_source_data_invalid", "只读数据返回格式无效")
            return [dict(row) for row in rows]
        except RepositoryError:
            raise
        except Exception:
            raise RepositoryError("fb_auto_source_query_failed", "Page或素材只读查询失败") from None
        finally:
            for value in (cursor, connection):
                close = getattr(value, "close", None)
                if callable(close):
                    close()

    def iter_select(self, sql: str, params: Sequence[Any], *, batch_size: int = 1000):
        """Server-side bounded read used only by exact one-day metric refresh."""
        if not re.match(r"(?is)^\s*SELECT\b", str(sql or "")) or not 1 <= int(batch_size) <= 5000:
            raise RepositoryError("fb_auto_read_only_query_denied", "只读仓库拒绝了无效查询", 500)
        connection = cursor = None
        try:
            connection = self.connection_factory()
            try:
                import pymysql
                cursor = connection.cursor(pymysql.cursors.SSDictCursor)
            except (ImportError, TypeError):
                cursor = connection.cursor()
            cursor.execute(sql, tuple(params))
            fetchmany = getattr(cursor, "fetchmany", None)
            while callable(fetchmany):
                batch = fetchmany(batch_size)
                if not batch:
                    return
                for row in batch:
                    if not isinstance(row, Mapping):
                        raise RepositoryError("fb_auto_source_data_invalid", "只读数据返回格式无效")
                    yield dict(row)
            for row in cursor.fetchall():
                if not isinstance(row, Mapping):
                    raise RepositoryError("fb_auto_source_data_invalid", "只读数据返回格式无效")
                yield dict(row)
        except RepositoryError:
            raise
        except Exception:
            raise RepositoryError("fb_auto_metric_source_query_failed", "单日指标只读查询失败") from None
        finally:
            for value in (cursor, connection):
                close = getattr(value, "close", None)
                if callable(close):
                    close()


class PagePoolRepository:
    def __init__(self, mysql: ReadOnlyMySQL):
        self.mysql = mysql

    def visible_group_ids(self, group_ids: Sequence[str], *, is_admin: bool, owner_user_id: str) -> set[str]:
        """Fresh save-time scope check; do not count Pages or read credentials."""
        ids = list(dict.fromkeys(str(item) for item in group_ids))
        if not ids or any(not re.fullmatch(r"[1-9][0-9]{0,30}", item) for item in ids):
            raise RepositoryError("invalid_request", "Page池ID无效", 400)
        if not is_admin and not re.fullmatch(r"[1-9][0-9]{0,30}", owner_user_id):
            raise RepositoryError("fb_auto_owner_mapping_missing", "当前账号未唯一映射到Page池负责人", 403)
        owner_sql = "" if is_admin else " AND CAST(g.user_id AS CHAR)=%s"
        params = ids + ([] if is_admin else [owner_user_id])
        rows = self.mysql.select(f"""
            SELECT CAST(g.id AS CHAR) AS group_id
              FROM `{self.mysql.schema}`.ads_facebook_page_group g
             WHERE g.is_delete=0 AND g.type IN (0,1)
               AND g.id IN ({','.join('%s' for _ in ids)}){owner_sql}
        """, params)
        return {str(row["group_id"]) for row in rows}

    def list_groups(self, *, is_admin: bool, owner_user_id: str) -> List[PageGroup]:
        owner_sql, params = ("", []) if is_admin else (" AND CAST(g.user_id AS CHAR)=%s", [owner_user_id])
        if not is_admin and not re.fullmatch(r"[1-9][0-9]{0,30}", owner_user_id):
            raise RepositoryError("fb_auto_owner_mapping_missing", "当前账号未唯一映射到Page池负责人", 403)
        sql = f"""
            SELECT CAST(g.id AS CHAR) AS group_id,
                   CAST(g.user_id AS CHAR) AS owner_user_id,g.type AS group_type,
                   COALESCE(g.name,'') AS group_name,CAST(g.app_id AS CHAR) AS app_id,
                   COALESCE(a.name,'') AS product,
                   COUNT(DISTINCT i.page_id) AS total_pages,
                   COUNT(DISTINCT CASE WHEN EXISTS (
                       SELECT 1 FROM `{self.mysql.schema}`.ads_facebook_page_post p
                        WHERE p.page_id=i.page_id AND p.status<>1
                          AND TRIM(p.page_access_token)<>''
                   ) THEN i.page_id END) AS publishable_pages
              FROM `{self.mysql.schema}`.ads_facebook_page_group g
              LEFT JOIN `{self.mysql.schema}`.ads_apps_setting a ON a.id=g.app_id
              LEFT JOIN `{self.mysql.schema}`.ads_facebook_page_group_ins i
                ON i.group_id=g.id AND i.deleted_at=0 AND TRIM(i.page_id)<>''
             WHERE g.is_delete=0 AND g.type IN (0,1){owner_sql}
             GROUP BY g.id,g.user_id,g.type,g.name,g.app_id,a.name ORDER BY g.id
        """
        return [PageGroup(str(r.get("group_id") or ""), str(r.get("owner_user_id") or ""), int(r.get("group_type") or 0), str(r.get("group_name") or "")[:200], str(r.get("app_id") or ""), str(r.get("product") or "")[:128], int(r.get("total_pages") or 0), int(r.get("publishable_pages") or 0)) for r in self.mysql.select(sql, params)]

    def list_pages(self, group_ids: Sequence[str], *, is_admin: bool, owner_user_id: str) -> List[PageTarget]:
        ids = list(dict.fromkeys(str(item) for item in group_ids))
        if not ids or any(not re.fullmatch(r"[1-9][0-9]{0,30}", item) for item in ids):
            raise RepositoryError("invalid_request", "Page池ID无效", 400)
        if not is_admin and not re.fullmatch(r"[1-9][0-9]{0,30}", owner_user_id):
            raise RepositoryError("fb_auto_owner_mapping_missing", "当前账号未唯一映射到Page池负责人", 403)
        placeholders = ",".join("%s" for _ in ids)
        owner_sql = "" if is_admin else " AND CAST(g.user_id AS CHAR)=%s"
        params: List[Any] = list(ids) + ([] if is_admin else [owner_user_id])
        sql = f"""
            SELECT CAST(g.id AS CHAR) AS group_id,CAST(g.user_id AS CHAR) AS owner_user_id,
                   CAST(i.page_id AS CHAR) AS page_id,COALESCE(i.timezone,'') AS timezone,
                   LOWER(TRIM(COALESCE(i.language,''))) AS language,
                   COALESCE((SELECT MAX(TRIM(pn.page_name)) FROM `{self.mysql.schema}`.ads_facebook_page_post pn
                              WHERE pn.page_id=i.page_id AND pn.status<>1
                                AND TRIM(pn.page_access_token)<>'' AND TRIM(COALESCE(pn.page_name,''))<>''),'') AS page_name,
                   (SELECT COUNT(*) FROM `{self.mysql.schema}`.ads_facebook_page_post p
                     WHERE p.page_id=i.page_id AND p.status<>1 AND TRIM(p.page_access_token)<>'') AS eligible_token_count
              FROM `{self.mysql.schema}`.ads_facebook_page_group g
              JOIN `{self.mysql.schema}`.ads_facebook_page_group_ins i ON i.group_id=g.id
             WHERE g.is_delete=0 AND g.type IN (0,1) AND i.deleted_at=0 AND TRIM(i.page_id)<>''
               AND CAST(g.id AS CHAR) IN ({placeholders}){owner_sql}
             ORDER BY g.id,i.page_id
        """
        rows = self.mysql.select(sql, params)
        grouped: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            page_id = str(row.get("page_id") or "").strip()
            if not page_id:
                continue
            group_id = str(row.get("group_id") or "")
            item = grouped.setdefault(page_id, {"group_ids": [], "owner_user_id": str(row.get("owner_user_id") or ""), "timezone": str(row.get("timezone") or "")[:64], "language": str(row.get("language") or "")[:32], "tokens": int(row.get("eligible_token_count") or 0), "page_name": str(row.get("page_name") or page_id).strip()[:255]})
            if group_id not in item["group_ids"]:
                item["group_ids"].append(group_id)
        return [PageTarget(sorted(item["group_ids"], key=int)[0], tuple(sorted(item["group_ids"], key=int)), page_id, item["owner_user_id"], item["timezone"], item["language"], item["tokens"], item["page_name"]) for page_id, item in sorted(grouped.items())]

    def legacy_conflicts(self, group_ids: Sequence[str]) -> List[Dict[str, str]]:
        """Compatibility hook: external legacy queues do not reserve these Pages.

        Activation and planning share this policy. Real publication exclusion,
        material dedupe, leases and unknown outcomes remain in the native ledger.
        """
        return []

    @staticmethod
    def _credential_owner(owner_user_id):
        if isinstance(owner_user_id, bool) or not re.fullmatch(r"[1-9][0-9]{0,30}", str(owner_user_id or "")):
            raise RepositoryError("operator_identity_invalid", "个人授权的操作人身份无效", 409)
        return str(owner_user_id)

    def owner_credential_counts(self, page_ids, owner_user_id) -> Dict[str, int]:
        """Only counts leave preflight; access tokens are read at execution."""
        owner = self._credential_owner(owner_user_id)
        if (not isinstance(page_ids, (list, tuple)) or len(page_ids) > 200
                or any(isinstance(pid, bool) or not re.fullmatch(r"[1-9][0-9]{3,40}", str(pid)) for pid in page_ids)):
            raise RepositoryError("fb_auto_page_id_invalid", "Page ID列表无效", 400)
        wanted = list(dict.fromkeys(str(pid) for pid in page_ids))
        if not wanted:
            return {}
        slots = ",".join("%s" for _ in wanted)
        rows = self.mysql.select(f"""
            SELECT /*+ MAX_EXECUTION_TIME(8000) */ CAST(p.page_id AS CHAR) AS page_id,
                   COUNT(DISTINCT p.page_access_token) AS credential_count
              FROM `{self.mysql.schema}`.ads_facebook_page_post p
              JOIN `{self.mysql.schema}`.ads_facebook_info f
                ON CAST(p.fb_user_id AS BINARY)=CAST(f.facebookUserID AS BINARY)
             WHERE f.user_id=%s AND p.page_id IN ({slots}) AND p.status<>1
               AND TRIM(p.page_access_token)<>'' AND TRIM(p.fb_user_id)<>''
             GROUP BY p.page_id
        """, [owner, *wanted])
        result, seen = dict.fromkeys(wanted, 0), set()
        for row in rows:
            pid, raw_count = str(row.get("page_id") or ""), str(row.get("credential_count"))
            if pid not in result or pid in seen or not re.fullmatch(r"[0-9]{1,9}", raw_count):
                raise RepositoryError("operator_credentials_invalid", "个人授权查询结果无效", 503)
            seen.add(pid)
            result[pid] = int(raw_count)
        return result

    def eligible_credentials(self, page_id: str, *, owner_user_id=None) -> List[PageCredential]:
        # Page authorization status is mutable.  Keep this as a live query on
        # every execute/reconcile call instead of caching the planning snapshot.
        if not re.fullmatch(r"[1-9][0-9]{3,40}", str(page_id or "")):
            raise RepositoryError("fb_auto_page_id_invalid", "Page ID无效", 400)
        owner = self._credential_owner(owner_user_id) if owner_user_id is not None else None
        if owner is None:
            sql = f"""
                SELECT CAST(id AS CHAR) AS credential_id,CAST(page_id AS CHAR) AS page_id,CAST(fb_user_id AS CHAR) AS fb_user_id,page_access_token
                  FROM `{self.mysql.schema}`.ads_facebook_page_post
                 WHERE page_id=%s AND status<>1 AND TRIM(page_access_token)<>''
                 ORDER BY fb_user_id
            """
            rows = self.mysql.select(sql, (str(page_id),))
        else:
            sql = f"""
                SELECT /*+ MAX_EXECUTION_TIME(8000) */ CAST(p.id AS CHAR) AS credential_id,
                       CAST(p.page_id AS CHAR) AS page_id,CAST(p.fb_user_id AS CHAR) AS fb_user_id,
                       CAST(f.user_id AS CHAR) AS credential_owner_id,p.page_access_token
                  FROM `{self.mysql.schema}`.ads_facebook_page_post p
                  JOIN `{self.mysql.schema}`.ads_facebook_info f
                    ON CAST(p.fb_user_id AS BINARY)=CAST(f.facebookUserID AS BINARY)
                 WHERE p.page_id=%s AND f.user_id=%s AND p.status<>1
                   AND TRIM(p.page_access_token)<>'' AND TRIM(p.fb_user_id)<>''
                 ORDER BY p.fb_user_id,p.id
            """
            rows = self.mysql.select(sql, (str(page_id), owner))
        result, seen = [], set()
        for row in rows:
            if owner is not None and (str(row.get("credential_owner_id") or "") != owner
                                      or str(row.get("page_id") or "") != str(page_id)):
                raise RepositoryError("operator_credentials_invalid", "个人授权归属不一致，未使用其他用户授权", 503)
            token = str(row.get("page_access_token") or "")
            user = str(row.get("fb_user_id") or "")
            if token and user and token not in seen:
                seen.add(token)
                result.append(PageCredential(str(page_id), user, str(row.get("credential_id") or ""), token))
        return result


class MaterialRepository:
    """Select video candidates using the current X-auto source semantics."""

    def __init__(self, mysql: ReadOnlyMySQL, metric_store: Any | None = None, *, now_fn: Callable[[], datetime] = lambda: datetime.now(UTC), rng: random.Random | None = None, monotonic_fn: Callable[[], float] = time.monotonic, catalog_deadline_seconds: int = 600, catalog_max_pages: int = 100, metric_prefilter_min_content_ids: int = 100, metric_prefilter_batch_size: int = 200, candidate_limit: int = 5000, duration_probe: Callable[[str], Any] | None = None):
        self.mysql, self.metric_store, self.now_fn, self.rng = mysql, metric_store, now_fn, rng or random.SystemRandom()
        self.monotonic_fn, self.catalog_deadline_seconds, self.catalog_max_pages = monotonic_fn, max(60, int(catalog_deadline_seconds)), max(1, int(catalog_max_pages))
        self.metric_prefilter_min_content_ids = max(1, int(metric_prefilter_min_content_ids))
        self.metric_prefilter_batch_size = max(1, min(int(metric_prefilter_batch_size), 500))
        self.candidate_limit = max(1, min(int(candidate_limit), 5000))
        self.duration_probe = duration_probe or _probe_exact_material_duration

    @staticmethod
    def _in_range(value: Decimal | None, low: Any, high: Any) -> bool:
        if value is None:
            return low is None and high is None
        return (low is None or value >= Decimal(str(low))) and (high is None or value <= Decimal(str(high)))

    @staticmethod
    def _material_language(product: str, material_language: Any, drama_language: Any = "") -> str:
        from .languages import page_language
        # A populated source language remains authoritative, including an
        # invalid value. Only this source product can inherit a missing value.
        value = material_language
        if not str(value or "").strip() and product.casefold() == "dramawavesource":
            value = drama_language
        return page_language(value)

    def exact_material(self, config: Mapping[str, Any], material_id: str, *, allow_future=False) -> MaterialCandidate:
        """Resolve one trusted source ID without automatic ranking or Page language filters."""
        from features.material_products import contains as product_matches
        from .languages import page_language
        from .manual_batch import BatchError, prepare_source_url

        if not re.fullmatch(r"[1-9][0-9]{0,30}", str(material_id)):
            raise RepositoryError("invalid_request", "素材ID必须为正整数", 400)
        rows = self.mysql.select(f"""
            SELECT CAST(s.id AS CHAR) material_id,s.data_source,s.product,s.type,s.is_delete,
                   TRIM(s.data_source_id) content_id,s.url media_url,
                   LOWER(TRIM(s.language)) language,COALESCE(s.name,'') material_name,
                   COALESCE(s.tag_name,'') material_tag,s.video_duration
              FROM `{self.mysql.schema}`.ads_custom_source s WHERE s.id=%s
        """, (str(material_id),))
        if not rows:
            raise RepositoryError("fb_auto_material_not_found", "指定素材ID不存在", 404)
        if len(rows) != 1 or str(rows[0].get("material_id")) != str(material_id):
            raise RepositoryError("fb_auto_source_data_invalid", "指定素材ID返回了不唯一的数据")
        row = rows[0]
        if (str(row.get("type")) != "2" or str(row.get("data_source")) != str(config["material_data_source"])
                or str(row.get("is_delete")) != "0"
                or not product_matches(config, row.get("product"))):
            raise RepositoryError("fb_auto_material_invalid", "指定素材须为所选素材产品下未删除的视频素材", 409)
        content_id = str(row.get("content_id") or "").strip()
        language = page_language(row.get("language"))
        inherit_language = (str(row.get("product") or "").casefold() == "dramawavesource"
                            and not str(row.get("language") or "").strip())
        try:
            duration = Decimal(str(row.get("video_duration") or 0))
        except (InvalidOperation, TypeError, ValueError):
            duration = Decimal(0)
        if not duration.is_finite():
            duration = Decimal(0)
        if not content_id or (not language and not inherit_language):
            raise RepositoryError("fb_auto_material_invalid", "指定素材缺少短剧或语言信息", 409)
        if duration > 3600:
            raise RepositoryError("fb_auto_material_duration_invalid", "指定视频时长超过当前1小时制作上限", 409)
        try:
            source_url = prepare_source_url(row.get("media_url"))
        except (BatchError, ValueError):
            raise RepositoryError("fb_auto_material_url_invalid", "指定素材必须为素材库COS中的有效MP4地址", 409) from None
        dramas = self.mysql.select(f"""
            SELECT d.id,COALESCE(d.name,'') drama_name,LOWER(TRIM(d.language)) language,
                   CAST(d.resource_type_v2 AS CHAR) resource_type_v2,
                   CAST(d.series_code AS CHAR) series_code
              FROM `{self.mysql.schema}`.ads_drama_info d
             WHERE d.app_id=%s AND d.content_id=%s AND d.release_status=1
               AND d.deploy_time>0 AND (%s=1 OR d.deploy_time<=%s) ORDER BY d.id DESC
        """, (str(config["app_id"]), content_id, int(allow_future), int(self.now_fn().timestamp())))
        detail = (dramas[0] if dramas else None) if inherit_language else next(
            (item for item in dramas if page_language(item.get("language")) == language), None)
        if detail is None:
            raise RepositoryError("fb_auto_material_drama_unavailable", "指定素材未匹配到已上架且已到投放时间的短剧", 409)
        language = self._material_language(str(row.get("product") or ""), row.get("language"), detail.get("language"))
        if not language:
            raise RepositoryError("fb_auto_material_invalid", "指定素材及关联短剧缺少有效语言信息", 409)
        blocked = self.mysql.select(f"""
            SELECT b.id FROM `{self.mysql.blacklist_schema}`.ads_facebook_post_blacklist b
             WHERE b.is_delete=0 AND ((b.type=1 AND b.content_id=%s) OR
               (b.type=0 AND EXISTS (SELECT 1 FROM `{self.mysql.schema}`.ads_drama_info d
                  WHERE d.app_id=%s AND d.content_id=%s AND d.series_code=b.content_id))) LIMIT 1
        """, (content_id, str(config["app_id"]), content_id))
        if blocked:
            raise RepositoryError("fb_auto_material_blacklisted", "指定素材对应短剧在Facebook发布黑名单中，未创建运行", 409)
        from features.material_duration import lookup, remember, missing
        if missing(row.get('video_duration')):
            duration = Decimal(str(lookup(material_id, row.get('media_url')) or 0))
        if duration <= 0:
            try:
                duration = Decimal(str(self.duration_probe(source_url)))
                if duration.is_finite() and duration > 0:
                    remember(material_id, row.get('media_url'), duration)
            except RepositoryError:
                raise
            except (OSError, subprocess.TimeoutExpired):
                raise RepositoryError("fb_auto_material_probe_failed", "素材库缺少视频时长，媒体时长探测失败或超时，请稍后重试", 503) from None
            except (InvalidOperation, TypeError, ValueError):
                raise RepositoryError("fb_auto_material_probe_failed", "实际媒体未返回有效视频时长", 409) from None
            if not duration.is_finite() or not 0 < duration <= 3600:
                raise RepositoryError("fb_auto_material_duration_invalid", "实际媒体时长无效或超过当前1小时制作上限", 409)
        description = ""
        required_description = "{{desc}}" in str(config.get("message_template") or "")
        if required_description or config.get('_page_caption_description'):
            descriptions = self.mysql.select(f"""
                SELECT MAX(TRIM(r.`desc`)) drama_description,
                       COUNT(DISTINCT BINARY TRIM(r.`desc`)) description_count
                  FROM `{self.mysql.schema}`.ads_drama_resource r
                 WHERE r.app_id=%s AND r.content_id=%s AND r.type=2
                   AND LOWER(TRIM(r.language))=%s AND TRIM(COALESCE(r.`desc`,''))<>''
            """, (str(config["app_id"]), content_id, language))
            if len(descriptions) == 1 and int(descriptions[0].get("description_count") or 0) == 1:
                description = _description(descriptions[0].get("drama_description"))
            if required_description and not description:
                raise RepositoryError("fb_auto_material_description_invalid", "模板使用短剧简介，但指定素材没有唯一有效的同语言简介", 409)
        return MaterialCandidate(str(material_id), content_id, source_url,
                                 str(row.get("material_name") or ""), str(detail.get("drama_name") or ""),
                                 language, duration, Decimal(0), None, Decimal(0), None,
                                 str(detail.get("resource_type_v2") or ""), description,
                                 str(row.get("material_tag") or "FBmanual"))

    def candidate_snapshot(self, config: Mapping[str, Any]) -> CandidateSnapshot:
        from features.fb_video_publish.moboreels import contains
        if contains(config.get("message_template")):
            from .moboreels import candidate_snapshot
            return candidate_snapshot(self, config)
        # Trusted planner-only bound: retain enough ranked rows for every known
        # Page cooldown plus the unchanged random choice among its first 50.
        candidate_limit=max(1,min(int(config.get("_candidate_limit",self.candidate_limit)),self.candidate_limit))
        profile_mode = bool(config.get('_profile_selection'))
        strict_hit = bool(config.get('hit_drama_publish', {}).get('match_policy'))
        balance_drama = config.get('_balance_drama_pool', False)
        classifications, classified_ids = {}, set()
        profile_error = ''
        if self.metric_store is None:
            raise RepositoryError("fb_auto_metric_cache_not_configured", "FB指标缓存尚未配置", 503)
        days = int(config["metric_window_days"])
        selection_now = config.get('_social_now') or self.now_fn()
        today = selection_now.astimezone(timezone(timedelta(hours=8))).date()
        start, end = today - timedelta(days=days), today - timedelta(days=1)
        dates = tuple((start + timedelta(days=offset)).isoformat() for offset in range(days))
        metric_window = self.metric_store.load_metric_window(
            product=str(config["metric_product"]), platform=int(config["metric_platform"]), dates=dates
        )
        language = str(config["language"])
        from features.social_material_effects.selection import facebook_rules
        social = facebook_rules(config,language,now=selection_now)
        from features.hit_publish import POLICY
        hit = config.get('hit_drama_publish') or {}
        window_lookup = config.get('_window_metadata')
        window_epoch = window_lookup.epoch if window_lookup is not None else int(selection_now.timestamp())
        selection_end_epoch = window_epoch
        if hit.get('timing_policy') == POLICY:
            selection_end_epoch = max([selection_end_epoch, *hit.get('release_times', {}).values()])
        from features.drama_launch_window import bounds, is_range
        window = config["drama_launch_window_days"]
        lower, upper = bounds(window, window_epoch)
        explicit_range = is_range(window)
        if explicit_range:
            selection_end_epoch = upper
        # The SQL uses >; ranges have inclusive endpoints. Keep legacy N-day behavior.
        deploy_after = lower - 1 if explicit_range or not window else lower
        drama_rule, material_rule = config["drama_rule"], config["material_rule"]
        allowed_types = [str(item) for item in drama_rule.get("resource_type_v2") or []]
        type_sql = "" if not allowed_types else " AND CAST(d.resource_type_v2 AS CHAR) IN (" + ",".join("%s" for _ in allowed_types) + ")"
        # The target app still owns drama metadata and attribution. For source
        # videos with no language, admit the row for the existing metadata read
        # below, then match the resolved language before retaining a candidate.
        from features.material_products import selected
        products, app_id = selected(config), str(config["app_id"])
        product_params = ",".join("%s" for _ in products)
        inherit_language = any(p.casefold() == "dramawavesource" for p in products)
        source_language_sql = "LOWER(TRIM(s.language))=%s"
        if inherit_language:
            source_language_sql = "(" + source_language_sql + " OR (LOWER(s.product)='dramawavesource' AND TRIM(COALESCE(s.language,''))=''))"
        keyset_sql = f"""
            SELECT /*+ MAX_EXECUTION_TIME(45000) */ CAST(s.id AS CHAR) material_id,TRIM(s.data_source_id) content_id,s.url media_url,
                   COALESCE(s.name,'') material_name,COALESCE(s.tag_name,'') material_tag,
                   LOWER(TRIM(s.language)) language,s.video_duration,s.product
              FROM `{self.mysql.schema}`.ads_custom_source s FORCE INDEX(PRIMARY)
             WHERE s.data_source=%s AND s.product IN ({product_params}) AND s.type=2 AND s.is_delete=0
               AND {source_language_sql}
               AND EXISTS (SELECT 1 FROM `{self.mysql.schema}`.ads_drama_info d FORCE INDEX(ac)
                            WHERE d.content_id=s.data_source_id AND d.app_id=%s
                              AND d.release_status=1 AND d.deploy_time>%s AND d.deploy_time<=%s{type_sql})
               AND NOT EXISTS (SELECT 1 FROM `{self.mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                                WHERE b.is_delete=0 AND b.type=1 AND b.content_id=s.data_source_id)
               AND NOT EXISTS (SELECT 1 FROM `{self.mysql.schema}`.ads_drama_info db FORCE INDEX(ac)
                                JOIN `{self.mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                                  ON b.is_delete=0 AND b.type=0 AND b.content_id=db.series_code
                                WHERE db.content_id=s.data_source_id AND db.app_id=%s)
               AND ((s.video_duration>=%s AND s.video_duration<=%s AND s.video_duration>0)
                    OR s.video_duration IS NULL OR s.video_duration=0)
               AND s.id>%s
             ORDER BY s.id LIMIT %s
        """
        # The source catalog product is independent of the Page's target app,
        # drama metadata, metrics and attribution. Legacy configs keep their scope.
        allowed_type_set = set(allowed_types)
        uses_description = "{{desc}}" in str(config.get("message_template") or "")
        fetch_description = uses_description or config.get('_page_caption_description')
        from .strategy import diverse_candidates
        per_drama_limit = (config.get('_candidate_per_drama', 20)
                           if config.get('_dw_plan') or int(config.get("drama_cooldown_hours", 0)) else 0)
        from .drama_limit import shared_limit, PagePercentiles
        if not per_drama_limit and language in config.get('_drama_depths', {}):
            per_drama_limit = candidate_limit
        candidate_limit = shared_limit(config, language, candidate_limit, per_drama_limit)
        candidates: List[MaterialCandidate] = []
        seen_material_ids: set[str] = set()
        drama_population = set()
        drama_key = "drama_spend" if drama_rule["sort_by"] == "spend" else "drama_roas"
        material_key = "material_spend" if material_rule["sort_by"] == "spend" else "material_roas"

        def compare(left: MaterialCandidate, right: MaterialCandidate) -> int:
            for key, direction in ((drama_key, drama_rule["sort_direction"]), (material_key, material_rule["sort_direction"])):
                level = "drama" if key == drama_key else "material"
                if social.sorts(level):
                    a = social.rank(level,left.content_id,left.material_id)
                    b = social.rank(level,right.content_id,right.material_id)
                    if a != b:
                        return -1 if a < b else 1
                    continue
                left_value, right_value = getattr(left, key), getattr(right, key)
                if left_value is None or right_value is None:
                    if left_value is right_value: continue
                    return 1 if left_value is None else -1
                if left_value != right_value:
                    ordered = -1 if left_value < right_value else 1
                    return -ordered if direction == "desc" else ordered
            return (int(left.material_id) > int(right.material_id)) - (int(left.material_id) < int(right.material_id))

        deadline = self.monotonic_fn() + self.catalog_deadline_seconds

        window_details = None

        def add_rows(rows: Sequence[Mapping[str, Any]], *, expected_content_ids: set[str] | None = None) -> None:
            nonlocal profile_error
            if hit.get("material_ids") is not None:
                rows = [row for row in rows if str(row.get("material_id")) in hit["material_ids"]]
            if expected_content_ids is not None:
                rows = [row for row in rows if str(row.get("content_id") or "").strip() in expected_content_ids]
            rows = [r for r in with_measured_durations(self, rows, hit)
                    if Decimal(str(material_rule["duration_min_seconds"])) <= _decimal(r.get("video_duration"))
                    <= Decimal(str(material_rule["duration_max_seconds"]))]
            content_ids = tuple(dict.fromkeys(str(row.get("content_id") or "").strip() for row in rows if str(row.get("content_id") or "").strip()))
            metadata: Dict[str, Mapping[str, Any]] = {}
            descriptions: Dict[str, str] = {}
            if content_ids:
                ids_sql = ",".join("%s" for _ in content_ids)
                metadata_type_sql = "" if not allowed_types else " AND CAST(d0.resource_type_v2 AS CHAR) IN (" + ",".join("%s" for _ in allowed_types) + ")"
                metadata_sql = f"""
                    SELECT TRIM(d.content_id) content_id,COALESCE(d.name,'') drama_name,
                           LOWER(TRIM(d.language)) language,
                           CAST(d.resource_type_v2 AS CHAR) resource_type_v2,COALESCE(d.series_code,'') series_code,d.deploy_time
                      FROM `{self.mysql.schema}`.ads_drama_info d
                      JOIN (SELECT d0.content_id,MAX(d0.id) id
                              FROM `{self.mysql.schema}`.ads_drama_info d0 FORCE INDEX(ac)
                             WHERE d0.app_id=%s AND d0.release_status=1
                               AND d0.deploy_time>%s AND d0.deploy_time<=%s{metadata_type_sql}
                               AND TRIM(d0.content_id) IN ({ids_sql})
                             GROUP BY d0.content_id) pick ON pick.id=d.id
                     ORDER BY d.content_id
                """
                end_epoch = selection_end_epoch
                if window_details is None:
                    metadata_rows = self.mysql.select(metadata_sql, (app_id, deploy_after, end_epoch, *allowed_types, *content_ids))
                    metadata = {str(item.get("content_id") or "").strip(): item for item in metadata_rows}
                else:
                    metadata = window_details
                if fetch_description:
                    description_sql = f"""
                        SELECT r.content_id,MAX(TRIM(r.`desc`)) drama_description,
                               COUNT(DISTINCT BINARY TRIM(r.`desc`)) description_count
                          FROM `{self.mysql.schema}`.ads_drama_resource r FORCE INDEX(content_id)
                         WHERE r.app_id=%s AND r.type=2 AND LOWER(TRIM(r.language))=%s
                           AND r.content_id IN ({ids_sql})
                           AND TRIM(COALESCE(r.`desc`,''))<>''
                         GROUP BY r.content_id
                         ORDER BY r.content_id
                    """
                    description_rows = self.mysql.select(description_sql, (app_id, language, *content_ids))
                    for item in description_rows:
                        content_id = str(item.get("content_id") or "").strip()
                        description = _description(item.get("drama_description"))
                        if content_id and description and int(item.get("description_count") or 0) == 1:
                            descriptions[content_id] = description
            for row in rows:
                raw_id = str(row.get("material_id") or "")
                if not re.fullmatch(r"[1-9][0-9]*", raw_id):
                    raise RepositoryError("fb_auto_catalog_page_invalid", "素材目录分页顺序无效")
                if raw_id in seen_material_ids:
                    continue
                content_id = str(row.get("content_id") or "").strip()
                url, duration = _https(row.get("media_url")), _decimal(row.get("video_duration"))
                material_totals = metric_window.by_material.get((content_id, raw_id))
                drama_totals = metric_window.by_drama.get(content_id)
                m_spend = material_totals.spend if material_totals else Decimal("0")
                m_roas = material_totals.roas if material_totals else None
                d_spend = drama_totals.spend if drama_totals else Decimal("0")
                d_roas = drama_totals.roas if drama_totals else None
                detail = metadata.get(content_id, row)
                deploy_time = int(detail.get("deploy_time") or 0)
                if explicit_range and not lower <= deploy_time <= upper:
                    continue
                if inherit_language and self._material_language(str(row.get("product") or ""), row.get("language"),
                        metadata.get(content_id, {}).get("language")) != language:
                    continue
                resource_type = str(detail.get("resource_type_v2") or "")
                if (not url and not social.percent_active) or (allowed_type_set and resource_type not in allowed_type_set):
                    continue
                description = descriptions.get(content_id, "")
                if uses_description and not description:
                    continue
                if (social.percent_active
                        and self._in_range(d_spend, drama_rule["spend_min"], drama_rule["spend_max"])
                        and self._in_range(d_roas, drama_rule["roas_min"], drama_rule["roas_max"])
                        and social.matches("drama", content_id)):
                    drama_population.add(content_id)
                if not Decimal(str(material_rule["duration_min_seconds"])) <= duration <= Decimal(str(material_rule["duration_max_seconds"])):
                    continue
                if not self._in_range(m_spend, material_rule["spend_min"], material_rule["spend_max"]) or not self._in_range(m_roas, material_rule["roas_min"], material_rule["roas_max"]):
                    continue
                if not self._in_range(d_spend, drama_rule["spend_min"], drama_rule["spend_max"]) or not self._in_range(d_roas, drama_rule["roas_min"], drama_rule["roas_max"]):
                    continue
                if social.rules and not (social.matches("drama",content_id) and social.matches("material",content_id,raw_id)):
                    continue
                seen_material_ids.add(raw_id)
                candidates.append(MaterialCandidate(raw_id, content_id, url, str(row.get("material_name") or "")[:500], str(detail.get("drama_name") or "")[:500], language, duration, m_spend, m_roas, d_spend, d_roas, resource_type, description, str(row.get("material_tag") or "").strip()[:255], deploy_time,social.audit(content_id,raw_id)))
            if social.percent_active:
                return
            candidates.sort(key=cmp_to_key(compare))
            if profile_mode and not profile_error:
                # Rank-equivalent buckets retain the same bounded old-metric
                # top-N. A later audience/theme must not disappear behind an
                # earlier, unrelated paid-metric top-N before Page selection.
                missing = {item.content_id for item in candidates} - classified_ids
                if missing:
                    try:
                        from .profile_selection import load_classifications
                        classifications.update(load_classifications(self.mysql, sorted(missing)))
                        classified_ids.update(missing)
                    except Exception:
                        profile_error = 'candidate_metadata_unavailable'
                if not profile_error and not balance_drama:
                    from .profile_material import retain_profile_candidates
                    candidates[:] = retain_profile_candidates(candidates, classifications, candidate_limit, per_drama_limit)
            if strict_hit:
                # Different Pages can match different same-language versions
                # of one resource. Retain each version before the final Page
                # restriction, rather than letting one version consume top-N.
                groups = {}
                for item in candidates:
                    groups.setdefault(item.content_id, []).append(item)
                kept = {item.material_id for group in groups.values()
                        for item in diverse_candidates(group, candidate_limit, per_drama_limit)}
                candidates[:] = [item for item in candidates if item.material_id in kept]
            elif not balance_drama and (not profile_mode or profile_error):
                candidates[:] = diverse_candidates(candidates, candidate_limit, per_drama_limit)

        def snapshot():
            nonlocal profile_error
            population = drama_population
            if social.percent_rules['drama'] is not None:
                from .social_population import drama_populations
                population = drama_populations(self.mysql, config, metric_window, {language:social},
                                               deploy_after, selection_end_epoch)[language]
                if target:
                    population.intersection_update(scan_content_ids)
            ranks = None
            if social.percent_active and config.get('_drama_depths'):
                ranks = PagePercentiles(social, population, ((m.content_id, m.material_id) for m in candidates))
                selected = candidates
            else:
                selected = social.filter_candidates(candidates, population)
            if social.percent_active:
                selected = [m for m in selected if m.media_url]
                selected.sort(key=cmp_to_key(compare))
                if profile_mode:
                    try:
                        from .profile_selection import load_classifications
                        classifications.update(load_classifications(self.mysql, sorted({m.content_id for m in selected})))
                    except Exception:
                        profile_error = 'candidate_metadata_unavailable'
                if ranks is not None or balance_drama:
                    # Keep percentile winners until Page restrictions and batch allocation.
                    return CandidateSnapshot(tuple(selected), tuple(metric_window.generation_ids),
                                             tuple(metric_window.dates), classifications, profile_error, ranks)
                if profile_mode and not profile_error:
                    from .profile_material import retain_profile_candidates
                    selected = retain_profile_candidates(selected, classifications, candidate_limit, per_drama_limit)
                else:
                    selected = diverse_candidates(selected, candidate_limit, per_drama_limit)
            return CandidateSnapshot(tuple(selected), tuple(metric_window.generation_ids),
                                     tuple(metric_window.dates), classifications, profile_error)

        # The primary ordering is always drama-level.  For descending spend,
        # every positive-spend drama sorts before every zero-history drama; for
        # ROAS, every defined value sorts before an undefined value in either
        # direction.  If the indexed metric-drama scan alone produces the full
        # retained candidate limit, it is therefore an exact top-N proof and a
        # six-million-row PRIMARY keyset scan is unnecessary.  Otherwise the
        # original complete scan remains the fail-closed fallback.
        priority_content_ids: List[str] = []
        if drama_rule["sort_by"] == "spend" and drama_rule["sort_direction"] == "desc":
            priority_content_ids = [str(content_id) for content_id, totals in metric_window.by_drama.items() if totals.spend > 0]
        elif drama_rule["sort_by"] == "roas":
            priority_content_ids = [str(content_id) for content_id, totals in metric_window.by_drama.items() if totals.roas is not None]
        priority_content_ids.sort(key=lambda value: value.encode("utf-8"))
        # Empty-language source rows cannot use a selective material-language
        # predicate. Enumerate the complete eligible drama set first, then use
        # the source/content index. This includes zero-history dramas and avoids
        # repeating a full source-table scan for each Page language.
        from features.hit_drama_target import content_ids as target_content_ids
        target = config.get('hit_drama_publish')
        complete_content_scan = (inherit_language or bool(target) or profile_mode or bool(social.rules)
                                 or bool(config.get('_automatic_depth')))
        scan_content_ids = target_content_ids(target, language) if target else priority_content_ids
        if (target or {}).get("candidate_pool"):
            from features.publish_candidate_pool import allowed_content
            scan_content_ids = allowed_content(target["candidate_pool"], language, target.get("catalog", "dramawave"))
        if config.get('_dw_plan') is not None and not target:
            complete_content_scan = True
            scan_content_ids = sorted(cid for cid, row in config['_dw_plan']['stories'].items()
                                      if row['language'] == language)
            window_details = window_lookup.load(self.mysql, app_id, deploy_after, selection_end_epoch, allowed_types)
        elif complete_content_scan and not target:
            eligible = self.mysql.select(f"""
                SELECT /*+ MAX_EXECUTION_TIME(45000) */ DISTINCT TRIM(d.content_id) content_id
                  FROM `{self.mysql.schema}`.ads_drama_info d
                 WHERE d.app_id=%s AND d.release_status=1
                   AND d.deploy_time>%s AND d.deploy_time<=%s{type_sql}
                   AND TRIM(COALESCE(d.content_id,''))<>''
            """, (app_id, deploy_after, selection_end_epoch, *allowed_types))
            scan_content_ids = sorted({str(row["content_id"]) for row in eligible}, key=lambda value: value.encode("utf-8"))
            if (explicit_range and window_lookup is not None
                    and selection_end_epoch-deploy_after <= 7*86400+1):
                window_details = window_lookup.load(self.mysql,app_id,deploy_after,selection_end_epoch,allowed_types)
        if complete_content_scan or len(scan_content_ids) >= self.metric_prefilter_min_content_ids:
            for start_at in range(0, len(scan_content_ids), self.metric_prefilter_batch_size):
                if self.monotonic_fn() >= deadline:
                    raise RepositoryError("fb_auto_catalog_scan_timeout", "素材目录完整扫描超过整体安全时限，已停止选择", 409)
                batch = scan_content_ids[start_at:start_at + self.metric_prefilter_batch_size]
                ids_sql = ",".join("%s" for _ in batch)
                priority_sql = f"""
                    SELECT /*+ MAX_EXECUTION_TIME(45000) */ CAST(s.id AS CHAR) material_id,TRIM(s.data_source_id) content_id,s.url media_url,
                           COALESCE(s.name,'') material_name,COALESCE(s.tag_name,'') material_tag,
                           LOWER(TRIM(s.language)) language,s.video_duration,s.product
                      FROM `{self.mysql.schema}`.ads_custom_source s FORCE INDEX(idx_source_type_source_id)
                     WHERE s.data_source=%s AND s.data_source_id IN ({ids_sql})
                       AND s.product IN ({product_params}) AND s.type=2 AND s.is_delete=0
                       AND {source_language_sql}
                       AND EXISTS (SELECT 1 FROM `{self.mysql.schema}`.ads_drama_info d FORCE INDEX(ac)
                                    WHERE d.content_id=s.data_source_id AND d.app_id=%s
                                      AND d.release_status=1 AND d.deploy_time>%s AND d.deploy_time<=%s{type_sql})
                       AND NOT EXISTS (SELECT 1 FROM `{self.mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                                       WHERE b.is_delete=0 AND b.type=1 AND b.content_id=s.data_source_id)
                       AND NOT EXISTS (SELECT 1 FROM `{self.mysql.schema}`.ads_drama_info db FORCE INDEX(ac)
                                       JOIN `{self.mysql.blacklist_schema}`.ads_facebook_post_blacklist b
                                         ON b.is_delete=0 AND b.type=0 AND b.content_id=db.series_code
                                       WHERE db.content_id=s.data_source_id AND db.app_id=%s)
                       AND ((s.video_duration>=%s AND s.video_duration<=%s AND s.video_duration>0)
                    OR s.video_duration IS NULL OR s.video_duration=0)
                     ORDER BY s.id
                """
                end_epoch = selection_end_epoch
                params: tuple[Any, ...] = (int(config["material_data_source"]), *batch, *products, language, app_id, deploy_after, end_epoch, *allowed_types, app_id, material_rule["duration_min_seconds"], material_rule["duration_max_seconds"])
                add_rows(self.mysql.select(priority_sql, params), expected_content_ids=set(batch))
            # A capped batch may need lower-ranked originals after other Pages fill these.
            enough_diverse = (config.get('drama_cooldown_hours') and not config.get('max_pages_per_material')
                              and len({m.content_id for m in candidates}) >= 20 + config.get('_drama_depths', {}).get(language, 0))
            if complete_content_scan or len(candidates) >= candidate_limit or enough_diverse:
                return snapshot()
            candidates.clear()
            seen_material_ids.clear()

        page_size, cursor_id, page_count = 1000, 0, 0
        while True:
            if self.monotonic_fn() >= deadline:
                raise RepositoryError("fb_auto_catalog_scan_timeout", "素材目录完整扫描超过整体安全时限，已停止选择", 409)
            end_epoch = selection_end_epoch
            params: tuple[Any, ...] = (int(config["material_data_source"]), *products, language, app_id, deploy_after, end_epoch, *allowed_types, app_id, material_rule["duration_min_seconds"], material_rule["duration_max_seconds"], cursor_id, page_size)
            rows = self.mysql.select(keyset_sql, params)
            if not rows: break
            page_count += 1
            if page_count > self.catalog_max_pages:
                raise RepositoryError("fb_auto_catalog_scan_too_large", "素材目录超过安全分页上限，已停止选择", 409)
            for row in rows:
                raw_id = str(row.get("material_id") or "")
                if not re.fullmatch(r"[1-9][0-9]*", raw_id) or int(raw_id) <= cursor_id:
                    raise RepositoryError("fb_auto_catalog_page_invalid", "素材目录分页顺序无效")
                cursor_id = int(raw_id)
            add_rows(rows)
            if len(rows) < page_size: break
            if self.monotonic_fn() >= deadline:
                raise RepositoryError("fb_auto_catalog_scan_timeout", "素材目录完整扫描超过整体安全时限，已停止选择", 409)
        candidates.sort(key=cmp_to_key(compare))
        return snapshot()

    def candidates(self, config: Mapping[str, Any]) -> List[MaterialCandidate]:
        return list(self.candidate_snapshot(config).candidates)

    def choose(self, config: Mapping[str, Any], excluded_material_ids: Iterable[str]) -> MaterialCandidate | None:
        return self.choose_from(self.candidates(config), excluded_material_ids)

    def choose_from(self, candidates: Sequence[MaterialCandidate], excluded_material_ids: Iterable[str]) -> MaterialCandidate | None:
        blocked = {str(item) for item in excluded_material_ids}
        available = [item for item in candidates if item.material_id not in blocked]
        if not available:
            return None
        # Keep the configured metric order but randomize within the first 50 to avoid a global hot spot.
        return self.rng.choice(available[:50])


__all__ = ["CandidateSnapshot", "MaterialCandidate", "MaterialRepository", "PageCredential", "PageGroup", "PagePoolRepository", "PageTarget", "ReadOnlyMySQL", "RepositoryError"]
