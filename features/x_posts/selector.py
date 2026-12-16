"""Read-only Dramawave candidate selection for the daily X publisher.

The selector deliberately keeps the reporting database outside the publishing
transaction.  It only returns candidates whose source metadata, material tags
and drama mapping can all be checked unambiguously.  Violation-history stores
are intentionally outside the X publishing eligibility contract.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone

from features.x_posts.source_duration import probe_source_duration
from features.x_posts.service import XPostError
from features.x_accounts.language import canonical_drama_language
from features.x_posts.read_failures import read_failure


SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
DEFAULT_SCHEMA = "kunlunads_dev"
DEFAULT_PRODUCT = "Dramawave"
DEFAULT_DRAMAWAVE_APP_ID = 1479
# The material pool must not impose the former 600-second ceiling on a source
# that can be routed to a token-confirmed Premium account.  Keep only the
# platform/API upload boundary used by the final account-aware preflight.
MAX_X_SOURCE_DURATION_SECONDS = 4 * 60 * 60
AUTO_TEMPLATE_MAX_SOURCE_DURATION_SECONDS = MAX_X_SOURCE_DURATION_SECONDS
MAX_SUPPORTED_EPOCH_SECONDS = 253402300799

_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")
_MATERIAL_ID = re.compile(r"^[0-9]+$")
_ENGLISH_DANGER = re.compile(
    r"\b(?:"
    r"porn(?:ography|ographic|o)?s?|nudes?|nudity|naked(?:ness)?|nsfw|adults?|"
    r"erotic(?:a|ism)?|sex(?:ual(?:ly)?|y|es)?|explicit(?:ly)?|"
    r"rap(?:e[sd]?|ing)|rapists?|bdsm|hentai|xxx|fetish(?:es)?|"
    r"org(?:y|ies)|prostitut(?:e[sd]?|ing|ion)|brothels?|"
    r"strip(?:per(?:s)?|ping)|lingerie|blood(?:y|shed)?|gore|gory|"
    r"incest(?:uous)?|violen(?:ce|t(?:ly)?)|weapons?|weaponry|"
    r"guns?|gunfire|firearms?|pistols?|rifles?|shotguns?|"
    r"ammunition|ammo|bullets?|shoot(?:s|ing|er(?:s)?)?|"
    r"kni(?:fe|ves)|stabb(?:ed|ing)|tortur(?:e[sd]?|ing)|"
    r"beating|beaten|bleed(?:s|ing)?|brutal(?:ity|ly)?|dismember(?:ed|ing|ment)?|"
    r"murder(?:s|ed|ing|er(?:s)?|ous)?|suicid(?:e[sd]?|al)|"
    r"abus(?:e[sd]?|ing|ive)|assault(?:s|ed|ing)?|"
    r"kill(?:s|ed|ing|er(?:s)?)?|deaths?"
    r")\b",
    re.IGNORECASE,
)
_AGE_RATING_DANGER = re.compile(r"(?:\br[\s_-]*18\b|\b18\s*\+)", re.IGNORECASE)
_CJK_DANGER = (
    "色情",
    "暴力",
    "情色",
    "涉黄",
    "成人内容",
    "成人影片",
    "成人向",
    "18禁",
    "血腥",
    "流血",
    "裸",
    "强奸",
    "性侵",
    "乱伦",
    "虐待",
    "殴打",
    "折磨",
    "拷打",
    "自杀",
    "杀人",
    "凶杀",
    "武器",
    "枪支",
    "枪械",
    "枪击",
    "射击",
    "刀具",
)


class CandidateSelectionError(RuntimeError):
    """The source could not be checked safely enough to publish."""


class CandidateQueryError(CandidateSelectionError):
    """A read-only database query failed; the entire run must stop."""

    code = "x_post_source_query_failed"
    _MESSAGES = {
        "source": "候选来源数据查询失败，请稍后重试",
        "material": "素材来源数据查询失败，请稍后重试",
        "drama": "短剧映射数据查询失败，请稍后重试",
        "deploy_time": "短剧可投放时间查询失败，请稍后重试",
    }

    def __init__(self, query_stage="source", *, read_failure=None):
        normalized_stage = str(query_stage or "").strip().lower()
        if normalized_stage not in self._MESSAGES:
            normalized_stage = "source"
        self.query_stage = normalized_stage
        self.error_code = self.code
        self.error_message = self._MESSAGES[normalized_stage]
        self.read_failure = read_failure
        super().__init__(self.error_message)


class PoolCandidateRejection(CandidateSelectionError):
    """A single pool item is unsafe or incomplete and must be skipped."""

    def __init__(self, error_code, error_message):
        super().__init__(error_message)
        self.error_code = str(error_code)
        self.error_message = str(error_message)


def shanghai_now(now=None):
    """Return an aware Asia/Shanghai timestamp without requiring zoneinfo data."""
    if now is None:
        return datetime.now(timezone.utc).astimezone(SHANGHAI_TZ)
    if not isinstance(now, datetime):
        raise TypeError("now must be a datetime")
    if now.tzinfo is None:
        now = now.replace(tzinfo=SHANGHAI_TZ)
    return now.astimezone(SHANGHAI_TZ)


def previous_source_date(now=None):
    return (shanghai_now(now).date() - timedelta(days=1)).isoformat()


def normalize_date(value, label="source_date"):
    if isinstance(value, date):
        parsed = value
    else:
        try:
            parsed = datetime.strptime(str(value or ""), "%Y-%m-%d").date()
        except (TypeError, ValueError):
            raise CandidateSelectionError("%s must be YYYY-MM-DD" % label) from None
    return parsed.isoformat()


def material_key(material_id):
    value = str(material_id or "").strip()
    if not _MATERIAL_ID.fullmatch(value):
        raise CandidateSelectionError("invalid material id")
    # The ledger's global key is the canonical positive decimal material ID.
    # Source IDs are global across products. Product metadata never changes
    # the established automatic de-duplication identity.
    parsed = int(value)
    if parsed <= 0 or parsed > 9223372036854775807:
        raise CandidateSelectionError("invalid material id")
    return str(parsed)


def normalize_material_url(value):
    """Upgrade an absolute HTTP material URL to HTTPS without changing its target."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    scheme = value[:8].lower()
    if scheme.startswith("http://"):
        return "https://" + value[7:]
    if scheme == "https://":
        return "https://" + value[8:]
    return value


def contains_dangerous_tag(value):
    """Fail closed for undecodable tag values; otherwise apply the shared lexicon."""
    if value is None:
        raise CandidateSelectionError("tag value is null")
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise CandidateSelectionError("tag value is not valid UTF-8") from None
    if not isinstance(value, str):
        raise CandidateSelectionError("tag value is not text")
    normalized = value.strip()
    # Tags commonly use underscores (for example ``sexual_content``). Python
    # treats ``_`` as a word character, so searching the raw tag with ``\b``
    # would miss those explicit safety labels.
    english_tokens = re.sub(r"[\W_]+", " ", normalized, flags=re.UNICODE)
    return bool(
        _AGE_RATING_DANGER.search(normalized)
        or _ENGLISH_DANGER.search(english_tokens)
    ) or any(
        word in normalized for word in _CJK_DANGER
    )


def _text(value, label, required=True, limit=4096):
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise CandidateSelectionError("%s is not valid UTF-8" % label) from None
    if value is None:
        value = ""
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    if (required and not value) or len(value) > limit or any(ord(char) < 32 for char in value):
        raise CandidateSelectionError("%s is incomplete" % label)
    return value


def _required_drama_language(value):
    if value is None or str(value).strip() == "":
        raise PoolCandidateRejection(
            "drama_language_missing", "关联短剧缺少语言信息"
        )
    try:
        return canonical_drama_language(
            _text(value, "drama language", limit=32), default=""
        )
    except (CandidateSelectionError, ValueError):
        raise PoolCandidateRejection(
            "drama_language_invalid", "关联短剧的语言格式无效"
        ) from None


def _integer(value, label):
    if isinstance(value, bool):
        raise CandidateSelectionError("%s is invalid" % label)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise CandidateSelectionError("%s is invalid" % label) from None


def _float(value, label):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise CandidateSelectionError("%s is invalid" % label) from None
    if result < 0 or not math.isfinite(result):
        raise CandidateSelectionError("%s is invalid" % label)
    return result


def _cursor_rows(connection, sql, params, *, query_stage="source"):
    statement = str(sql or "").lstrip()
    if not re.match(r"(?i)^SELECT\b", statement):
        raise CandidateSelectionError("selector attempted a non-read-only statement")
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute(sql, tuple(params))
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    except CandidateSelectionError:
        raise
    except Exception as exc:
        # The source exception can contain SQL text, connection details or
        # credentials.  Persist only a stable code, a bounded stage and the
        # corresponding operator-safe message.
        raise CandidateQueryError(query_stage=query_stage,read_failure=read_failure(exc)) from None
    finally:
        close = getattr(cursor, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                # Cleanup failures must not replace the stable query outcome
                # with a driver exception that may contain connection detail.
                pass


def _cursor_row(connection, sql, params, *, query_stage="source"):
    rows = _cursor_rows(connection, sql, params, query_stage=query_stage)
    if len(rows) != 1:
        raise CandidateSelectionError("candidate check returned an ambiguous result")
    return rows[0]


class DramawaveCandidateSelector:
    """Select spend-ranked, compliant and unambiguous video candidates."""

    def __init__(self, connection, schema=DEFAULT_SCHEMA, now=None):
        if not _SAFE_IDENTIFIER.fullmatch(str(schema or "")):
            raise CandidateSelectionError("invalid MySQL schema")
        self.connection = connection
        self.schema = str(schema)
        self.now = shanghai_now(now)

    def _base_rows(self, source_date, scan_limit, product):
        schema = self.schema
        sql = """
            SELECT
                s.resource_id AS material_id,
                ROUND(SUM(COALESCE(s.spend, 0)), 6) AS spend,
                COUNT(DISTINCT NULLIF(TRIM(s.series_code), '')) AS series_count,
                MIN(NULLIF(TRIM(s.series_code), '')) AS series_code,
                COUNT(DISTINCT NULLIF(TRIM(s.drama_language), '')) AS drama_language_count,
                MIN(NULLIF(TRIM(s.drama_language), '')) AS drama_language,
                COUNT(DISTINCT NULLIF(TRIM(s.data_source_id), '')) AS insight_content_id_count,
                MIN(NULLIF(TRIM(s.data_source_id), '')) AS insight_content_id,
                cs.url AS material_url,
                cs.name AS material_name,
                cs.language AS material_language,
                cs.data_source_id AS content_id,
                cs.tag_name AS source_tag_name,
                cs.video_duration AS video_duration
            FROM `{schema}`.ads_custom_source_insight s FORCE INDEX (pss)
            JOIN `{schema}`.ads_custom_source cs
              ON cs.id = CAST(s.resource_id AS UNSIGNED)
            WHERE s.product = %s
              AND s.dt = %s
              AND s.resource_id REGEXP '^[1-9][0-9]*$'
              AND cs.type = %s
              AND cs.is_delete = %s
              AND cs.video_duration BETWEEN %s AND %s
            GROUP BY
                s.resource_id, cs.url, cs.name, cs.language, cs.data_source_id,
                cs.tag_name, cs.video_duration
            ORDER BY
                SUM(COALESCE(s.spend, 0)) DESC,
                CAST(s.resource_id AS UNSIGNED) ASC,
                s.resource_id ASC
            LIMIT %s
        """.format(schema=schema)
        return _cursor_rows(
            self.connection,
            sql,
            (
                product,
                source_date,
                2,
                0,
                1,
                MAX_X_SOURCE_DURATION_SECONDS,
                int(scan_limit),
            ),
            query_stage="material",
        )

    def _material_tags(self, material_id):
        sql = """
            SELECT rt.tag_name
              FROM `{schema}`.resource_tags rt
             WHERE rt.source_id = %s
             ORDER BY rt.id ASC
        """.format(schema=self.schema)
        return [
            row.get("tag_name")
            for row in _cursor_rows(
                self.connection,
                sql,
                (material_id,),
                query_stage="material",
            )
        ]

    def _drama_rows(self, content_id, series_code, language):
        sql = """
            SELECT
                r.content_id, r.series_code, r.language, r.name AS drama_name,
                r.labels AS drama_labels, r.desc AS drama_description
              FROM `{schema}`.ads_drama_resource r FORCE INDEX (content_id)
             WHERE r.content_id = %s
               AND r.series_code = %s
               AND r.language = %s
        """.format(schema=self.schema)
        return _cursor_rows(
            self.connection,
            sql,
            (content_id, series_code, language),
            query_stage="drama",
        )

    def _pool_material_rows(
        self,
        material_id,
        *,
        allow_long_duration=False,
        max_duration_seconds=None,
    ):
        """Load one material directly from the custom material library.

        Eligibility is checked in Python after the exact ID lookup so a manual
        run can persist a precise rejection such as missing material, non-video
        material, inactive material, missing duration, or duration overflow.
        The later account-aware media preflight remains authoritative for the
        downloaded file and the selected account's current entitlement.
        """
        sql = """
            SELECT
                CAST(cs.id AS CHAR) AS material_id,
                cs.product AS product,
                cs.type AS material_type,
                cs.is_delete AS material_is_deleted,
                cs.url AS material_url,
                cs.name AS material_name,
                cs.language AS material_language,
                cs.data_source_id AS content_id,
                cs.tag_name AS source_tag_name,
                cs.video_duration AS video_duration
             FROM `{schema}`.ads_custom_source cs
             WHERE cs.id = %s
              LIMIT 2
        """.format(schema=self.schema)
        return _cursor_rows(
            self.connection,
            sql,
            (material_id,),
            query_stage="material",
        )

    def _pool_drama_rows(self, content_id, language=None):
        """Resolve a manual material without depending on delivery insight rows."""
        language_clause = (
            "AND LOWER(TRIM(r.language)) = LOWER(%s)"
            if language is not None else ""
        )
        sql = """
            SELECT
                r.content_id, r.series_code, r.language, r.name AS drama_name,
                r.labels AS drama_labels, r.desc AS drama_description
              FROM `{schema}`.ads_drama_resource r FORCE INDEX (content_id)
             WHERE r.content_id = %s
               AND r.app_id = 1479
               {language_clause}
             ORDER BY r.id ASC
        """.format(schema=self.schema, language_clause=language_clause)
        return _cursor_rows(
            self.connection,
            sql,
            (content_id, language) if language is not None else (content_id,),
            query_stage="drama",
        )

    def _drama_deploy_rows(self, content_id, language, *, canonical_language=False):
        """Load the authoritative Dramawave delivery time for one drama."""
        languages = [language]
        if canonical_language:
            language = canonical_drama_language(language, default="")
            languages = [language, "jp"] if language == "ja" else [language]
        language_clause = (
            "LOWER(REPLACE(TRIM(i.language), '_', '-')) IN (%s)"
            % ",".join("%s" for _ in languages)
            if canonical_language else "LOWER(TRIM(i.language)) = LOWER(%s)"
        )
        sql = """
            SELECT
                i.content_id, i.app_id, i.app, i.language, i.deploy_time
              FROM `{schema}`.ads_drama_info i FORCE INDEX (ac)
             WHERE i.content_id = %s
               AND i.app_id = %s
               AND {language_clause}
             ORDER BY i.app ASC
        """.format(schema=self.schema, language_clause=language_clause)
        return _cursor_rows(
            self.connection,
            sql,
            (content_id, DEFAULT_DRAMAWAVE_APP_ID, *languages),
            query_stage="deploy_time",
        )

    def _validate_drama_deploy_time(self, content_id, language, *, canonical_language=False):
        rows = self._drama_deploy_rows(
            content_id, language, canonical_language=canonical_language
        )
        if not rows:
            raise PoolCandidateRejection(
                "drama_deploy_time_missing",
                "短剧没有可核验的Dramawave可投放时间",
            )
        deploy_times = []
        for row in rows:
            try:
                mapped_content_id = _text(
                    row.get("content_id"), "delivery content_id", limit=128
                )
                mapped_app_id = _integer(row.get("app_id"), "delivery app_id")
                mapped_language = _text(
                    row.get("language"), "delivery language", limit=32
                )
                if canonical_language:
                    mapped_language = canonical_drama_language(mapped_language, default="")
                deploy_time = _integer(
                    row.get("deploy_time"), "drama deploy_time"
                )
            except (CandidateSelectionError, ValueError) as exc:
                raise PoolCandidateRejection(
                    "drama_deploy_time_invalid",
                    "短剧可投放时间数据无效：%s" % exc,
                ) from None
            if (
                mapped_content_id != content_id
                or mapped_app_id != DEFAULT_DRAMAWAVE_APP_ID
                or mapped_language.casefold() != language.casefold()
                or deploy_time < 0
                or deploy_time > MAX_SUPPORTED_EPOCH_SECONDS
            ):
                raise PoolCandidateRejection(
                    "drama_deploy_time_invalid",
                    "短剧可投放时间与Dramawave素材映射不一致",
                )
            deploy_times.append(deploy_time)

        effective_deploy_time = max(deploy_times)
        from features.hit_publish import future_allowed
        if effective_deploy_time > int(self.now.timestamp()) and not future_allowed(content_id, language, effective_deploy_time):
            available_at = datetime.fromtimestamp(
                effective_deploy_time, timezone.utc
            ).astimezone(SHANGHAI_TZ)
            raise PoolCandidateRejection(
                "drama_not_yet_deliverable",
                "短剧可投放时间为%s（北京时间），当前尚未到达"
                % available_at.strftime("%Y-%m-%d %H:%M:%S"),
            )
        return effective_deploy_time

    def _pool_candidate(
        self,
        material_id,
        source_date,
        *,
        allow_long_duration=False,
        max_duration_seconds=None,
        allow_images=False,
        allow_deleted_materials=False,
        require_dramawave_product=True,
        use_drama_language=False,
    ):
        material_rows = self._pool_material_rows(
            material_id,
            allow_long_duration=allow_long_duration,
            max_duration_seconds=max_duration_seconds,
        )
        if not material_rows:
            raise PoolCandidateRejection(
                "material_not_found",
                "素材 %s 不存在" % material_id,
            )
        if len(material_rows) != 1:
            raise PoolCandidateRejection(
                "material_source_ambiguous",
                "素材 %s 存在重复源数据" % material_id,
            )
        row = material_rows[0]
        from features.x_tag_publish.material_catalog import MOBO_PRODUCTS
        moboreels = str(row.get("product") or "").strip().casefold() in MOBO_PRODUCTS
        if moboreels:
            require_dramawave_product = False
            use_drama_language = True
        try:
            candidate_id = _text(row.get("material_id"), "material_id", limit=64)
            key = material_key(candidate_id)
            if key != material_id:
                raise CandidateSelectionError("material identity mismatch")
            product = (
                _text(row.get("product"), "product", limit=64)
                if require_dramawave_product else None
            )
            material_type = _integer(row.get("material_type"), "material_type")
            material_is_deleted = _integer(
                row.get("material_is_deleted"), "material_is_deleted"
            )
            material_language = (
                None if use_drama_language else _text(
                    row.get("material_language"), "material_language", limit=32
                )
            )
            content_id = _text(row.get("content_id"), "content_id", limit=128)
            material_url = normalize_material_url(
                _text(row.get("material_url"), "material_url", limit=4096)
            )
            material_name = _text(
                row.get("material_name"), "material_name", limit=500
            )
        except PoolCandidateRejection:
            raise
        except CandidateSelectionError as exc:
            raise PoolCandidateRejection(
                "material_metadata_invalid",
                "素材 %s 的基础信息不完整" % material_id,
            ) from None
        if require_dramawave_product and product != DEFAULT_PRODUCT:
            raise PoolCandidateRejection(
                "material_product_mismatch",
                "素材 %s 不属于Dramawave" % material_id,
            )
        source_duration = 0.0
        if material_type == 1:
            if not allow_images:
                raise PoolCandidateRejection(
                    "material_not_video",
                    "素材 %s 不是视频" % material_id,
                )
            media_kind = "image"
        elif material_type == 2:
            media_kind = "video"
        else:
            raise PoolCandidateRejection(
                "material_type_unsupported",
                "素材 %s 的媒体类型不受支持" % material_id,
            )
        # Exact operator-selected IDs may refer to soft-deleted source rows.
        # The source record, media object and all downstream checks still apply.
        if material_is_deleted != 0 and not allow_deleted_materials:
            raise PoolCandidateRejection(
                (
                    "material_deleted_image_unsupported"
                    if media_kind == "image"
                    else "material_inactive"
                ),
                "素材 %s 已删除或不可用" % material_id,
            )
        if media_kind == "video":
            try:
                source_duration = _float(
                    row.get("video_duration") or 0, "video_duration"
                )
            except CandidateSelectionError:
                raise PoolCandidateRejection(
                    "material_duration_invalid",
                    "素材 %s 的视频时长数据无效" % material_id,
                ) from None
            if source_duration <= 0:
                from features.material_duration import lookup, remember, missing
                raw_url = row.get("material_url")
                if missing(row.get("video_duration")):
                    source_duration = lookup(material_id, raw_url) or 0.0
            if source_duration <= 0:
                try:
                    source_duration = _float(probe_source_duration(material_url), "video_duration")
                    if source_duration > 0:
                        remember(material_id, raw_url, source_duration)
                    if source_duration <= 0:
                        raise CandidateSelectionError("empty measured duration")
                except (XPostError, OSError, CandidateSelectionError):
                    # Do not expose a signed media URL or subprocess details.
                    # Failure stays item-local and is eligible for later recheck.
                    raise PoolCandidateRejection(
                        "material_duration_missing",
                        "素材 %s 的视频时长缺失，读取视频文件时长失败，请稍后重试" % material_id,
                    ) from None
            if max_duration_seconds is None:
                max_duration_seconds = MAX_X_SOURCE_DURATION_SECONDS
            try:
                duration_limit = float(max_duration_seconds)
            except (TypeError, ValueError, OverflowError):
                raise CandidateSelectionError(
                    "material duration limit is invalid"
                ) from None
            if not math.isfinite(duration_limit) or duration_limit <= 0:
                raise CandidateSelectionError("material duration limit is invalid")
            if source_duration > duration_limit:
                limit_label = (
                    "4小时"
                    if duration_limit == MAX_X_SOURCE_DURATION_SECONDS
                    else "%d秒" % int(duration_limit)
                )
                raise PoolCandidateRejection(
                    "material_duration_exceeds_limit",
                    "素材 %s 的视频时长超过%s上限"
                    % (material_id, limit_label),
                )
        if not material_url.startswith("https://"):
            raise PoolCandidateRejection(
                "material_url_not_https",
                "material URL is not HTTPS",
            )

        # Keep the frozen compliance shape stable without consulting external
        # violation-history tables. X publishing eligibility is independent of
        # whether the material has a historical violation record.
        normalized_counts = {
            "facebook_count": 0,
            "tiktok_count": 0,
            "twitter_count": 0,
            "resource_audit_count": 0,
        }

        # Source and resource tags are descriptive metadata, not X publishing
        # eligibility gates. Historical tag classifications remain visible in
        # the source system, but they do not remove an otherwise valid item.

        if moboreels:
            from .moboreels import story_metadata
            from features.moboreels_library.macro_client import MoboreelsLinkError
            try:
                drama = story_metadata(content_id)
            except MoboreelsLinkError as exc:
                raise PoolCandidateRejection("moboreels_story_invalid", str(exc)) from None
            material_language = drama["language"]
            drama_deploy_time = ""
        else:
            drama_rows = self._pool_drama_rows(content_id, material_language)
            if not drama_rows:
                raise PoolCandidateRejection(
                    "drama_mapping_missing",
                    "drama mapping is missing",
                )

            canonical = {}
            for drama in drama_rows:
                try:
                    mapped_content_id = _text(
                        drama.get("content_id"), "drama content_id", limit=128
                    )
                    series_code = _text(
                        drama.get("series_code"), "drama series_code", limit=128
                    )
                    mapped_language = (
                        _required_drama_language(drama.get("language"))
                        if use_drama_language else _text(
                            drama.get("language"), "drama language", limit=32
                        )
                    )
                    drama_name = _text(drama.get("drama_name"), "drama name", limit=500)
                    raw_labels = _text(
                        drama.get("drama_labels"), "drama labels", limit=4096
                    )
                    description = _text(
                        drama.get("drama_description"),
                        "drama description",
                        limit=4096,
                    )
                except PoolCandidateRejection:
                    raise
                except CandidateSelectionError as exc:
                    raise PoolCandidateRejection(
                        "drama_mapping_invalid",
                        "drama mapping is incomplete or invalid: %s" % exc,
                    ) from None
                if (
                    mapped_content_id != content_id
                    or (not use_drama_language
                        and mapped_language.casefold() != material_language.casefold())
                ):
                    raise PoolCandidateRejection(
                        "drama_mapping_invalid",
                        "drama mapping identity does not match the material",
                    )
                labels = [item.strip() for item in raw_labels.split(",") if item.strip()]
                if not labels:
                    raise PoolCandidateRejection(
                        "drama_mapping_invalid",
                        "drama labels are incomplete",
                    )
                canonical_key = (
                    mapped_content_id,
                    series_code,
                    mapped_language.casefold(),
                    drama_name,
                    description,
                )
                mapped = canonical.setdefault(
                    canonical_key,
                    {
                        "series_code": series_code,
                        "language": mapped_language,
                        "drama_name": drama_name,
                        "labels": [],
                        "description": description,
                    },
                )
                # Labels describe a drama; differences must not change its identity.
                # Preserve the first source row's tag order and append unseen labels.
                seen_labels = {label.casefold() for label in mapped["labels"]}
                for label in labels:
                    if label.casefold() not in seen_labels:
                        mapped["labels"].append(label)
                        seen_labels.add(label.casefold())
            if use_drama_language and len({item["language"] for item in canonical.values()}) > 1:
                raise PoolCandidateRejection(
                    "drama_language_ambiguous", "关联短剧存在多个语言，无法确定发布语言"
                )
            if len(canonical) != 1:
                raise PoolCandidateRejection(
                    "drama_mapping_ambiguous",
                    "drama mapping is ambiguous",
                )
            drama = next(iter(canonical.values()))
            if use_drama_language:
                material_language = drama["language"]
            drama_deploy_time = self._validate_drama_deploy_time(
                content_id,
                material_language,
                canonical_language=use_drama_language,
            )

        return {
            "source_date": source_date,
            "material_key": key,
            "material_id": candidate_id,
            "media_kind": media_kind,
            "source_provider": "moboreels" if moboreels else "dramawave",
            "source_duration": source_duration,
            "content_id": content_id,
            "material_url": material_url,
            "material_name": material_name,
            "material_language": material_language,
            "drama_name": drama["drama_name"],
            "drama_deploy_time": drama_deploy_time,
            "tag": drama["labels"][0],
            "drama_labels": list(drama["labels"]),
            "description": drama["description"],
            "spend": 0.0,
            "facebook_violation_count": normalized_counts["facebook_count"],
            "tiktok_violation_count": normalized_counts["tiktok_count"],
            "twitter_violation_count": normalized_counts["twitter_count"],
            "resource_audit_count": normalized_counts["resource_audit_count"],
            "dangerous_tag_count": 0,
        }

    def _candidate(self, row, source_date):
        candidate_id = _text(row.get("material_id"), "material_id", limit=64)
        key = material_key(candidate_id)
        if _integer(row.get("series_count"), "series_count") != 1:
            raise CandidateSelectionError("series mapping is ambiguous")
        if _integer(row.get("drama_language_count"), "drama_language_count") != 1:
            raise CandidateSelectionError("drama language mapping is ambiguous")
        if _integer(row.get("insight_content_id_count"), "insight_content_id_count") != 1:
            raise CandidateSelectionError("insight content mapping is ambiguous")

        series_code = _text(row.get("series_code"), "series_code", limit=128)
        material_language = _text(row.get("material_language"), "material_language", limit=32)
        drama_language = _text(row.get("drama_language"), "drama_language", limit=32)
        if material_language.casefold() != drama_language.casefold():
            raise CandidateSelectionError("material and drama language do not match")
        content_id = _text(row.get("content_id"), "content_id", limit=128)
        insight_content_id = _text(
            row.get("insight_content_id"), "insight content_id", limit=128
        )
        if insight_content_id != content_id:
            raise CandidateSelectionError("insight and material content IDs do not match")
        material_url = normalize_material_url(
            _text(row.get("material_url"), "material_url", limit=4096)
        )
        if not material_url.startswith("https://"):
            raise CandidateSelectionError("material URL is not HTTPS")

        # Preserve the queue audit fields, but do not query or gate on
        # violation-history tables for any X publishing path.
        normalized_counts = {
            "facebook_count": 0,
            "tiktok_count": 0,
            "twitter_count": 0,
            "resource_audit_count": 0,
        }

        # Keep legacy selection aligned with the material-pool path: tags are
        # retained as source metadata but do not gate X publishing.

        drama_rows = self._drama_rows(content_id, series_code, material_language)
        if not drama_rows:
            raise CandidateSelectionError("drama mapping is missing")
        canonical = set()
        labels = []
        seen_labels = set()
        for drama in drama_rows:
            mapped_content_id = _text(drama.get("content_id"), "drama content_id", limit=128)
            mapped_series_code = _text(drama.get("series_code"), "drama series_code", limit=128)
            mapped_language = _text(drama.get("language"), "drama language", limit=32)
            drama_name = _text(drama.get("drama_name"), "drama name", limit=500)
            drama_labels = _text(drama.get("drama_labels"), "drama labels", limit=4096)
            description = _text(
                drama.get("drama_description"), "drama description", limit=4096
            )
            if (
                mapped_content_id != content_id
                or mapped_series_code != series_code
                or mapped_language.casefold() != material_language.casefold()
            ):
                raise CandidateSelectionError("drama mapping identity mismatch")
            row_labels = [item.strip() for item in drama_labels.split(",") if item.strip()]
            if not row_labels:
                raise CandidateSelectionError("drama labels are incomplete")
            for label in row_labels:
                if label.casefold() not in seen_labels:
                    labels.append(label)
                    seen_labels.add(label.casefold())
            canonical.add(
                (
                    mapped_content_id,
                    mapped_series_code,
                    mapped_language.casefold(),
                    drama_name,
                    description,
                )
            )
        if len(canonical) != 1:
            raise CandidateSelectionError("drama mapping is ambiguous")
        (
            _mapped_content_id,
            _mapped_series_code,
            _mapped_language,
            drama_name,
            description,
        ) = next(iter(canonical))

        return {
            "source_date": source_date,
            "material_key": key,
            "material_id": candidate_id,
            "content_id": content_id,
            "material_url": material_url,
            "material_name": _text(row.get("material_name"), "material_name", limit=500),
            "material_language": material_language,
            "drama_name": drama_name,
            "tag": labels[0],
            "drama_labels": list(labels),
            "description": description,
            "spend": _float(row.get("spend"), "spend"),
            "facebook_violation_count": normalized_counts["facebook_count"],
            "tiktok_violation_count": normalized_counts["tiktok_count"],
            "twitter_violation_count": normalized_counts["twitter_count"],
            "resource_audit_count": normalized_counts["resource_audit_count"],
            "dangerous_tag_count": 0,
        }

    def select(self, source_date, excluded_material_keys=(), limit=3, scan_limit=1000):
        source_date = normalize_date(source_date)
        try:
            limit = int(limit)
            scan_limit = int(scan_limit)
        except (TypeError, ValueError, OverflowError):
            raise CandidateSelectionError("candidate limits are invalid") from None
        if limit <= 0 or limit > 100 or scan_limit < limit or scan_limit > 5000:
            raise CandidateSelectionError("candidate limits are out of range")
        excluded = {str(value or "").strip() for value in excluded_material_keys}
        selected = []
        seen = set()
        for row in self._base_rows(source_date, scan_limit, DEFAULT_PRODUCT):
            raw_id = str(row.get("material_id", "") or "").strip()
            try:
                key = material_key(raw_id)
            except CandidateSelectionError:
                continue
            if key in excluded or key in seen:
                continue
            seen.add(key)
            try:
                selected.append(self._candidate(row, source_date))
            except CandidateQueryError:
                raise
            except CandidateSelectionError:
                continue
            if len(selected) >= limit:
                break
        return selected

    def select_pool(self, pool_items, source_date, limit=3, *, allow_images=True):
        """Hydrate the newest safe manual-pool items.

        Pool order is determined exclusively by ``created_at`` then ``id``.
        A data-quality or safety rejection is returned per item, while a
        database query failure aborts the whole operation.
        """
        source_date = normalize_date(source_date)
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            raise CandidateSelectionError("candidate limit is invalid") from None
        if limit <= 0 or limit > 100:
            raise CandidateSelectionError("candidate limit is out of range")
        try:
            raw_items = list(pool_items)
        except TypeError:
            raise CandidateSelectionError("pool_items must be iterable") from None
        if len(raw_items) > 5000:
            raise CandidateSelectionError("pool_items exceeds the safety limit")

        prepared = []
        rejections = []
        for position, item in enumerate(raw_items):
            if not isinstance(item, dict):
                rejections.append(
                    {
                        "pool_item_id": "",
                        "material_id": "",
                        "error_code": "pool_item_invalid",
                        "error_message": "pool item is not an object",
                    }
                )
                continue
            raw_pool_item_id = item.get("id", item.get("pool_item_id"))
            raw_material_id = item.get("material_id")
            try:
                pool_item_id = _integer(raw_pool_item_id, "pool_item_id")
                if pool_item_id <= 0:
                    raise CandidateSelectionError("pool_item_id is invalid")
                created_at = _text(
                    item.get("created_at"), "pool created_at", limit=64
                )
                parsed_created_at = datetime.fromisoformat(
                    created_at.replace("Z", "+00:00")
                )
                if parsed_created_at.tzinfo is None:
                    parsed_created_at = parsed_created_at.replace(tzinfo=timezone.utc)
                created_timestamp = parsed_created_at.astimezone(timezone.utc).timestamp()
                key = material_key(raw_material_id)
            except (CandidateSelectionError, ValueError, OverflowError, OSError) as exc:
                rejections.append(
                    {
                        "pool_item_id": raw_pool_item_id,
                        "material_id": str(raw_material_id or "").strip(),
                        "error_code": "pool_item_invalid",
                        "error_message": "pool item is invalid: %s" % exc,
                    }
                )
                continue
            prepared.append(
                {
                    "pool_item_id": pool_item_id,
                    "material_id": key,
                    "created_at": created_at,
                    "sort_key": (created_timestamp, pool_item_id, position),
                }
            )
        prepared.sort(key=lambda item: item["sort_key"], reverse=True)

        selected = []
        seen_pool_ids = set()
        seen_material_keys = set()
        for item in prepared:
            pool_item_id = item["pool_item_id"]
            candidate_id = item["material_id"]
            if pool_item_id in seen_pool_ids:
                rejections.append(
                    {
                        "pool_item_id": pool_item_id,
                        "material_id": candidate_id,
                        "error_code": "duplicate_pool_item",
                        "error_message": "pool item is duplicated",
                    }
                )
                continue
            seen_pool_ids.add(pool_item_id)
            if candidate_id in seen_material_keys:
                rejections.append(
                    {
                        "pool_item_id": pool_item_id,
                        "material_id": candidate_id,
                        "error_code": "duplicate_material_id",
                        "error_message": "material ID is duplicated in the pool input",
                    }
                )
                continue
            seen_material_keys.add(candidate_id)
            try:
                candidate = self._pool_candidate(
                    candidate_id,
                    source_date,
                    allow_images=allow_images,
                    allow_deleted_materials=True,
                    require_dramawave_product=False,
                    use_drama_language=True,
                )
            except CandidateQueryError:
                raise
            except PoolCandidateRejection as exc:
                rejections.append(
                    {
                        "pool_item_id": pool_item_id,
                        "material_id": candidate_id,
                        "error_code": exc.error_code,
                        "error_message": exc.error_message,
                    }
                )
                continue
            except CandidateSelectionError as exc:
                rejections.append(
                    {
                        "pool_item_id": pool_item_id,
                        "material_id": candidate_id,
                        "error_code": "material_safety_check_failed",
                        "error_message": str(exc),
                    }
                )
                continue
            candidate["pool_item_id"] = pool_item_id
            candidate["pool_created_at"] = item["created_at"]
            selected.append(candidate)
            if len(selected) >= limit:
                break
        return selected, rejections

    def select_manual(self, material_ids, source_date, limit=50):
        """Hydrate an exact operator-selected material set in request order.

        Unlike ``select_pool``, this path never invents or persists pool rows.
        Every requested identity receives either one candidate or one rejection,
        allowing the caller to fail the whole batch before queue reservation.
        """
        source_date = normalize_date(source_date)
        try:
            limit = int(limit)
            raw_ids = list(material_ids)
        except (TypeError, ValueError, OverflowError):
            raise CandidateSelectionError(
                "manual material IDs and limit are invalid"
            ) from None
        if limit <= 0 or limit > 50 or not raw_ids or len(raw_ids) > limit:
            raise CandidateSelectionError(
                "manual material count is outside the supported range"
            )
        normalized = []
        seen = set()
        for raw in raw_ids:
            key = material_key(raw)
            if key in seen:
                raise CandidateSelectionError(
                    "manual material IDs must be unique"
                )
            seen.add(key)
            normalized.append(key)

        selected = []
        rejections = []
        for position, candidate_id in enumerate(normalized, 1):
            try:
                candidate = self._pool_candidate(
                    candidate_id,
                    source_date,
                    allow_long_duration=True,
                    allow_images=True,
                    allow_deleted_materials=True,
                    require_dramawave_product=False,
                    use_drama_language=True,
                )
            except CandidateQueryError:
                raise
            except PoolCandidateRejection as exc:
                rejections.append(
                    {
                        "manual_item_id": position,
                        "material_id": candidate_id,
                        "error_code": exc.error_code,
                        "error_message": exc.error_message,
                    }
                )
                continue
            except CandidateSelectionError as exc:
                rejections.append(
                    {
                        "manual_item_id": position,
                        "material_id": candidate_id,
                        "error_code": "material_safety_check_failed",
                        "error_message": str(exc),
                    }
                )
                continue
            candidate["manual_item_id"] = position
            candidate["pool_item_id"] = None
            candidate["pool_created_at"] = ""
            candidate["source_type"] = "material"
            selected.append(candidate)
        return selected, rejections

    def select_auto_template(self, material_ids, source_date, limit=1):
        """Hydrate one exact auto-template material within the upload boundary.

        Keep automatic source gates; the final preflight checks account entitlement.
        """
        source_date = normalize_date(source_date)
        try:
            limit = int(limit)
            raw_ids = list(material_ids)
        except (TypeError, ValueError, OverflowError):
            raise CandidateSelectionError(
                "auto template material IDs and limit are invalid"
            ) from None
        if limit != 1 or len(raw_ids) != 1:
            raise CandidateSelectionError(
                "auto template selection requires exactly one material"
            )
        candidate_id = material_key(raw_ids[0])
        try:
            candidate = self._pool_candidate(
                candidate_id,
                source_date,
                allow_long_duration=False,
                max_duration_seconds=AUTO_TEMPLATE_MAX_SOURCE_DURATION_SECONDS,
            )
        except CandidateQueryError:
            raise
        except PoolCandidateRejection as exc:
            return [], [
                {
                    "auto_template_item_id": 1,
                    "material_id": candidate_id,
                    "error_code": exc.error_code,
                    "error_message": exc.error_message,
                }
            ]
        except CandidateSelectionError as exc:
            return [], [
                {
                    "auto_template_item_id": 1,
                    "material_id": candidate_id,
                    "error_code": "material_safety_check_failed",
                    "error_message": str(exc),
                }
            ]
        candidate["auto_template_item_id"] = 1
        # Shared X media repair/preflight code uses this bounded per-run
        # identity when the material did not originate in an operator pool.
        candidate["manual_item_id"] = 1
        candidate["pool_item_id"] = None
        candidate["pool_created_at"] = ""
        candidate["source_type"] = "material"
        return [candidate], []


def select_candidates(
    connection,
    source_date,
    excluded_material_keys=(),
    limit=3,
    scan_limit=1000,
    schema=DEFAULT_SCHEMA,
):
    return DramawaveCandidateSelector(connection, schema=schema).select(
        source_date,
        excluded_material_keys=excluded_material_keys,
        limit=limit,
        scan_limit=scan_limit,
    )


def select_pool_candidates(
    connection,
    pool_items,
    source_date,
    limit=3,
    schema=DEFAULT_SCHEMA,
    now=None,
    *,
    allow_images=True,
):
    """Hydrate manual-pool materials in newest-first order.

    Returns ``(candidates, rejections)``. Rejections are safe item-level
    outcomes; a :class:`CandidateQueryError` still aborts the whole call.
    """
    return DramawaveCandidateSelector(
        connection,
        schema=schema,
        now=now,
    ).select_pool(
        pool_items,
        source_date,
        limit=limit,
        allow_images=allow_images,
    )


def select_manual_candidates(
    connection,
    material_ids,
    source_date,
    limit=50,
    schema=DEFAULT_SCHEMA,
    now=None,
):
    """Hydrate an exact manual batch without adding it to the material pool."""
    return DramawaveCandidateSelector(
        connection,
        schema=schema,
        now=now,
    ).select_manual(
        material_ids,
        source_date,
        limit=limit,
    )


def select_auto_template_candidates(
    connection,
    material_ids,
    source_date,
    limit=1,
    schema=DEFAULT_SCHEMA,
    now=None,
):
    """Hydrate one exact auto-template material within the upload boundary."""
    return DramawaveCandidateSelector(
        connection,
        schema=schema,
        now=now,
    ).select_auto_template(
        material_ids,
        source_date,
        limit=limit,
    )


def ranked_material_ids(
    connection,
    source_date,
    scan_limit=1000,
    schema=DEFAULT_SCHEMA,
    product=DEFAULT_PRODUCT,
):
    """Return the bounded candidate universe used for occupancy lookup.

    This intentionally applies the same product/date/video filters and stable
    spend order as full selection, but avoids violation/tag/drama joins.
    """
    source_date = normalize_date(source_date)
    if not _SAFE_IDENTIFIER.fullmatch(str(schema or "")):
        raise CandidateSelectionError("invalid MySQL schema")
    try:
        scan_limit = int(scan_limit)
    except (TypeError, ValueError, OverflowError):
        raise CandidateSelectionError("scan limit is invalid") from None
    if scan_limit < 3 or scan_limit > 1000:
        raise CandidateSelectionError("scan limit is out of range")
    sql = """
        SELECT s.resource_id AS material_id
          FROM `{schema}`.ads_custom_source_insight s FORCE INDEX (pss)
          JOIN `{schema}`.ads_custom_source cs
            ON cs.id = CAST(s.resource_id AS UNSIGNED)
         WHERE s.product = %s
           AND s.dt = %s
           AND s.resource_id REGEXP '^[1-9][0-9]*$'
           AND cs.type = %s
           AND cs.is_delete = %s
           AND cs.video_duration BETWEEN %s AND %s
         GROUP BY s.resource_id
         ORDER BY
             SUM(COALESCE(s.spend, 0)) DESC,
             CAST(s.resource_id AS UNSIGNED) ASC,
             s.resource_id ASC
         LIMIT %s
    """.format(schema=schema)
    rows = _cursor_rows(
        connection,
        sql,
        (
            product,
            source_date,
            2,
            0,
            1,
            MAX_X_SOURCE_DURATION_SECONDS,
            scan_limit,
        ),
        query_stage="material",
    )
    values = []
    seen = set()
    for row in rows:
        key = material_key(row.get("material_id"))
        if key not in seen:
            seen.add(key)
            values.append(key)
    if not values:
        raise CandidateSelectionError("no ranked Dramawave video materials were found")
    return values


def connect_read_only(
    *,
    host,
    port,
    user,
    password,
    database=DEFAULT_SCHEMA,
    connect_timeout=5,
    read_timeout=30,
):
    """Open and verify a PyMySQL connection to a read-only replica."""
    try:
        import pymysql
    except ImportError:
        raise CandidateSelectionError("PyMySQL is required for candidate selection") from None
    if not host or not user or password is None:
        raise CandidateSelectionError("read-only MySQL credentials are incomplete")
    if not _SAFE_IDENTIFIER.fullmatch(str(database or "")):
        raise CandidateSelectionError("invalid MySQL database")
    try:
        connection = pymysql.connect(
            host=str(host),
            port=int(port),
            user=str(user),
            password=str(password),
            database=str(database),
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            connect_timeout=int(connect_timeout),
            read_timeout=int(read_timeout),
            write_timeout=int(read_timeout),
        )
        cursor = connection.cursor()
        try:
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            cursor.execute("SELECT @@read_only AS read_only")
            row = cursor.fetchone()
        finally:
            cursor.close()
        if not row or _integer(row.get("read_only"), "read_only") != 1:
            connection.close()
            raise CandidateSelectionError("MySQL endpoint is not read-only")
        return connection
    except CandidateSelectionError:
        raise
    except Exception as exc:
        error=CandidateSelectionError("read-only MySQL connection failed: %s" % type(exc).__name__)
        error.read_failure=read_failure(exc)
        raise error from None
