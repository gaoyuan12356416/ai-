"""Queue, redirect, media and X API support for a single X Post canary.

The caller must invoke :func:`publish_canary` while the X account sidecar holds
``publish_credentials(...)``.  This module never persists or returns an access
token and all HTTP collaborators are injectable for offline tests.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import http.client
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
from datetime import datetime, timedelta, timezone
from pathlib import Path

from features.x_accounts.language import (
    DEFAULT_DRAMA_LANGUAGE,
    canonical_drama_language,
    same_drama_language,
)
from features.x_posts.account_blockers import read_account_publish_blockers
from features.x_posts.account_limits import MAX_PUBLISH_ACCOUNTS
from features.x_posts import duration_policy
from features import social_random_schedule as target_random
from features.x_posts.media_limits import MAX_POST_VIDEO_BYTES, MAX_UPLOAD_SEGMENTS, video_byte_limit


W2A_BASE_URL = "https://www.dramawavew2a.com/ads/101/2116/view"
X_API_BASE_URL = "https://api.x.com"
DEFAULT_PUBLIC_ROOT = "/mnt/data-disk/x-post-automation/s2l"
DEFAULT_SHORT_BASE_URL = "https://gy.g2flow.com/s2l"
DEFAULT_STORAGE_MOUNT_ROOT = "/mnt/data-disk"
DEFAULT_STORAGE_ROOT = "/mnt/data-disk/x-post-automation"
DEFAULT_MAX_MEDIA_BYTES = MAX_POST_VIDEO_BYTES
DEFAULT_MAX_IMAGE_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_GIF_BYTES = 15 * 1024 * 1024
STANDARD_MAX_DURATION_SECONDS = 1200.0
# Preserve the existing duration contract; byte policy is maintained separately.
PREMIUM_MAX_DURATION_SECONDS = 4.0 * 60.0 * 60.0
MAX_SUPPORTED_EPOCH_SECONDS = 253402300799
STANDARD_MEDIA_CATEGORY = "tweet_video"
PREMIUM_MEDIA_CATEGORY = "amplify_video"
IMAGE_MEDIA_CATEGORY = "tweet_image"
GIF_MEDIA_CATEGORY = "tweet_gif"
MEDIA_CATEGORIES = frozenset(
    {
        STANDARD_MEDIA_CATEGORY,
        PREMIUM_MEDIA_CATEGORY,
        IMAGE_MEDIA_CATEGORY,
        GIF_MEDIA_CATEGORY,
    }
)
SUPPORTED_IMAGE_MEDIA_TYPES = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif"}
)
PREMIUM_SUBSCRIPTION_TYPES = frozenset(
    {"basic", "premium", "premium_plus"}
)
DEFAULT_CHUNK_BYTES = 4 * 1024 * 1024
MAX_HTTP_RESPONSE_BYTES = 2 * 1024 * 1024
SQLITE_QUERY_BATCH_SIZE = 900
MAX_DAILY_BATCH_SIZE = 50
MAX_SCHEDULE_ACCOUNTS = MAX_PUBLISH_ACCOUNTS
MAX_RANDOM_DAILY_COUNT = 24
RANDOM_PUBLISH_MIN_GAP_MINUTES = 60
MAX_DRAMA_POOL_BATCH_DELETE_SIZE = 100
MAX_DRAMA_POOL_REPLAY_SIZE = 100
MAX_MANUAL_PUBLISH_SIZE = 50
MANUAL_TRIGGER_SOURCE = "manual"
AUTO_TEMPLATE_TRIGGER_SOURCE = "auto_template"
MANUAL_TRIGGER_SOURCES = frozenset(
    {MANUAL_TRIGGER_SOURCE, AUTO_TEMPLATE_TRIGGER_SOURCE}
)
MANUAL_PUBLISH_MODES = frozenset({"immediate", "scheduled"})
AUTO_TEMPLATE_MAX_DURATION_SECONDS = PREMIUM_MAX_DURATION_SECONDS
SCHEDULE_TIMEZONE = "Asia/Shanghai"
SCHEDULE_SOURCE_TYPES = frozenset({"material", "drama"})
SCHEDULE_MODES = frozenset({"fixed", "random"})
DRAMA_REPLAY_REASON = "operator_full_replay_v1"
DRAMA_POOL_DELETABLE_STATUSES = frozenset(
    {"pending", "validation_failed"}
)
DRAMA_POOL_DETERMINISTIC_REJECTION_CODES = frozenset(
    {
        "drama_episode_gap",
        "drama_episode_url_ambiguous",
        "drama_id_invalid",
        "drama_metadata_ambiguous",
        "drama_no_free_episodes",
        "drama_not_found",
        "drama_progress_invalid",
        "drama_resource_invalid",
        "invalid_media_duration",
        "invalid_media_frame_rate",
        "invalid_media_scan",
        "invalid_media_type",
        "invalid_media_url",
        "media_host_not_allowed",
        "media_too_large",
        "source_not_repairable",
        "x_post_daily_copy_validation_failed",
    }
)
PRE_X_RECOVERABLE_ERROR_CODES = frozenset(
    {
        "invalid_short_base_url",
    }
)
FAILED_PREFLIGHT_RECOVERY_REASON = "operator_same_day_compensation_v1"
FAILED_PREFLIGHT_PROVEN_CONFIG_ERROR_MESSAGES = {
    "x_post_schedule_material_preflight_shortage": (
        "not enough FIFO material candidates passed media preflight",
    ),
    "invalid_media_dimensions": (
        "media preflight failed: 素材分辨率或宽高比不符合X",
    ),
    "x_publish_unknown": (
        "存在待人工确认的发布结果，已暂停后续短剧发布",
    ),
}
FAILED_PREFLIGHT_RECOVERABLE_ERROR_CODES = frozenset(
    {
        "x_token_missing",
        "x_token_invalid",
        "x_upstream_error",
        "x_post_schedule_preflight_interrupted",
        *FAILED_PREFLIGHT_PROVEN_CONFIG_ERROR_MESSAGES,
    }
)
MATERIAL_OPERATOR_STOP_ERROR_CODE = (
    "x_post_schedule_operator_stopped_before_x"
)
MATERIAL_OPERATOR_STOP_RECOVERY_REASON = (
    "operator_same_day_material_operator_stop_recovery_v1"
)
FAILED_MEDIA_PREFLIGHT_RECOVERY_REASON = (
    "operator_same_day_failed_media_preflight_retry_v1"
)
FAILED_MEDIA_PREFLIGHT_ERROR_CODES = frozenset(
    {"invalid_media_codec", "invalid_media_dimensions", "media_too_large"}
)
BOUND_DRAMA_FAILED_MEDIA_RECOVERY_REASON = (
    "operator_bound_drama_failed_media_repair_v1"
)
BOUND_DRAMA_FAILED_MEDIA_ERROR_CODES = frozenset(
    {"invalid_media_dimensions"}
)
DRAMA_POOL_RETRYABLE_VALIDATION_CODES = frozenset(
    {"x_long_video_requires_premium"}
)
FAILED_PREFLIGHT_CORRECTIVE_RECOVERY_REASON = (
    "operator_same_day_corrective_retry_v1"
)
FAILED_PREFLIGHT_CORRECTIVE_ERROR_MESSAGES = {
    "x_post_schedule_operator_deferred_for_due_slot": (
        "operator deferred zero-write material preflight to protect "
        "scheduled drama slot",
    ),
    "x_post_pool_invalid_response": (
        "Material pool FIFO order is invalid",
    ),
    "x_post_schedule_preflight_failed": (
        "read-only candidate query failed: OperationalError",
    ),
    "x_long_video_requires_premium": (
        "Videos longer than 140 seconds require a token-confirmed X Premium subscription",
        "Videos longer than 1200 seconds require a token-confirmed X Premium subscription",
    ),
    "x_publish_unknown": (
        "存在待人工确认的发布结果，已暂停后续短剧发布",
    ),
}
FAILED_PREFLIGHT_CAPACITY_RECOVERY_REASON = (
    "operator_same_day_capacity_retry_v1"
)
FAILED_PREFLIGHT_CAPACITY_ERROR_MESSAGES = {
    "x_post_schedule_operator_deferred_for_due_slot": (
        "operator deferred zero-write material preflight to protect "
        "scheduled drama slot",
    ),
}
FAILED_PREFLIGHT_POST_CAPACITY_RECOVERY_REASON = (
    "operator_same_day_post_capacity_transient_retry_v1"
)
FAILED_PREFLIGHT_POST_CAPACITY_ERROR_MESSAGES = {
    "x_post_schedule_material_preflight_shortage": (
        "not enough FIFO material candidates passed media preflight",
    ),
}
FAILED_PREFLIGHT_VERIFIED_REPAIR_RECOVERY_REASON = (
    "operator_same_day_verified_repair_retry_v1"
)
FAILED_PREFLIGHT_VERIFIED_REPAIR_ERROR_MESSAGES = {
    "x_post_media_repair_invalid_response": (
        "unassigned Premium drama routing failed: "
        "X media repair probe does not meet the X video contract",
    ),
}
FAILED_PREFLIGHT_CODEFIX_COMPENSATION_REASON = (
    "operator_same_day_codefix_compensation_v1"
)
FAILED_PREFLIGHT_DRAMA_CAPABILITY_RECOVERY_REASON = (
    "operator_same_day_drama_capability_fallback_v1"
)
FAILED_PREFLIGHT_DRAMA_CAPABILITY_ERROR_MESSAGES = {
    "x_long_video_requires_premium": (
        "Videos longer than 140 seconds require a token-confirmed X Premium subscription",
        "Videos longer than 1200 seconds require a token-confirmed X Premium subscription",
    ),
}
FAILED_PREFLIGHT_TOKEN_REFRESH_RECOVERY_REASON = (
    "operator_same_day_preflight_token_refresh_v1"
)
FAILED_PREFLIGHT_TOKEN_REFRESH_ERROR_MESSAGES = {
    "x_account_not_publishable": (
        "X账号当前不可用于手动发布",
    ),
}
FAILED_PREFLIGHT_TRANSIENT_MEDIA_RECOVERY_REASON = (
    "operator_same_day_transient_media_retry_v1"
)
DRAMA_SCOPE_COMPENSATION_REASON = (
    "operator_same_day_drama_scope_compensation_v1"
)
PREVIOUS_DAY_STALE_CLAIM_RECOVERY_REASON = (
    "operator_previous_day_stale_claim_recovery_v1"
)
FAILED_PREFLIGHT_TRANSIENT_MEDIA_ERROR_MESSAGES = {
    "media_download_failed": (
        "素材下载响应中断:",
        "素材下载网络失败:",
        "素材下载失败(HTTP ",
    ),
}

QUEUE_FIELDS = (
    "account_id",
    "account_username",
    "source_date",
    "material_id",
    "content_id",
    "material_url",
    "material_name",
    "material_language",
    "drama_name",
    "tag",
    "description",
    "page_name",
    "page_id",
)

QUEUE_LEDGER_FIELDS = (
    "duration_policy_version",
    "copy_contract_version",
    "run_id",
    "catchup_run_id",
    "schedule_run_id",
    "manual_run_id",
    "run_date",
    "source_type",
    "body_template",
    "random_template_enabled",
    "account_drama_language",
    "account_drama_language_frozen",
    "delivery_mode",
    "relay_account_id",
    "relay_account_username",
    "material_key",
    "episode_key",
    "drama_replay_generation",
    "pool_item_id",
    "drama_pool_item_id",
    "pool_created_at",
    "drama_pool_created_at",
    "episode_number",
    "name_tag",
    "candidate_rank",
    "spend",
    "original_material_url",
    "media_repair_trigger_code",
    "media_repair_job_key",
    "media_repair_profile",
    "media_repair_source_sha256",
    "media_validation_mode",
    "preflight_sha256",
    "preflight_size",
    "preflight_duration",
    "facebook_violation_count",
    "tiktok_violation_count",
    "twitter_violation_count",
    "resource_audit_count",
    "dangerous_tag_count",
)

MEDIA_VALIDATION_PREFLIGHT = "preflight"
MEDIA_VALIDATION_DEFERRED = "deferred"
MEDIA_VALIDATION_MODES = frozenset(
    {MEDIA_VALIDATION_PREFLIGHT, MEDIA_VALIDATION_DEFERRED}
)

DIRECT_DELIVERY_MODE = "direct"
PREMIUM_RELAY_REPOST_MODE = "premium_relay_repost"
DURATION_PENDING_DELIVERY_MODE = "duration_pending"
DRAMA_DURATION_ROUTE_VERSION = 1
DRAMA_ROUTE_PENDING = "duration_pending"
DRAMA_ROUTE_WAITING_RELAY = "waiting_relay"
DRAMA_ROUTE_RESOLVED = "resolved"
DRAMA_ROUTE_STATES = frozenset(
    {
        DRAMA_ROUTE_PENDING,
        DRAMA_ROUTE_WAITING_RELAY,
        DRAMA_ROUTE_RESOLVED,
    }
)


def _unresolved_drama_duration_route_sql(queue_alias, route_alias):
    """Return the exact pre-resolution queue predicate for internal SQL."""
    q = queue_alias
    route = route_alias
    return (
        f"({q}.source_type='drama' "
        f"AND {q}.schedule_run_id IS NOT NULL "
        f"AND {route}.route_version={DRAMA_DURATION_ROUTE_VERSION} "
        f"AND (({route}.route_state='{DRAMA_ROUTE_PENDING}' "
        f"AND {q}.status='queued') OR "
        f"({route}.route_state='{DRAMA_ROUTE_WAITING_RELAY}' "
        f"AND {q}.status='waiting_relay')) "
        "AND NOT EXISTS(SELECT 1 FROM x_post_publish_log route_log "
        f"WHERE route_log.queue_id={q}.id) "
        "AND NOT EXISTS(SELECT 1 FROM x_post_repost_ledger route_repost "
        f"WHERE route_repost.queue_id={q}.id))"
    )


def _resolved_pre_attempt_drama_duration_route_sql(
    queue_alias,
    route_alias,
):
    """Return resolved routes safe to resume before the first X attempt."""
    q = queue_alias
    route = route_alias
    return (
        f"({q}.source_type='drama' "
        f"AND {q}.schedule_run_id IS NOT NULL "
        f"AND {q}.status='queued' "
        f"AND {q}.media_validation_mode='preflight' "
        f"AND length({q}.preflight_sha256)=64 "
        f"AND {q}.preflight_size>0 AND {q}.preflight_duration>0 "
        f"AND {route}.route_version={DRAMA_DURATION_ROUTE_VERSION} "
        f"AND {route}.route_state='{DRAMA_ROUTE_RESOLVED}' "
        f"AND {route}.resolved_at<>'' "
        f"AND {route}.preflight_width>0 "
        f"AND {route}.preflight_height>0 "
        "AND (NOT EXISTS(SELECT 1 FROM x_post_publish_log route_log "
        f"WHERE route_log.queue_id={q}.id) "
        "OR EXISTS(SELECT 1 FROM x_post_publish_log route_log "
        f"WHERE route_log.queue_id={q}.id "
        "AND route_log.status='reserved' "
        "AND route_log.attempt_count=0 "
        "AND route_log.unknown_outcome=0)) AND (("
        f"{route}.resolved_delivery_mode='{DIRECT_DELIVERY_MODE}' "
        f"AND {q}.delivery_mode='{DIRECT_DELIVERY_MODE}' "
        f"AND {q}.relay_account_id=0 "
        f"AND {q}.relay_account_username='' "
        "AND NOT EXISTS(SELECT 1 FROM x_post_repost_ledger route_repost "
        f"WHERE route_repost.queue_id={q}.id)) OR ("
        f"{route}.resolved_delivery_mode='{PREMIUM_RELAY_REPOST_MODE}' "
        f"AND {q}.delivery_mode='{PREMIUM_RELAY_REPOST_MODE}' "
        f"AND {q}.preflight_duration>CASE {q}.duration_policy_version WHEN 1 THEN 140 ELSE 1200 END "
        f"AND {q}.relay_account_id>0 "
        f"AND {q}.relay_account_id<>{q}.account_id "
        f"AND {q}.relay_account_username<>'' "
        "AND EXISTS(SELECT 1 FROM x_post_repost_ledger route_repost "
        f"WHERE route_repost.queue_id={q}.id "
        f"AND route_repost.run_date={q}.run_date "
        f"AND route_repost.target_account_id={q}.account_id "
        f"AND route_repost.relay_account_id={q}.relay_account_id "
        "AND route_repost.status='reserved' "
        "AND route_repost.source_attempt_count=0 "
        "AND route_repost.repost_attempt_count=0 "
        "AND route_repost.unknown_outcome=0 "
        "AND route_repost.source_post_id='' "
        "AND route_repost.source_post_url='' "
        "AND route_repost.repost_id=''))))"
    )


def _resumable_drama_duration_route_sql(queue_alias, route_alias):
    """Share the exact held/resumable route semantics across selectors."""
    return "(%s OR %s)" % (
        _unresolved_drama_duration_route_sql(queue_alias, route_alias),
        _resolved_pre_attempt_drama_duration_route_sql(
            queue_alias,
            route_alias,
        ),
    )


MATERIAL_RELAY_ASSIGNMENT_VERSION = "material-random-relay-v1"
DELIVERY_MODES = frozenset(
    {DIRECT_DELIVERY_MODE, PREMIUM_RELAY_REPOST_MODE}
)
COMPLIANCE_FIELD_ALIASES = {
    "facebook_violation_count": ("facebook_violation_count", "facebook_violations"),
    "tiktok_violation_count": ("tiktok_violation_count", "tiktok_violations"),
    "twitter_violation_count": ("twitter_violation_count", "twitter_violations"),
    "resource_audit_count": ("resource_audit_count", "resource_audit_violations"),
    "dangerous_tag_count": ("dangerous_tag_count", "dangerous_tags"),
}

# X keeps these historical validation results as audit evidence, but they no
# longer make a material unavailable or change newest-first ordering.
NONBLOCKING_MATERIAL_VALIDATION_CODES = frozenset(
    {
        "material_has_violation",
        "material_source_tag_unsafe",
        "material_tag_unsafe",
        "material_language_not_scheduled",
        "x_long_video_requires_premium",
    }
)
_NONBLOCKING_MATERIAL_VALIDATION_SQL = "(" + ",".join(
    "'%s'" % code for code in sorted(NONBLOCKING_MATERIAL_VALIDATION_CODES)
) + ")"
# These outcomes temporarily block publication without making the material a
# validation failure. They remain unbound and are reconsidered by every later
# natural material-pool preflight until the authoritative source gate opens.
DEFERRED_MATERIAL_VALIDATION_CODES = frozenset(
    {
        "drama_not_yet_deliverable",
    }
)
_DEFERRED_MATERIAL_VALIDATION_SQL = "(" + ",".join(
    "'%s'" % code for code in sorted(DEFERRED_MATERIAL_VALIDATION_CODES)
) + ")"
# Historical selectors collapsed missing, image, and inactive-video outcomes
# into these codes. They stay unavailable until revalidated, but candidate
# scans may revisit them so the current selector can clear or refine the code.
REVALIDATABLE_MATERIAL_VALIDATION_CODES = frozenset(
    {
        # A future drama delivery boundary is not a permanent failure. The
        # selector must reread deploy_time and may clear it only while the
        # successfully prepared queue is frozen.
        "drama_not_yet_deliverable",
        # Source mappings can be corrected after admission. Revisit the exact
        # material with the current selector; this never treats ambiguity as
        # valid or clears the stored error before successful full preflight.
        "drama_mapping_ambiguous",
        # Pool/operator-manual routing now resolves language from the drama.
        # A fresh source/media check must still pass before clearing history.
        "material_metadata_invalid",
        "drama_language_missing",
        "drama_language_invalid",
        "drama_language_ambiguous",
        # Product restrictions were removed for operator-selected materials.
        # Revisit historical failures through full source/media preflight.
        "material_product_mismatch",
        "material_not_found_or_ineligible",
        "material_not_video",
        "material_inactive",
        "material_deleted_image_unsupported",
        # Missing database durations can now be measured from the media file.
        "material_duration_missing",
        # An old selector may have rejected against the former duration cap.
        # Preserve that error until a new full source/media preflight passes.
        "material_duration_exceeds_limit",
        # Media-only failures are safe to revisit. The current source metadata
        # and final publish-time download/probe decide whether the item is now
        # usable; other identity/mapping and unknown-result errors remain
        # excluded from this list.
        "media_download_failed",
        "media_download_incomplete",
        "media_download_length_mismatch",
        "invalid_media_codec",
        "invalid_media_dimensions",
        "invalid_media_duration",
        "invalid_media_frame_rate",
        "invalid_media_response",
        "invalid_media_scan",
        "invalid_media_type",
        "source_not_repairable",
        "repaired_media_invalid",
        "x_post_media_repair_invalid_response",
        "x_post_media_repair_unreachable",
        "cos_upload_failed",
    }
)
_REVALIDATABLE_MATERIAL_VALIDATION_SQL = "(" + ",".join(
    "'%s'" % code for code in sorted(REVALIDATABLE_MATERIAL_VALIDATION_CODES)
) + ")"
MATERIAL_CAPACITY_PROOF_PRESERVED_ERROR_CODES = frozenset(
    NONBLOCKING_MATERIAL_VALIDATION_CODES
    | REVALIDATABLE_MATERIAL_VALIDATION_CODES
)
_MATERIAL_CAPACITY_PROOF_PRESERVED_ERROR_SQL = "(" + ",".join(
    "'%s'" % code
    for code in sorted(MATERIAL_CAPACITY_PROOF_PRESERVED_ERROR_CODES)
) + ")"
MATERIAL_FIFO_SKIP_CODES = frozenset(
    {
        "drama_not_yet_deliverable",
        "material_source_tag_unsafe",
        "material_tag_unsafe",
        "material_language_not_scheduled",
        "x_long_video_requires_premium",
    }
)
SCHEDULE_RUN_LEASE_SECONDS = 2 * 60 * 60

BEIJING_TZ = timezone(timedelta(hours=8))

_SECRET_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(
        r"(?i)(access_token|refresh_token|client_secret|code_verifier|authorization)"
        r"(\s*[:=]\s*)([^\s,;&]+)"
    ),
)


class XPostError(RuntimeError):
    """Stable, secret-safe error passed across the internal sidecar boundary."""

    def __init__(self, code, message, status=400, unknown_outcome=False):
        self.code = _clean_token(code, "error code", 64)
        self.status = int(status or 400)
        self.unknown_outcome = bool(unknown_outcome)
        super().__init__(redact_text(message, 500))


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def redact_text(value, limit=1000):
    text = str(value or "").replace("\x00", " ").replace("\r", " ").replace("\n", " ")
    for pattern in _SECRET_PATTERNS:
        if pattern.pattern.lower().startswith("(?i)\\bbearer"):
            text = pattern.sub("Bearer [redacted]", text)
        else:
            text = pattern.sub(lambda match: match.group(1) + match.group(2) + "[redacted]", text)
    return text.strip()[: max(1, int(limit))]


def _clean_token(value, label, limit=128):
    value = str(value or "").strip()
    if not value or len(value) > limit or not re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
        raise ValueError("invalid %s" % label)
    return value


def _clean_text(value, label, limit=500, forbidden=""):
    value = str(value or "").strip()
    if not value or len(value) > limit or any(ord(char) < 32 for char in value):
        raise XPostError("invalid_request", "%s无效" % label, 400)
    if any(char in value for char in forbidden):
        raise XPostError("invalid_request", "%s包含保留分隔符" % label, 400)
    return value


def _positive_int(value, label):
    if isinstance(value, bool):
        raise XPostError("invalid_request", "%s无效" % label, 400)
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        raise XPostError("invalid_request", "%s无效" % label, 400) from None
    if parsed <= 0 or parsed > 9223372036854775807:
        raise XPostError("invalid_request", "%s无效" % label, 400)
    return parsed


def _w2a_channel_for_duration(value, *, duration_policy_version=2):
    if isinstance(value, bool):
        raise XPostError("invalid_request", "视频时长无效", 400)
    try:
        duration = float(value)
    except (TypeError, ValueError, OverflowError):
        raise XPostError("invalid_request", "视频时长无效", 400) from None
    if not math.isfinite(duration) or duration < 0 or duration > PREMIUM_MAX_DURATION_SECONDS:
        raise XPostError("invalid_request", "视频时长无效", 400)
    # Images have no video duration and retain the existing short-channel
    # attribution contract. Sub-half-second non-zero videos remain invalid.
    if duration == 0:
        return "short"
    if duration < 0.5:
        raise XPostError("invalid_request", "视频时长无效", 400)
    return "long" if duration > duration_policy.standard_limit({"duration_policy_version": duration_policy_version}) else "short"


def build_w2a_url(params, *, duration_policy_version=2):
    """Build the exact Dramawave W2A attribution URL with fixed field order."""
    if not isinstance(params, dict):
        raise XPostError("invalid_request", "W2A参数必须是对象", 400)
    required = {
        "username", "timestamp", "material_language", "drama_name", "tag",
        "log_id", "page_name", "page_id", "material_name", "material_id",
        "queue_id", "content_id", "video_duration_seconds",
    }
    missing = sorted(required.difference(params))
    unknown = sorted(set(params).difference(required))
    if missing or unknown:
        raise XPostError("invalid_request", "W2A参数字段不完整或包含未知字段", 400)

    username = str(params["username"] or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,50}", username):
        raise XPostError("invalid_request", "X用户名无效", 400)
    timestamp = _positive_int(params["timestamp"], "时间戳")
    log_id = _positive_int(params["log_id"], "日志ID")
    language = _clean_text(params["material_language"], "素材语言", 32, "*[]")
    drama_name = _clean_text(params["drama_name"], "剧名", 255, "*[]")
    tag = _clean_text(params["tag"], "标签", 255, "*[]")
    page_name = _clean_text(params["page_name"], "page名", 255)
    page_id = _clean_token(params["page_id"], "page_id", 64)
    material_name = _clean_text(params["material_name"], "素材名", 255)
    material_id = _clean_token(params["material_id"], "素材ID", 128)
    queue_id = _positive_int(params["queue_id"], "队列ID")
    content_id = _clean_token(params["content_id"], "content_id", 128)
    channel = _w2a_channel_for_duration(params["video_duration_seconds"], duration_policy_version=duration_policy_version)

    campaign = "yingliang_post_CLV_VL_%s*%snone%s*%s*%s*%s" % (
        username, timestamp, language, drama_name, tag, log_id,
    )
    query = urllib.parse.urlencode(
        (
            ("c", campaign),
            ("af_adset", page_name),
            ("af_adset_id", page_id),
            ("af_ad", "%s_contentid[%s]" % (material_name, content_id)),
            ("af_ad_id", material_id),
            ("af_channel", channel),
            ("af_c_id", str(queue_id)),
            ("af_dp", content_id),
        ),
        quote_via=urllib.parse.quote,
        safe="*",
    )
    return W2A_BASE_URL + "?" + query


def _validate_w2a_url(url):
    parsed = urllib.parse.urlsplit(str(url or ""))
    base = urllib.parse.urlsplit(W2A_BASE_URL)
    if (
        parsed.scheme != "https" or parsed.hostname != base.hostname or parsed.port is not None
        or parsed.username is not None or parsed.password is not None or parsed.path != base.path
        or parsed.fragment
    ):
        raise XPostError("invalid_short_link_target", "短链目标不是允许的W2A地址", 400)
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    expected = ["c", "af_adset", "af_adset_id", "af_ad", "af_ad_id", "af_channel", "af_c_id", "af_dp"]
    if [key for key, _value in pairs] != expected or any(not value for _key, value in pairs):
        raise XPostError("invalid_short_link_target", "W2A参数不完整", 400)
    values = dict(pairs)
    v2 = re.fullmatch(r"yingliang_post_CLV_VL_x_[1-9][0-9]*\*[^*]+\*[^*]+\*[^*]+\*[1-9][0-9]*", values.get("c", ""))
    if not (v2 and re.fullmatch(r"[1-9][0-9]*", values.get("af_channel", ""))) and values.get("af_channel") not in {"AIpost", "short", "long"}:
        raise XPostError("invalid_short_link_target", "W2A渠道无效", 400)
    return str(url)


def _build_short_url(short_base_url, log_id):
    log_id = _positive_int(log_id, "日志ID")
    parsed = urllib.parse.urlsplit(str(short_base_url or "").rstrip("/"))
    if (
        parsed.scheme != "https"
        or parsed.hostname != "gy.g2flow.com"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path.rstrip("/") != "/s2l"
        or parsed.query
        or parsed.fragment
    ):
        raise XPostError("invalid_short_base_url", "短链基础地址无效", 500)
    base = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))
    from features.x_posts.shared_short_links import allocate
    allocated = allocate(base, log_id)
    if allocated is not None:
        return allocated
    return "%s/%s.html" % (base, log_id)


def _tweet_char_weight(char):
    value = ord(char)
    if (
        value <= 0x10FF
        or 0x2000 <= value <= 0x200D
        or 0x2010 <= value <= 0x201F
        or 0x2032 <= value <= 0x2037
    ):
        return 1
    return 2


X_POST_HASHTAGS = "#shortdrama #shortfilms #tvdrama #aidrama #dramawave"
DEFAULT_MATERIAL_POST_TEMPLATE = (
    "🎬 {{drama_name}}\n"
    "{{desc}}\n\n"
    + X_POST_HASHTAGS
)
DEFAULT_DRAMA_POST_TEMPLATE = (
    "🎬 {{drama_name}}\n"
    "Episode {{episode_number}}\n"
    "{{desc}}\n\n"
    + X_POST_HASHTAGS
)
POST_TEMPLATE_MACRO_RE = re.compile(r"\{\{([a-z_]+)\}\}")
POST_TEMPLATE_ALLOWED_MACROS = frozenset(
    {"drama_name", "episode_number", "desc", "url", "m_url"}
)


def _default_post_template(source_type):
    source_type = _schedule_source_type(source_type)
    return (
        DEFAULT_DRAMA_POST_TEMPLATE
        if source_type == "drama"
        else DEFAULT_MATERIAL_POST_TEMPLATE
    )


def _normalize_post_template(value, source_type):
    if source_type == "drama" and "{{m_url}}" in str(value or ""):
        raise XPostError("invalid_post_template", "剧集池没有 Moboreels 素材 story_id，请从素材发布入口使用 m_url", 400)
    if "{{m_url}}" in str(value or "") and "{{url}}" in str(value or ""):
        raise XPostError("invalid_post_template", "Moboreels 推广宏与旧 url 宏不能在同一模板混用", 400)
    source_type = _schedule_source_type(source_type)
    if value in (None, ""):
        value = _default_post_template(source_type)
    template = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not template or len(template) > 2000:
        raise XPostError(
            "invalid_post_template",
            "X Post描述模板不能为空且不能超过2000个字符",
            400,
        )
    if any(ord(char) < 32 and char not in {"\n", "\t"} for char in template):
        raise XPostError("invalid_post_template", "X Post描述模板包含无效字符", 400)
    macros = POST_TEMPLATE_MACRO_RE.findall(template)
    unmatched = POST_TEMPLATE_MACRO_RE.sub("", template)
    if "{{" in unmatched or "}}" in unmatched:
        raise XPostError(
            "invalid_post_template",
            "X Post描述模板包含不完整或格式无效的宏",
            400,
        )
    unknown = sorted(set(macros) - POST_TEMPLATE_ALLOWED_MACROS)
    if unknown:
        raise XPostError(
            "invalid_post_template",
            "X Post描述模板包含不支持的宏: %s" % "、".join(unknown),
            400,
        )
    required = {"drama_name", "desc"}
    if source_type == "drama":
        required.add("episode_number")
    missing = sorted(required - set(macros))
    if missing:
        raise XPostError(
            "invalid_post_template",
            "X Post描述模板缺少必需宏: %s" % "、".join(missing),
            400,
        )
    repeated = sorted(macro for macro in set(macros) if macros.count(macro) > 1)
    if repeated:
        raise XPostError(
            "invalid_post_template",
            "X Post描述模板宏不能重复: %s" % "、".join(repeated),
            400,
        )
    if source_type == "material" and "episode_number" in macros:
        raise XPostError(
            "invalid_post_template",
            "素材池模板不支持episode_number宏",
            400,
        )
    return template


def _tweet_text_weight(value):
    return sum(_tweet_char_weight(char) for char in str(value or ""))


def _normalize_post_field(value, label, maximum):
    normalized = re.sub(r"\s+", " ", str(value or "")).strip()
    if (
        not normalized
        or len(normalized) > maximum
        or any(ord(char) < 32 for char in normalized)
    ):
        raise XPostError("invalid_request", "%s无效" % label, 400)
    return normalized


def _render_post_text(
    short_url,
    drama_name,
    description,
    episode_number=None,
    body_template=None,
    m_url=None,
):
    """Render a validated frozen template while truncating only ``desc``."""
    parsed = urllib.parse.urlsplit(str(short_url or ""))
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise XPostError("invalid_request", "短链无效", 400)
    normalized_name = _normalize_post_field(drama_name, "剧名", 500)
    normalized_description = _normalize_post_field(description, "剧描述", 10000)
    source_type = "drama" if episode_number is not None else "material"
    template = _normalize_post_template(body_template, source_type)
    substitutions = {
        "drama_name": normalized_name,
        "url": str(short_url),
        "m_url": m_url or "https://ai.yingliangads.com/m/preview",
    }
    if episode_number is not None:
        substitutions["episode_number"] = str(_positive_int(
            episode_number,
            "episode_number",
        ))
    before_description, after_description = template.split("{{desc}}", 1)
    for macro, replacement in substitutions.items():
        marker = "{{%s}}" % macro
        before_description = before_description.replace(marker, replacement)
        after_description = after_description.replace(marker, replacement)
    mandatory_weight = (
        _tweet_text_weight(before_description)
        + _tweet_text_weight(after_description)
    )
    remaining = 280 - mandatory_weight
    if remaining < 1:
        raise XPostError("x_post_copy_too_long", "X Post固定文案超过字数限制", 409)
    description_weight = _tweet_text_weight(normalized_description)
    if description_weight <= remaining:
        rendered_description = normalized_description
    else:
        ellipsis = "…"
        budget = remaining - _tweet_char_weight(ellipsis)
        if budget < 1:
            raise XPostError("x_post_copy_too_long", "X Post没有可用的描述空间", 409)
        selected = []
        used = 0
        for char in normalized_description:
            weight = _tweet_char_weight(char)
            if used + weight > budget:
                break
            selected.append(char)
            used += weight
        rendered_description = "".join(selected).rstrip() + ellipsis
    if not rendered_description.strip(" …"):
        raise XPostError("x_post_copy_too_long", "X Post描述截断后为空", 409)
    return before_description + rendered_description + after_description


def build_post_text(short_url, drama_name, description, body_template=None, *, copy_contract_version=1, m_url=None):
    if copy_contract_version == 2:
        from features.x_video_publish.templates import render_caption
        return render_caption(body_template, drama_name, description, short_url, m_url=m_url)
    if copy_contract_version != 1:
        raise XPostError("invalid_post_template", "Unknown copy contract version", 400)
    return _render_post_text(
        short_url,
        drama_name,
        description,
        body_template=body_template,
        m_url=m_url,
    )


def build_drama_episode_post_text(
    short_url,
    sub_num,
    drama_name,
    description,
    body_template=None,
    m_url=None,
):
    return _render_post_text(
        short_url,
        drama_name,
        description,
        episode_number=sub_num,
        body_template=body_template,
        m_url=m_url,
    )


def _validate_post_storage_layout(
    public_root,
    *,
    mount_root=DEFAULT_STORAGE_MOUNT_ROOT,
    storage_root=DEFAULT_STORAGE_ROOT,
):
    """Resolve the fixed production layout and prove it is still on the mount."""
    mount = Path(mount_root)
    storage = Path(storage_root)
    public = Path(public_root)
    if not all(path.is_absolute() for path in (mount, storage, public)):
        raise XPostError("x_post_storage_unavailable", "X Post存储路径必须为绝对路径", 503)
    if not mount.exists() or not mount.is_dir() or mount.is_symlink():
        raise XPostError("x_post_storage_unavailable", "X Post数据盘挂载点无效", 503)
    if not os.path.ismount(str(mount)):
        raise XPostError("x_post_storage_unavailable", "X Post数据盘未挂载", 503)
    for path in (storage, public):
        if not path.exists() or not path.is_dir() or path.is_symlink():
            raise XPostError("x_post_storage_unavailable", "X Post存储目录无效", 503)
    try:
        mount_resolved = mount.resolve(strict=True)
        storage_resolved = storage.resolve(strict=True)
        public_resolved = public.resolve(strict=True)
        devices = {
            mount_resolved.stat().st_dev,
            storage_resolved.stat().st_dev,
            public_resolved.stat().st_dev,
        }
    except OSError:
        raise XPostError("x_post_storage_unavailable", "X Post存储目录无法解析", 503) from None
    expected_public = storage_resolved / "s2l"
    media_work = storage_resolved / "media-work"
    if (
        storage_resolved.parent != mount_resolved
        or public_resolved != expected_public
        or public_resolved.parent != storage_resolved
        or len(devices) != 1
    ):
        raise XPostError("x_post_storage_unavailable", "X Post存储目录不符合固定布局", 503)
    if (
        not media_work.exists()
        or not media_work.is_dir()
        or media_work.is_symlink()
    ):
        raise XPostError("x_post_storage_unavailable", "X Post媒体工作目录无效", 503)
    try:
        media_work_resolved = media_work.resolve(strict=True)
        if (
            media_work_resolved.parent != storage_resolved
            or media_work_resolved.stat().st_dev != mount_resolved.stat().st_dev
        ):
            raise XPostError(
                "x_post_storage_unavailable", "X Post媒体工作目录不在数据盘", 503
            )
    except OSError:
        raise XPostError("x_post_storage_unavailable", "X Post媒体工作目录无法解析", 503) from None
    return {
        "mount": mount_resolved,
        "storage": storage_resolved,
        "public": public_resolved,
        "media_work": media_work_resolved,
    }


def _fsync_directory(path):
    """Persist directory metadata on POSIX; Windows has no directory fsync."""
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(str(path), flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_existing_short_redirect(path):
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(path), flags)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o644)
        else:
            os.chmod(path, 0o644)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    _fsync_directory(path.parent)


def write_short_redirect(public_root, log_id, long_url, *, durable_storage=None):
    from features.x_posts.shared_short_links import write_allocated
    target = _validate_w2a_url(long_url)
    allocated = write_allocated(DEFAULT_SHORT_BASE_URL, log_id, target, _write_short_redirect_file)
    if allocated is not None:
        return allocated
    return _write_short_redirect_file(public_root, log_id, target, durable_storage=durable_storage)


def _write_short_redirect_file(public_root, log_id, long_url, *, durable_storage=None):
    """Atomically create an immutable ``<log_id>.html`` redirect page."""
    target = _validate_w2a_url(long_url)
    log_id = _positive_int(log_id, "日志ID")
    if durable_storage is not None:
        if not isinstance(durable_storage, dict):
            raise XPostError("x_post_storage_unavailable", "X Post持久存储配置无效", 503)
        layout = _validate_post_storage_layout(
            public_root,
            mount_root=durable_storage.get("mount_root", DEFAULT_STORAGE_MOUNT_ROOT),
            storage_root=durable_storage.get("storage_root", DEFAULT_STORAGE_ROOT),
        )
        root = layout["public"]
    else:
        configured_root = Path(public_root).expanduser()
        if configured_root.exists() and configured_root.is_symlink():
            raise XPostError("short_link_write_failed", "短链目录不能是符号链接", 500)
        configured_root.mkdir(parents=True, exist_ok=True)
        root = configured_root.resolve()
    if not root.is_dir():
        raise XPostError("short_link_write_failed", "短链目录无效", 500)
    try:
        os.chmod(root, 0o755)
    except OSError as exc:
        raise XPostError("short_link_write_failed", "短链目录权限设置失败: %s" % exc, 500) from None
    destination = root / (str(log_id) + ".html")
    escaped = html.escape(target, quote=True)
    js_target = json.dumps(target, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    payload = (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        "<meta http-equiv=\"Cache-Control\" content=\"no-store\">"
        "<meta http-equiv=\"refresh\" content=\"0;url=%s\">"
        "<link rel=\"canonical\" href=\"%s\"><title>Redirecting</title>"
        "<script>location.replace(%s);</script></head>"
        "<body><a rel=\"noreferrer\" href=\"%s\">Continue</a></body></html>\n"
        % (escaped, escaped, js_target, escaped)
    ).encode("utf-8")
    if destination.exists():
        if destination.is_symlink():
            raise XPostError("short_link_conflict", "短链文件不能是符号链接", 409)
        try:
            if destination.is_file() and destination.read_bytes() == payload:
                _sync_existing_short_redirect(destination)
                return destination
        except OSError as exc:
            raise XPostError(
                "short_link_write_failed",
                "短链文件持久化失败: %s" % exc,
                500,
            ) from None
        raise XPostError("short_link_conflict", "该日志ID的短链已存在且目标不同", 409)
    fd, temporary = tempfile.mkstemp(prefix=".%s." % destination.name, dir=str(root))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o644)
            else:
                os.chmod(temporary, 0o644)
            os.fsync(handle.fileno())
        if durable_storage is not None:
            refreshed = _validate_post_storage_layout(
                public_root,
                mount_root=durable_storage.get("mount_root", DEFAULT_STORAGE_MOUNT_ROOT),
                storage_root=durable_storage.get("storage_root", DEFAULT_STORAGE_ROOT),
            )
            if refreshed["public"] != root:
                raise XPostError("x_post_storage_unavailable", "X Post存储挂载身份已变化", 503)
        os.replace(temporary, destination)
        _fsync_directory(root)
    except XPostError:
        raise
    except OSError as exc:
        raise XPostError("short_link_write_failed", "短链页面写入失败: %s" % exc, 500) from None
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return destination


def preflight_post_storage(
    public_root,
    *,
    mount_root=DEFAULT_STORAGE_MOUNT_ROOT,
    storage_root=DEFAULT_STORAGE_ROOT,
    minimum_free_bytes=(DEFAULT_MAX_MEDIA_BYTES * 3) + (64 * 1024 * 1024),
):
    """Fail closed before a daily plan if durable redirect storage is unsafe."""
    layout = _validate_post_storage_layout(
        public_root,
        mount_root=mount_root,
        storage_root=storage_root,
    )
    storage_resolved = layout["storage"]
    public_resolved = layout["public"]
    try:
        free_bytes = int(shutil.disk_usage(storage_resolved).free)
    except OSError:
        raise XPostError("x_post_storage_unavailable", "X Post存储空间无法读取", 503) from None
    if free_bytes < _positive_int(minimum_free_bytes, "存储可用空间下限"):
        raise XPostError("x_post_storage_unavailable", "X Post数据盘可用空间不足", 503)

    for probe_root in (public_resolved, layout["media_work"]):
        source = probe_root / (".preflight-%s.tmp" % secrets.token_hex(12))
        destination = probe_root / (".preflight-%s.ok" % secrets.token_hex(12))
        file_descriptor = None
        directory_descriptor = None
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            if hasattr(os, "O_BINARY"):
                flags |= os.O_BINARY
            file_descriptor = os.open(str(source), flags, 0o600)
            os.write(file_descriptor, b"x-post-storage-preflight\n")
            os.fsync(file_descriptor)
            os.close(file_descriptor)
            file_descriptor = None
            os.replace(source, destination)
            if destination.read_bytes() != b"x-post-storage-preflight\n":
                raise OSError("storage probe content mismatch")
            destination.unlink()
            if os.name != "nt":
                directory_descriptor = os.open(str(probe_root), os.O_RDONLY)
                os.fsync(directory_descriptor)
        except OSError:
            raise XPostError(
                "x_post_storage_unavailable",
                "X Post存储未通过原子写入检查",
                503,
            ) from None
        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)
            if directory_descriptor is not None:
                os.close(directory_descriptor)
            for path in (source, destination):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
    return {"ready": True, "mounted": True, "atomic_write": True}


# The pool joins on pool_item_id OR material_key. Its material-key branch
# cannot use the historical partial index without an explicit nonempty
# predicate, so keep a full lookup index for existing reader processes too.
POOL_MATERIAL_LOOKUP_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_x_post_queue_material_lookup "
    "ON x_post_queue(material_key)"
)


def _connect(db_path):
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _date_value(value, label):
    value = str(value or "").strip()
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise XPostError("invalid_request", "%s必须为YYYY-MM-DD" % label, 400) from None
    return value


def _beijing_today():
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _legacy_run_date(created_at):
    value = str(created_at or "").strip()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(BEIJING_TZ).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError):
        raise XPostError(
            "x_post_storage_conflict",
            "历史X发布队列缺少可解析的创建时间，迁移已中止",
            500,
        ) from None


def normalize_material_key(value, error_code="invalid_request", *, allow_episode=False):
    raw = str(value or "").strip()
    if allow_episode:
        from features.x_video_publish.material_identity import is_episode_id, normalize_material_id
        if is_episode_id(raw):
            return normalize_material_id(raw)
    if not re.fullmatch(r"[0-9]+", raw):
        raise XPostError(error_code, "素材ID必须为正十进制整数", 500 if error_code != "invalid_request" else 400)
    parsed = int(raw)
    if parsed <= 0 or parsed > 9223372036854775807:
        raise XPostError(error_code, "素材ID超出允许范围", 500 if error_code != "invalid_request" else 400)
    return str(parsed)


def _catchup_reason(value):
    reason = str(value or "").strip()
    if reason != "scope_expansion_v1":
        raise XPostError(
            "invalid_request",
            "补发原因必须为scope_expansion_v1",
            400,
        )
    return reason


def _configured_account_scope(values):
    if not isinstance(values, (list, tuple)):
        raise XPostError(
            "invalid_request",
            "configured_account_ids必须为有序数组",
            400,
        )
    normalized = tuple(
        _positive_int(value, "configured_account_ids")
        for value in values
    )
    if (
        not normalized
        or len(normalized) > MAX_DAILY_BATCH_SIZE
        or len(set(normalized)) != len(normalized)
    ):
        raise XPostError(
            "invalid_request",
            "configured_account_ids必须包含1到%s个互异正整数"
            % MAX_DAILY_BATCH_SIZE,
            400,
        )
    return normalized


def _stored_account_ids(value, expected_count=None):
    try:
        decoded = json.loads(str(value or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        raise XPostError(
            "x_post_storage_conflict",
            "补发批次账号快照无效",
            500,
        ) from None
    try:
        normalized = _configured_account_scope(decoded)
    except XPostError:
        raise XPostError(
            "x_post_storage_conflict",
            "补发批次账号快照无效",
            500,
        ) from None
    if expected_count is not None and len(normalized) != int(expected_count):
        raise XPostError(
            "x_post_storage_conflict",
            "补发批次账号快照数量异常",
            500,
        )
    return normalized


def _nonnegative_int(value, label, default=0):
    if value in (None, ""):
        return int(default)
    if isinstance(value, bool):
        raise XPostError("invalid_request", "%s无效" % label, 400)
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        raise XPostError("invalid_request", "%s无效" % label, 400) from None
    if parsed < 0 or parsed > 2147483647:
        raise XPostError("invalid_request", "%s无效" % label, 400)
    return parsed


def _nonnegative_float(value, label, default=0.0):
    if value in (None, ""):
        return float(default)
    if isinstance(value, bool):
        raise XPostError("invalid_request", "%s无效" % label, 400)
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        raise XPostError("invalid_request", "%s无效" % label, 400) from None
    if parsed < 0 or not math.isfinite(parsed):
        raise XPostError("invalid_request", "%s无效" % label, 400)
    return parsed


def _compliance_counts(payload, require_all=False):
    """Normalize audit-only X compliance evidence."""
    if "compliance_counts" in payload:
        compliance = payload.get("compliance_counts")
        if not isinstance(compliance, dict):
            raise XPostError("invalid_request", "compliance_counts必须为对象", 400)
    else:
        compliance = {}
    result = {}
    for field, aliases in COMPLIANCE_FIELD_ALIASES.items():
        supplied = []
        for container in (payload, compliance):
            for alias in aliases:
                if alias not in container:
                    continue
                raw_value = container.get(alias)
                if raw_value in (None, ""):
                    raise XPostError("invalid_request", "%s缺少明确证据" % field, 400)
                supplied.append(_nonnegative_int(raw_value, field))
        if not supplied:
            if require_all:
                raise XPostError("invalid_request", "%s缺少明确证据" % field, 400)
            result[field] = 0
            continue
        if len(set(supplied)) != 1:
            raise XPostError("invalid_request", "%s证据冲突" % field, 400)
        result[field] = supplied[0]
    return result


def _material_validation_availability(error_code):
    error_code = str(error_code or "")
    if not error_code or error_code in NONBLOCKING_MATERIAL_VALIDATION_CODES:
        return "available"
    if error_code in DEFERRED_MATERIAL_VALIDATION_CODES:
        return "deferred"
    return "validation_failed"


def _material_validation_is_blocking(error_code):
    """Compatibility helper: true only for durable validation failures."""
    return _material_validation_availability(error_code) == "validation_failed"


def _material_fifo_selection_matches(
    pool_rows,
    prepared,
    account_ids,
    premium_account_ids,
    *,
    validation_cutoff="",
    capacity_skips=None,
    material_language_capacities=None,
):
    """Replay the account-aware FIFO boundary from durable pool evidence."""
    actual_by_pool = {
        int(values["pool_item_id"]): values for values in prepared
    }
    account_id_set = {int(value) for value in account_ids}
    try:
        premium_ids = {
            int(value) for value in (premium_account_ids or [])
        }
    except (TypeError, ValueError, OverflowError):
        return False
    if not premium_ids.issubset(account_id_set):
        return False
    selected_pool_ids = set()
    try:
        capacity_skip_by_pool = {
            int(item["pool_item_id"]): item
            for item in (capacity_skips or [])
        }
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if len(capacity_skip_by_pool) != len(capacity_skips or []):
        return False
    try:
        capacities = {
            canonical_drama_language(language): int(count)
            for language, count in (material_language_capacities or {}).items()
        }
    except (TypeError, ValueError, OverflowError):
        return False
    if any(count <= 0 for count in capacities.values()):
        return False
    consumed_capacity_skips = set()
    selected_language_counts = {}
    cutoff = str(validation_cutoff or "")
    for pool in pool_rows:
        pool_id = int(pool["id"])
        if len(selected_pool_ids) == len(actual_by_pool):
            # A partial mixed-language batch can have capacity proofs after
            # its last selected item. Validate those proofs too; unrelated
            # older rows are outside the selected FIFO prefix.
            if consumed_capacity_skips == set(capacity_skip_by_pool):
                break
            if pool_id not in capacity_skip_by_pool:
                continue
        values = actual_by_pool.get(pool_id)
        if values is not None:
            account_id = int(values["account_id"])
            try:
                material_language = canonical_drama_language(
                    values.get("material_language")
                )
            except (TypeError, ValueError):
                return False
            try:
                duration = float(values.get("preflight_duration", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                return False
            delivery_mode = str(
                values.get("delivery_mode", DIRECT_DELIVERY_MODE) or ""
            )
            relay_account_id = int(values.get("relay_account_id") or 0)
            if (
                not math.isfinite(duration)
                or duration < 0
                or (
                    duration > duration_policy.standard_limit(values)
                    and delivery_mode == DIRECT_DELIVERY_MODE
                    and account_id not in premium_ids
                )
                or (
                    delivery_mode == PREMIUM_RELAY_REPOST_MODE
                    and (
                        duration <= duration_policy.standard_limit(values)
                        or relay_account_id <= 0
                        or relay_account_id == account_id
                    )
                )
            ):
                return False
            selected_language_counts[material_language] = (
                selected_language_counts.get(material_language, 0) + 1
            )
            if str(pool["last_error_code"] or "") in (
                DEFERRED_MATERIAL_VALIDATION_CODES
            ):
                # A historical defer may be cleared only by a candidate that
                # carries the deploy_time returned by the current read-only
                # source selection, and only after that boundary has passed.
                try:
                    deploy_time = int(values.get("drama_deploy_time"))
                except (TypeError, ValueError, OverflowError):
                    return False
                if (
                    deploy_time < 0
                    or deploy_time > MAX_SUPPORTED_EPOCH_SECONDS
                    or deploy_time > int(time.time())
                ):
                    return False
            selected_pool_ids.add(pool_id)
            continue

        error_code = str(pool["last_error_code"] or "")
        checked_at = str(pool["last_checked_at"] or "")
        capacity_skip = capacity_skip_by_pool.get(pool_id)
        if capacity_skip is not None:
            try:
                skip_language = canonical_drama_language(
                    capacity_skip.get("material_language")
                )
            except (TypeError, ValueError):
                return False
            if (
                (
                    error_code
                    and error_code
                    not in MATERIAL_CAPACITY_PROOF_PRESERVED_ERROR_CODES
                )
                or str(pool["material_id"] or "")
                != str(capacity_skip.get("material_id", "") or "")
                or str(pool["source_material_language"] or "")
                != skip_language
                or not cutoff
                or not str(pool["source_hydrated_at"] or "")
                or str(pool["source_hydrated_at"] or "") < cutoff
                or str(capacity_skip.get("reason", "") or "")
                != "language_capacity_full"
                or selected_language_counts.get(skip_language, 0)
                != capacities.get(skip_language, 0)
            ):
                return False
            consumed_capacity_skips.add(pool_id)
            continue
        checked_in_this_preflight = bool(
            error_code in MATERIAL_FIFO_SKIP_CODES
            and (not cutoff or (checked_at and checked_at >= cutoff))
        )
        if error_code in REVALIDATABLE_MATERIAL_VALIDATION_CODES:
            # A historical media/source failure cannot authorize a FIFO jump.
            # It must have been reread by this claimed run.
            checked_in_this_preflight = bool(
                cutoff and checked_at and checked_at >= cutoff
            )
        if error_code in DEFERRED_MATERIAL_VALIDATION_CODES:
            # Unlike historical nonblocking evidence, a delivery-time skip is
            # safe only after this claimed run has reread the source boundary.
            # This prevents an old future-time result from authorizing a FIFO
            # jump without a current selector pass.
            checked_in_this_preflight = bool(
                cutoff and checked_at and checked_at >= cutoff
            )
        if not checked_in_this_preflight:
            return False
    return (
        selected_pool_ids == set(actual_by_pool)
        and consumed_capacity_skips == set(capacity_skip_by_pool)
    )


# Additive reporting migration. These literal statements can also be applied in
# one online transaction, so already-running publishers need no restart.
# Bootstrap timestamps reflect observation time, never a claimed historical state.
SCHEDULE_CONFIG_AUDIT_DDL = (
    "CREATE TABLE IF NOT EXISTS x_post_schedule_config_audit ("
    "source_type TEXT NOT NULL,config_version INTEGER NOT NULL,"
    "snapshot_json TEXT NOT NULL,created_at TEXT NOT NULL,"
    "PRIMARY KEY(source_type,config_version))",
    "CREATE TRIGGER IF NOT EXISTS trg_x_post_schedule_config_audit_insert "
    "AFTER INSERT ON x_post_schedule_config BEGIN "
    "INSERT OR IGNORE INTO x_post_schedule_config_audit "
    "(source_type,config_version,snapshot_json,created_at) VALUES "
    "(NEW.source_type,NEW.version,json_object("
    "'source_type',NEW.source_type,'enabled',NEW.enabled,"
    "'timezone',NEW.timezone,'account_ids_json',NEW.account_ids_json,"
    "'publish_times_json',NEW.publish_times_json,'schedule_mode',NEW.schedule_mode,"
    "'random_daily_count',NEW.random_daily_count,"
    "'random_effective_date',NEW.random_effective_date,'random_template_enabled',NEW.random_template_enabled,'version',NEW.version),"
    "strftime('%Y-%m-%dT%H:%M:%SZ','now')); END",
    "CREATE TRIGGER IF NOT EXISTS trg_x_post_schedule_config_audit_update "
    "AFTER UPDATE ON x_post_schedule_config BEGIN "
    "INSERT OR IGNORE INTO x_post_schedule_config_audit "
    "(source_type,config_version,snapshot_json,created_at) VALUES "
    "(NEW.source_type,NEW.version,json_object("
    "'source_type',NEW.source_type,'enabled',NEW.enabled,"
    "'timezone',NEW.timezone,'account_ids_json',NEW.account_ids_json,"
    "'publish_times_json',NEW.publish_times_json,'schedule_mode',NEW.schedule_mode,"
    "'random_daily_count',NEW.random_daily_count,"
    "'random_effective_date',NEW.random_effective_date,'random_template_enabled',NEW.random_template_enabled,'version',NEW.version),"
    "strftime('%Y-%m-%dT%H:%M:%SZ','now')); END",
    "INSERT OR IGNORE INTO x_post_schedule_config_audit "
    "(source_type,config_version,snapshot_json,created_at) "
    "SELECT source_type,version,json_object("
    "'source_type',source_type,'enabled',enabled,'timezone',timezone,"
    "'account_ids_json',account_ids_json,'publish_times_json',publish_times_json,"
    "'schedule_mode',schedule_mode,'random_daily_count',random_daily_count,"
    "'random_effective_date',random_effective_date,'version',version),"
    "strftime('%Y-%m-%dT%H:%M:%SZ','now') FROM x_post_schedule_config",
)


def ensure_storage(db_path):
    """Create and migrate the additive X Post ledger.

    The migration deliberately fails closed before unique indexes are created
    when legacy rows would violate the global material or account/day guards.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(_connect(path)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_daily_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_date TEXT NOT NULL UNIQUE,
                    source_date TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    expected_count INTEGER NOT NULL DEFAULT 3,
                    queued_count INTEGER NOT NULL DEFAULT 0,
                    published_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    unknown_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT '',
                    finished_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_catchup_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    parent_run_id INTEGER NOT NULL UNIQUE,
                    catchup_key TEXT NOT NULL UNIQUE,
                    run_date TEXT NOT NULL,
                    source_date TEXT NOT NULL,
                    reason TEXT NOT NULL
                        CHECK(reason='scope_expansion_v1'),
                    account_ids_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    expected_count INTEGER NOT NULL,
                    queued_count INTEGER NOT NULL DEFAULT 0,
                    published_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    unknown_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT '',
                    finished_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(parent_run_id) REFERENCES x_post_daily_run(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_material_pool (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    material_key TEXT NOT NULL UNIQUE,
                    material_id TEXT NOT NULL,
                    source_material_language TEXT NOT NULL DEFAULT '',
                    source_hydrated_at TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'unpublished'
                        CHECK(status IN ('unpublished','published')),
                    published_at TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT NOT NULL DEFAULT '',
                    last_error_code TEXT NOT NULL DEFAULT '',
                    last_error_message TEXT NOT NULL DEFAULT '',
                    created_by_user_id TEXT NOT NULL DEFAULT '',
                    created_by_name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_manual_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    trigger_source TEXT NOT NULL DEFAULT 'manual'
                        CHECK(trigger_source IN ('manual','auto_template')),
                    external_task_key TEXT NOT NULL DEFAULT '',
                    template_ref TEXT NOT NULL DEFAULT '',
                    template_version INTEGER NOT NULL DEFAULT 0
                        CHECK(template_version>=0),
                    body_template_sha256 TEXT NOT NULL DEFAULT '',
                    publish_mode TEXT NOT NULL DEFAULT 'immediate'
                        CHECK(publish_mode IN ('immediate','scheduled')),
                    scheduled_at TEXT NOT NULL DEFAULT '',
                    scheduled_timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai'
                        CHECK(scheduled_timezone='Asia/Shanghai'),
                    run_date TEXT NOT NULL,
                    source_date TEXT NOT NULL,
                    account_ids_json TEXT NOT NULL,
                    material_ids_json TEXT NOT NULL,
                    body_template TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    actor_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued'
                        CHECK(status IN (
                            'queued','running','completed',
                            'completed_with_errors','needs_review',
                            'stopped','failed_preflight'
                        )),
                    expected_count INTEGER NOT NULL,
                    queued_count INTEGER NOT NULL DEFAULT 0,
                    published_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    unknown_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT '',
                    finished_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            if "actor_tenant_key" not in {r[1] for r in conn.execute("PRAGMA table_info(x_post_manual_run)")}:
                conn.execute("ALTER TABLE x_post_manual_run ADD COLUMN actor_tenant_key TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_manual_preflight_failure (
                    manual_run_id INTEGER NOT NULL REFERENCES x_post_manual_run(id),
                    account_id INTEGER NOT NULL,
                    material_id TEXT NOT NULL,
                    error_code TEXT NOT NULL,
                    error_message TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(manual_run_id,account_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_manual_material_reservation (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    manual_run_id INTEGER NOT NULL,
                    material_key TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'active'
                        CHECK(state IN ('active','consumed','released')),
                    release_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(manual_run_id,material_key),
                    FOREIGN KEY(manual_run_id) REFERENCES x_post_manual_run(id)
                )
                """
            )
            conn.execute(
                """
            CREATE TABLE IF NOT EXISTS x_post_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                run_id INTEGER,
                catchup_run_id INTEGER,
                manual_run_id INTEGER,
                run_date TEXT NOT NULL DEFAULT '',
                material_key TEXT NOT NULL DEFAULT '',
                pool_item_id INTEGER,
                pool_created_at TEXT NOT NULL DEFAULT '',
                account_id INTEGER NOT NULL,
                account_username TEXT NOT NULL,
                account_drama_language TEXT NOT NULL DEFAULT 'en',
                account_drama_language_frozen INTEGER NOT NULL DEFAULT 0
                    CHECK(account_drama_language_frozen IN (0,1)),
                source_date TEXT NOT NULL,
                material_id TEXT NOT NULL,
                content_id TEXT NOT NULL,
                material_url TEXT NOT NULL,
                material_name TEXT NOT NULL,
                material_language TEXT NOT NULL,
                drama_name TEXT NOT NULL,
                tag TEXT NOT NULL,
                description TEXT NOT NULL,
                page_name TEXT NOT NULL,
                page_id TEXT NOT NULL,
                candidate_rank INTEGER NOT NULL DEFAULT 0,
                spend REAL NOT NULL DEFAULT 0,
                original_material_url TEXT NOT NULL DEFAULT '',
                media_repair_trigger_code TEXT NOT NULL DEFAULT '',
                media_repair_job_key TEXT NOT NULL DEFAULT '',
                media_repair_profile TEXT NOT NULL DEFAULT '',
                media_repair_source_sha256 TEXT NOT NULL DEFAULT '',
                media_validation_mode TEXT NOT NULL DEFAULT 'preflight'
                    CHECK(media_validation_mode IN ('preflight','deferred')),
                preflight_sha256 TEXT NOT NULL DEFAULT '',
                preflight_size INTEGER NOT NULL DEFAULT 0,
                preflight_duration REAL NOT NULL DEFAULT 0,
                facebook_violation_count INTEGER NOT NULL DEFAULT 0,
                tiktok_violation_count INTEGER NOT NULL DEFAULT 0,
                twitter_violation_count INTEGER NOT NULL DEFAULT 0,
                resource_audit_count INTEGER NOT NULL DEFAULT 0,
                dangerous_tag_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'queued',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES x_post_daily_run(id),
                FOREIGN KEY(catchup_run_id) REFERENCES x_post_catchup_run(id),
                FOREIGN KEY(manual_run_id) REFERENCES x_post_manual_run(id),
                FOREIGN KEY(pool_item_id) REFERENCES x_post_material_pool(id)
            )
                """
            )
            conn.execute(
                """
            CREATE TABLE IF NOT EXISTS x_post_publish_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                queue_id INTEGER NOT NULL UNIQUE,
                account_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'reserved',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                long_url TEXT NOT NULL DEFAULT '',
                short_url TEXT NOT NULL DEFAULT '',
                post_text TEXT NOT NULL DEFAULT '',
                x_media_id TEXT NOT NULL DEFAULT '',
                x_post_id TEXT NOT NULL DEFAULT '',
                x_post_url TEXT NOT NULL DEFAULT '',
                error_code TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                unknown_outcome INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL DEFAULT '',
                published_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(queue_id) REFERENCES x_post_queue(id)
            )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_repost_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    queue_id INTEGER NOT NULL UNIQUE,
                    run_date TEXT NOT NULL,
                    target_account_id INTEGER NOT NULL
                        CHECK(target_account_id>0),
                    relay_account_id INTEGER NOT NULL
                        CHECK(relay_account_id>0),
                    source_post_id TEXT NOT NULL DEFAULT '',
                    source_post_url TEXT NOT NULL DEFAULT '',
                    repost_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'reserved'
                        CHECK(status IN (
                            'reserved','source_publishing','source_published',
                            'reposting','reposted','failed','needs_review'
                        )),
                    source_attempt_count INTEGER NOT NULL DEFAULT 0
                        CHECK(source_attempt_count>=0),
                    repost_attempt_count INTEGER NOT NULL DEFAULT 0
                        CHECK(repost_attempt_count>=0),
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    unknown_outcome INTEGER NOT NULL DEFAULT 0
                        CHECK(unknown_outcome IN (0,1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    source_published_at TEXT NOT NULL DEFAULT '',
                    reposted_at TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(queue_id) REFERENCES x_post_queue(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_drama_delivery_route (
                    queue_id INTEGER PRIMARY KEY,
                    route_version INTEGER NOT NULL DEFAULT 1
                        CHECK(route_version=1),
                    route_state TEXT NOT NULL
                        CHECK(route_state IN (
                            'duration_pending','waiting_relay','resolved'
                        )),
                    resolved_delivery_mode TEXT NOT NULL DEFAULT ''
                        CHECK(resolved_delivery_mode IN (
                            '','direct','premium_relay_repost'
                        )),
                    preflight_width INTEGER NOT NULL DEFAULT 0
                        CHECK(preflight_width>=0),
                    preflight_height INTEGER NOT NULL DEFAULT 0
                        CHECK(preflight_height>=0),
                    resolved_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    CHECK(
                        (
                            route_state IN (
                                'duration_pending','waiting_relay'
                            )
                            AND resolved_delivery_mode=''
                            AND resolved_at=''
                        ) OR (
                            route_state='resolved'
                            AND resolved_delivery_mode IN (
                                'direct','premium_relay_repost'
                            )
                            AND resolved_at<>''
                        )
                    ),
                    CHECK(
                        route_state='duration_pending'
                        OR (
                            preflight_width>0
                            AND preflight_height>0
                        )
                    ),
                    FOREIGN KEY(queue_id) REFERENCES x_post_queue(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_config (
                    source_type TEXT PRIMARY KEY
                        CHECK(source_type IN ('material','drama')),
                    enabled INTEGER NOT NULL DEFAULT 0
                        CHECK(enabled IN (0,1)),
                    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai'
                        CHECK(timezone='Asia/Shanghai'),
                    account_ids_json TEXT NOT NULL DEFAULT '[]',
                    publish_times_json TEXT NOT NULL DEFAULT '[]',
                    schedule_mode TEXT NOT NULL DEFAULT 'fixed'
                        CHECK(schedule_mode IN ('fixed','random')),
                    random_daily_count INTEGER NOT NULL DEFAULT 0
                        CHECK(random_daily_count BETWEEN 0 AND 24),
                    random_effective_date TEXT NOT NULL DEFAULT '',
                    body_template TEXT NOT NULL DEFAULT '',
                    version INTEGER NOT NULL DEFAULT 1,
                    updated_by_user_id TEXT NOT NULL DEFAULT '',
                    updated_by_name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_run (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slot_key TEXT NOT NULL UNIQUE,
                    source_type TEXT NOT NULL
                        CHECK(source_type IN ('material','drama')),
                    run_date TEXT NOT NULL,
                    publish_time TEXT NOT NULL,
                    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai'
                        CHECK(timezone='Asia/Shanghai'),
                    config_version INTEGER NOT NULL,
                    account_ids_json TEXT NOT NULL,
                    schedule_mode TEXT NOT NULL DEFAULT 'fixed'
                        CHECK(schedule_mode IN ('fixed','random')),
                    body_template TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    expected_count INTEGER NOT NULL,
                    queued_count INTEGER NOT NULL DEFAULT 0,
                    published_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    unknown_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT '',
                    finished_at TEXT NOT NULL DEFAULT '',
                    lease_heartbeat_at TEXT NOT NULL DEFAULT '',
                    plan_attempted_at TEXT NOT NULL DEFAULT '',
                    material_pool_snapshot_max_id INTEGER
                        CHECK(material_pool_snapshot_max_id >= 0),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(source_type,run_date,publish_time)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_compensation_v1'),
                    actor TEXT NOT NULL,
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL,
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_material_operator_stop_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_material_operator_stop_recovery_v1'),
                    actor TEXT NOT NULL,
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='completed_with_errors'),
                    expected_error_code TEXT NOT NULL
                        CHECK(expected_error_code='x_post_schedule_operator_stopped_before_x'),
                    target_queue_ids_json TEXT NOT NULL,
                    target_state_json TEXT NOT NULL,
                    target_count INTEGER NOT NULL CHECK(target_count>0),
                    validated_queue_count INTEGER NOT NULL
                        CHECK(validated_queue_count=target_count),
                    validated_log_count INTEGER NOT NULL
                        CHECK(validated_log_count=target_count),
                    validated_relay_count INTEGER NOT NULL
                        CHECK(validated_relay_count BETWEEN 0 AND target_count),
                    previous_queued_count INTEGER NOT NULL,
                    previous_published_count INTEGER NOT NULL,
                    previous_failed_count INTEGER NOT NULL,
                    previous_unknown_count INTEGER NOT NULL
                        CHECK(previous_unknown_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_corrective_retry_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    initial_recovery_audit_id INTEGER NOT NULL,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_corrective_retry_v1'),
                    actor TEXT NOT NULL,
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL,
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(initial_recovery_audit_id)
                        REFERENCES x_post_schedule_recovery_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_verified_repair_retry_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    initial_recovery_audit_id INTEGER NOT NULL,
                    corrective_retry_audit_id INTEGER NOT NULL,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_verified_repair_retry_v1'),
                    actor TEXT NOT NULL,
                    verified_repair_job_key TEXT NOT NULL
                        CHECK(length(verified_repair_job_key)=64),
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_post_media_repair_invalid_response'),
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(initial_recovery_audit_id)
                        REFERENCES x_post_schedule_recovery_audit(id),
                    FOREIGN KEY(corrective_retry_audit_id)
                        REFERENCES x_post_schedule_corrective_retry_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_codefix_compensation_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    original_schedule_run_id INTEGER NOT NULL UNIQUE,
                    compensation_schedule_run_id INTEGER NOT NULL UNIQUE,
                    verified_repair_retry_audit_id INTEGER NOT NULL,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_codefix_compensation_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL
                        CHECK(length(deployed_commit)=40),
                    verified_repair_job_key TEXT NOT NULL
                        CHECK(length(verified_repair_job_key)=64),
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_post_media_repair_invalid_response'),
                    previous_error_message TEXT NOT NULL,
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(original_schedule_run_id)
                        REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(compensation_schedule_run_id)
                        REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(verified_repair_retry_audit_id)
                        REFERENCES x_post_schedule_verified_repair_retry_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_drama_capability_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_drama_capability_fallback_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL
                        CHECK(length(deployed_commit)=40),
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_long_video_requires_premium'),
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id)
                        REFERENCES x_post_schedule_run(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_token_refresh_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    drama_capability_recovery_audit_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_preflight_token_refresh_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL
                        CHECK(length(deployed_commit)=40),
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_account_not_publishable'),
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id)
                        REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(drama_capability_recovery_audit_id)
                        REFERENCES x_post_schedule_drama_capability_recovery_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_transient_media_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    token_refresh_recovery_audit_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_transient_media_retry_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL
                        CHECK(length(deployed_commit)=40),
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='media_download_failed'),
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id)
                        REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(token_refresh_recovery_audit_id)
                        REFERENCES x_post_schedule_token_refresh_recovery_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_capacity_retry_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    initial_recovery_audit_id INTEGER NOT NULL,
                    corrective_retry_audit_id INTEGER NOT NULL,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_capacity_retry_v1'),
                    actor TEXT NOT NULL,
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_post_schedule_operator_deferred_for_due_slot'),
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(initial_recovery_audit_id)
                        REFERENCES x_post_schedule_recovery_audit(id),
                    FOREIGN KEY(corrective_retry_audit_id)
                        REFERENCES x_post_schedule_corrective_retry_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_post_capacity_retry_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    initial_recovery_audit_id INTEGER NOT NULL,
                    corrective_retry_audit_id INTEGER NOT NULL,
                    capacity_retry_audit_id INTEGER NOT NULL,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_post_capacity_transient_retry_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL CHECK(length(deployed_commit)=40),
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='failed_preflight'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_post_schedule_material_preflight_shortage'),
                    previous_error_message TEXT NOT NULL,
                    previous_started_at TEXT NOT NULL DEFAULT '',
                    previous_finished_at TEXT NOT NULL DEFAULT '',
                    validated_queue_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_queue_count=0),
                    validated_log_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_log_count=0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(initial_recovery_audit_id)
                        REFERENCES x_post_schedule_recovery_audit(id),
                    FOREIGN KEY(corrective_retry_audit_id)
                        REFERENCES x_post_schedule_corrective_retry_audit(id),
                    FOREIGN KEY(capacity_retry_audit_id)
                        REFERENCES x_post_schedule_capacity_retry_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_drama_scope_compensation_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    original_schedule_run_id INTEGER NOT NULL UNIQUE,
                    compensation_schedule_run_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_drama_scope_compensation_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL
                        CHECK(length(deployed_commit)=40),
                    previous_config_version INTEGER NOT NULL,
                    previous_account_ids_json TEXT NOT NULL,
                    new_config_version INTEGER NOT NULL,
                    new_account_ids_json TEXT NOT NULL,
                    removed_account_ids_json TEXT NOT NULL,
                    publish_times_json TEXT NOT NULL,
                    compensation_publish_time TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(original_schedule_run_id)
                        REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(compensation_schedule_run_id)
                        REFERENCES x_post_schedule_run(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_failed_media_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL,
                    queue_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_same_day_failed_media_preflight_retry_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL CHECK(length(deployed_commit)=40),
                    previous_run_status TEXT NOT NULL
                        CHECK(previous_run_status='completed_with_errors'),
                    previous_queue_status TEXT NOT NULL
                        CHECK(previous_queue_status='failed'),
                    previous_log_status TEXT NOT NULL
                        CHECK(previous_log_status='failed'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code IN (
                            'invalid_media_codec',
                            'invalid_media_dimensions',
                            'media_too_large'
                        )),
                    previous_material_url TEXT NOT NULL,
                    final_material_url TEXT NOT NULL,
                    preflight_sha256 TEXT NOT NULL CHECK(length(preflight_sha256)=64),
                    preflight_size INTEGER NOT NULL CHECK(preflight_size>0),
                    preflight_duration REAL NOT NULL CHECK(preflight_duration>=0),
                    media_repair_trigger_code TEXT NOT NULL,
                    media_repair_job_key TEXT NOT NULL CHECK(length(media_repair_job_key)=64),
                    media_repair_profile TEXT NOT NULL,
                    media_repair_source_sha256 TEXT NOT NULL
                        CHECK(length(media_repair_source_sha256)=64),
                    validated_relay_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(queue_id) REFERENCES x_post_queue(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_previous_day_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_previous_day_stale_claim_recovery_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL CHECK(length(deployed_commit)=40),
                    previous_status TEXT NOT NULL CHECK(previous_status='stopped'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_post_schedule_stale_claim'),
                    previous_error_message TEXT NOT NULL,
                    run_date TEXT NOT NULL,
                    validated_queue_count INTEGER NOT NULL DEFAULT 0,
                    validated_log_count INTEGER NOT NULL DEFAULT 0,
                    validated_published_count INTEGER NOT NULL DEFAULT 0,
                    validated_queued_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_previous_day_resume_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL UNIQUE,
                    recovery_audit_id INTEGER NOT NULL UNIQUE,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_previous_day_stale_claim_recovery_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL CHECK(length(deployed_commit)=40),
                    previous_status TEXT NOT NULL CHECK(previous_status='stopped'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='x_post_schedule_stale_claim'),
                    validated_queue_count INTEGER NOT NULL DEFAULT 0,
                    validated_log_count INTEGER NOT NULL DEFAULT 0,
                    validated_published_count INTEGER NOT NULL DEFAULT 0,
                    validated_queued_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(recovery_audit_id)
                        REFERENCES x_post_schedule_previous_day_recovery_audit(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_random_plan (
                    source_type TEXT NOT NULL
                        CHECK(source_type IN ('material','drama')),
                    run_date TEXT NOT NULL,
                    config_version INTEGER NOT NULL,
                    account_ids_json TEXT NOT NULL,
                    body_template TEXT NOT NULL,
                    publish_times_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(source_type,run_date)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_drama_pool (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content_id TEXT NOT NULL UNIQUE,
                    app_id INTEGER NOT NULL DEFAULT 1479,
                    drama_name TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT '',
                    labels TEXT NOT NULL DEFAULT '',
                    name_tag TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN (
                            'pending','active','completed',
                            'validation_failed','needs_review'
                        )),
                    free_episode_count INTEGER NOT NULL DEFAULT 0,
                    next_sub_number INTEGER NOT NULL DEFAULT 1,
                    published_episode_count INTEGER NOT NULL DEFAULT 0,
                    replay_generation INTEGER NOT NULL DEFAULT 1
                        CHECK(replay_generation>0),
                    assigned_account_id INTEGER NOT NULL DEFAULT 0
                        CHECK(assigned_account_id>=0),
                    assigned_at TEXT NOT NULL DEFAULT '',
                    assigned_source_queue_id INTEGER,
                    priority_at TEXT NOT NULL DEFAULT '',
                    priority_by_user_id TEXT NOT NULL DEFAULT '',
                    priority_by_name TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT NOT NULL DEFAULT '',
                    last_error_code TEXT NOT NULL DEFAULT '',
                    last_error_message TEXT NOT NULL DEFAULT '',
                    created_by_user_id TEXT NOT NULL DEFAULT '',
                    created_by_name TEXT NOT NULL DEFAULT '',
                    completed_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_schedule_bound_drama_failed_media_recovery_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_run_id INTEGER NOT NULL,
                    queue_id INTEGER NOT NULL UNIQUE,
                    drama_pool_item_id INTEGER NOT NULL,
                    content_id TEXT NOT NULL,
                    episode_number INTEGER NOT NULL CHECK(episode_number>0),
                    replay_generation INTEGER NOT NULL CHECK(replay_generation>0),
                    account_id INTEGER NOT NULL CHECK(account_id>0),
                    assigned_source_queue_id INTEGER NOT NULL,
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason='operator_bound_drama_failed_media_repair_v1'),
                    actor TEXT NOT NULL,
                    deployed_commit TEXT NOT NULL CHECK(length(deployed_commit)=40),
                    previous_run_status TEXT NOT NULL
                        CHECK(previous_run_status='completed_with_errors'),
                    previous_queue_status TEXT NOT NULL
                        CHECK(previous_queue_status='failed'),
                    previous_log_status TEXT NOT NULL
                        CHECK(previous_log_status='failed'),
                    previous_pool_status TEXT NOT NULL
                        CHECK(previous_pool_status='active'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code='invalid_media_dimensions'),
                    previous_material_url TEXT NOT NULL,
                    final_material_url TEXT NOT NULL,
                    preflight_sha256 TEXT NOT NULL CHECK(length(preflight_sha256)=64),
                    preflight_size INTEGER NOT NULL CHECK(preflight_size>0),
                    preflight_duration REAL NOT NULL CHECK(preflight_duration>0),
                    media_repair_trigger_code TEXT NOT NULL
                        CHECK(media_repair_trigger_code='invalid_media_dimensions'),
                    media_repair_job_key TEXT NOT NULL
                        CHECK(length(media_repair_job_key)=64),
                    media_repair_profile TEXT NOT NULL,
                    media_repair_source_sha256 TEXT NOT NULL
                        CHECK(length(media_repair_source_sha256)=64),
                    validated_relay_count INTEGER NOT NULL DEFAULT 0
                        CHECK(validated_relay_count IN (0,1)),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(schedule_run_id) REFERENCES x_post_schedule_run(id),
                    FOREIGN KEY(queue_id) REFERENCES x_post_queue(id),
                    FOREIGN KEY(drama_pool_item_id) REFERENCES x_post_drama_pool(id),
                    FOREIGN KEY(assigned_source_queue_id) REFERENCES x_post_queue(id)
                )
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_bound_drama_failed_media_audit_immutable_update"
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_bound_drama_failed_media_audit_immutable_update
                BEFORE UPDATE ON
                    x_post_schedule_bound_drama_failed_media_recovery_audit
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post bound drama failed media recovery audit immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_bound_drama_failed_media_audit_immutable_delete"
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_bound_drama_failed_media_audit_immutable_delete
                BEFORE DELETE ON
                    x_post_schedule_bound_drama_failed_media_recovery_audit
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post bound drama failed media recovery audit immutable'
                    );
                END
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_drama_replay_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pool_item_id INTEGER NOT NULL,
                    content_id TEXT NOT NULL,
                    from_generation INTEGER NOT NULL
                        CHECK(from_generation>0),
                    to_generation INTEGER NOT NULL
                        CHECK(to_generation=from_generation+1),
                    from_status TEXT NOT NULL,
                    from_free_episode_count INTEGER NOT NULL
                        CHECK(from_free_episode_count>0),
                    from_next_sub_number INTEGER NOT NULL
                        CHECK(from_next_sub_number>1),
                    from_published_episode_count INTEGER NOT NULL
                        CHECK(from_published_episode_count>0),
                    from_assigned_account_id INTEGER NOT NULL
                        CHECK(from_assigned_account_id>0),
                    from_assigned_at TEXT NOT NULL DEFAULT '',
                    from_assigned_source_queue_id INTEGER,
                    actor_user_id TEXT NOT NULL,
                    actor_name TEXT NOT NULL,
                    reason TEXT NOT NULL
                        CHECK(reason='operator_full_replay_v1'),
                    created_at TEXT NOT NULL,
                    UNIQUE(pool_item_id,to_generation),
                    FOREIGN KEY(pool_item_id)
                        REFERENCES x_post_drama_pool(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS x_post_drama_cancel_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pool_item_id INTEGER NOT NULL,
                    content_id TEXT NOT NULL,
                    from_generation INTEGER NOT NULL
                        CHECK(from_generation>0),
                    to_generation INTEGER NOT NULL
                        CHECK(to_generation=from_generation+1),
                    from_status TEXT NOT NULL,
                    from_free_episode_count INTEGER NOT NULL
                        CHECK(from_free_episode_count>0),
                    from_next_sub_number INTEGER NOT NULL
                        CHECK(from_next_sub_number>0),
                    from_published_episode_count INTEGER NOT NULL
                        CHECK(from_published_episode_count>=0),
                    from_assigned_account_id INTEGER NOT NULL
                        CHECK(from_assigned_account_id>0),
                    from_assigned_at TEXT NOT NULL DEFAULT '',
                    from_assigned_source_queue_id INTEGER,
                    actor_user_id TEXT NOT NULL,
                    actor_name TEXT NOT NULL,
                    reason TEXT NOT NULL
                        CHECK(reason='operator_full_replay_v1'),
                    created_at TEXT NOT NULL,
                    UNIQUE(pool_item_id,to_generation),
                    FOREIGN KEY(pool_item_id)
                        REFERENCES x_post_drama_pool(id)
                )
                """
            )
            queue_columns = {row[1] for row in conn.execute("PRAGMA table_info(x_post_queue)")}
            additive_columns = {
                "account_username": "TEXT NOT NULL DEFAULT ''",
                "run_id": "INTEGER",
                "catchup_run_id": "INTEGER",
                "schedule_run_id": "INTEGER",
                "manual_run_id": "INTEGER",
                "run_date": "TEXT NOT NULL DEFAULT ''",
                "source_type": "TEXT NOT NULL DEFAULT 'material'",
                "body_template": "TEXT NOT NULL DEFAULT ''",
                "account_drama_language": "TEXT NOT NULL DEFAULT 'en'",
                "account_drama_language_frozen": (
                    "INTEGER NOT NULL DEFAULT 0 "
                    "CHECK(account_drama_language_frozen IN (0,1))"
                ),
                "delivery_mode": (
                    "TEXT NOT NULL DEFAULT 'direct' "
                    "CHECK(delivery_mode IN "
                    "('direct','premium_relay_repost'))"
                ),
                "relay_account_id": (
                    "INTEGER NOT NULL DEFAULT 0 CHECK(relay_account_id>=0)"
                ),
                "relay_account_username": "TEXT NOT NULL DEFAULT ''",
                "material_key": "TEXT NOT NULL DEFAULT ''",
                "episode_key": "TEXT NOT NULL DEFAULT ''",
                "drama_replay_generation": (
                    "INTEGER NOT NULL DEFAULT 0 "
                    "CHECK(drama_replay_generation>=0)"
                ),
                "pool_item_id": "INTEGER",
                "drama_pool_item_id": "INTEGER",
                "pool_created_at": "TEXT NOT NULL DEFAULT ''",
                "drama_pool_created_at": "TEXT NOT NULL DEFAULT ''",
                "episode_number": "INTEGER NOT NULL DEFAULT 0",
                "name_tag": "TEXT NOT NULL DEFAULT ''",
                "candidate_rank": "INTEGER NOT NULL DEFAULT 0",
                "spend": "REAL NOT NULL DEFAULT 0",
                "original_material_url": "TEXT NOT NULL DEFAULT ''",
                "media_repair_trigger_code": "TEXT NOT NULL DEFAULT ''",
                "media_repair_job_key": "TEXT NOT NULL DEFAULT ''",
                "media_repair_profile": "TEXT NOT NULL DEFAULT ''",
                "media_repair_source_sha256": "TEXT NOT NULL DEFAULT ''",
                "media_validation_mode": (
                    "TEXT NOT NULL DEFAULT 'preflight' "
                    "CHECK(media_validation_mode IN ('preflight','deferred'))"
                ),
                "preflight_sha256": "TEXT NOT NULL DEFAULT ''",
                "preflight_size": "INTEGER NOT NULL DEFAULT 0",
                "preflight_duration": "REAL NOT NULL DEFAULT 0",
                "facebook_violation_count": "INTEGER NOT NULL DEFAULT 0",
                "tiktok_violation_count": "INTEGER NOT NULL DEFAULT 0",
                "twitter_violation_count": "INTEGER NOT NULL DEFAULT 0",
                "resource_audit_count": "INTEGER NOT NULL DEFAULT 0",
                "dangerous_tag_count": "INTEGER NOT NULL DEFAULT 0",
            }
            for name, definition in additive_columns.items():
                if name not in queue_columns:
                    conn.execute("ALTER TABLE x_post_queue ADD COLUMN %s %s" % (name, definition))

            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_x_post_repost_relay_day "
                "ON x_post_repost_ledger(run_date,relay_account_id,status,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_x_post_repost_relay_load "
                "ON x_post_repost_ledger(relay_account_id,id)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "ux_x_post_repost_source_target "
                "ON x_post_repost_ledger(source_post_id,target_account_id) "
                "WHERE source_post_id<>''"
            )

            manual_run_columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(x_post_manual_run)"
                )
            }
            manual_run_additive_columns = {
                "reuse_context_json": "TEXT NOT NULL DEFAULT '{}'",
                "trigger_source": (
                    "TEXT NOT NULL DEFAULT 'manual' "
                    "CHECK(trigger_source IN ('manual','auto_template'))"
                ),
                "external_task_key": "TEXT NOT NULL DEFAULT ''",
                "template_ref": "TEXT NOT NULL DEFAULT ''",
                "template_version": (
                    "INTEGER NOT NULL DEFAULT 0 CHECK(template_version>=0)"
                ),
                "body_template_sha256": "TEXT NOT NULL DEFAULT ''",
                "publish_mode": (
                    "TEXT NOT NULL DEFAULT 'immediate' "
                    "CHECK(publish_mode IN ('immediate','scheduled'))"
                ),
                "scheduled_at": "TEXT NOT NULL DEFAULT ''",
                "scheduled_timezone": (
                    "TEXT NOT NULL DEFAULT 'Asia/Shanghai' "
                    "CHECK(scheduled_timezone='Asia/Shanghai')"
                ),
            }
            for name, definition in manual_run_additive_columns.items():
                if name not in manual_run_columns:
                    conn.execute(
                        "ALTER TABLE x_post_manual_run ADD COLUMN %s %s"
                        % (name, definition)
                    )

            conn.execute("CREATE TRIGGER IF NOT EXISTS trg_x_effect_parent_frozen BEFORE UPDATE OF reuse_context_json ON x_post_manual_run WHEN OLD.reuse_context_json<>NEW.reuse_context_json BEGIN SELECT RAISE(ABORT,'reuse policy immutable'); END")
            conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_x_effect_account_dedupe BEFORE INSERT ON x_post_queue
                WHEN EXISTS(SELECT 1 FROM x_post_manual_run m WHERE m.id=NEW.manual_run_id AND m.reuse_context_json<>'{}')
                AND EXISTS(SELECT 1 FROM x_post_queue q WHERE q.material_key=NEW.material_key AND q.account_id=NEW.account_id)
                BEGIN SELECT RAISE(ABORT,'effect material already used by account'); END""")
            schedule_config_columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(x_post_schedule_config)"
                )
            }
            if "body_template" not in schedule_config_columns:
                conn.execute(
                    "ALTER TABLE x_post_schedule_config "
                    "ADD COLUMN body_template TEXT NOT NULL DEFAULT ''"
                )
            schedule_config_additive_columns = {
                "schedule_mode": (
                    "TEXT NOT NULL DEFAULT 'fixed' "
                    "CHECK(schedule_mode IN ('fixed','random'))"
                ),
                "random_daily_count": (
                    "INTEGER NOT NULL DEFAULT 0 "
                    "CHECK(random_daily_count BETWEEN 0 AND 24)"
                ),
                "random_effective_date": "TEXT NOT NULL DEFAULT ''",
            }
            for name, definition in schedule_config_additive_columns.items():
                if name not in schedule_config_columns:
                    conn.execute(
                        "ALTER TABLE x_post_schedule_config ADD COLUMN %s %s"
                        % (name, definition)
                    )
            schedule_run_columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(x_post_schedule_run)"
                )
            }
            if "body_template" not in schedule_run_columns:
                conn.execute(
                    "ALTER TABLE x_post_schedule_run "
                    "ADD COLUMN body_template TEXT NOT NULL DEFAULT ''"
                )
            if "schedule_mode" not in schedule_run_columns:
                conn.execute(
                    "ALTER TABLE x_post_schedule_run "
                    "ADD COLUMN schedule_mode TEXT NOT NULL DEFAULT 'fixed' "
                    "CHECK(schedule_mode IN ('fixed','random'))"
                )
            if "lease_heartbeat_at" not in schedule_run_columns:
                conn.execute(
                    "ALTER TABLE x_post_schedule_run "
                    "ADD COLUMN lease_heartbeat_at TEXT NOT NULL DEFAULT ''"
                )
            if "plan_attempted_at" not in schedule_run_columns:
                conn.execute(
                    "ALTER TABLE x_post_schedule_run "
                    "ADD COLUMN plan_attempted_at TEXT NOT NULL DEFAULT ''"
                )
            if "material_pool_snapshot_max_id" not in schedule_run_columns:
                conn.execute(
                    "ALTER TABLE x_post_schedule_run "
                    "ADD COLUMN material_pool_snapshot_max_id INTEGER "
                    "CHECK(material_pool_snapshot_max_id >= 0)"
                )

            material_pool_columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(x_post_material_pool)"
                ).fetchall()
            }
            if "source_material_language" not in material_pool_columns:
                conn.execute(
                    "ALTER TABLE x_post_material_pool ADD COLUMN "
                    "source_material_language TEXT NOT NULL DEFAULT ''"
                )
            if "source_hydrated_at" not in material_pool_columns:
                conn.execute(
                    "ALTER TABLE x_post_material_pool ADD COLUMN "
                    "source_hydrated_at TEXT NOT NULL DEFAULT ''"
                )

            drama_pool_columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(x_post_drama_pool)"
                )
            }
            drama_pool_additive_columns = {
                "assigned_account_id": (
                    "INTEGER NOT NULL DEFAULT 0 "
                    "CHECK(assigned_account_id>=0)"
                ),
                "assigned_at": "TEXT NOT NULL DEFAULT ''",
                "assigned_source_queue_id": "INTEGER",
                "replay_generation": (
                    "INTEGER NOT NULL DEFAULT 1 "
                    "CHECK(replay_generation>0)"
                ),
                "priority_at": "TEXT NOT NULL DEFAULT ''",
                "priority_by_user_id": "TEXT NOT NULL DEFAULT ''",
                "priority_by_name": "TEXT NOT NULL DEFAULT ''",
            }
            for name, definition in drama_pool_additive_columns.items():
                if name not in drama_pool_columns:
                    conn.execute(
                        "ALTER TABLE x_post_drama_pool ADD COLUMN %s %s"
                        % (name, definition)
                    )

            conn.execute(
                "UPDATE x_post_queue SET drama_replay_generation=1 "
                "WHERE source_type='drama' "
                "AND drama_replay_generation=0"
            )
            migration_timestamp = utc_now()
            from features.x_posts.random_template_store import migrate
            migrate(conn)
            for statement in SCHEDULE_CONFIG_AUDIT_DDL:
                conn.execute(statement)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS x_post_drama_progress_sync_audit ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,pool_item_id INTEGER NOT NULL,"
                "content_id TEXT NOT NULL,replay_generation INTEGER NOT NULL,"
                "from_free_episode_count INTEGER NOT NULL,to_free_episode_count INTEGER NOT NULL,"
                "next_sub_number INTEGER NOT NULL,published_episode_count INTEGER NOT NULL,"
                "assigned_account_id INTEGER NOT NULL,previous_status TEXT NOT NULL,"
                "new_status TEXT NOT NULL,created_at TEXT NOT NULL)"
            )
            for source_type in sorted(SCHEDULE_SOURCE_TYPES):
                conn.execute(
                    "INSERT OR IGNORE INTO x_post_schedule_config("
                    "source_type,enabled,timezone,account_ids_json,publish_times_json,"
                    "schedule_mode,random_daily_count,random_effective_date,"
                    "body_template,version,created_at,updated_at"
                    ") VALUES(?,0,?,'[]','[]','fixed',0,'',?,1,?,?)",
                    (
                        source_type,
                        SCHEDULE_TIMEZONE,
                        _default_post_template(source_type),
                        migration_timestamp,
                        migration_timestamp,
                    ),
                )
                conn.execute(
                    "UPDATE x_post_schedule_config SET body_template=? "
                    "WHERE source_type=? AND body_template=''",
                    (_default_post_template(source_type), source_type),
                )

            legacy_rows = conn.execute(
                "SELECT id,source_type,material_id,material_key,episode_key,"
                "content_id,episode_number,drama_replay_generation,"
                "run_date,created_at,manual_run_id," +
                ("copy_contract_version" if "copy_contract_version" in queue_columns else "1 AS copy_contract_version") +
                " FROM x_post_queue ORDER BY id"
            ).fetchall()
            for row in legacy_rows:
                source_type = str(row["source_type"] or "material").strip()
                if source_type == "drama":
                    content_id = _clean_token(
                        row["content_id"], "content_id", 128
                    )
                    episode_number = _positive_int(
                        row["episode_number"], "episode_number"
                    )
                    replay_generation = _positive_int(
                        row["drama_replay_generation"],
                        "drama_replay_generation",
                    )
                    expected_episode_key = _drama_episode_key(
                        content_id,
                        episode_number,
                        replay_generation,
                    )
                    if str(row["episode_key"] or "") != expected_episode_key:
                        raise XPostError(
                            "x_post_storage_conflict",
                            "历史X短剧队列episode_key不一致，迁移已中止",
                            500,
                        )
                    material_key = ""
                elif source_type == "material":
                    allow_episode = int(row["copy_contract_version"] or 1) == 2 and bool(row["manual_run_id"])
                    material_key = normalize_material_key(
                        row["material_id"],
                        error_code="x_post_storage_conflict",
                        allow_episode=allow_episode,
                    )
                    existing_material_key = str(row["material_key"] or "").strip()
                    if existing_material_key and normalize_material_key(
                        existing_material_key,
                        error_code="x_post_storage_conflict",
                        allow_episode=allow_episode,
                    ) != material_key:
                        raise XPostError(
                            "x_post_storage_conflict",
                            "历史X发布队列material_key与素材ID不一致，迁移已中止",
                            500,
                        )
                else:
                    raise XPostError(
                        "x_post_storage_conflict",
                        "历史X发布队列source_type无效，迁移已中止",
                        500,
                    )
                run_date = str(row["run_date"] or "").strip() or _legacy_run_date(row["created_at"])
                try:
                    _date_value(run_date, "run_date")
                except XPostError:
                    raise XPostError(
                        "x_post_storage_conflict",
                        "历史X发布队列run_date无效，迁移已中止",
                        500,
                    ) from None
                normalized_values = (source_type, material_key, run_date)
                stored_values = (
                    str(row["source_type"] or ""),
                    str(row["material_key"] or ""),
                    str(row["run_date"] or ""),
                )
                if stored_values != normalized_values:
                    conn.execute(
                        "UPDATE x_post_queue SET source_type=?,material_key=?,"
                        "run_date=? WHERE id=?",
                        normalized_values + (row["id"],),
                    )

            # The legacy short-drama scheduler could spread consecutive
            # episodes of one drama across multiple accounts.  Preserve every
            # historical queue/log row, but deterministically bind the
            # unfinished drama to the account that owns its earliest confirmed
            # episode.  If no episode was confirmed, the earliest reservation
            # remains the fail-closed owner.
            drama_rows = conn.execute(
                "SELECT id,content_id,replay_generation,"
                "assigned_account_id,assigned_at,"
                "assigned_source_queue_id FROM x_post_drama_pool "
                "ORDER BY created_at,id"
            ).fetchall()
            for pool in drama_rows:
                canonical = conn.execute(
                    "SELECT q.id,q.account_id,q.created_at "
                    "FROM x_post_queue q "
                    "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                    "WHERE q.source_type='drama' AND ("
                    "q.drama_pool_item_id=? OR "
                    "(q.drama_pool_item_id IS NULL AND q.content_id=?)"
                    ") AND q.drama_replay_generation=? "
                    "ORDER BY CASE WHEN q.status='published' "
                    "AND COALESCE(l.status,'')='published' "
                    "AND COALESCE(l.unknown_outcome,0)=0 "
                    "THEN 0 ELSE 1 END,"
                    "q.episode_number,q.created_at,q.id LIMIT 1",
                    (
                        pool["id"],
                        pool["content_id"],
                        pool["replay_generation"],
                    ),
                ).fetchone()
                current_owner = int(pool["assigned_account_id"] or 0)
                if canonical is None:
                    if current_owner:
                        raise XPostError(
                            "x_post_storage_conflict",
                            "短剧池存在没有队列依据的账号绑定，迁移已中止",
                            500,
                        )
                    continue
                canonical_owner = int(canonical["account_id"])
                if current_owner not in (0, canonical_owner):
                    raise XPostError(
                        "x_post_storage_conflict",
                        "短剧池账号绑定与首个发布账号冲突，迁移已中止",
                        500,
                    )
                if (
                    current_owner == 0
                    or not str(pool["assigned_at"] or "")
                    or pool["assigned_source_queue_id"] is None
                ):
                    conn.execute(
                        "UPDATE x_post_drama_pool SET assigned_account_id=?,"
                        "assigned_at=?,assigned_source_queue_id=? WHERE id=?",
                        (
                            canonical_owner,
                            str(canonical["created_at"] or migration_timestamp),
                            int(canonical["id"]),
                            int(pool["id"]),
                        ),
                    )

            duplicate_material = conn.execute(
                "SELECT q.material_key,COUNT(*) AS total FROM x_post_queue q "
                "WHERE q.material_key<>'' AND NOT EXISTS("
                "SELECT 1 FROM x_post_manual_run mr "
                "WHERE mr.id=q.manual_run_id AND mr.trigger_source='manual'"
                ") GROUP BY q.material_key HAVING COUNT(*)>1 LIMIT 1"
            ).fetchone()
            if duplicate_material:
                raise XPostError(
                    "x_post_storage_conflict",
                    "历史X发布队列存在重复素材%s，迁移已中止" % duplicate_material["material_key"],
                    500,
                )
            duplicate_account_day = conn.execute(
                "SELECT account_id,run_date,COUNT(*) AS total FROM x_post_queue "
                "WHERE run_date<>'' AND schedule_run_id IS NULL "
                "AND manual_run_id IS NULL "
                "GROUP BY account_id,run_date HAVING COUNT(*)>1 LIMIT 1"
            ).fetchone()
            if duplicate_account_day:
                raise XPostError(
                    "x_post_storage_conflict",
                    "历史X发布队列存在同账号同日重复，迁移已中止",
                    500,
                )

            conn.execute("DROP INDEX IF EXISTS ux_x_post_queue_material_key")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_queue_material_key "
                "ON x_post_queue(material_key) WHERE material_key<>''"
            )
            conn.execute(POOL_MATERIAL_LOOKUP_INDEX_SQL)
            conn.execute("DROP INDEX IF EXISTS ux_x_post_queue_account_run_date")
            conn.execute(
                "DROP INDEX IF EXISTS ux_x_post_queue_legacy_account_run_date"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_x_post_queue_account_run_date "
                "ON x_post_queue(account_id,run_date) "
                "WHERE run_date<>'' AND schedule_run_id IS NULL "
                "AND manual_run_id IS NULL"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_x_post_queue_schedule_account "
                "ON x_post_queue(schedule_run_id,account_id) "
                "WHERE schedule_run_id IS NOT NULL"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_x_post_queue_manual_account "
                "ON x_post_queue(manual_run_id,account_id) "
                "WHERE manual_run_id IS NOT NULL"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_x_post_queue_episode_key "
                "ON x_post_queue(episode_key) WHERE episode_key<>''"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_x_post_queue_pool_item_id "
                "ON x_post_queue(pool_item_id) WHERE pool_item_id IS NOT NULL"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_queue_run ON x_post_queue(run_id,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_queue_catchup "
                "ON x_post_queue(catchup_run_id,candidate_rank,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_queue_schedule "
                "ON x_post_queue(schedule_run_id,candidate_rank,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_queue_manual "
                "ON x_post_queue(manual_run_id,candidate_rank,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_queue_status ON x_post_queue(status,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_log_status ON x_post_publish_log(status,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_log_account ON x_post_publish_log(account_id,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_run_status ON x_post_daily_run(status,run_date,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_catchup_status "
                "ON x_post_catchup_run(status,run_date,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_pool_fifo "
                "ON x_post_material_pool(status,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_run_status "
                "ON x_post_schedule_run(status,run_date,publish_time,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_recovery_created "
                "ON x_post_schedule_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_material_operator_stop_recovery_created "
                "ON x_post_schedule_material_operator_stop_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_failed_media_recovery_created "
                "ON x_post_schedule_failed_media_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_bound_drama_failed_media_recovery_created "
                "ON x_post_schedule_bound_drama_failed_media_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_corrective_created "
                "ON x_post_schedule_corrective_retry_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_capacity_created "
                "ON x_post_schedule_capacity_retry_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_post_capacity_created "
                "ON x_post_schedule_post_capacity_retry_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_previous_day_recovery_created "
                "ON x_post_schedule_previous_day_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_previous_day_resume_created "
                "ON x_post_schedule_previous_day_resume_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_verified_repair_created "
                "ON x_post_schedule_verified_repair_retry_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_codefix_comp_created "
                "ON x_post_schedule_codefix_compensation_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_drama_cap_recovery_created "
                "ON x_post_schedule_drama_capability_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_token_refresh_recovery_created "
                "ON x_post_schedule_token_refresh_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_transient_media_recovery_created "
                "ON x_post_schedule_transient_media_recovery_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_schedule_drama_scope_comp_created "
                "ON x_post_schedule_drama_scope_compensation_audit(created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_manual_run_status "
                "ON x_post_manual_run(status,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_manual_run_source_status "
                "ON x_post_manual_run(trigger_source,status,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_manual_run_due "
                "ON x_post_manual_run("
                "trigger_source,status,publish_mode,scheduled_at,created_at,id)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "ux_x_post_manual_reservation_active_material "
                "ON x_post_manual_material_reservation(material_key) "
                "WHERE state='active'"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_manual_reservation_run "
                "ON x_post_manual_material_reservation(manual_run_id,state,id)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "ux_x_post_manual_run_auto_external_task "
                "ON x_post_manual_run(external_task_key) "
                "WHERE trigger_source='auto_template'"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_drama_pool_fifo "
                "ON x_post_drama_pool(status,created_at,id)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "ux_x_post_drama_pool_active_account "
                "ON x_post_drama_pool(assigned_account_id) "
                "WHERE assigned_account_id>0 "
                "AND status IN ('pending','active','needs_review') "
                "AND next_sub_number<=free_episode_count"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_drama_pool_assignment "
                "ON x_post_drama_pool(assigned_account_id,status,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_drama_pool_priority "
                "ON x_post_drama_pool(assigned_account_id,status,priority_at,created_at,id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_x_post_drama_replay_audit_pool "
                "ON x_post_drama_replay_audit(pool_item_id,to_generation,id)"
            )
            # SQLite cannot add a FOREIGN KEY to a legacy table with ALTER
            # TABLE. These triggers preserve the same run_id integrity for
            # both newly-created and migrated queue schemas.
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_x_post_queue_run_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.run_id IS NOT NULL
                  AND NOT EXISTS(SELECT 1 FROM x_post_daily_run WHERE id=NEW.run_id)
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue run_id missing');
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_x_post_queue_run_update
                BEFORE UPDATE OF run_id ON x_post_queue
                WHEN NEW.run_id IS NOT NULL
                  AND NOT EXISTS(SELECT 1 FROM x_post_daily_run WHERE id=NEW.run_id)
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue run_id missing');
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_x_post_queue_catchup_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.catchup_run_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1
                        FROM x_post_catchup_run
                       WHERE id=NEW.catchup_run_id
                         AND run_date=NEW.run_date
                         AND source_date=NEW.source_date
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue catchup_run_id missing or mismatched');
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_x_post_queue_catchup_update
                BEFORE UPDATE OF catchup_run_id,run_date,source_date ON x_post_queue
                WHEN NEW.catchup_run_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1
                        FROM x_post_catchup_run
                       WHERE id=NEW.catchup_run_id
                         AND run_date=NEW.run_date
                         AND source_date=NEW.source_date
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue catchup_run_id missing or mismatched');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_schedule_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_schedule_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.schedule_run_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1
                        FROM x_post_schedule_run
                       WHERE id=NEW.schedule_run_id
                         AND source_type=NEW.source_type
                         AND run_date=NEW.run_date
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue schedule_run_id missing or mismatched');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_schedule_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_schedule_update
                BEFORE UPDATE OF schedule_run_id,source_type,run_date ON x_post_queue
                WHEN NEW.schedule_run_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1
                        FROM x_post_schedule_run
                       WHERE id=NEW.schedule_run_id
                         AND source_type=NEW.source_type
                         AND run_date=NEW.run_date
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue schedule_run_id missing or mismatched');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_manual_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_manual_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.manual_run_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1
                        FROM x_post_manual_run
                       WHERE id=NEW.manual_run_id
                         AND run_date=NEW.run_date
                         AND source_date=NEW.source_date
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue manual_run_id missing or mismatched');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_manual_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_manual_update
                BEFORE UPDATE OF manual_run_id,run_date,source_date ON x_post_queue
                WHEN NEW.manual_run_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1
                        FROM x_post_manual_run
                       WHERE id=NEW.manual_run_id
                         AND run_date=NEW.run_date
                         AND source_date=NEW.source_date
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue manual_run_id missing or mismatched');
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS trg_x_post_manual_run_identity_update"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_manual_run_identity_update
                BEFORE UPDATE OF idempotency_key,trigger_source,
                    external_task_key,template_ref,template_version,
                    body_template_sha256,publish_mode,scheduled_at,
                    scheduled_timezone,run_date,source_date,
                    account_ids_json,material_ids_json,body_template,
                    actor_user_id,actor_name
                ON x_post_manual_run
                WHEN NEW.idempotency_key<>OLD.idempotency_key
                  OR NEW.trigger_source<>OLD.trigger_source
                  OR NEW.external_task_key<>OLD.external_task_key
                  OR NEW.template_ref<>OLD.template_ref
                  OR NEW.template_version<>OLD.template_version
                  OR NEW.body_template_sha256<>OLD.body_template_sha256
                  OR NEW.publish_mode<>OLD.publish_mode
                  OR NEW.scheduled_at<>OLD.scheduled_at
                  OR NEW.scheduled_timezone<>OLD.scheduled_timezone
                  OR NEW.run_date<>OLD.run_date
                  OR NEW.source_date<>OLD.source_date
                  OR NEW.account_ids_json<>OLD.account_ids_json
                  OR NEW.material_ids_json<>OLD.material_ids_json
                  OR NEW.body_template<>OLD.body_template
                  OR NEW.actor_user_id<>OLD.actor_user_id
                  OR NEW.actor_name<>OLD.actor_name
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_manual_run identity is immutable');
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS trg_x_post_manual_run_timing_insert"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_manual_run_timing_insert
                BEFORE INSERT ON x_post_manual_run
                WHEN NEW.scheduled_timezone<>'Asia/Shanghai'
                  OR NEW.publish_mode NOT IN ('immediate','scheduled')
                  OR (NEW.publish_mode='immediate' AND NEW.scheduled_at<>'')
                  OR (NEW.publish_mode='scheduled' AND NEW.scheduled_at='')
                  OR (
                      NEW.publish_mode='scheduled'
                      AND (
                          length(NEW.scheduled_at)<>20
                          OR NEW.scheduled_at NOT GLOB
                             '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
                          OR (COALESCE(NEW.copy_contract_version,1)<>2
                              AND substr(NEW.scheduled_at,18,2)<>'00')
                          OR strftime(
                              '%Y-%m-%dT%H:%M:%SZ',
                              NEW.scheduled_at
                          ) IS NULL
                          OR strftime(
                              '%Y-%m-%dT%H:%M:%SZ',
                              NEW.scheduled_at
                          )<>NEW.scheduled_at
                      )
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_manual_run timing invalid');
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_manual_reservation_insert_guard"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_manual_reservation_insert_guard
                BEFORE INSERT ON x_post_manual_material_reservation
                WHEN NEW.state<>'active'
                  OR NEW.release_reason<>''
                  OR NOT EXISTS(
                      SELECT 1 FROM x_post_manual_run
                       WHERE id=NEW.manual_run_id
                         AND status IN ('queued','running')
                  )
                  OR (
                      NOT EXISTS(
                          SELECT 1 FROM x_post_manual_run
                           WHERE id=NEW.manual_run_id
                             AND (trigger_source='manual' OR (trigger_source='auto_template' AND reuse_context_json<>'{}'))
                      )
                      AND (
                          EXISTS(
                              SELECT 1 FROM x_post_material_pool
                               WHERE material_key=NEW.material_key
                          )
                          OR EXISTS(
                              SELECT 1 FROM x_post_queue
                               WHERE material_key=NEW.material_key
                          )
                      )
                  )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_manual_material_reservation invalid'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_manual_reservation_identity_update"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_manual_reservation_identity_update
                BEFORE UPDATE OF manual_run_id,material_key,created_at
                ON x_post_manual_material_reservation
                WHEN NEW.manual_run_id<>OLD.manual_run_id
                  OR NEW.material_key<>OLD.material_key
                  OR NEW.created_at<>OLD.created_at
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_manual_material_reservation identity immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_manual_reservation_state_update"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_manual_reservation_state_update
                BEFORE UPDATE OF state,release_reason
                ON x_post_manual_material_reservation
                WHEN OLD.state<>'active'
                  OR NEW.state NOT IN ('consumed','released')
                  OR (NEW.state='consumed' AND NEW.release_reason<>'')
                  OR (NEW.state='released' AND NEW.release_reason='')
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_manual_material_reservation transition invalid'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_manual_reservation_delete_guard"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_manual_reservation_delete_guard
                BEFORE DELETE ON x_post_manual_material_reservation
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_manual_material_reservation history immutable'
                    );
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_batch_parent_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_batch_parent_insert
                BEFORE INSERT ON x_post_queue
                WHEN (
                    (NEW.run_id IS NOT NULL)
                    + (NEW.catchup_run_id IS NOT NULL)
                    + (NEW.schedule_run_id IS NOT NULL)
                    + (NEW.manual_run_id IS NOT NULL)
                ) > 1
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue has multiple batch parents');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_batch_parent_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_batch_parent_update
                BEFORE UPDATE OF run_id,catchup_run_id,schedule_run_id,
                    manual_run_id ON x_post_queue
                WHEN (
                    (NEW.run_id IS NOT NULL)
                    + (NEW.catchup_run_id IS NOT NULL)
                    + (NEW.schedule_run_id IS NOT NULL)
                    + (NEW.manual_run_id IS NOT NULL)
                ) > 1
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue has multiple batch parents');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_drama_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_drama_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.source_type='drama'
                  AND (
                      NEW.drama_pool_item_id IS NULL
                      OR NEW.episode_number <= 0
                      OR NEW.episode_key=''
                      OR NOT EXISTS(
                          SELECT 1 FROM x_post_drama_pool
                           WHERE id=NEW.drama_pool_item_id
                             AND content_id=NEW.content_id
                             AND replay_generation=
                                 NEW.drama_replay_generation
                             AND assigned_account_id IN (0,NEW.account_id)
                      )
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue drama binding invalid');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_drama_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_drama_update
                BEFORE UPDATE OF source_type,drama_pool_item_id,content_id,
                    episode_number,episode_key,drama_replay_generation,
                    account_id ON x_post_queue
                WHEN (OLD.source_type='drama' OR NEW.source_type='drama')
                  AND (
                      NEW.source_type<>'drama'
                      OR
                      NEW.drama_pool_item_id IS NULL
                      OR NEW.episode_number <= 0
                      OR NEW.episode_key=''
                      OR NOT EXISTS(
                          SELECT 1 FROM x_post_drama_pool
                           WHERE id=NEW.drama_pool_item_id
                             AND content_id=NEW.content_id
                             AND replay_generation=
                                 NEW.drama_replay_generation
                             AND assigned_account_id IN (0,NEW.account_id)
                      )
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue drama binding invalid');
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_queue_drama_assignment_source_delete"
            )
            duration_policy.migrate(conn, (
                "x_post_queue", "x_post_daily_run", "x_post_catchup_run",
                "x_post_manual_run", "x_post_schedule_run",
            ))
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_relay_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_relay_insert
                BEFORE INSERT ON x_post_queue
                WHEN (
                    NEW.delivery_mode='direct'
                    AND (
                        NEW.relay_account_id<>0
                        OR NEW.relay_account_username<>''
                    )
                ) OR (
                    NEW.delivery_mode='premium_relay_repost'
                    AND (
                        NEW.source_type NOT IN ('drama','material')
                        OR (
                            NEW.source_type='material'
                            AND NEW.schedule_run_id IS NULL
                        )
                        OR NEW.preflight_duration<=CASE NEW.duration_policy_version WHEN 1 THEN 140 ELSE 1200 END
                        OR NEW.relay_account_id<=0
                        OR NEW.relay_account_id=NEW.account_id
                        OR NEW.relay_account_username=''
                    )
                )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue relay binding invalid');
                END
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS
                    x_post_drama_capability_block_recovery (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pool_item_id INTEGER NOT NULL UNIQUE,
                    previous_status TEXT NOT NULL
                        CHECK(previous_status='needs_review'),
                    previous_error_code TEXT NOT NULL
                        CHECK(previous_error_code=
                            'x_long_video_requires_premium'),
                    recovery_reason TEXT NOT NULL
                        CHECK(recovery_reason=
                            'premium_relay_repost_zero_write_migration_v1'),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(pool_item_id)
                        REFERENCES x_post_drama_pool(id)
                )
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_relay_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_relay_update
                BEFORE UPDATE OF delivery_mode,relay_account_id,
                    relay_account_username,source_type,preflight_duration,
                    account_id,schedule_run_id,material_url,
                    original_material_url,media_validation_mode,
                    preflight_sha256,preflight_size,
                    media_repair_trigger_code,media_repair_job_key,
                    media_repair_profile,media_repair_source_sha256,
                    drama_pool_item_id,content_id,episode_number,episode_key,
                    drama_replay_generation,drama_pool_created_at
                    ON x_post_queue
                WHEN (
                    NEW.delivery_mode='direct'
                    AND (
                        NEW.relay_account_id<>0
                        OR NEW.relay_account_username<>''
                    )
                ) OR (
                    NEW.delivery_mode='premium_relay_repost'
                    AND (
                        NEW.source_type NOT IN ('drama','material')
                        OR (
                            NEW.source_type='material'
                            AND NEW.schedule_run_id IS NULL
                        )
                        OR (
                            NEW.preflight_duration<=CASE NEW.duration_policy_version WHEN 1 THEN 140 ELSE 1200 END
                            AND NOT (
                                OLD.delivery_mode='premium_relay_repost'
                                AND OLD.source_type='drama'
                                AND NEW.source_type=OLD.source_type
                                AND NEW.schedule_run_id=
                                    OLD.schedule_run_id
                                AND OLD.media_validation_mode='deferred'
                                AND OLD.preflight_duration=CASE OLD.duration_policy_version WHEN 1 THEN 141 ELSE 1201 END
                                AND OLD.status='failed'
                                AND NEW.status='queued'
                                AND NEW.media_validation_mode='preflight'
                                AND NEW.delivery_mode=OLD.delivery_mode
                                AND NEW.relay_account_id=OLD.relay_account_id
                                AND NEW.relay_account_username=
                                    OLD.relay_account_username
                                AND NEW.account_id=OLD.account_id
                                AND EXISTS(
                                    SELECT 1 FROM
                                    x_post_schedule_bound_drama_failed_media_recovery_audit a
                                    JOIN x_post_publish_log l
                                      ON l.queue_id=OLD.id
                                    JOIN x_post_repost_ledger r
                                      ON r.queue_id=OLD.id
                                    JOIN x_post_drama_pool p
                                      ON p.id=NEW.drama_pool_item_id
                                    WHERE a.queue_id=OLD.id
                                      AND a.schedule_run_id=NEW.schedule_run_id
                                      AND a.drama_pool_item_id=
                                          NEW.drama_pool_item_id
                                      AND a.drama_pool_item_id=
                                          OLD.drama_pool_item_id
                                      AND a.content_id=NEW.content_id
                                      AND a.content_id=OLD.content_id
                                      AND a.episode_number=NEW.episode_number
                                      AND a.episode_number=OLD.episode_number
                                      AND a.replay_generation=
                                          NEW.drama_replay_generation
                                      AND a.replay_generation=
                                          OLD.drama_replay_generation
                                      AND NEW.episode_key=OLD.episode_key
                                      AND NEW.drama_pool_created_at=
                                          OLD.drama_pool_created_at
                                      AND a.account_id=NEW.account_id
                                      AND a.assigned_source_queue_id=
                                          p.assigned_source_queue_id
                                      AND a.validated_relay_count=1
                                      AND a.previous_queue_status=OLD.status
                                      AND a.previous_log_status=l.status
                                      AND a.previous_pool_status=p.status
                                      AND a.previous_error_code=l.error_code
                                      AND a.previous_error_code=r.error_code
                                      AND a.previous_error_code=
                                          p.last_error_code
                                      AND a.previous_material_url=
                                          OLD.material_url
                                      AND NEW.original_material_url=
                                          a.previous_material_url
                                      AND a.final_material_url=NEW.material_url
                                      AND a.preflight_sha256=
                                          NEW.preflight_sha256
                                      AND a.preflight_size=NEW.preflight_size
                                      AND a.preflight_duration=
                                          NEW.preflight_duration
                                      AND a.media_repair_trigger_code=
                                          NEW.media_repair_trigger_code
                                      AND a.media_repair_job_key=
                                          NEW.media_repair_job_key
                                      AND a.media_repair_profile=
                                          NEW.media_repair_profile
                                      AND a.media_repair_source_sha256=
                                          NEW.media_repair_source_sha256
                                      AND a.recovery_reason=
                                          'operator_bound_drama_failed_media_repair_v1'
                                      AND l.account_id=NEW.account_id
                                      AND l.status='failed'
                                      AND l.attempt_count=0
                                      AND l.unknown_outcome=0
                                      AND r.target_account_id=NEW.account_id
                                      AND r.relay_account_id=
                                          NEW.relay_account_id
                                      AND r.status='failed'
                                      AND r.source_attempt_count=0
                                      AND r.repost_attempt_count=0
                                      AND r.unknown_outcome=0
                                      AND p.content_id=NEW.content_id
                                      AND p.created_at=
                                          NEW.drama_pool_created_at
                                      AND p.replay_generation=
                                          NEW.drama_replay_generation
                                      AND p.next_sub_number=
                                          NEW.episode_number
                                      AND p.assigned_account_id=NEW.account_id
                                )
                            )
                        )
                        OR NEW.relay_account_id<=0
                        OR NEW.relay_account_id=NEW.account_id
                        OR NEW.relay_account_username=''
                    )
                ) OR (
                    EXISTS(
                        SELECT 1 FROM x_post_repost_ledger r
                        WHERE r.queue_id=OLD.id
                          AND r.source_attempt_count>0
                    )
                    AND (
                        NEW.delivery_mode<>OLD.delivery_mode
                        OR NEW.relay_account_id<>OLD.relay_account_id
                        OR NEW.relay_account_username<>
                            OLD.relay_account_username
                        OR NEW.account_id<>OLD.account_id
                    )
                )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue relay binding invalid');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_repost_binding_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_repost_binding_insert
                BEFORE INSERT ON x_post_repost_ledger
                WHEN NOT EXISTS(
                    SELECT 1 FROM x_post_queue q
                    WHERE q.id=NEW.queue_id
                      AND q.delivery_mode='premium_relay_repost'
                      AND q.run_date=NEW.run_date
                      AND q.account_id=NEW.target_account_id
                      AND q.relay_account_id=NEW.relay_account_id
                )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_repost binding invalid');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_repost_binding_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_repost_binding_update
                BEFORE UPDATE OF queue_id,run_date,target_account_id,
                    relay_account_id ON x_post_repost_ledger
                WHEN NOT EXISTS(
                    SELECT 1 FROM x_post_queue q
                    WHERE q.id=NEW.queue_id
                      AND q.delivery_mode='premium_relay_repost'
                      AND q.run_date=NEW.run_date
                      AND q.account_id=NEW.target_account_id
                      AND q.relay_account_id=NEW.relay_account_id
                ) OR (
                    OLD.source_attempt_count>0
                    AND NEW.relay_account_id<>OLD.relay_account_id
                ) OR (
                    EXISTS(
                        SELECT 1 FROM x_post_drama_delivery_route d
                        WHERE d.queue_id=OLD.queue_id
                          AND d.route_state='resolved'
                          AND d.resolved_delivery_mode=
                              'premium_relay_repost'
                    )
                    AND (
                        NEW.queue_id<>OLD.queue_id
                        OR NEW.run_date<>OLD.run_date
                        OR NEW.target_account_id<>OLD.target_account_id
                        OR NEW.relay_account_id<>OLD.relay_account_id
                    )
                )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_repost binding invalid');
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_duration_repost_delete"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_drama_duration_repost_delete
                BEFORE DELETE ON x_post_repost_ledger
                WHEN EXISTS(
                    SELECT 1 FROM x_post_drama_delivery_route d
                    WHERE d.queue_id=OLD.queue_id
                      AND d.route_state='resolved'
                      AND d.resolved_delivery_mode=
                          'premium_relay_repost'
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_duration_repost immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_delivery_route_insert"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_drama_delivery_route_insert
                BEFORE INSERT ON x_post_drama_delivery_route
                WHEN NEW.route_state<>'duration_pending'
                  OR NEW.resolved_delivery_mode<>''
                  OR NEW.resolved_at<>''
                  OR NEW.preflight_width<>0
                  OR NEW.preflight_height<>0
                  OR NOT EXISTS(
                      SELECT 1 FROM x_post_queue q
                      WHERE q.id=NEW.queue_id
                        AND q.source_type='drama'
                        AND q.schedule_run_id IS NOT NULL
                        AND q.delivery_mode='direct'
                        AND q.relay_account_id=0
                        AND q.relay_account_username=''
                        AND q.status='queued'
                        AND q.media_validation_mode='deferred'
                        AND q.original_material_url=''
                        AND q.media_repair_trigger_code=''
                        AND q.media_repair_job_key=''
                        AND q.media_repair_profile=''
                        AND q.media_repair_source_sha256=''
                        AND q.preflight_sha256=''
                        AND q.preflight_size=0
                        AND q.preflight_duration=0
                        AND NOT EXISTS(
                            SELECT 1 FROM x_post_publish_log l
                            WHERE l.queue_id=q.id
                        )
                        AND NOT EXISTS(
                            SELECT 1 FROM x_post_repost_ledger r
                            WHERE r.queue_id=q.id
                        )
                  )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_delivery_route insert invalid'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_delivery_route_update"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_drama_delivery_route_update
                BEFORE UPDATE ON x_post_drama_delivery_route
                WHEN NEW.queue_id<>OLD.queue_id
                  OR NEW.route_version<>OLD.route_version
                  OR NEW.created_at<>OLD.created_at
                  OR OLD.route_state='resolved'
                  OR (
                      OLD.route_state='waiting_relay'
                      AND (
                          NEW.preflight_width<>OLD.preflight_width
                          OR NEW.preflight_height<>OLD.preflight_height
                      )
                  )
                  OR NOT (
                      (
                          OLD.route_state='duration_pending'
                          AND NEW.route_state IN (
                              'waiting_relay','resolved'
                          )
                      ) OR (
                          OLD.route_state='waiting_relay'
                          AND NEW.route_state='resolved'
                      )
                  )
                  OR EXISTS(
                      SELECT 1 FROM x_post_publish_log l
                      WHERE l.queue_id=OLD.queue_id
                  )
                  OR (
                      NEW.route_state='waiting_relay'
                      AND NOT EXISTS(
                          SELECT 1 FROM x_post_queue q
                          WHERE q.id=NEW.queue_id
                            AND q.source_type='drama'
                            AND q.schedule_run_id IS NOT NULL
                            AND q.delivery_mode='direct'
                            AND q.relay_account_id=0
                            AND q.relay_account_username=''
                            AND q.status='waiting_relay'
                            AND q.media_validation_mode='preflight'
                            AND q.preflight_sha256<>''
                            AND q.preflight_size>0
                            AND q.preflight_duration>CASE q.duration_policy_version WHEN 1 THEN 140 ELSE 1200 END
                            AND NOT EXISTS(
                                SELECT 1 FROM x_post_repost_ledger r
                                WHERE r.queue_id=q.id
                            )
                      )
                  )
                  OR (
                      NEW.route_state='resolved'
                      AND NEW.resolved_delivery_mode='direct'
                      AND NOT EXISTS(
                          SELECT 1 FROM x_post_queue q
                          WHERE q.id=NEW.queue_id
                            AND q.source_type='drama'
                            AND q.schedule_run_id IS NOT NULL
                            AND q.delivery_mode='direct'
                            AND q.relay_account_id=0
                            AND q.relay_account_username=''
                            AND q.status='queued'
                            AND q.media_validation_mode='preflight'
                            AND q.preflight_sha256<>''
                            AND q.preflight_size>0
                            AND q.preflight_duration>0
                            AND NOT EXISTS(
                                SELECT 1 FROM x_post_repost_ledger r
                                WHERE r.queue_id=q.id
                            )
                      )
                  )
                  OR (
                      NEW.route_state='resolved'
                      AND NEW.resolved_delivery_mode=
                          'premium_relay_repost'
                      AND NOT EXISTS(
                          SELECT 1 FROM x_post_queue q
                          JOIN x_post_repost_ledger r
                            ON r.queue_id=q.id
                          WHERE q.id=NEW.queue_id
                            AND q.source_type='drama'
                            AND q.schedule_run_id IS NOT NULL
                            AND q.delivery_mode=
                                'premium_relay_repost'
                            AND q.relay_account_id>0
                            AND q.relay_account_id<>q.account_id
                            AND q.relay_account_username<>''
                            AND q.status='queued'
                            AND q.media_validation_mode='preflight'
                            AND q.preflight_sha256<>''
                            AND q.preflight_size>0
                            AND q.preflight_duration>CASE q.duration_policy_version WHEN 1 THEN 140 ELSE 1200 END
                            AND r.target_account_id=q.account_id
                            AND r.relay_account_id=q.relay_account_id
                            AND r.status='reserved'
                            AND r.source_attempt_count=0
                            AND r.repost_attempt_count=0
                            AND r.unknown_outcome=0
                      )
                  )
                  OR (
                      NEW.route_state='resolved'
                      AND NEW.resolved_delivery_mode NOT IN (
                          'direct','premium_relay_repost'
                      )
                  )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_delivery_route update invalid'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_delivery_route_delete"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_drama_delivery_route_delete
                BEFORE DELETE ON x_post_drama_delivery_route
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_delivery_route immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_queue_drama_delivery_route_update"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_drama_delivery_route_update
                BEFORE UPDATE OF delivery_mode,relay_account_id,
                    relay_account_username,material_url,
                    original_material_url,media_validation_mode,
                    preflight_sha256,preflight_size,preflight_duration,
                    media_repair_trigger_code,media_repair_job_key,
                    media_repair_profile,media_repair_source_sha256
                    ON x_post_queue
                WHEN (
                    EXISTS(
                        SELECT 1 FROM x_post_drama_delivery_route d
                        WHERE d.queue_id=OLD.id
                          AND d.route_state='resolved'
                    )
                    AND (
                        NEW.delivery_mode<>OLD.delivery_mode
                        OR NEW.relay_account_id<>OLD.relay_account_id
                        OR NEW.relay_account_username<>
                            OLD.relay_account_username
                        OR NEW.material_url<>OLD.material_url
                        OR NEW.original_material_url<>
                            OLD.original_material_url
                        OR NEW.media_validation_mode<>
                            OLD.media_validation_mode
                        OR NEW.preflight_sha256<>OLD.preflight_sha256
                        OR NEW.preflight_size<>OLD.preflight_size
                        OR NEW.preflight_duration<>OLD.preflight_duration
                        OR NEW.media_repair_trigger_code<>
                            OLD.media_repair_trigger_code
                        OR NEW.media_repair_job_key<>
                            OLD.media_repair_job_key
                        OR NEW.media_repair_profile<>
                            OLD.media_repair_profile
                        OR NEW.media_repair_source_sha256<>
                            OLD.media_repair_source_sha256
                    )
                ) OR (
                    EXISTS(
                        SELECT 1 FROM x_post_drama_delivery_route d
                        WHERE d.queue_id=OLD.id
                          AND d.route_state='waiting_relay'
                    )
                    AND (
                        NEW.material_url<>OLD.material_url
                        OR NEW.original_material_url<>
                            OLD.original_material_url
                        OR NEW.media_validation_mode<>
                            OLD.media_validation_mode
                        OR NEW.preflight_sha256<>OLD.preflight_sha256
                        OR NEW.preflight_size<>OLD.preflight_size
                        OR NEW.preflight_duration<>OLD.preflight_duration
                        OR NEW.media_repair_trigger_code<>
                            OLD.media_repair_trigger_code
                        OR NEW.media_repair_job_key<>
                            OLD.media_repair_job_key
                        OR NEW.media_repair_profile<>
                            OLD.media_repair_profile
                        OR NEW.media_repair_source_sha256<>
                            OLD.media_repair_source_sha256
                    )
                ) OR (
                    EXISTS(
                        SELECT 1 FROM x_post_drama_delivery_route d
                        WHERE d.queue_id=OLD.id
                          AND d.route_state IN (
                              'duration_pending','waiting_relay'
                          )
                    )
                    AND EXISTS(
                        SELECT 1 FROM x_post_publish_log l
                        WHERE l.queue_id=OLD.id
                    )
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_delivery_route queue immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_publish_log_drama_delivery_route_insert"
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_publish_log_drama_delivery_route_insert
                BEFORE INSERT ON x_post_publish_log
                WHEN EXISTS(
                    SELECT 1 FROM x_post_drama_delivery_route d
                    WHERE d.queue_id=NEW.queue_id
                      AND (
                          d.route_state<>'resolved'
                          OR NOT EXISTS(
                              SELECT 1 FROM x_post_queue q
                              WHERE q.id=d.queue_id
                                AND q.status IN (
                                    'queued','reserved','publishing',
                                    'published','failed'
                                )
                                AND q.media_validation_mode='preflight'
                                AND q.preflight_sha256<>''
                                AND q.preflight_size>0
                                AND q.preflight_duration>0
                                AND (
                                    (
                                        d.resolved_delivery_mode='direct'
                                        AND q.delivery_mode='direct'
                                        AND q.relay_account_id=0
                                        AND q.relay_account_username=''
                                        AND NOT EXISTS(
                                            SELECT 1
                                            FROM x_post_repost_ledger r
                                            WHERE r.queue_id=q.id
                                        )
                                    ) OR (
                                        d.resolved_delivery_mode=
                                            'premium_relay_repost'
                                        AND q.delivery_mode=
                                            'premium_relay_repost'
                                        AND EXISTS(
                                            SELECT 1
                                            FROM x_post_repost_ledger r
                                            WHERE r.queue_id=q.id
                                              AND r.target_account_id=
                                                  q.account_id
                                              AND r.relay_account_id=
                                                  q.relay_account_id
                                        )
                                    )
                                )
                          )
                      )
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_delivery_route unresolved'
                    );
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_queue_drama_assignment_source_delete
                BEFORE DELETE ON x_post_queue
                WHEN EXISTS(
                    SELECT 1 FROM x_post_drama_pool
                     WHERE assigned_source_queue_id=OLD.id
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_pool assignment source immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_pool_assignment_immutable"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_drama_pool_assignment_immutable
                BEFORE UPDATE OF assigned_account_id,assigned_at,
                    assigned_source_queue_id ON x_post_drama_pool
                WHEN OLD.assigned_account_id>0
                  AND (
                      NEW.assigned_account_id<>OLD.assigned_account_id
                      OR NEW.assigned_at<>OLD.assigned_at
                      OR NEW.assigned_source_queue_id
                         IS NOT OLD.assigned_source_queue_id
                  )
                  AND NOT (
                      NEW.replay_generation=OLD.replay_generation+1
                      AND NEW.assigned_account_id=0
                      AND NEW.assigned_at=''
                      AND NEW.assigned_source_queue_id IS NULL
                      AND EXISTS(
                          SELECT 1 FROM (SELECT * FROM x_post_drama_replay_audit
                                UNION ALL SELECT * FROM x_post_drama_cancel_audit) a
                           WHERE a.pool_item_id=OLD.id
                             AND a.content_id=OLD.content_id
                             AND a.from_generation=
                                 OLD.replay_generation
                             AND a.to_generation=
                                 NEW.replay_generation
                             AND a.from_status=OLD.status
                             AND a.from_free_episode_count=
                                 OLD.free_episode_count
                             AND a.from_next_sub_number=
                                 OLD.next_sub_number
                             AND a.from_published_episode_count=
                                 OLD.published_episode_count
                             AND a.from_assigned_account_id=
                                 OLD.assigned_account_id
                             AND a.from_assigned_at=OLD.assigned_at
                             AND a.from_assigned_source_queue_id
                                 IS OLD.assigned_source_queue_id
                             AND a.reason='operator_full_replay_v1'
                      )
                  )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_pool assignment immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_pool_replay_generation_guard"
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_drama_pool_replay_generation_guard
                BEFORE UPDATE OF replay_generation ON x_post_drama_pool
                WHEN NEW.replay_generation<>OLD.replay_generation
                  AND NOT (
                      NEW.replay_generation=OLD.replay_generation+1
                      AND NEW.status='pending'
                      AND NEW.next_sub_number=1
                      AND NEW.published_episode_count=0
                      AND NEW.assigned_account_id=0
                      AND NEW.assigned_at=''
                      AND NEW.assigned_source_queue_id IS NULL
                      AND NEW.completed_at=''
                      AND NEW.last_error_code=''
                      AND NEW.last_error_message=''
                      AND EXISTS(
                          SELECT 1 FROM (SELECT * FROM x_post_drama_replay_audit
                                UNION ALL SELECT * FROM x_post_drama_cancel_audit) a
                           WHERE a.pool_item_id=OLD.id
                             AND a.content_id=OLD.content_id
                             AND a.from_generation=
                                 OLD.replay_generation
                             AND a.to_generation=
                                 NEW.replay_generation
                             AND a.from_status=OLD.status
                             AND a.from_free_episode_count=
                                 OLD.free_episode_count
                             AND a.from_next_sub_number=
                                 OLD.next_sub_number
                             AND a.from_published_episode_count=
                                 OLD.published_episode_count
                             AND a.from_assigned_account_id=
                                 OLD.assigned_account_id
                             AND a.from_assigned_at=OLD.assigned_at
                             AND a.from_assigned_source_queue_id
                                 IS OLD.assigned_source_queue_id
                             AND a.reason='operator_full_replay_v1'
                      )
                  )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_pool replay generation invalid'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_replay_audit_immutable_update"
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_drama_replay_audit_immutable_update
                BEFORE UPDATE ON x_post_drama_replay_audit
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_replay_audit immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_replay_audit_immutable_delete"
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_drama_replay_audit_immutable_delete
                BEFORE DELETE ON x_post_drama_replay_audit
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_replay_audit immutable'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_pool_assignment_evidence"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_drama_pool_assignment_evidence
                BEFORE UPDATE OF assigned_account_id,assigned_at,
                    assigned_source_queue_id ON x_post_drama_pool
                WHEN (
                    NEW.assigned_account_id=0
                    AND (
                        NEW.assigned_at<>''
                        OR NEW.assigned_source_queue_id IS NOT NULL
                    )
                ) OR (
                    NEW.assigned_account_id>0
                    AND (
                        NEW.assigned_at=''
                        OR NEW.assigned_source_queue_id IS NULL
                        OR NOT EXISTS(
                            SELECT 1 FROM x_post_queue q
                             WHERE q.id=NEW.assigned_source_queue_id
                               AND q.source_type='drama'
                               AND q.account_id=NEW.assigned_account_id
                               AND q.drama_replay_generation=
                                   NEW.replay_generation
                               AND (
                                   q.drama_pool_item_id=NEW.id
                                   OR (
                                       q.drama_pool_item_id IS NULL
                                       AND q.content_id=NEW.content_id
                                   )
                               )
                        )
                    )
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_pool assignment evidence invalid'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_drama_pool_assignment_insert_evidence"
            )
            conn.execute(
                """
                CREATE TRIGGER
                    trg_x_post_drama_pool_assignment_insert_evidence
                BEFORE INSERT ON x_post_drama_pool
                WHEN (
                    NEW.assigned_account_id<>0
                    OR NEW.assigned_at<>''
                    OR NEW.assigned_source_queue_id IS NOT NULL
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_drama_pool insert assignment invalid'
                    );
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_pool_insert")
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_material_dedupe_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_material_dedupe_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.material_key<>''
                  AND NOT EXISTS(
                      SELECT 1 FROM x_post_manual_run mr
                       WHERE mr.id=NEW.manual_run_id
                         AND (mr.trigger_source='manual' OR (mr.trigger_source='auto_template' AND mr.reuse_context_json<>'{}'))
                  )
                  AND EXISTS(
                      SELECT 1 FROM x_post_queue q
                       WHERE q.material_key=NEW.material_key
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue material occupied');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_material_dedupe_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_material_dedupe_update
                BEFORE UPDATE OF material_key,manual_run_id ON x_post_queue
                WHEN NEW.material_key<>''
                  AND NOT EXISTS(
                      SELECT 1 FROM x_post_manual_run mr
                       WHERE mr.id=NEW.manual_run_id
                         AND (mr.trigger_source='manual' OR (mr.trigger_source='auto_template' AND mr.reuse_context_json<>'{}'))
                  )
                  AND EXISTS(
                      SELECT 1 FROM x_post_queue q
                       WHERE q.material_key=NEW.material_key
                         AND q.id<>OLD.id
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue material occupied');
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_pool_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.pool_item_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1 FROM x_post_material_pool
                       WHERE id=NEW.pool_item_id
                         AND material_key=NEW.material_key
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue pool binding invalid');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_pool_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_pool_update
                BEFORE UPDATE OF pool_item_id,material_key ON x_post_queue
                WHEN NEW.pool_item_id IS NOT NULL
                  AND NOT EXISTS(
                      SELECT 1 FROM x_post_material_pool
                       WHERE id=NEW.pool_item_id
                         AND material_key=NEW.material_key
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue pool binding invalid');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_pool_required_insert")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_pool_required_insert
                BEFORE INSERT ON x_post_queue
                WHEN NEW.pool_item_id IS NULL
                  AND NOT EXISTS(
                      SELECT 1 FROM x_post_manual_run mr
                       WHERE mr.id=NEW.manual_run_id
                         AND (mr.trigger_source='manual' OR (mr.trigger_source='auto_template' AND mr.reuse_context_json<>'{}'))
                  )
                  AND EXISTS(
                      SELECT 1 FROM x_post_material_pool
                       WHERE material_key=NEW.material_key
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue pool binding required');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_queue_pool_required_update")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_pool_required_update
                BEFORE UPDATE OF pool_item_id,material_key,manual_run_id ON x_post_queue
                WHEN NEW.pool_item_id IS NULL
                  AND NOT EXISTS(
                      SELECT 1 FROM x_post_manual_run mr
                       WHERE mr.id=NEW.manual_run_id
                         AND (mr.trigger_source='manual' OR (mr.trigger_source='auto_template' AND mr.reuse_context_json<>'{}'))
                  )
                  AND EXISTS(
                      SELECT 1 FROM x_post_material_pool
                       WHERE material_key=NEW.material_key
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_queue pool binding required');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_pool_queue_guard")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_pool_queue_guard
                BEFORE INSERT ON x_post_material_pool
                WHEN EXISTS(
                    SELECT 1 FROM x_post_queue
                     WHERE material_key=NEW.material_key
                ) OR EXISTS(
                    SELECT 1 FROM x_post_manual_material_reservation
                     WHERE material_key=NEW.material_key
                       AND state='active'
                )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_material_pool material occupied');
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_queue_manual_reservation_insert"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_manual_reservation_insert
                BEFORE INSERT ON x_post_queue
                WHEN EXISTS(
                    SELECT 1 FROM x_post_manual_material_reservation r
                     WHERE (r.material_key=NEW.material_key OR (NEW.source_type='drama'
                         AND length(NEW.material_id)=32 AND r.material_key=lower(NEW.material_id)))
                       AND r.state='active'
                       AND (
                           NEW.manual_run_id IS NULL
                           OR r.manual_run_id<>NEW.manual_run_id
                       )
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_queue material reserved by manual run'
                    );
                END
                """
            )
            conn.execute(
                "DROP TRIGGER IF EXISTS "
                "trg_x_post_queue_manual_reservation_update"
            )
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_queue_manual_reservation_update
                BEFORE UPDATE OF material_key,material_id,source_type,manual_run_id ON x_post_queue
                WHEN EXISTS(
                    SELECT 1 FROM x_post_manual_material_reservation r
                     WHERE (r.material_key=NEW.material_key OR (NEW.source_type='drama'
                         AND length(NEW.material_id)=32 AND r.material_key=lower(NEW.material_id)))
                       AND r.state='active'
                       AND (
                           NEW.manual_run_id IS NULL
                           OR r.manual_run_id<>NEW.manual_run_id
                       )
                )
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'x_post_queue material reserved by manual run'
                    );
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_pool_delete_guard")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_pool_delete_guard
                BEFORE DELETE ON x_post_material_pool
                WHEN EXISTS(
                    SELECT 1 FROM x_post_queue
                     WHERE pool_item_id=OLD.id
                        OR material_key=OLD.material_key
                )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_material_pool item occupied');
                END
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS trg_x_post_drama_pool_delete_guard")
            conn.execute(
                """
                CREATE TRIGGER trg_x_post_drama_pool_delete_guard
                BEFORE DELETE ON x_post_drama_pool
                WHEN OLD.status NOT IN ('pending','validation_failed')
                  OR EXISTS(
                      SELECT 1 FROM x_post_queue
                       WHERE drama_pool_item_id=OLD.id
                          OR (
                              source_type='drama'
                              AND content_id=OLD.content_id
                          )
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'x_post_drama_pool item occupied');
                END
                """
            )
            # Keep the historical recovery audit table, but never clear a
            # duration rejection during schema migration. Only a successful
            # media recheck may release an unbound candidate.
            from features.x_video_publish.core import ensure_core_schema
            ensure_core_schema(conn)
            target_random.ensure_schema(conn)
            for table in ("x_post_schedule_run", "x_post_manual_run"):
                columns = {row[1] for row in conn.execute("PRAGMA table_info(" + table + ")")}
                for name in ("schedule_policy", "planned_publish_at_utc"):
                    if name not in columns:
                        conn.execute("ALTER TABLE " + table + " ADD COLUMN " + name + " TEXT NOT NULL DEFAULT ''")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _random_template_enabled(value=False):
    if type(value) is not bool:
        raise XPostError("invalid_request", "random_template_enabled必须是布尔值", 400)
    return value


def _row_dict(row):
    item = dict(row) if row is not None else None
    if item is not None and "random_template_enabled" in item:
        item["random_template_enabled"] = bool(item["random_template_enabled"])
    return item


def _overlay_drama_delivery_route(item):
    if item is None:
        return None
    route_state = str(item.get("route_state", "") or "")
    if route_state in {DRAMA_ROUTE_PENDING, DRAMA_ROUTE_WAITING_RELAY}:
        item["delivery_mode"] = DURATION_PENDING_DELIVERY_MODE
    item["route_version"] = int(item.get("route_version", 0) or 0)
    item["preflight_width"] = int(item.get("preflight_width", 0) or 0)
    item["preflight_height"] = int(item.get("preflight_height", 0) or 0)
    item["resolved_delivery_mode"] = str(
        item.get("resolved_delivery_mode", "") or ""
    )
    item["resolved_at"] = str(item.get("resolved_at", "") or "")
    return item


def _public_drama_delivery_route(item):
    """Overlay the operator-facing route while hiding internal route metadata."""
    item = _overlay_drama_delivery_route(item)
    if item is not None:
        item.pop("route_version", None)
        item.pop("resolved_at", None)
    return item


def _normalize_drama_duration_media_evidence(payload):
    if not isinstance(payload, dict):
        raise XPostError(
            "invalid_request",
            "短剧最终媒体证据必须是对象",
            400,
        )

    material_url = str(
        payload.get("material_url")
        or payload.get("final_material_url")
        or ""
    ).strip()

    def checked_https_url(value, label):
        if (
            not value
            or len(value) > 4096
            or any(ord(char) < 32 for char in value)
        ):
            raise XPostError("invalid_request", "%s无效" % label, 400)
        parsed = urllib.parse.urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise XPostError("invalid_request", "%s无效" % label, 400)
        return value

    checked_https_url(material_url, "短剧最终媒体地址")
    preflight_sha256 = str(
        payload.get("preflight_sha256")
        or payload.get("sha256")
        or ""
    ).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", preflight_sha256):
        raise XPostError(
            "invalid_request",
            "短剧最终媒体指纹无效",
            400,
        )
    preflight_size = _positive_int(
        payload.get("preflight_size", payload.get("size")),
        "preflight_size",
    )
    preflight_duration = _nonnegative_float(
        payload.get("preflight_duration", payload.get("duration")),
        "preflight_duration",
    )
    if preflight_duration <= 0:
        raise XPostError(
            "invalid_request",
            "短剧最终媒体时长无效",
            400,
        )
    preflight_width = _positive_int(
        payload.get("preflight_width", payload.get("width")),
        "preflight_width",
    )
    preflight_height = _positive_int(
        payload.get("preflight_height", payload.get("height")),
        "preflight_height",
    )

    original_material_url = str(
        payload.get("original_material_url", "") or ""
    ).strip()
    repair_trigger_code = str(
        payload.get("media_repair_trigger_code", "") or ""
    ).strip()
    repair_job_key = str(
        payload.get("media_repair_job_key", "") or ""
    ).strip()
    repair_profile = str(
        payload.get("media_repair_profile", "") or ""
    ).strip()
    repair_source_sha256 = str(
        payload.get("media_repair_source_sha256", "") or ""
    ).strip().lower()
    repair_values = (
        original_material_url,
        repair_trigger_code,
        repair_job_key,
        repair_profile,
        repair_source_sha256,
    )
    if any(repair_values):
        if not all(repair_values):
            raise XPostError(
                "invalid_request",
                "短剧媒体修复审计字段必须完整提供",
                400,
            )
        checked_https_url(original_material_url, "短剧原始媒体地址")
        if original_material_url == material_url:
            raise XPostError(
                "invalid_request",
                "短剧修复前后媒体地址不能相同",
                400,
            )
        if repair_trigger_code not in {
            "invalid_media_codec",
            "invalid_media_dimensions",
            "invalid_media_duration",
        }:
            raise XPostError(
                "invalid_request",
                "短剧媒体修复触发原因无效",
                400,
            )
        try:
            repair_job_key = _clean_token(
                repair_job_key,
                "media repair job key",
                200,
            )
            repair_profile = _clean_token(
                repair_profile,
                "media repair profile",
                64,
            )
        except ValueError:
            raise XPostError(
                "invalid_request",
                "短剧媒体修复标识无效",
                400,
            ) from None
        if not re.fullmatch(r"[0-9a-f]{64}", repair_source_sha256):
            raise XPostError(
                "invalid_request",
                "短剧媒体修复源文件指纹无效",
                400,
            )

    return {
        "material_url": material_url,
        "original_material_url": original_material_url,
        "media_repair_trigger_code": repair_trigger_code,
        "media_repair_job_key": repair_job_key,
        "media_repair_profile": repair_profile,
        "media_repair_source_sha256": repair_source_sha256,
        "media_validation_mode": MEDIA_VALIDATION_PREFLIGHT,
        "preflight_sha256": preflight_sha256,
        "preflight_size": preflight_size,
        "preflight_duration": preflight_duration,
        "preflight_width": preflight_width,
        "preflight_height": preflight_height,
    }


def _schedule_source_type(value):
    source_type = str(value or "").strip().lower()
    if source_type not in SCHEDULE_SOURCE_TYPES:
        raise XPostError("invalid_request", "排程来源无效", 400)
    return source_type


def _schedule_publish_time(value):
    publish_time = str(value or "").strip()
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", publish_time):
        raise XPostError("invalid_request", "发布时间必须为HH:MM", 400)
    return publish_time


def _schedule_account_ids(values, *, allow_empty=False):
    if not isinstance(values, list):
        raise XPostError("invalid_request", "account_ids必须是数组", 400)
    if (not allow_empty and not values) or len(values) > MAX_SCHEDULE_ACCOUNTS:
        raise XPostError(
            "invalid_request",
            "account_ids必须包含1到%s个账号" % MAX_SCHEDULE_ACCOUNTS,
            400,
        )
    normalized = []
    seen = set()
    for raw in values:
        account_id = _positive_int(raw, "account_id")
        if account_id in seen:
            raise XPostError("invalid_request", "account_ids不能重复", 400)
        seen.add(account_id)
        normalized.append(account_id)
    return normalized


def _is_ordered_account_subset(values, configured):
    """Return whether values is a non-empty ordered subset of configured."""
    if (
        not values
        or len(values) > len(configured)
        or len(set(values)) != len(values)
    ):
        return False
    positions = {account_id: index for index, account_id in enumerate(configured)}
    try:
        ranks = [positions[account_id] for account_id in values]
    except KeyError:
        return False
    return ranks == sorted(ranks)


def _manual_material_ids(values, *, allow_episode=False):
    if (
        not isinstance(values, list)
        or not values
        or len(values) > MAX_MANUAL_PUBLISH_SIZE
    ):
        raise XPostError(
            "invalid_request",
            "material_ids必须包含1到%s个素材" % MAX_MANUAL_PUBLISH_SIZE,
            400,
        )
    normalized = []
    seen = set()
    for raw in values:
        material_id = normalize_material_key(raw, allow_episode=allow_episode)
        if material_id in seen:
            raise XPostError(
                "invalid_request",
                "material_ids不能重复",
                400,
            )
        seen.add(material_id)
        normalized.append(material_id)
    return normalized


def _manual_idempotency_key(value):
    try:
        return _clean_token(value, "manual idempotency key", 200)
    except ValueError:
        raise XPostError(
            "invalid_request",
            "idempotency_key无效",
            400,
        ) from None


def _manual_publish_timing(publish_mode=None, scheduled_at=None, *, allow_seconds=False):
    mode = str(publish_mode or "immediate").strip().lower()
    if mode not in MANUAL_PUBLISH_MODES:
        raise XPostError(
            "invalid_request",
            "publish_mode必须为immediate或scheduled",
            400,
        )
    raw = str(scheduled_at or "").strip()
    if mode == "immediate":
        if raw:
            raise XPostError(
                "invalid_request",
                "立即发布不能设置scheduled_at",
                400,
            )
        return mode, "", None
    if not raw:
        raise XPostError(
            "invalid_request",
            "定时发布必须设置scheduled_at",
            400,
        )
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise XPostError(
            "invalid_request",
            "scheduled_at必须是带时区的ISO时间",
            400,
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise XPostError(
            "invalid_request",
            "scheduled_at必须包含时区",
            400,
        )
    if parsed.microsecond or (parsed.second and not allow_seconds):
        raise XPostError(
            "invalid_request",
            "scheduled_at必须精确到秒" if allow_seconds else "scheduled_at必须精确到分钟",
            400,
        )
    normalized = parsed.astimezone(timezone.utc)
    return (
        mode,
        normalized.isoformat(timespec="seconds").replace("+00:00", "Z"),
        normalized,
    )


def _manual_trigger_source(value):
    source = str(value or MANUAL_TRIGGER_SOURCE).strip().lower()
    if source not in MANUAL_TRIGGER_SOURCES:
        raise XPostError(
            "invalid_request",
            "trigger_source invalid",
            400,
        )
    return source


def _auto_provenance_token(value, label):
    try:
        return _clean_token(value, label, 200)
    except ValueError:
        raise XPostError(
            "invalid_request",
            "%s invalid" % label,
            400,
        ) from None


def _schedule_publish_times(values, *, allow_empty=False):
    if not isinstance(values, list):
        raise XPostError("invalid_request", "publish_times必须是数组", 400)
    if (not allow_empty and not values) or len(values) > 24:
        raise XPostError(
            "invalid_request",
            "publish_times必须包含1到24个时间点",
            400,
        )
    normalized = [_schedule_publish_time(value) for value in values]
    if len(set(normalized)) != len(normalized):
        raise XPostError("invalid_request", "publish_times不能重复", 400)
    return sorted(normalized)


def _schedule_mode(value):
    mode = str(value or "fixed").strip().lower()
    if mode not in SCHEDULE_MODES:
        raise XPostError(
            "invalid_schedule_mode",
            "自动发布模式必须是fixed或random",
            400,
        )
    return mode


def _schedule_random_daily_count(value, *, allow_zero=False):
    if isinstance(value, bool):
        raise XPostError(
            "invalid_random_daily_count",
            "每日随机发布次数必须是1到24",
            400,
        )
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        raise XPostError(
            "invalid_random_daily_count",
            "每日随机发布次数必须是1到24",
            400,
        ) from None
    minimum = 0 if allow_zero else 1
    if count < minimum or count > MAX_RANDOM_DAILY_COUNT:
        raise XPostError(
            "invalid_random_daily_count",
            "每日随机发布次数必须是1到24",
            400,
        )
    return count


def _generate_random_publish_times(
    count,
    *,
    previous_times=(),
    forbidden_times=(),
):
    """Generate one immutable Beijing-day plan with bounded spacing."""

    normalized_count = _schedule_random_daily_count(count)
    previous = list(previous_times)
    forbidden = {
        _schedule_publish_time(value) for value in forbidden_times
    }
    upper = 1439 - (normalized_count - 1) * (
        RANDOM_PUBLISH_MIN_GAP_MINUTES - 1
    )
    rng = secrets.SystemRandom()
    for _attempt in range(1024):
        compressed = sorted(
            rng.sample(range(upper + 1), normalized_count)
        )
        minute_values = [
            value
            + index * (RANDOM_PUBLISH_MIN_GAP_MINUTES - 1)
            for index, value in enumerate(compressed)
        ]
        if any(value % 60 == 0 for value in minute_values):
            continue
        result = [
            "%02d:%02d" % divmod(value, 60)
            for value in minute_values
        ]
        if result == previous or forbidden.intersection(result):
            continue
        return result
    raise XPostError(
        "x_post_random_plan_generation_failed",
        "无法生成满足间隔与账号冲突要求的随机发布时间",
        500,
    )


def _json_array(value, label):
    try:
        parsed = json.loads(str(value or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        raise XPostError(
            "x_post_storage_conflict",
            "%s存储格式无效" % label,
            500,
        ) from None
    if not isinstance(parsed, list):
        raise XPostError(
            "x_post_storage_conflict",
            "%s存储格式无效" % label,
            500,
        )
    return parsed


def _drama_content_id(value):
    content_id = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", content_id):
        raise XPostError("invalid_request", "短剧ID无效", 400)
    return content_id


def _drama_episode_key(content_id, episode_number, replay_generation=1):
    content_id = _drama_content_id(content_id)
    episode_number = _positive_int(episode_number, "episode_number")
    replay_generation = _positive_int(
        replay_generation,
        "drama_replay_generation",
    )
    if replay_generation == 1:
        return "%s:%s" % (content_id, episode_number)
    return "%s:replay%s:%s" % (
        content_id,
        replay_generation,
        episode_number,
    )


def _drama_pool_item_ids(values):
    if (
        not isinstance(values, list)
        or not values
        or len(values) > MAX_DRAMA_POOL_BATCH_DELETE_SIZE
    ):
        raise XPostError(
            "invalid_request",
            "pool_item_ids必须是包含1到%s项的数组"
            % MAX_DRAMA_POOL_BATCH_DELETE_SIZE,
            400,
        )
    normalized = []
    seen = set()
    for raw in values:
        pool_item_id = _positive_int(raw, "pool_item_id")
        if pool_item_id in seen:
            raise XPostError(
                "invalid_request",
                "pool_item_ids不能重复",
                400,
            )
        seen.add(pool_item_id)
        normalized.append(pool_item_id)
    return normalized


def _drama_pool_delete_block_reason(status, has_history):
    if has_history:
        return "已有发布队列或历史，不能删除"
    if str(status or "").strip().lower() not in DRAMA_POOL_DELETABLE_STATUSES:
        return "仅待发布或不可用且无发布历史的短剧可以删除"
    return ""


def _schedule_next_due(account_ids, publish_times, enabled, now=None):
    if not enabled or not account_ids or not publish_times:
        return ""
    current = now or datetime.now(BEIJING_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=BEIJING_TZ)
    else:
        current = current.astimezone(BEIJING_TZ)
    for day_offset in (0, 1):
        target_date = current.date() + timedelta(days=day_offset)
        for publish_time in publish_times:
            hour, minute = (int(part) for part in publish_time.split(":"))
            candidate = datetime(
                target_date.year,
                target_date.month,
                target_date.day,
                hour,
                minute,
                tzinfo=BEIJING_TZ,
            )
            if candidate > current:
                return candidate.isoformat(timespec="minutes")
    return ""



def _independent_queued_sql(parent, column):
    return (
        "EXISTS(SELECT 1 FROM x_post_queue iq LEFT JOIN x_post_publish_log il ON il.queue_id=iq.id "
        "WHERE iq.%s=%s AND iq.status='queued' AND COALESCE(il.attempt_count,0)=0 "
        "AND COALESCE(il.unknown_outcome,0)=0 AND COALESCE(il.status,'reserved')='reserved')"
    ) % (column, parent)


_STORE_SCHEMA_IDENTITIES = {}
_STORE_SCHEMA_LOCKS = weakref.WeakValueDictionary()
_STORE_SCHEMA_LOCKS_GUARD = threading.Lock()


def _storage_schema_identity(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    # Query-side stores must not acquire a write lock just to check schema.
    # Include SQLite's schema cookie so explicit migrations or dropped guards
    # invalidate the cache, while ordinary task updates do not.
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
    return stat.st_dev, stat.st_ino, version


def _ensure_store_storage(db_path):
    path = Path(db_path).resolve()
    key = str(path)
    with _STORE_SCHEMA_LOCKS_GUARD:
        lock = _STORE_SCHEMA_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STORE_SCHEMA_LOCKS[key] = lock
    with lock:
        identity = _storage_schema_identity(path)
        if identity is not None and _STORE_SCHEMA_IDENTITIES.get(key) == identity:
            return
        # Only remember a successful migration. Replacement files and schema
        # changes are checked on every construction, including after failure.
        _STORE_SCHEMA_IDENTITIES.pop(key, None)
        ensure_storage(path)
        _STORE_SCHEMA_IDENTITIES[key] = _storage_schema_identity(path)


class XPostStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        _ensure_store_storage(self.db_path)

    @staticmethod
    def _schedule_config_item(row, now=None):
        if not row:
            raise XPostError(
                "x_post_schedule_not_found",
                "X自动发布设置不存在",
                404,
            )
        item = _row_dict(row)
        account_ids = _schedule_account_ids(
            _json_array(item.pop("account_ids_json"), "account_ids"),
            allow_empty=True,
        )
        publish_times = _schedule_publish_times(
            _json_array(item.pop("publish_times_json"), "publish_times"),
            allow_empty=True,
        )
        schedule_mode = _schedule_mode(item.get("schedule_mode", "fixed"))
        random_daily_count = _schedule_random_daily_count(
            item.get("random_daily_count", 0),
            allow_zero=True,
        )
        random_effective_date = str(
            item.get("random_effective_date", "") or ""
        ).strip()
        if random_effective_date:
            random_effective_date = _date_value(
                random_effective_date,
                "random_effective_date",
            )
        item["enabled"] = bool(item["enabled"])
        item["account_ids"] = account_ids
        item["publish_times"] = publish_times
        item["schedule_mode"] = schedule_mode
        item["random_daily_count"] = random_daily_count
        item["random_effective_date"] = random_effective_date
        item["body_template"] = _normalize_post_template(
            item.get("body_template"),
            item["source_type"],
        )
        item["supported_macros"] = ["drama_name"]
        if item["source_type"] == "drama":
            item["supported_macros"].append("episode_number")
        item["supported_macros"].extend(["desc", "url", "m_url"])
        item["posts_per_day"] = (
            len(account_ids)
            * (
                random_daily_count
                if schedule_mode == "random"
                else len(publish_times)
            )
            if item["enabled"]
            else 0
        )
        item["next_due_at"] = (
            ""
            if schedule_mode == "random"
            else _schedule_next_due(
                account_ids,
                publish_times,
                item["enabled"],
                now=now,
            )
        )
        item["random_daily_plans"] = []
        return item

    @staticmethod
    def _random_schedule_plan_item(row):
        if not row:
            return None
        item = _row_dict(row)
        item["source_type"] = _schedule_source_type(item["source_type"])
        item["run_date"] = _date_value(item["run_date"], "run_date")
        item["config_version"] = _positive_int(
            item["config_version"],
            "config_version",
        )
        item["account_ids"] = _schedule_account_ids(
            _json_array(item.pop("account_ids_json"), "account_ids")
        )
        item["body_template"] = _normalize_post_template(
            item.get("body_template"),
            item["source_type"],
        )
        item["publish_times"] = _schedule_publish_times(
            _json_array(item.pop("publish_times_json"), "publish_times")
        )
        return item

    def _ensure_random_schedule_plan(
        self,
        conn,
        config_row,
        run_date,
        timestamp,
        *,
        replace_future=False,
    ):
        config = self._schedule_config_item(config_row)
        normalized_date = _date_value(run_date, "run_date")
        if target_random.is_active(conn, normalized_date):
            plan = self._target_random_pool_plan(conn, config_row, normalized_date, timestamp)
            return self._target_random_pool_item(plan) if plan else None
        if (
            not config["enabled"]
            or config["schedule_mode"] != "random"
            or config["random_daily_count"] < 1
            or not config["random_effective_date"]
            or normalized_date < config["random_effective_date"]
        ):
            return None
        existing = conn.execute(
            "SELECT * FROM x_post_schedule_random_plan "
            "WHERE source_type=? AND run_date=?",
            (config["source_type"], normalized_date),
        ).fetchone()
        if existing is not None and not replace_future:
            return self._random_schedule_plan_item(existing)
        if existing is not None:
            started = conn.execute(
                "SELECT 1 FROM x_post_schedule_run "
                "WHERE source_type=? AND run_date=? LIMIT 1",
                (config["source_type"], normalized_date),
            ).fetchone()
            if started is not None:
                return self._random_schedule_plan_item(existing)
        previous = conn.execute(
            "SELECT * FROM x_post_schedule_random_plan "
            "WHERE source_type=? AND run_date<? "
            "ORDER BY run_date DESC LIMIT 1",
            (config["source_type"], normalized_date),
        ).fetchone()
        previous_times = (
            self._random_schedule_plan_item(previous)["publish_times"]
            if previous is not None
            else []
        )
        forbidden_times = set()
        other_rows = conn.execute(
            "SELECT * FROM x_post_schedule_config "
            "WHERE source_type<>? AND enabled=1",
            (config["source_type"],),
        ).fetchall()
        for other_row in other_rows:
            other = self._schedule_config_item(other_row)
            if not set(other["account_ids"]).intersection(
                config["account_ids"]
            ):
                continue
            if other["schedule_mode"] == "fixed":
                forbidden_times.update(other["publish_times"])
                continue
            other_plan = conn.execute(
                "SELECT * FROM x_post_schedule_random_plan "
                "WHERE source_type=? AND run_date=?",
                (other["source_type"], normalized_date),
            ).fetchone()
            if other_plan is not None:
                forbidden_times.update(
                    self._random_schedule_plan_item(other_plan)[
                        "publish_times"
                    ]
                )
        publish_times = _generate_random_publish_times(
            config["random_daily_count"],
            previous_times=previous_times,
            forbidden_times=forbidden_times,
        )
        values = (
            int(config["version"]),
            json.dumps(config["account_ids"], separators=(",", ":")),
            config["body_template"],
            int(config["random_template_enabled"]),
            json.dumps(publish_times, separators=(",", ":")),
            timestamp,
        )
        if existing is None:
            conn.execute(
                "INSERT INTO x_post_schedule_random_plan("
                "source_type,run_date,config_version,account_ids_json,"
                "body_template,random_template_enabled,publish_times_json,created_at"
                ") VALUES(?,?,?,?,?,?,?,?)",
                (
                    config["source_type"],
                    normalized_date,
                    *values,
                ),
            )
        else:
            conn.execute(
                "UPDATE x_post_schedule_random_plan SET "
                "config_version=?,account_ids_json=?,body_template=?,random_template_enabled=?,"
                "publish_times_json=?,created_at=? "
                "WHERE source_type=? AND run_date=?",
                (
                    *values,
                    config["source_type"],
                    normalized_date,
                ),
            )
        row = conn.execute(
            "SELECT * FROM x_post_schedule_random_plan "
            "WHERE source_type=? AND run_date=?",
            (config["source_type"], normalized_date),
        ).fetchone()
        return self._random_schedule_plan_item(row)

    @staticmethod
    def _target_random_pool_item(plan):
        config = plan["config"]
        return {**config, "run_date": plan["local_date"], "config_version": int(plan["config_version"]),
                "schedule_policy": target_random.POLICY, "prepare_at": plan["prepare_at"],
                "publish_times": sorted({time for target in plan["targets"] for time in target["times"]}),
                "target_plans": [{"account_id": int(target["target_id"]), "publish_times": target["times"]} for target in plan["targets"]]}

    def _target_random_pool_plan(self, conn, config_row, day, timestamp):
        source = "x:pool:" + str(config_row["source_type"])
        saved = target_random.get_day_plan(conn, source, day)
        if saved:
            return saved
        current = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(BEIJING_TZ)
        config = self._schedule_config_item(config_row, now=current)
        if (day != current.date().isoformat() or not config["enabled"] or config["schedule_mode"] != "random"
            or not config["random_effective_date"] or day < config["random_effective_date"]):
            return None
        previous_date = (current.date() - timedelta(days=1)).isoformat()
        previous = target_random.get_day_plan(conn, source, previous_date)
        others = conn.execute("SELECT * FROM x_post_schedule_config WHERE source_type<>? AND enabled=1", (config["source_type"],)).fetchall()
        def times_for(account):
            prior = next((target["times"] for target in (previous or {}).get("targets", []) if target["target_id"] == account), [])
            forbidden = set()
            for raw in others:
                other = self._schedule_config_item(raw, now=current)
                if int(account) not in other["account_ids"]:
                    continue
                if other["schedule_mode"] == "fixed":
                    forbidden.update(other["publish_times"])
                else:
                    other_plan = target_random.get_day_plan(conn, "x:pool:" + other["source_type"], day)
                    if other_plan:
                        forbidden.update(time for target in other_plan["targets"] if target["target_id"] == account for time in target["times"])
            return _generate_random_publish_times(config["random_daily_count"], previous_times=prior, forbidden_times=forbidden)
        return target_random.ensure_day_plan(conn, source, day, config["version"], config, config["account_ids"], times_for, now=current)

    def ensure_random_schedule_plans(self, run_dates):
        if not isinstance(run_dates, list):
            raise XPostError(
                "invalid_request",
                "随机计划日期必须是数组",
                400,
            )
        normalized_dates = sorted(
            {_date_value(value, "run_date") for value in run_dates}
        )
        if len(normalized_dates) > 7:
            raise XPostError(
                "invalid_request",
                "单次最多生成7天随机计划",
                400,
            )
        timestamp = utc_now()
        results = []
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            configs = conn.execute(
                "SELECT * FROM x_post_schedule_config "
                "WHERE enabled=1 AND schedule_mode='random' "
                "ORDER BY source_type"
            ).fetchall()
            for normalized_date in normalized_dates:
                for config in configs:
                    item = self._ensure_random_schedule_plan(
                        conn,
                        config,
                        normalized_date,
                        timestamp,
                    )
                    if item is not None:
                        results.append(item)
            conn.commit()
        return sorted(
            results,
            key=lambda item: (item["run_date"], item["source_type"]),
        )

    def get_schedule_config(self, source_type, now=None):
        source_type = _schedule_source_type(source_type)
        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT * FROM x_post_schedule_config WHERE source_type=?",
                (source_type,),
            ).fetchone()
            item = self._schedule_config_item(row, now=current)
            if item["schedule_mode"] == "random":
                dates = [
                    current.date().isoformat(),
                    (current.date() + timedelta(days=1)).isoformat(),
                ]
                placeholders = ",".join("?" for _value in dates)
                plans = conn.execute(
                    "SELECT * FROM x_post_schedule_random_plan "
                    "WHERE source_type=? AND run_date IN (%s) "
                    "ORDER BY run_date" % placeholders,
                    (source_type, *dates),
                ).fetchall()
                item["random_daily_plans"] = [
                    self._random_schedule_plan_item(plan) for plan in plans
                ]
                for day in dates:
                    if target_random.is_active(conn, day):
                        item["random_daily_plans"] = [plan for plan in item["random_daily_plans"] if plan["run_date"] != day]
                        target_plan = target_random.get_day_plan(conn, "x:pool:" + source_type, day)
                        if target_plan:
                            item["random_daily_plans"].append(self._target_random_pool_item(target_plan))
                item["random_daily_plans"].sort(key=lambda plan: plan["run_date"])
                item["preparation_schedule"] = "每天北京时间 00:00 开始备料"
        if item["schedule_mode"] == "random" and item["enabled"]:
            for plan in item["random_daily_plans"]:
                for publish_time in plan["publish_times"]:
                    hour, minute = (
                        int(part) for part in publish_time.split(":")
                    )
                    plan_date = datetime.strptime(
                        plan["run_date"], "%Y-%m-%d"
                    ).date()
                    candidate = datetime(
                        plan_date.year,
                        plan_date.month,
                        plan_date.day,
                        hour,
                        minute,
                        tzinfo=BEIJING_TZ,
                    )
                    if candidate > current:
                        item["next_due_at"] = candidate.isoformat(
                            timespec="minutes"
                        )
                        return item
        return item

    def scheduled_account_ids(
        self,
        *,
        enabled_only=True,
        include_nonterminal_runs=False,
    ):
        clauses = " WHERE enabled=1" if enabled_only else ""
        with contextlib.closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT account_ids_json FROM x_post_schedule_config"
                + clauses
                + " ORDER BY source_type"
            ).fetchall()
            if include_nonterminal_runs:
                rows = list(rows) + list(
                    conn.execute(
                        "SELECT account_ids_json FROM x_post_schedule_run "
                        "WHERE status IN ('claimed','queued','running') "
                        "ORDER BY run_date,publish_time,source_type,id"
                    ).fetchall()
                )
        account_ids = []
        seen = set()
        for row in rows:
            values = _schedule_account_ids(
                _json_array(row["account_ids_json"], "account_ids"),
                allow_empty=True,
            )
            for account_id in values:
                if account_id not in seen:
                    seen.add(account_id)
                    account_ids.append(account_id)
        return account_ids

    @staticmethod
    def _required_drama_owner(conn, rows):
        """Keep unavailable owners bound without blocking other accounts."""
        owner_ids = list(dict.fromkeys(int(row["assigned_account_id"]) for row in rows))
        blockers = read_account_publish_blockers(conn, owner_ids)
        # Only an explicit persisted authorization/approval failure permits an
        # owner to leave the schedule. Unknown writes, ledger holds and missing
        # account evidence retain the unfinished-owner protection.
        return next(
            (
                row for row in rows
                if blockers.get(int(row["assigned_account_id"]), {}).get("code")
                != "x_account_not_publishable"
            ),
            None,
        )

    @staticmethod
    def _restart_removed_drama_owners(conn, removed_ids, actor, timestamp):
        """Operator-confirmed restart; keep every old queue and receipt immutable."""
        if not removed_ids:
            return []
        placeholders = ",".join("?" for _ in removed_ids)
        rows = conn.execute(
            "SELECT * FROM x_post_drama_pool WHERE assigned_account_id IN (%s) "
            "AND status IN ('pending','active','needs_review') "
            "AND next_sub_number<=free_episode_count ORDER BY id" % placeholders,
            tuple(removed_ids),
        ).fetchall()
        blockers = read_account_publish_blockers(conn, removed_ids)
        restarted = []
        for row in rows:
            owner = int(row["assigned_account_id"])
            if blockers.get(owner, {}).get("code") not in {
                "x_account_not_publishable", "x_post_account_locked",
                "x_account_verification_rejected",
            }:
                continue  # Healthy owners still require their existing binding.
            # Unknown writes and work in progress cannot be cancelled as failures.
            unsettled = conn.execute(
                "SELECT q.id FROM x_post_queue q LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.drama_pool_item_id=? AND (q.status IN "
                "('queued','reserved','publishing','waiting_relay') OR COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('post_creating','repost_creating') "
                "OR EXISTS(SELECT 1 FROM x_post_repost_ledger r WHERE r.queue_id=q.id AND r.unknown_outcome=1)) LIMIT 1", (row["id"],),
            ).fetchone()
            if unsettled:
                raise XPostError("x_post_drama_restart_unsettled",
                    "短剧%s仍有执行中或结果待核实的旧任务%s，请先核实后再取消绑定" %
                    (row["content_id"], unsettled["id"]), 409)
            published = int(row["published_episode_count"])
            queues = conn.execute(
                "SELECT q.*,l.status log_status,l.unknown_outcome,l.x_post_id,l.x_post_url "
                "FROM x_post_queue q LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.drama_pool_item_id=? AND q.drama_replay_generation=? ORDER BY q.episode_number,q.id",
                (row["id"], row["replay_generation"]),
            ).fetchall()
            confirmed = [q for q in queues if q["status"] == "published"]
            if (published < 0 or int(row["next_sub_number"]) != published + 1
                    or [q["episode_number"] for q in confirmed] != list(range(1, published + 1))
                    or any(q["log_status"] != "published" or q["unknown_outcome"]
                           or not q["x_post_id"] or not q["x_post_url"] for q in confirmed)
                    or any(q["status"] not in ('published','failed') or q["log_status"] not in ('published','failed')
                           for q in queues)):
                raise XPostError("x_post_drama_restart_history_conflict",
                    "短剧%s的旧发布记录尚不满足安全重发条件，请先核实首集及历史回执" % row["content_id"], 409)
            if not actor.get("user_id") or not (actor.get("name") or actor.get("email")):
                raise XPostError("invalid_request", "取消绑定需要完整操作人信息", 400)
            conn.execute(
                "INSERT INTO x_post_drama_cancel_audit("
                "pool_item_id,content_id,from_generation,to_generation,from_status,from_free_episode_count,"
                "from_next_sub_number,from_published_episode_count,from_assigned_account_id,from_assigned_at,"
                "from_assigned_source_queue_id,actor_user_id,actor_name,reason,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row["id"],row["content_id"],row["replay_generation"],int(row["replay_generation"])+1,
                 row["status"],row["free_episode_count"],row["next_sub_number"],published,owner,row["assigned_at"],
                 row["assigned_source_queue_id"],str(actor["user_id"]),str(actor.get("name") or actor["email"]),
                 DRAMA_REPLAY_REASON,timestamp),
            )
            conn.execute(
                "UPDATE x_post_drama_pool SET replay_generation=replay_generation+1,status='pending',"
                "next_sub_number=1,published_episode_count=0,assigned_account_id=0,assigned_at='',"
                "assigned_source_queue_id=NULL,completed_at='',last_error_code='',last_error_message='',"
                "priority_at=?,updated_at=? WHERE id=?", (timestamp,timestamp,row["id"]),
            )
            restarted.append({"pool_item_id":int(row["id"]),"content_id":row["content_id"],
                              "previous_account_id":owner,"replay_generation":int(row["replay_generation"])+1})
        return restarted

    def save_schedule_config(
        self,
        source_type,
        payload,
        actor=None,
        eligible_account_ids=None,
        now=None,
        skippable_account_ids=None,
        known_account_ids=None,
    ):
        source_type = _schedule_source_type(source_type)
        if not isinstance(payload, dict):
            raise XPostError("invalid_request", "自动发布设置必须是对象", 400)
        if payload.get("timezone", SCHEDULE_TIMEZONE) != SCHEDULE_TIMEZONE:
            raise XPostError(
                "invalid_request",
                "自动发布时区固定为Asia/Shanghai",
                400,
            )
        random_template_enabled = _random_template_enabled(payload.get("random_template_enabled", False))
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise XPostError("invalid_request", "enabled必须是布尔值", 400)
        account_ids = _schedule_account_ids(
            payload.get("account_ids"),
            allow_empty=not enabled,
        )
        # Legacy eligibility/skip arguments no longer trim the saved scope.
        # Restrictions are transient execution state, not configuration errors.
        publish_times = _schedule_publish_times(
            payload.get("publish_times"),
            allow_empty=True,
        )
        schedule_mode = _schedule_mode(
            payload.get("schedule_mode", "fixed")
        )
        random_daily_count = _schedule_random_daily_count(
            payload.get("random_daily_count", 0),
            allow_zero=not enabled or schedule_mode == "fixed",
        )
        if schedule_mode == "random" and publish_times:
            raise XPostError(
                "x_post_random_times_must_be_empty",
                "随机发布模式不能同时设置固定发布时间",
                400,
            )
        if schedule_mode == "fixed":
            random_daily_count = 0
        if enabled and not account_ids:
            raise XPostError(
                "invalid_request",
                "启用自动发布时必须选择账号",
                400,
            )
        if enabled and schedule_mode == "fixed" and not publish_times:
            raise XPostError(
                "invalid_request",
                "启用固定时间发布时必须设置发布时间",
                400,
            )
        if (
            enabled
            and schedule_mode == "random"
            and random_daily_count < 1
        ):
            raise XPostError(
                "invalid_random_daily_count",
                "启用随机发布时必须设置每天1到24次",
                400,
            )
        if known_account_ids is not None:
            known = set(
                _schedule_account_ids(
                    list(known_account_ids),
                    allow_empty=True,
                )
            )
            missing = [
                account_id
                for account_id in account_ids
                if account_id not in known
            ]
            if missing:
                raise XPostError(
                    "x_account_not_found",
                    "所选X账号不存在，请刷新账号列表",
                    404,
                )
        expected_version = _positive_int(payload.get("version"), "version")
        actor = actor if isinstance(actor, dict) else {}
        updated_by_user_id = str(actor.get("user_id", "") or "").strip()[:255]
        updated_by_name = str(
            actor.get("name", "") or actor.get("email", "") or ""
        ).strip()[:255]
        if any(
            ord(char) < 32
            for value in (updated_by_user_id, updated_by_name)
            for char in value
        ):
            raise XPostError("invalid_request", "修改人信息无效", 400)
        timestamp = utc_now()
        current_time = now or datetime.now(BEIJING_TZ)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=BEIJING_TZ)
        else:
            current_time = current_time.astimezone(BEIJING_TZ)
        protected_times = set()
        protected_cursor = (
            current_time - timedelta(seconds=90)
        ).replace(second=0, microsecond=0)
        protected_end = current_time.replace(second=0, microsecond=0)
        while protected_cursor <= protected_end:
            if 0 <= (
                current_time - protected_cursor
            ).total_seconds() <= 90:
                protected_times.add(
                    protected_cursor.strftime("%H:%M")
                )
            protected_cursor += timedelta(minutes=1)
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT * FROM x_post_schedule_config WHERE source_type=?",
                (source_type,),
            ).fetchone()
            if not current:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_not_found",
                    "X自动发布设置不存在",
                    404,
                )
            if int(current["version"]) != expected_version:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_version_conflict",
                    "自动发布设置已被其他人修改，请刷新后重试",
                    409,
                )
            current_item = self._schedule_config_item(
                current,
                now=current_time,
            )
            body_template = (
                current_item["body_template"]
                if "body_template" not in payload
                else _normalize_post_template(
                    payload.get("body_template"),
                    source_type,
                )
            )
            current_mode = current_item["schedule_mode"]
            current_random_count = current_item["random_daily_count"]
            settings_changed = (
                bool(current_item["enabled"]) != enabled
                or list(current_item["account_ids"]) != account_ids
                or list(current_item["publish_times"]) != publish_times
                or current_mode != schedule_mode
                or current_random_count != random_daily_count
                or current_item["body_template"] != body_template
                or current_item["random_template_enabled"] != random_template_enabled
            )
            protected_schedule_times = set(
                current_item["publish_times"]
                if current_item["enabled"]
                else []
            ).union(publish_times if enabled else [])
            current_plan = conn.execute(
                "SELECT publish_times_json "
                "FROM x_post_schedule_random_plan "
                "WHERE source_type=? AND run_date=?",
                (source_type, current_time.date().isoformat()),
            ).fetchone()
            if current_plan is not None:
                protected_schedule_times.update(
                    _schedule_publish_times(
                        _json_array(
                            current_plan["publish_times_json"],
                            "publish_times",
                        )
                    )
                )
            if (
                settings_changed
                and protected_schedule_times.intersection(
                    protected_times
                )
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_slot_in_progress",
                    "当前发布时间点正在冻结或执行，请在90秒窗口结束后再修改配置",
                    409,
                )
            restarted_dramas = []
            restart_removed = payload.get("restart_removed_dramas", False)
            if not isinstance(restart_removed, bool):
                raise XPostError("invalid_request", "restart_removed_dramas必须是布尔值", 400)
            if source_type == "drama" and restart_removed:
                removed_ids = [value for value in current_item["account_ids"] if value not in account_ids]
                restarted_dramas = self._restart_removed_drama_owners(conn, removed_ids, actor, timestamp)
            if enabled:
                if source_type == "drama":
                    placeholders = ",".join(
                        "?" for _item in account_ids
                    )
                    missing_owners = conn.execute(
                        "SELECT content_id,assigned_account_id "
                        "FROM x_post_drama_pool "
                        "WHERE status IN ('pending','active','needs_review') "
                        "AND assigned_account_id>0 "
                        "AND next_sub_number<=free_episode_count "
                        "AND assigned_account_id NOT IN (%s) "
                        "ORDER BY created_at,id" % placeholders,
                        tuple(account_ids),
                    ).fetchall()
                    missing_owner = self._required_drama_owner(conn, missing_owners)
                    if missing_owner:
                        conn.rollback()
                        raise XPostError(
                            "x_post_drama_owner_not_configured",
                            "短剧%s尚未发完，必须保留绑定账号%s"
                            % (
                                missing_owner["content_id"],
                                missing_owner["assigned_account_id"],
                            ),
                            409,
                        )
                other = conn.execute(
                    "SELECT * FROM x_post_schedule_config "
                    "WHERE source_type<>? AND enabled=1",
                    (source_type,),
                ).fetchone()
                if other:
                    other_item = self._schedule_config_item(
                        other,
                        now=current_time,
                    )
                    other_accounts = set(
                        other_item["account_ids"]
                    )
                    other_times = set(other_item["publish_times"])
                    if (
                        schedule_mode == "fixed"
                        and other_item["schedule_mode"] == "random"
                    ):
                        tomorrow = (
                            current_time.date() + timedelta(days=1)
                        ).isoformat()
                        other_plans = conn.execute(
                            "SELECT publish_times_json "
                            "FROM x_post_schedule_random_plan "
                            "WHERE source_type=? AND run_date IN (?,?)",
                            (
                                other_item["source_type"],
                                current_time.date().isoformat(),
                                tomorrow,
                            ),
                        ).fetchall()
                        for plan in other_plans:
                            other_times.update(
                                _schedule_publish_times(
                                    _json_array(
                                        plan["publish_times_json"],
                                        "publish_times",
                                    )
                                )
                            )
                        for day in (current_time.date().isoformat(), tomorrow):
                            frozen_targets = target_random.get_day_plan(conn, "x:pool:" + other_item["source_type"], day)
                            for target in (frozen_targets or {}).get("targets", []):
                                if int(target["target_id"]) in account_ids and set(target["times"]).intersection(publish_times):
                                    raise XPostError("x_post_schedule_collision", "同一X账号不能与另一素材池已冻结的随机时间冲突", 409)
                    if (
                        schedule_mode == "fixed"
                        and other_accounts.intersection(account_ids)
                        and other_times.intersection(publish_times)
                    ):
                        conn.rollback()
                        raise XPostError(
                            "x_post_schedule_collision",
                            "同一X账号不能在素材池和短剧池配置相同发布时间",
                            409,
                        )
            tomorrow_date = (
                current_time.date() + timedelta(days=1)
            ).isoformat()
            random_effective_date = ""
            if schedule_mode == "random":
                random_effective_date = (
                    tomorrow_date
                    if settings_changed
                    or not current_item["random_effective_date"]
                    else current_item["random_effective_date"]
                )
            cursor = conn.execute(
                "UPDATE x_post_schedule_config SET enabled=?,timezone=?,"
                "account_ids_json=?,publish_times_json=?,schedule_mode=?,"
                "random_daily_count=?,random_effective_date=?,body_template=?,random_template_enabled=?,"
                "version=version+1,"
                "updated_by_user_id=?,updated_by_name=?,updated_at=? "
                "WHERE source_type=? AND version=?",
                (
                    1 if enabled else 0,
                    SCHEDULE_TIMEZONE,
                    json.dumps(account_ids, separators=(",", ":")),
                    json.dumps(publish_times, separators=(",", ":")),
                    schedule_mode,
                    random_daily_count,
                    random_effective_date,
                    body_template,
                    int(random_template_enabled),
                    updated_by_user_id,
                    updated_by_name,
                    timestamp,
                    source_type,
                    expected_version,
                ),
            )
            if cursor.rowcount != 1:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_version_conflict",
                    "自动发布设置已被其他人修改，请刷新后重试",
                    409,
                )
            from .moboreels import freeze_schedule_actor
            freeze_schedule_actor(conn, source_type, expected_version + 1, actor, body_template)
            if settings_changed:
                conn.execute(
                    "DELETE FROM x_post_schedule_random_plan "
                    "WHERE source_type=? AND run_date>=? "
                    "AND NOT EXISTS("
                    "SELECT 1 FROM x_post_schedule_run r "
                    "WHERE r.source_type=x_post_schedule_random_plan.source_type "
                    "AND r.run_date=x_post_schedule_random_plan.run_date)",
                    (source_type, tomorrow_date),
                )
            row = conn.execute(
                "SELECT * FROM x_post_schedule_config WHERE source_type=?",
                (source_type,),
            ).fetchone()
            if schedule_mode == "random" and enabled:
                self._ensure_random_schedule_plan(
                    conn,
                    row,
                    tomorrow_date,
                    timestamp,
                )
            conn.commit()
        item = self.get_schedule_config(source_type, now=current_time)
        if restarted_dramas:
            item["restarted_dramas"] = restarted_dramas
        return item

    def due_schedule_slots(self, now=None, grace_seconds=90, limit=100):
        from features.pipeline_dispatch.x_planning import enabled as dispatch_enabled, cutoff as dispatch_cutoff
        delegated = dispatch_enabled()
        planning_boundary = dispatch_cutoff() if delegated else None
        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        if isinstance(grace_seconds, bool):
            raise XPostError(
                "invalid_request",
                "grace_seconds无效",
                400,
            )
        try:
            grace_seconds = int(grace_seconds)
        except (TypeError, ValueError, OverflowError):
            raise XPostError(
                "invalid_request",
                "grace_seconds无效",
                400,
            ) from None
        if grace_seconds < 0 or grace_seconds > 300:
            raise XPostError(
                "invalid_request",
                "grace_seconds无效",
                400,
            )
        if isinstance(limit, bool):
            raise XPostError("invalid_request", "limit无效", 400)
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            raise XPostError("invalid_request", "limit无效", 400) from None
        if limit < 1 or limit > 100:
            raise XPostError("invalid_request", "limit无效", 400)
        earliest = current - timedelta(seconds=grace_seconds)
        cursor = earliest.replace(second=0, microsecond=0)
        final_minute = current.replace(second=0, microsecond=0)
        slots = []
        while cursor <= final_minute:
            late_seconds = (current - cursor).total_seconds()
            if 0 <= late_seconds <= grace_seconds:
                slots.append(
                    (
                        cursor.date().isoformat(),
                        cursor.strftime("%H:%M"),
                    )
                )
            cursor += timedelta(minutes=1)
        terminal_statuses = {
            "completed",
            "completed_with_errors",
            "failed_preflight",
            "needs_review",
            "stopped",
        }
        terminal_status_values = tuple(sorted(terminal_statuses))
        resumable_queues = _independent_queued_sql("x_post_schedule_run.id", "schedule_run_id")
        current_slot_keys = set(slots)
        timestamp = current.astimezone(timezone.utc).isoformat(
            timespec="seconds"
        ).replace("+00:00", "Z")
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            configs = conn.execute(
                "SELECT * FROM x_post_schedule_config "
                "WHERE enabled=1 ORDER BY source_type"
            ).fetchall()
            plan_dates = [
                current.date().isoformat(),
                (current.date() + timedelta(days=1)).isoformat(),
            ]
            for plan_date in plan_dates:
                for row in configs:
                    if _schedule_mode(row["schedule_mode"]) == "random":
                        self._ensure_random_schedule_plan(
                            conn,
                            row,
                            plan_date,
                            timestamp,
                        )
            random_plan_rows = conn.execute(
                "SELECT * FROM x_post_schedule_random_plan "
                "WHERE run_date IN (?,?)",
                tuple(plan_dates),
            ).fetchall()
            random_plans = {
                (str(row["source_type"]), str(row["run_date"])):
                    self._random_schedule_plan_item(row)
                for row in random_plan_rows
            }
            today = current.date().isoformat()
            if target_random.is_active(conn, today):
                for raw in configs:
                    if raw["schedule_mode"] != "random" and not target_random.get_day_plan(conn, "x:pool:" + raw["source_type"], today):
                        continue
                    plan = self._target_random_pool_plan(conn, raw, today, timestamp)
                    if not plan:
                        continue
                    config = plan["config"]
                    grouped = {}
                    for target in plan["targets"]:
                        for slot in target["slots"]:
                            grouped.setdefault(slot["publish_time"], []).append((target["target_id"], slot["ordinal"]))
                    for publish_time, identities in sorted(grouped.items()):
                        account_ids = [int(identity[0]) for identity in identities]
                        key = "xpost:schedule:target_midnight_v1:%s:%s:%s" % (config["source_type"], today, publish_time.replace(":", ""))
                        conn.execute(
                            "INSERT OR IGNORE INTO x_post_schedule_run(slot_key,source_type,run_date,publish_time,timezone,config_version,account_ids_json,schedule_mode,body_template,random_template_enabled,status,expected_count,queued_count,created_at,updated_at,lease_heartbeat_at,duration_policy_version,schedule_policy,planned_publish_at_utc) "
                            "VALUES(?,?,?,?,?,?,?,'random',?,?,'claimed',?,0,?,?,?,2,?,?)",
                            (key, config["source_type"], today, publish_time, SCHEDULE_TIMEZONE, int(plan["config_version"]), json.dumps(account_ids, separators=(",", ":")),
                             config["body_template"], int(config["random_template_enabled"]), len(account_ids), timestamp, timestamp, timestamp,
                             target_random.POLICY, target_random.utc_at(today, publish_time)))
                        native = conn.execute("SELECT id,schedule_policy FROM x_post_schedule_run WHERE source_type=? AND run_date=? AND publish_time=?", (config["source_type"], today, publish_time)).fetchone()
                        if native and native["schedule_policy"] == target_random.POLICY:
                            for account_id, ordinal in identities:
                                target_random.bind_slot(conn, "x:pool:" + config["source_type"], today, account_id, ordinal, "x_post_schedule_run", native["id"])
            for run_date, publish_time in slots:
                if planning_boundary and datetime.fromisoformat(run_date + "T" + publish_time + ":00").replace(tzinfo=BEIJING_TZ) <= planning_boundary:
                    continue
                for row in configs:
                    config = self._schedule_config_item(row, now=current)
                    if target_random.is_active(conn, run_date) and target_random.get_day_plan(conn, "x:pool:" + config["source_type"], run_date):
                        continue
                    schedule_mode = config["schedule_mode"]
                    slot_config = config
                    if schedule_mode == "fixed":
                        if publish_time not in config["publish_times"]:
                            continue
                    else:
                        if target_random.is_active(conn, run_date):
                            continue
                        slot_config = random_plans.get(
                            (config["source_type"], run_date)
                        )
                        if (
                            not slot_config
                            or publish_time
                            not in slot_config["publish_times"]
                        ):
                            continue
                    slot_key = "xpost:schedule:v1:%s:%s:%s" % (
                        config["source_type"],
                        run_date,
                        publish_time.replace(":", ""),
                    )
                    conn.execute(
                        "INSERT OR IGNORE INTO x_post_schedule_run("
                        "slot_key,source_type,run_date,publish_time,timezone,"
                        "config_version,account_ids_json,schedule_mode,"
                        "body_template,random_template_enabled,status,"
                        "expected_count,queued_count,created_at,updated_at,"
                        "lease_heartbeat_at,duration_policy_version"
                        ") VALUES(?,?,?,?,?,?,?,?,?,?,'claimed',?,0,?,?,?,2)",
                        (
                            slot_key,
                            config["source_type"],
                            run_date,
                            publish_time,
                            SCHEDULE_TIMEZONE,
                            int(slot_config["config_version"])
                            if schedule_mode == "random"
                            else int(config["version"]),
                            json.dumps(
                                slot_config["account_ids"],
                                separators=(",", ":"),
                            ),
                            schedule_mode,
                            slot_config["body_template"],
                            int(slot_config["random_template_enabled"]),
                            len(slot_config["account_ids"]),
                            timestamp,
                            timestamp,
                            timestamp,
                        ),
                    )
            current_run_date = current.date().isoformat()
            lease_cutoff = (
                current.astimezone(timezone.utc)
                - timedelta(seconds=SCHEDULE_RUN_LEASE_SECONDS)
            ).isoformat(timespec="seconds").replace("+00:00", "Z")
            unresolved_drama_route_sql = (
                "(x_post_schedule_run.source_type='drama' AND EXISTS("
                "SELECT 1 FROM x_post_queue dq JOIN "
                "x_post_drama_delivery_route dd ON dd.queue_id=dq.id "
                "WHERE dq.schedule_run_id=x_post_schedule_run.id AND %s))"
                % _unresolved_drama_duration_route_sql("dq", "dd")
            )
            resolved_pre_attempt_drama_route_sql = (
                "(x_post_schedule_run.source_type='drama' AND EXISTS("
                "SELECT 1 FROM x_post_queue dq JOIN "
                "x_post_drama_delivery_route dd ON dd.queue_id=dq.id "
                "WHERE dq.schedule_run_id=x_post_schedule_run.id AND %s))"
                % _resolved_pre_attempt_drama_duration_route_sql("dq", "dd")
            )
            resumable_drama_route_sql = "(%s OR %s)" % (
                unresolved_drama_route_sql,
                resolved_pre_attempt_drama_route_sql,
            )
            stale_rows = [] if delegated else conn.execute(
                "SELECT id,run_date,publish_time FROM x_post_schedule_run "
                "WHERE run_date<? AND status NOT IN (?,?,?,?,?) "
                "AND schedule_policy<>'target_midnight_v1' "
                "AND NOT (status='claimed' AND queued_count=0) "
                "AND COALESCE(NULLIF(lease_heartbeat_at,''),updated_at)<=? "
                "AND NOT " + resumable_drama_route_sql + " "
                "AND NOT (status='running' AND EXISTS("
                "SELECT 1 FROM "
                "x_post_schedule_bound_drama_failed_media_recovery_audit a "
                "WHERE a.schedule_run_id=x_post_schedule_run.id))",
                (
                    current_run_date,
                    *terminal_status_values,
                    lease_cutoff,
                ),
            ).fetchall()
            stale_run_ids = [
                int(row["id"])
                for row in stale_rows
                if (
                    str(row["run_date"]),
                    str(row["publish_time"]),
                )
                not in current_slot_keys
            ]
            if stale_run_ids:
                stale_placeholders = ",".join(
                    "?" for _run_id in stale_run_ids
                )
                stale_message = "冻结批次跨日未完成，已停止自动处理"
                conn.execute(
                    "UPDATE x_post_drama_pool SET status='needs_review',"
                    "last_checked_at=?,"
                    "last_error_code=CASE WHEN last_error_code='' "
                    "THEN 'x_post_schedule_stale_claim' "
                    "ELSE last_error_code END,"
                    "last_error_message=CASE WHEN last_error_message='' "
                    "THEN ? ELSE last_error_message END,updated_at=? "
                    "WHERE status<>'completed' AND id IN ("
                    "SELECT DISTINCT q.drama_pool_item_id "
                    "FROM x_post_queue q "
                    "WHERE q.source_type='drama' "
                    "AND q.drama_pool_item_id IS NOT NULL "
                    "AND q.status<>'published' "
                    "AND q.schedule_run_id IN (%s))"
                    % stale_placeholders,
                    (
                        timestamp,
                        stale_message,
                        timestamp,
                        *stale_run_ids,
                    ),
                )
                conn.execute(
                    "UPDATE x_post_schedule_run SET "
                    "status=CASE WHEN unknown_count>0 "
                    "THEN 'needs_review' ELSE 'stopped' END,"
                    "error_code=CASE WHEN error_code='' "
                    "THEN 'x_post_schedule_stale_claim' "
                    "ELSE error_code END,"
                    "error_message=CASE WHEN error_message='' "
                    "THEN ? ELSE error_message END,"
                    "finished_at=CASE WHEN finished_at='' "
                    "THEN ? ELSE finished_at END,updated_at=? "
                    "WHERE id IN (%s)" % stale_placeholders,
                    (
                        stale_message,
                        timestamp,
                        timestamp,
                        *stale_run_ids,
                    ),
                )
            scope_clauses = ["run_date=?", "schedule_policy='target_midnight_v1'"]
            scope_values = [current_run_date]
            for run_date, publish_time in slots:
                if run_date == current_run_date:
                    continue
                scope_clauses.append(
                    "(run_date=? AND publish_time=?)"
                )
                scope_values.extend((run_date, publish_time))
            planning_sql = ""
            planning_values = []
            if delegated:
                # The planner never resumes or repairs a queue owned by a
                # live legacy publisher or a distributed node.
                planning_sql = " AND NOT EXISTS (SELECT 1 FROM x_post_queue pq WHERE pq.schedule_run_id=x_post_schedule_run.id) "
                if planning_boundary:
                    boundary = planning_boundary.isoformat(timespec="seconds").replace("+00:00", "Z")
                    planning_sql += " AND (created_at>? OR datetime(run_date||'T'||publish_time||':00+08:00')>datetime(?)"
                    planning_values = [boundary, boundary]
                    from features.pipeline_dispatch.x_schedule_recovery import authorized_run_ids
                    authorized = authorized_run_ids(conn)
                    if authorized:
                        planning_sql += " OR id IN (" + ",".join("?" for _ in authorized) + ")"
                        planning_values.extend(authorized)
                    planning_sql += ") "
            scoped_runs_sql = (
                "SELECT *,CASE WHEN %s THEN 1 ELSE 0 END AS "
                "unresolved_drama_route,CASE WHEN %s THEN 1 ELSE 0 END AS "
                "resolved_pre_attempt_drama_route,"
                "CASE WHEN %s THEN 1 ELSE 0 END AS "
                "resumable_drama_route FROM x_post_schedule_run "
                "WHERE ((%s) OR (status='claimed' AND queued_count=0) OR (status='running' AND EXISTS("
                "SELECT 1 FROM "
                "x_post_schedule_bound_drama_failed_media_recovery_audit a "
                "WHERE a.schedule_run_id=x_post_schedule_run.id)) OR %s) "
                "AND (status NOT IN (?,?,?,?,?) OR (status='needs_review' AND %s)) "
                % (
                    unresolved_drama_route_sql,
                    resolved_pre_attempt_drama_route_sql,
                    resumable_drama_route_sql,
                    " OR ".join(scope_clauses),
                    resumable_drama_route_sql,
                    resumable_queues,
                )
            ) + planning_sql + "ORDER BY run_date,publish_time,source_type,id"
            rows = conn.execute(
                scoped_runs_sql,
                (*scope_values, *terminal_status_values, *planning_values),
            ).fetchall()
            rows = sorted(
                rows,
                key=lambda row: (
                    0
                    if (
                        str(row["run_date"]),
                        str(row["publish_time"]),
                    )
                    in current_slot_keys
                    else (
                        2
                        if int(row["resumable_drama_route"] or 0) == 1
                        else 1
                    ),
                    (
                        str(row["lease_heartbeat_at"] or "")
                        or str(row["updated_at"] or "")
                        or str(row["created_at"] or "")
                    )
                    if (
                        int(row["resumable_drama_route"] or 0) == 1
                        and (
                            str(row["run_date"]),
                            str(row["publish_time"]),
                        )
                        not in current_slot_keys
                    )
                    else str(row["run_date"]),
                    str(row["publish_time"]),
                    str(row["source_type"]),
                    int(row["id"]),
                ),
            )[:limit]
            for row in rows:
                if int(row["resumable_drama_route"] or 0) != 1:
                    continue
                cursor = conn.execute(
                    "UPDATE x_post_schedule_run SET lease_heartbeat_at=? "
                    "WHERE id=? AND " + resumable_drama_route_sql,
                    (timestamp, int(row["id"])),
                )
                if cursor.rowcount != 1:
                    raise XPostError(
                        "x_post_storage_conflict",
                        "短剧时长路线自然重试游标更新冲突",
                        500,
                    )
            conn.commit()
        items = []
        for row in rows:
            account_ids = _schedule_account_ids(
                _json_array(row["account_ids_json"], "account_ids")
            )
            expected_count = int(row["expected_count"])
            if not 1 <= expected_count <= len(account_ids):
                raise XPostError(
                    "x_post_storage_conflict",
                    "X定时发布冻结批次计划数量超出账号范围",
                    500,
                )
            items.append(
                {
                    "source_type": str(row["source_type"]),
                    "schedule_policy": str(row["schedule_policy"]),
                    "planned_publish_at_utc": str(row["planned_publish_at_utc"]),
                    "run_date": str(row["run_date"]),
                    "publish_time": str(row["publish_time"]),
                    "timezone": str(row["timezone"]),
                    "version": int(row["config_version"]),
                    "account_ids": account_ids,
                    "schedule_mode": _schedule_mode(
                        row["schedule_mode"]
                    ),
                    "body_template": _normalize_post_template(
                        row["body_template"],
                        row["source_type"],
                    ),
                    "slot_key": str(row["slot_key"]),
                    "frozen": True,
                }
            )
        return {"items": items, "checked_at": current.isoformat(timespec="seconds")}

    def previous_day_recovered_schedule_slots(
        self,
        run_date,
        deployed_commit,
        *,
        now=None,
    ):
        """Return only yesterday's explicitly audited, re-armed schedule runs."""
        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        try:
            run_date = _date_value(run_date, "run_date")
            deployed_commit = _clean_token(
                deployed_commit, "deployed commit", 40
            ).lower()
        except ValueError:
            raise XPostError(
                "invalid_request", "Previous-day schedule scope is invalid", 400
            ) from None
        if (
            run_date != (current.date() - timedelta(days=1)).isoformat()
            or not re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
        ):
            raise XPostError(
                "x_post_previous_day_runner_date_conflict",
                "Previous-day schedule scope is not exact",
                409,
            )

        with contextlib.closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT r.* FROM x_post_schedule_run r "
                "JOIN x_post_schedule_previous_day_recovery_audit a "
                "ON a.schedule_run_id=r.id "
                "WHERE r.run_date=? AND r.status IN ('claimed','running') "
                "AND r.error_code='' AND a.recovery_reason=? "
                "AND a.deployed_commit=? "
                "ORDER BY r.publish_time DESC,r.source_type,r.id",
                (
                    run_date,
                    PREVIOUS_DAY_STALE_CLAIM_RECOVERY_REASON,
                    deployed_commit,
                ),
            ).fetchall()
        items = []
        for row in rows:
            account_ids = _schedule_account_ids(
                _json_array(row["account_ids_json"], "account_ids")
            )
            expected_count = int(row["expected_count"])
            if not 1 <= expected_count <= len(account_ids):
                raise XPostError(
                    "x_post_storage_conflict",
                    "X previous-day frozen run plan count is outside its account scope",
                    500,
                )
            items.append(
                {
                    "source_type": str(row["source_type"]),
                    "run_date": str(row["run_date"]),
                    "publish_time": str(row["publish_time"]),
                    "timezone": str(row["timezone"]),
                    "version": int(row["config_version"]),
                    "account_ids": account_ids,
                    "schedule_mode": _schedule_mode(row["schedule_mode"]),
                    "body_template": _normalize_post_template(
                        row["body_template"], row["source_type"]
                    ),
                    "slot_key": str(row["slot_key"]),
                    "frozen": True,
                }
            )
        return {
            "items": items,
            "checked_at": current.isoformat(timespec="seconds"),
        }

    def _queue_payload(
        self,
        payload,
        run_date=None,
        candidate_rank=None,
        require_compliance=False,
        allow_material_relay=False,
        allow_deferred_media=False,
        allow_duration_pending=False,
        duration_policy_version=2,
        copy_contract_version=1,
        allow_free_episode=False,
    ):
        if not isinstance(payload, dict):
            raise XPostError("invalid_request", "发布候选必须是对象", 400)
        result = {"duration_policy_version": duration_policy.version({"duration_policy_version": duration_policy_version})}
        if type(copy_contract_version) is not int or copy_contract_version not in (1, 2):
            raise XPostError("invalid_post_template", "Unknown copy contract version", 400)
        result["copy_contract_version"] = copy_contract_version
        result["account_id"] = _positive_int(payload.get("account_id"), "account_id")
        username = str(payload.get("account_username", "") or "").strip().lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,50}", username):
            raise XPostError("invalid_request", "account_username无效", 400)
        result["account_username"] = username
        result["source_date"] = _date_value(payload.get("source_date"), "source_date")
        for field in QUEUE_FIELDS[3:]:
            limit = 4096 if field in {"material_url", "description"} else 500
            result[field] = _clean_text(payload.get(field), field, limit)
        explicit_account_language = "account_drama_language" in payload
        try:
            candidate_language = canonical_drama_language(
                result["material_language"]
            )
        except ValueError:
            candidate_language = None
        try:
            account_language = canonical_drama_language(
                payload.get(
                    "account_drama_language",
                    candidate_language or DEFAULT_DRAMA_LANGUAGE,
                )
            )
        except ValueError as exc:
            raise XPostError(
                "x_account_drama_language_invalid",
                str(exc),
                400,
            ) from None
        if explicit_account_language and candidate_language is None:
            raise XPostError(
                "x_account_drama_language_invalid",
                "candidate language is not a routable language tag",
                400,
            )
        if (
            explicit_account_language
            and not same_drama_language(account_language, candidate_language)
        ):
            raise XPostError(
                "x_post_account_language_mismatch",
                "X account drama language does not match the candidate language",
                409,
            )
        result["account_drama_language"] = account_language
        # The marker distinguishes language-routed queues from historical or
        # manual queues that predate this contract.  Existing rows migrate as
        # 0, so adding the language column never changes their publish rules.
        result["account_drama_language_frozen"] = (
            1 if explicit_account_language else 0
        )
        material = urllib.parse.urlsplit(result["material_url"])
        if material.scheme != "https" or not material.hostname or material.username or material.password or material.fragment:
            raise XPostError("invalid_media_url", "素材地址必须是HTTPS URL", 400)
        original_material_url = str(
            payload.get("original_material_url", "") or ""
        ).strip()
        repair_trigger_code = str(
            payload.get("media_repair_trigger_code", "") or ""
        ).strip()
        repair_job_key = str(payload.get("media_repair_job_key", "") or "").strip()
        repair_profile = str(payload.get("media_repair_profile", "") or "").strip()
        repair_source_sha256 = str(
            payload.get("media_repair_source_sha256", "") or ""
        ).strip().lower()
        repair_values = (
            original_material_url,
            repair_trigger_code,
            repair_job_key,
            repair_profile,
            repair_source_sha256,
        )
        if any(repair_values):
            if not all(repair_values):
                raise XPostError(
                    "invalid_request",
                    "媒体修复审计字段必须完整提供",
                    400,
                )
            original = urllib.parse.urlsplit(original_material_url)
            if (
                len(original_material_url) > 4096
                or any(ord(char) < 32 for char in original_material_url)
                or original.scheme != "https"
                or not original.hostname
                or original.username
                or original.password
                or original.fragment
                or original_material_url == result["material_url"]
            ):
                raise XPostError(
                    "invalid_request",
                    "媒体修复原始素材地址无效",
                    400,
                )
            if repair_trigger_code not in {
                "invalid_media_codec",
                "invalid_media_dimensions",
                "invalid_media_duration",
            }:
                raise XPostError(
                    "invalid_request",
                    "媒体修复触发原因无效",
                    400,
                )
            try:
                repair_job_key = _clean_token(
                    repair_job_key, "media repair job key", 200
                )
                repair_profile = _clean_token(
                    repair_profile, "media repair profile", 64
                )
            except ValueError:
                raise XPostError(
                    "invalid_request",
                    "媒体修复标识无效",
                    400,
                ) from None
            if not re.fullmatch(r"[0-9a-f]{64}", repair_source_sha256):
                raise XPostError(
                    "invalid_request",
                    "媒体修复源文件指纹无效",
                    400,
                )
        result["original_material_url"] = original_material_url
        result["media_repair_trigger_code"] = repair_trigger_code
        result["media_repair_job_key"] = repair_job_key
        result["media_repair_profile"] = repair_profile
        result["media_repair_source_sha256"] = repair_source_sha256
        source_type = str(payload.get("source_type", "material") or "").strip().lower()
        if source_type not in SCHEDULE_SOURCE_TYPES:
            raise XPostError("invalid_request", "source_type无效", 400)
        result["source_type"] = source_type
        result["random_template_enabled"] = _random_template_enabled(payload.get("random_template_enabled", False))
        if copy_contract_version == 2:
            from features.x_video_publish.templates import normalize_caption
            result["body_template"] = normalize_caption(payload.get("body_template"))
        else:
            result["body_template"] = _normalize_post_template(
                payload.get("body_template"),
                source_type,
            )
        if source_type == "material" and payload.get("source_provider") == "moboreels":
            if copy_contract_version == 2:
                from features.x_video_publish.core import product_caption
                if product_caption(result["body_template"], payload) != result["body_template"]:
                    raise XPostError("x_video_material_changed", "Mobo 推广链接需要重新预览", 409)
            else:
                result["body_template"] = _normalize_post_template(
                    result["body_template"].replace("{{url}}", "{{m_url}}"), source_type)
        requested_delivery_mode = str(
            payload.get("delivery_mode", DIRECT_DELIVERY_MODE) or ""
        ).strip().lower()
        duration_pending = bool(
            requested_delivery_mode == DURATION_PENDING_DELIVERY_MODE
        )
        if duration_pending:
            if (
                not allow_duration_pending
                or not require_compliance
                or not allow_deferred_media
                or source_type != "drama"
            ):
                raise XPostError(
                    "invalid_request",
                    "duration_pending仅允许用于短剧池定时计划",
                    400,
                )
            delivery_mode = DIRECT_DELIVERY_MODE
        else:
            delivery_mode = requested_delivery_mode
        if delivery_mode not in DELIVERY_MODES:
            raise XPostError(
                "invalid_request", "delivery_mode is invalid", 400
            )
        result["delivery_mode"] = delivery_mode
        result["_logical_delivery_mode"] = requested_delivery_mode
        result["relay_account_id"] = _nonnegative_int(
            payload.get("relay_account_id", 0),
            "relay_account_id",
            0,
        )
        relay_username = str(
            payload.get("relay_account_username", "") or ""
        ).strip().lstrip("@")
        if relay_username and not re.fullmatch(
            r"[A-Za-z0-9_]{1,50}", relay_username
        ):
            raise XPostError(
                "invalid_request", "relay_account_username is invalid", 400
            )
        result["relay_account_username"] = relay_username
        if source_type == "material":
            material_key = normalize_material_key(result["material_id"], allow_episode=allow_free_episode)
            supplied_material_key = payload.get("material_key")
            if supplied_material_key not in (None, ""):
                supplied_material_key = normalize_material_key(supplied_material_key, allow_episode=allow_free_episode)
                if supplied_material_key != material_key:
                    raise XPostError(
                        "invalid_request",
                        "material_key与material_id不一致",
                        400,
                    )
            result["material_key"] = material_key
            result["material_id"] = material_key
            result["episode_key"] = ""
            result["episode_number"] = 0
            result["drama_replay_generation"] = 0
            result["name_tag"] = ""
        else:
            try:
                content_id = _clean_token(
                    result["content_id"], "content_id", 128
                )
                material_id = _clean_token(
                    result["material_id"], "material_id", 128
                )
            except ValueError:
                raise XPostError(
                    "invalid_request",
                    "短剧集数发布身份无效",
                    400,
                ) from None
            result["content_id"] = content_id
            result["material_id"] = material_id
            episode_number = _positive_int(
                payload.get("episode_number"), "episode_number"
            )
            replay_generation = _positive_int(
                payload.get("drama_replay_generation", 1),
                "drama_replay_generation",
            )
            expected_episode_key = _drama_episode_key(
                content_id,
                episode_number,
                replay_generation,
            )
            supplied_episode_key = str(
                payload.get("episode_key", expected_episode_key) or ""
            ).strip()
            if supplied_episode_key != expected_episode_key:
                raise XPostError(
                    "invalid_request",
                    "episode_key与短剧集数不一致",
                    400,
                )
            result["material_key"] = ""
            result["episode_key"] = supplied_episode_key
            result["episode_number"] = episode_number
            result["drama_replay_generation"] = replay_generation
            result["name_tag"] = _clean_text(
                payload.get("name_tag"), "name_tag", 500
            )
        result["run_date"] = _date_value(
            run_date if run_date is not None else (payload.get("run_date") or _beijing_today()),
            "run_date",
        )
        raw_run_id = payload.get("run_id")
        result["run_id"] = _positive_int(raw_run_id, "run_id") if raw_run_id not in (None, "") else None
        raw_catchup_run_id = payload.get("catchup_run_id")
        result["catchup_run_id"] = (
            _positive_int(raw_catchup_run_id, "catchup_run_id")
            if raw_catchup_run_id not in (None, "")
            else None
        )
        raw_schedule_run_id = payload.get("schedule_run_id")
        result["schedule_run_id"] = (
            _positive_int(raw_schedule_run_id, "schedule_run_id")
            if raw_schedule_run_id not in (None, "")
            else None
        )
        raw_manual_run_id = payload.get("manual_run_id")
        result["manual_run_id"] = (
            _positive_int(raw_manual_run_id, "manual_run_id")
            if raw_manual_run_id not in (None, "")
            else None
        )
        if sum(
            value is not None
            for value in (
                result["run_id"],
                result["catchup_run_id"],
                result["schedule_run_id"],
                result["manual_run_id"],
            )
        ) > 1:
            raise XPostError(
                "invalid_request",
                "发布队列不能同时关联多个批次",
                400,
            )
        raw_pool_item_id = payload.get("pool_item_id")
        result["pool_item_id"] = (
            _positive_int(raw_pool_item_id, "pool_item_id")
            if raw_pool_item_id not in (None, "")
            else None
        )
        pool_created_at = str(payload.get("pool_created_at", "") or "").strip()
        if (
            len(pool_created_at) > 64
            or any(ord(char) < 32 for char in pool_created_at)
            or (result["pool_item_id"] is None and pool_created_at)
            or (result["pool_item_id"] is not None and not pool_created_at)
        ):
            raise XPostError("invalid_request", "pool_created_at无效", 400)
        result["pool_created_at"] = pool_created_at
        raw_drama_pool_item_id = payload.get("drama_pool_item_id")
        result["drama_pool_item_id"] = (
            _positive_int(raw_drama_pool_item_id, "drama_pool_item_id")
            if raw_drama_pool_item_id not in (None, "")
            else None
        )
        drama_pool_created_at = str(
            payload.get("drama_pool_created_at", "") or ""
        ).strip()
        if (
            len(drama_pool_created_at) > 64
            or any(ord(char) < 32 for char in drama_pool_created_at)
            or (
                result["drama_pool_item_id"] is None
                and drama_pool_created_at
            )
            or (
                result["drama_pool_item_id"] is not None
                and not drama_pool_created_at
            )
        ):
            raise XPostError(
                "invalid_request",
                "drama_pool_created_at无效",
                400,
            )
        result["drama_pool_created_at"] = drama_pool_created_at
        if source_type == "material":
            if result["drama_pool_item_id"] is not None:
                raise XPostError(
                    "invalid_request",
                    "素材队列不能绑定短剧池",
                    400,
                )
        elif result["pool_item_id"] is not None or result["drama_pool_item_id"] is None:
            raise XPostError(
                "invalid_request",
                "短剧队列必须且只能绑定短剧池",
                400,
            )
        rank_value = candidate_rank if candidate_rank is not None else payload.get("candidate_rank")
        result["candidate_rank"] = _nonnegative_int(rank_value, "candidate_rank", 0)
        result["spend"] = _nonnegative_float(payload.get("spend"), "spend", 0)
        media_validation_mode = str(
            payload.get("media_validation_mode", MEDIA_VALIDATION_PREFLIGHT)
            or ""
        ).strip().lower()
        if media_validation_mode not in MEDIA_VALIDATION_MODES:
            raise XPostError(
                "invalid_request", "media_validation_mode is invalid", 400
            )
        if media_validation_mode == MEDIA_VALIDATION_DEFERRED and (
            not allow_deferred_media
            or not require_compliance
            or source_type not in {"material", "drama"}
        ):
            raise XPostError(
                "invalid_request",
                "deferred media validation is restricted to compliant schedule plans",
                400,
            )
        result["media_validation_mode"] = media_validation_mode
        preflight_sha256 = str(payload.get("preflight_sha256", "") or "").strip().lower()
        result["preflight_size"] = _nonnegative_int(
            payload.get("preflight_size"), "preflight_size", 0
        )
        result["preflight_duration"] = _nonnegative_float(
            payload.get("preflight_duration"), "preflight_duration", 0
        )
        if delivery_mode == DIRECT_DELIVERY_MODE:
            if result["relay_account_id"] or relay_username:
                raise XPostError(
                    "invalid_request",
                    "direct delivery cannot contain a relay account",
                    400,
                )
        elif (
            source_type not in {"drama", "material"}
            or (source_type == "material" and not allow_material_relay)
            or result["preflight_duration"]
            <= duration_policy.standard_limit(result)
            or result["relay_account_id"] <= 0
            or result["relay_account_id"] == result["account_id"]
            or not relay_username
        ):
            raise XPostError(
                "invalid_request",
                "Premium relay delivery requires eligible long schedule content and a distinct relay account",
                400,
            )
        if preflight_sha256 and not re.fullmatch(r"[0-9a-f]{64}", preflight_sha256):
            raise XPostError("invalid_request", "preflight_sha256无效", 400)
        if media_validation_mode == MEDIA_VALIDATION_DEFERRED:
            if preflight_sha256 or result["preflight_size"] != 0:
                raise XPostError(
                    "invalid_request",
                    "deferred media validation cannot contain a preflight fingerprint",
                    400,
                )
        elif require_compliance and (
            not preflight_sha256 or result["preflight_size"] <= 0
        ):
            raise XPostError("invalid_request", "每日计划缺少完整媒体预检指纹", 400)
        if duration_pending and (
            media_validation_mode != MEDIA_VALIDATION_DEFERRED
            or preflight_sha256
            or result["preflight_size"] != 0
            or result["preflight_duration"] != 0
            or any(repair_values)
            or result["relay_account_id"] != 0
            or relay_username
        ):
            raise XPostError(
                "invalid_request",
                "duration_pending短剧队列只能冻结未检测源媒体",
                400,
            )
        result["preflight_sha256"] = preflight_sha256
        result.update(_compliance_counts(payload, require_all=require_compliance))
        if source_type == "material":
            # Preserve the original canary idempotency identity so historical
            # published rows remain replayable without another X write.
            default_key = "xpost:%s:%s:%s" % (
                result["source_date"],
                result["account_id"],
                result["material_key"],
            )
        else:
            default_key = "xpost:drama:%s:%s:%s" % (
                result["source_date"],
                result["account_id"],
                result["episode_key"],
            )
        key = str(payload.get("idempotency_key", "") or default_key).strip()
        if not key or len(key) > 200 or any(ord(char) < 33 for char in key):
            raise XPostError("invalid_request", "idempotency_key无效", 400)
        result["idempotency_key"] = key
        return result

    def enqueue(self, payload):
        values = self._queue_payload(payload)
        timestamp = utc_now()
        columns = ("idempotency_key",) + QUEUE_LEDGER_FIELDS + QUEUE_FIELDS
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM x_post_queue WHERE idempotency_key=?", (values["idempotency_key"],)
            ).fetchone()
            if existing:
                # Preserve the historical one-off canary contract. Derived
                # ledger fields are compared only when the caller supplied
                # them, so a migrated published canary remains replayable on a
                # later calendar day without another X write.
                comparison_fields = list(
                    (
                        "idempotency_key",
                        "source_type",
                        "material_key",
                        "episode_key",
                        "drama_replay_generation",
                    )
                    + QUEUE_FIELDS
                )
                for field in (
                    "run_id",
                    "catchup_run_id",
                    "schedule_run_id",
                    "manual_run_id",
                    "run_date",
                    "pool_item_id",
                    "drama_pool_item_id",
                    "pool_created_at",
                    "drama_pool_created_at",
                    "episode_number",
                    "name_tag",
                    "candidate_rank",
                    "spend",
                    "delivery_mode",
                    "relay_account_id",
                    "relay_account_username",
                    "original_material_url",
                    "media_repair_trigger_code",
                    "media_repair_job_key",
                    "media_repair_profile",
                    "media_repair_source_sha256",
                    "media_validation_mode",
                    "preflight_sha256",
                    "preflight_size",
                    "preflight_duration",
                ):
                    if field in payload and payload.get(field) not in (None, ""):
                        comparison_fields.append(field)
                compliance_payload = payload.get("compliance_counts")
                compliance_payload = (
                    compliance_payload if isinstance(compliance_payload, dict) else {}
                )
                for field, aliases in COMPLIANCE_FIELD_ALIASES.items():
                    if any(alias in payload or alias in compliance_payload for alias in aliases):
                        comparison_fields.append(field)
                for field in comparison_fields:
                    if str(existing[field]) != str(values[field]):
                        conn.rollback()
                        raise XPostError("x_post_idempotency_conflict", "幂等键已对应其他发布候选", 409)
                conn.commit()
                item = _row_dict(existing)
                item["created"] = False
                return item
            if values["source_type"] == "material":
                pool = conn.execute(
                    "SELECT * FROM x_post_material_pool WHERE material_key=?",
                    (values["material_key"],),
                ).fetchone()
                if values["pool_item_id"] is None:
                    if pool:
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_occupied",
                            "该素材已进入素材池，发布队列必须绑定对应素材池记录",
                            409,
                        )
                elif (
                    not pool
                    or int(pool["id"]) != values["pool_item_id"]
                    or pool["status"] != "unpublished"
                    or str(pool["created_at"]) != values["pool_created_at"]
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_pool_item_unavailable",
                        "素材池记录不存在、已发布、已变更或与素材不一致",
                        409,
                    )
                if conn.execute(
                    "SELECT id FROM x_post_queue WHERE material_key=?",
                    (values["material_key"],),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_material_already_used",
                        "该素材已被X发布队列占用",
                        409,
                    )
                reservation = conn.execute(
                    "SELECT manual_run_id "
                    "FROM x_post_manual_material_reservation "
                    "WHERE material_key=? AND state='active'",
                    (values["material_key"],),
                ).fetchone()
                if reservation and (
                    values["manual_run_id"] is None
                    or int(reservation["manual_run_id"])
                    != int(values["manual_run_id"])
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_manual_material_unavailable",
                        "该素材已被待执行的X手动发布任务占用",
                        409,
                    )
            else:
                drama = conn.execute(
                    "SELECT * FROM x_post_drama_pool WHERE id=?",
                    (values["drama_pool_item_id"],),
                ).fetchone()
                if (
                    not drama
                    or str(drama["content_id"]) != values["content_id"]
                    or str(drama["created_at"]) != values["drama_pool_created_at"]
                    or int(drama["replay_generation"])
                    != int(values["drama_replay_generation"])
                    or drama["status"] in {
                        "completed",
                        "validation_failed",
                        "needs_review",
                    }
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_pool_item_unavailable",
                        "短剧池记录不存在、已完成、不可用或已变更",
                        409,
                    )
                if conn.execute(
                    "SELECT id FROM x_post_queue WHERE episode_key=?",
                    (values["episode_key"],),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_episode_already_used",
                        "该短剧集数已被X发布队列占用",
                        409,
                    )
            if (
                values["schedule_run_id"] is None
                and values["manual_run_id"] is None
                and conn.execute(
                "SELECT id FROM x_post_queue "
                "WHERE account_id=? AND run_date=? "
                "AND schedule_run_id IS NULL AND manual_run_id IS NULL",
                (values["account_id"], values["run_date"]),
                ).fetchone()
            ):
                conn.rollback()
                raise XPostError("x_post_account_day_already_reserved", "该X账号当日已有发布队列", 409)
            placeholders = ",".join("?" for _field in columns)
            try:
                cursor = conn.execute(
                    "INSERT INTO x_post_queue(%s,status,created_at,updated_at) VALUES(%s,'queued',?,?)"
                    % (",".join(columns), placeholders),
                    tuple(values[field] for field in columns) + (timestamp, timestamp),
                )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError("x_post_storage_conflict", "X发布队列唯一约束冲突", 409) from exc
            conn.commit()
            item = self.get_queue(cursor.lastrowid)
            item["created"] = True
            return item

    def add_pool_materials(
        self,
        material_ids,
        actor=None,
        validation_checks=None,
    ):
        if (
            not isinstance(material_ids, list)
            or not material_ids
            or len(material_ids) > 100
        ):
            raise XPostError(
                "invalid_request",
                "material_ids必须是包含1到100项的数组",
                400,
            )
        requested_count = len(material_ids)
        normalized = []
        seen = set()
        skipped_items = []
        duplicate_input_count = 0
        for raw in material_ids:
            key = normalize_material_key(raw)
            if key in seen:
                duplicate_input_count += 1
                skipped_items.append(
                    {
                        "material_id": key,
                        "code": "x_post_pool_material_duplicate_input",
                        "message": "本次提交中素材ID重复，已跳过",
                    }
                )
                continue
            seen.add(key)
            normalized.append(key)
        if validation_checks is None:
            checks_by_material = {
                material_id: (
                    "material_validation_pending",
                    "素材尚未完成X发布标准校验，当前不可发布",
                )
                for material_id in normalized
            }
        else:
            if not isinstance(validation_checks, list):
                raise XPostError(
                    "invalid_request",
                    "validation_checks必须是数组",
                    400,
                )
            checks_by_material = {}
            for raw in validation_checks:
                if not isinstance(raw, dict):
                    raise XPostError(
                        "invalid_request",
                        "validation_check必须是对象",
                        400,
                    )
                check_material_id = normalize_material_key(raw.get("material_id"))
                if check_material_id not in seen:
                    raise XPostError(
                        "invalid_request",
                        "validation_check素材ID无效",
                        400,
                    )
                raw_code = str(raw.get("error_code", "") or "").strip()
                if raw_code:
                    try:
                        error_code = _clean_token(
                            raw_code, "validation error code", 64
                        )
                    except ValueError:
                        raise XPostError(
                            "invalid_request",
                            "validation_check错误码无效",
                            400,
                        ) from None
                    error_message = redact_text(
                        raw.get("error_message")
                        or "素材未通过X发布标准校验",
                        500,
                    )
                else:
                    error_code = ""
                    error_message = ""
                check_value = (
                    error_code,
                    error_message,
                )
                if (
                    check_material_id in checks_by_material
                    and checks_by_material[check_material_id] != check_value
                ):
                    raise XPostError(
                        "invalid_request",
                        "重复素材的validation_check结果不一致",
                        400,
                    )
                checks_by_material[check_material_id] = check_value
            if set(checks_by_material) != seen:
                raise XPostError(
                    "invalid_request",
                    "validation_checks未覆盖全部素材ID",
                    400,
                )
        actor = actor if isinstance(actor, dict) else {}
        created_by_user_id = str(actor.get("user_id", "") or "").strip()[:255]
        created_by_name = str(
            actor.get("name", "") or actor.get("email", "") or ""
        ).strip()[:255]
        for value, label in (
            (created_by_user_id, "created_by_user_id"),
            (created_by_name, "created_by_name"),
        ):
            if any(ord(char) < 32 for char in value):
                raise XPostError("invalid_request", "%s无效" % label, 400)

        timestamp = utc_now()
        created_ids = []
        created_material_ids = []
        already_in_pool_count = 0
        already_used_count = 0
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for material_key_value in normalized:
                if conn.execute(
                    "SELECT id FROM x_post_material_pool WHERE material_key=?",
                    (material_key_value,),
                ).fetchone():
                    already_in_pool_count += 1
                    skipped_items.append(
                        {
                            "material_id": material_key_value,
                            "code": "x_post_pool_material_already_exists",
                            "message": "素材已在X素材池中",
                        }
                    )
                    continue
                if conn.execute(
                    "SELECT id FROM x_post_queue WHERE material_key=?",
                    (material_key_value,),
                ).fetchone():
                    already_used_count += 1
                    skipped_items.append(
                        {
                            "material_id": material_key_value,
                            "code": "x_post_pool_material_already_used",
                            "message": "素材已有X发布历史，已跳过",
                        }
                    )
                    continue
                if conn.execute(
                    "SELECT id FROM x_post_manual_material_reservation "
                    "WHERE material_key=? AND state='active'",
                    (material_key_value,),
                ).fetchone():
                    already_used_count += 1
                    skipped_items.append(
                        {
                            "material_id": material_key_value,
                            "code": "x_post_pool_material_manual_reserved",
                            "message": "素材已被待执行的X手动发布任务占用，已跳过",
                        }
                    )
                    continue
                try:
                    cursor = conn.execute(
                        "INSERT INTO x_post_material_pool("
                        "material_key,material_id,status,created_by_user_id,created_by_name,"
                        "last_checked_at,last_error_code,last_error_message,"
                        "created_at,updated_at"
                        ") VALUES(?,?,'unpublished',?,?,?,?,?,?,?)",
                        (
                            material_key_value,
                            material_key_value,
                            created_by_user_id,
                            created_by_name,
                            timestamp,
                            checks_by_material[material_key_value][0],
                            checks_by_material[material_key_value][1],
                            timestamp,
                            timestamp,
                        ),
                    )
                    created_ids.append(int(cursor.lastrowid))
                    created_material_ids.append(material_key_value)
                except sqlite3.IntegrityError as exc:
                    conn.rollback()
                    raise XPostError(
                        "x_post_storage_conflict",
                        "素材池唯一约束冲突，请重试",
                        409,
                    ) from exc
            if created_ids:
                rows = conn.execute(
                    "SELECT * FROM x_post_material_pool WHERE id IN (%s) ORDER BY id"
                    % ",".join("?" for _item in created_ids),
                    tuple(created_ids),
                ).fetchall()
            else:
                rows = []
            conn.commit()
        created_items = [_row_dict(row) for row in rows]
        return {
            "items": created_items,
            "requested_count": requested_count,
            "unique_count": len(normalized),
            "added_count": len(created_items),
            "created_count": len(created_items),
            "skipped_count": len(skipped_items),
            "duplicate_input_count": duplicate_input_count,
            "already_in_pool_count": already_in_pool_count,
            "already_used_count": already_used_count,
            "skipped_items": skipped_items,
            "available_count": sum(
                1
                for material_id in created_material_ids
                if _material_validation_availability(
                    checks_by_material[material_id][0]
                ) == "available"
            ),
            "deferred_count": sum(
                1
                for material_id in created_material_ids
                if _material_validation_availability(
                    checks_by_material[material_id][0]
                ) == "deferred"
            ),
            "validation_failed_count": sum(
                1
                for material_id in created_material_ids
                if _material_validation_availability(
                    checks_by_material[material_id][0]
                ) == "validation_failed"
            ),
        }

    def available_pool_items(self, limit=50, *, schedule_identity=None):
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            raise XPostError("invalid_request", "limit无效", 400) from None
        if limit <= 0 or limit > 1000:
            raise XPostError("invalid_request", "limit必须在1到1000之间", 400)
        identity = None
        if schedule_identity is not None:
            if (
                not isinstance(schedule_identity, dict)
                or schedule_identity.get("source_type") != "material"
            ):
                raise XPostError("invalid_request", "素材快照批次身份无效", 400)
            identity = {
                "run_date": _date_value(schedule_identity.get("run_date"), "run_date"),
                "publish_time": _schedule_publish_time(schedule_identity.get("publish_time")),
                "version": _positive_int(schedule_identity.get("version"), "version"),
                "account_ids": _schedule_account_ids(schedule_identity.get("account_ids")),
            }
        with contextlib.closing(_connect(self.db_path)) as conn:
            snapshot_max_id = None
            if identity is not None:
                # Freeze once, before source/media preflight. Pool additions remain
                # available to later batches; they cannot invalidate this batch.
                # The boundary belongs to the stored run, never to a plan payload.
                conn.execute("BEGIN IMMEDIATE")
                run = conn.execute(
                    "SELECT * FROM x_post_schedule_run WHERE source_type='material' "
                    "AND run_date=? AND publish_time=?",
                    (identity["run_date"], identity["publish_time"]),
                ).fetchone()
                if (
                    not run
                    or run["status"] != "claimed"
                    or run["plan_attempted_at"]
                    or int(run["config_version"]) != identity["version"]
                    or _schedule_account_ids(_json_array(run["account_ids_json"], "account_ids"))
                    != identity["account_ids"]
                    or conn.execute(
                        "SELECT 1 FROM x_post_queue WHERE schedule_run_id=? LIMIT 1",
                        (run["id"],),
                    ).fetchone()
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_schedule_lease_conflict",
                        "素材快照必须属于尚未提交计划的当前冻结批次", 409,
                    )
                snapshot_max_id = run["material_pool_snapshot_max_id"]
                if snapshot_max_id is None:
                    snapshot_max_id = int(conn.execute(
                        "SELECT COALESCE(MAX(id),0) FROM x_post_material_pool"
                    ).fetchone()[0])
                    conn.execute(
                        "UPDATE x_post_schedule_run SET material_pool_snapshot_max_id=? "
                        "WHERE id=? AND material_pool_snapshot_max_id IS NULL",
                        (snapshot_max_id, run["id"]),
                    )
            rows = conn.execute(
                "SELECT p.id,p.material_key,p.material_id,p.created_at "
                "FROM x_post_material_pool p "
                "WHERE p.status='unpublished' "
                "AND (? IS NULL OR p.id<=?) "
                "AND (p.last_error_code='' OR p.last_error_code IN %s "
                "OR p.last_error_code IN %s) "
                "AND NOT EXISTS(SELECT 1 FROM x_post_queue q "
                "WHERE q.pool_item_id=p.id OR q.material_key=p.material_key) "
                "AND NOT EXISTS("
                "SELECT 1 FROM x_post_manual_material_reservation r "
                "WHERE r.material_key=p.material_key AND r.state='active') "
                "ORDER BY p.created_at DESC,p.id DESC LIMIT ?"
                % (
                    _NONBLOCKING_MATERIAL_VALIDATION_SQL,
                    _REVALIDATABLE_MATERIAL_VALIDATION_SQL,
                ),
                (snapshot_max_id, snapshot_max_id, limit),
            ).fetchall()
            if identity is not None:
                conn.commit()
        return [_row_dict(row) for row in rows]

    def record_pool_checks(self, checks):
        if not isinstance(checks, list) or not checks or len(checks) > 100:
            raise XPostError(
                "invalid_request",
                "checks必须是包含1到100项的数组",
                400,
            )
        normalized = []
        seen = set()
        for raw in checks:
            if not isinstance(raw, dict):
                raise XPostError("invalid_request", "check必须是对象", 400)
            pool_item_id = _positive_int(raw.get("pool_item_id"), "pool_item_id")
            if pool_item_id in seen:
                raise XPostError("invalid_request", "pool_item_id重复", 400)
            seen.add(pool_item_id)
            raw_code = str(raw.get("error_code", "") or "").strip()
            try:
                code = _clean_token(raw_code, "error code", 64) if raw_code else ""
            except ValueError:
                raise XPostError("invalid_request", "error_code无效", 400) from None
            message = redact_text(raw.get("error_message", ""), 500) if code else ""
            proof_reason = str(raw.get("proof_reason", "") or "").strip()
            proof_material_id = ""
            proof_language = ""
            if proof_reason:
                if proof_reason != "language_capacity_full" or code or message:
                    raise XPostError(
                        "invalid_request", "素材来源证明无效", 400
                    )
                proof_material_id = normalize_material_key(
                    raw.get("material_id")
                )
                try:
                    proof_language = canonical_drama_language(
                        raw.get("material_language")
                    )
                except ValueError as exc:
                    raise XPostError(
                        "x_account_drama_language_invalid", str(exc), 400
                    ) from None
            normalized.append(
                (
                    pool_item_id,
                    code,
                    message,
                    proof_reason,
                    proof_material_id,
                    proof_language,
                )
            )
        timestamp = utc_now()
        updated = 0
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for (
                pool_item_id,
                code,
                message,
                proof_reason,
                proof_material_id,
                proof_language,
            ) in normalized:
                row = conn.execute(
                    "SELECT id,status,material_key,material_id,last_error_code "
                    "FROM x_post_material_pool WHERE id=?",
                    (pool_item_id,),
                ).fetchone()
                if not row:
                    conn.rollback()
                    raise XPostError(
                        "x_post_pool_item_not_found",
                        "素材池记录不存在",
                        404,
                    )
                if row["status"] != "unpublished" or conn.execute(
                    "SELECT 1 FROM x_post_queue "
                    "WHERE pool_item_id=? OR material_key=?",
                    (pool_item_id, row["material_key"]),
                ).fetchone():
                    continue
                if proof_reason:
                    if str(row["material_id"] or "") != proof_material_id:
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_fifo_conflict",
                            "素材来源证明与素材池身份不一致",
                            409,
                        )
                    cursor = conn.execute(
                        "UPDATE x_post_material_pool SET "
                        "source_material_language=?,source_hydrated_at=?,"
                        "updated_at=? "
                        "WHERE id=? AND status='unpublished' "
                        "AND material_id=? "
                        "AND (last_error_code='' OR last_error_code IN %s)"
                        % _MATERIAL_CAPACITY_PROOF_PRESERVED_ERROR_SQL,
                        (
                            proof_language,
                            timestamp,
                            timestamp,
                            pool_item_id,
                            proof_material_id,
                        ),
                    )
                else:
                    cursor = conn.execute(
                        "UPDATE x_post_material_pool SET last_checked_at=?,"
                        "last_error_code=?,last_error_message=?,updated_at=? "
                        "WHERE id=? AND status='unpublished'",
                        (timestamp, code, message, timestamp, pool_item_id),
                    )
                updated += int(cursor.rowcount or 0)
            conn.commit()
        return {"updated_count": updated}

    def query_pool(self, payload=None):
        payload = payload if isinstance(payload, dict) else {}
        page, page_size = self._pagination(payload)
        availability_sql = (
            "CASE "
            "WHEN p.status='published' THEN 'published' "
            "WHEN q.pool_item_id IS NULL AND l.status='published' "
            "AND l.x_post_id<>'' AND l.unknown_outcome=0 THEN 'published_elsewhere' "
            "WHEN q.id IS NOT NULL AND "
            "(COALESCE(l.unknown_outcome,0)=1 OR COALESCE(rl.unknown_outcome,0)=1 "
            "OR l.status IN ('post_creating','repost_creating')) "
            "THEN 'needs_review' "
            "WHEN q.id IS NOT NULL AND COALESCE(l.status,q.status)='failed' "
            "THEN 'failed' "
            "WHEN q.status='queued' AND sr.status='stopped' "
            "AND sr.error_code='operator_repaired_pending_publish' "
            "THEN 'repaired_pending' "
            "WHEN q.status='queued' AND COALESCE(sr.status,mr.status,dr.status) "
            "IN ('needs_review','stopped','failed','failed_preflight',"
            "'completed','completed_with_errors') THEN 'batch_blocked' "
            "WHEN q.id IS NOT NULL THEN 'occupied' "
            "WHEN r.id IS NOT NULL THEN 'occupied' "
            "WHEN p.last_error_code IN %s THEN 'deferred' "
            "WHEN p.last_error_code<>'' AND p.last_error_code NOT IN %s "
            "THEN 'validation_failed' "
            "ELSE 'available' END"
            % (
                _DEFERRED_MATERIAL_VALIDATION_SQL,
                _NONBLOCKING_MATERIAL_VALIDATION_SQL,
            )
        )
        clauses = []
        values = []
        status = str(payload.get("status", "") or "").strip().lower()
        if status:
            if status not in {"unpublished", "published"}:
                raise XPostError("invalid_request", "status筛选值无效", 400)
            clauses.append("p.status=?")
            values.append(status)
        availability = str(payload.get("availability", "") or "").strip().lower()
        if availability:
            if availability not in {
                "available",
                "deferred",
                "validation_failed",
                "occupied",
                "failed",
                "needs_review",
                "repaired_pending",
                "batch_blocked",
                "published_elsewhere",
                "published",
            }:
                raise XPostError("invalid_request", "availability筛选值无效", 400)
            clauses.append("(%s)=?" % availability_sql)
            values.append(availability)
        material_id = str(payload.get("material_id", "") or "").strip()
        if material_id:
            clauses.append("p.material_key=?")
            values.append(normalize_material_key(material_id))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        join_sql = (
            " FROM x_post_material_pool p "
            "LEFT JOIN x_post_queue q "
            "ON q.pool_item_id=p.id OR q.material_key=p.material_key "
            "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id"
            " LEFT JOIN x_post_manual_material_reservation r "
            "ON r.material_key=p.material_key AND r.state='active'"
            " LEFT JOIN x_post_schedule_run sr ON sr.id=q.schedule_run_id"
            " LEFT JOIN x_post_manual_run mr ON mr.id=q.manual_run_id"
            " LEFT JOIN x_post_daily_run dr ON dr.id=q.run_id"
            " LEFT JOIN x_post_repost_ledger rl ON rl.queue_id=q.id"
        )
        select_sql = (
            "SELECT p.id,p.material_key,p.material_id,p.status,p.published_at,"
            "p.last_checked_at,p.last_error_code,p.last_error_message,"
            "p.created_by_user_id,p.created_by_name,p.created_at,p.updated_at,"
            "q.id AS queue_id,q.run_id,q.run_date,q.account_id,"
            "q.account_username,q.status AS queue_status,"
            "q.schedule_run_id,q.manual_run_id,q.delivery_mode,"
            "COALESCE(sr.status,mr.status,dr.status,'') AS batch_status,"
            "COALESCE(sr.error_code,mr.error_code,dr.error_code,'') AS batch_error_code,"
            "COALESCE(sr.error_message,mr.error_message,dr.error_message,'') AS batch_error_message,"
            "COALESCE(rl.status,'') AS repost_status,"
            "COALESCE(rl.source_post_url,'') AS source_post_url,"
            "COALESCE(l.status,'') AS publish_status,"
            "COALESCE(l.unknown_outcome,0) AS unknown_outcome,"
            "COALESCE(l.x_post_url,'') AS preview_url,"
            "COALESCE(l.error_code,'') AS publish_error_code,"
            "COALESCE(l.error_message,'') AS publish_error_message,"
            + availability_sql
            + " AS availability"
            + join_sql
        )
        offset = (page - 1) * page_size
        with contextlib.closing(_connect(self.db_path)) as conn:
            total = int(
                conn.execute(
                    "SELECT COUNT(*)" + join_sql + where,
                    tuple(values),
                ).fetchone()[0]
            )
            rows = conn.execute(
                select_sql
                + where
                + " ORDER BY p.created_at DESC,p.id DESC LIMIT ? OFFSET ?",
                tuple(values) + (page_size, offset),
            ).fetchall()
            summary = conn.execute(
                "SELECT COUNT(*) AS total,"
                "SUM(CASE WHEN p.status='unpublished' THEN 1 ELSE 0 END) AS unpublished,"
                "SUM(CASE WHEN p.status='published' THEN 1 ELSE 0 END) AS published,"
                "SUM(CASE WHEN p.status='unpublished' AND q.id IS NULL "
                "AND r.id IS NULL "
                "AND (p.last_error_code='' OR p.last_error_code IN %s) "
                "THEN 1 ELSE 0 END) AS available,"
                "SUM(CASE WHEN p.status='unpublished' AND q.id IS NULL "
                "AND r.id IS NULL "
                "AND p.last_error_code IN %s "
                "THEN 1 ELSE 0 END) AS deferred,"
                "SUM(CASE WHEN p.status='unpublished' "
                "AND (q.id IS NOT NULL OR r.id IS NOT NULL) "
                "THEN 1 ELSE 0 END) AS occupied,"
                % (
                    _NONBLOCKING_MATERIAL_VALIDATION_SQL,
                    _DEFERRED_MATERIAL_VALIDATION_SQL,
                )
                + ",".join(
                    "SUM(CASE WHEN (%s)='%s' THEN 1 ELSE 0 END) AS %s"
                    % (availability_sql, state, state)
                    for state in ('repaired_pending', 'batch_blocked', 'failed', 'needs_review', 'validation_failed', 'published_elsewhere')
                )
                + join_sql
            ).fetchone()
        items = []
        for row in rows:
            item = _row_dict(row)
            item["unknown_outcome"] = bool(item["unknown_outcome"])
            item["last_error_message"] = redact_text(item["last_error_message"], 500)
            item["publish_error_message"] = redact_text(
                item["publish_error_message"], 500
            )
            item["batch_error_message"] = redact_text(item["batch_error_message"], 500)
            state = item["availability"]
            item["status_hint"] = ""
            if state == "repaired_pending":
                item["status_hint"] = "媒体已修复；原批次已停止，等待操作员安排发布。当前不会自动补发。"
            elif state == "published_elsewhere":
                item["status_hint"] = "该素材已通过独立手动任务发布；保留素材池原记录，不再供自动排期选取。"
            elif state == "batch_blocked":
                item["status_hint"] = (
                    "本条尚未开始发布；同批次有待核对结果，批次暂停。"
                    if item["batch_status"] == "needs_review"
                    else "本条尚未开始发布；所属批次已停止或结束，需要单独安排。"
                )
            elif state == "occupied" and item["queue_id"]:
                item["status_hint"] = (
                    "当前批次正在执行，按队列顺序处理。"
                    if item["batch_status"] == "running"
                    else "素材已绑定队列，不再供新排期选取。"
                )
            elif state in {"failed", "needs_review"} and item["source_post_url"]:
                item["status_hint"] = "中转原帖已发布；目标账号转发尚未确认成功，不能计为目标发布完成。"
            items.append(item)
        return {
            "items": items,
            "summary": {
                key: int(summary[key] or 0)
                for key in (
                    "total",
                    "unpublished",
                    "published",
                    "available",
                    "deferred",
                    "occupied",
                    "repaired_pending",
                    "batch_blocked",
                    "failed",
                    "needs_review",
                    "validation_failed",
                    "published_elsewhere",
                )
            },
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "pages": (total + page_size - 1) // page_size,
            },
        }

    def delete_pool_material(self, pool_item_id):
        pool_item_id = _positive_int(pool_item_id, "pool_item_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM x_post_material_pool WHERE id=?",
                (pool_item_id,),
            ).fetchone()
            if not row:
                conn.rollback()
                raise XPostError(
                    "x_post_pool_item_not_found",
                    "素材池记录不存在",
                    404,
                )
            if row["status"] == "published":
                conn.rollback()
                raise XPostError(
                    "x_post_pool_item_published",
                    "已发布素材必须保留审计记录",
                    409,
                )
            if conn.execute(
                "SELECT 1 FROM x_post_queue "
                "WHERE pool_item_id=? OR material_key=?",
                (pool_item_id, row["material_key"]),
            ).fetchone():
                conn.rollback()
                raise XPostError(
                    "x_post_pool_item_occupied",
                    "已被发布队列占用的素材不能删除",
                    409,
                )
            conn.execute("DELETE FROM x_post_material_pool WHERE id=?", (pool_item_id,))
            conn.commit()
        item = _row_dict(row)
        item["deleted"] = True
        return item

    @staticmethod
    def _drama_validation_check(raw, expected_content_id):
        if not isinstance(raw, dict):
            raise XPostError(
                "invalid_request",
                "短剧校验结果必须是对象",
                400,
            )
        content_id = _drama_content_id(raw.get("content_id"))
        if content_id != expected_content_id:
            raise XPostError(
                "invalid_request",
                "短剧校验结果与短剧ID不一致",
                400,
            )
        raw_code = str(raw.get("error_code", "") or "").strip()
        if raw_code:
            try:
                error_code = _clean_token(
                    raw_code,
                    "drama validation error code",
                    64,
                )
            except ValueError:
                raise XPostError(
                    "invalid_request",
                    "短剧校验错误码无效",
                    400,
                ) from None
            return {
                "content_id": content_id,
                "status": "validation_failed",
                "error_code": error_code,
                "error_message": redact_text(
                    raw.get("error_message") or "短剧未通过X发布校验",
                    500,
                ),
                "drama_name": "",
                "description": "",
                "language": "",
                "labels": "",
                "name_tag": "",
                "free_episode_count": 0,
            }
        drama_name = _clean_text(
            raw.get("drama_name"),
            "drama_name",
            500,
        )
        description = _clean_text(
            re.sub(r"\s+", " ", str(raw.get("description") or "")).strip(),
            "description",
            10000,
        )
        language = _clean_text(
            raw.get("language"),
            "language",
            64,
        )
        labels_value = raw.get("labels")
        if isinstance(labels_value, list):
            labels_value = ",".join(
                str(value or "").strip()
                for value in labels_value
                if str(value or "").strip()
            )
        labels = str(labels_value or "").strip()
        if len(labels) > 1000 or any(ord(char) < 32 for char in labels):
            raise XPostError("invalid_request", "labels无效", 400)
        name_tag = _clean_text(raw.get("name_tag"), "name_tag", 500)
        free_episode_count = _positive_int(
            raw.get("free_episode_count"),
            "free_episode_count",
        )
        if free_episode_count > 10000:
            raise XPostError(
                "invalid_request",
                "免费剧集数超过支持范围",
                400,
            )
        build_drama_episode_post_text(
            "https://gy.g2flow.com/s2l/1.html",
            1,
            drama_name,
            description,
        )
        return {
            "content_id": content_id,
            "status": "pending",
            "error_code": "",
            "error_message": "",
            "drama_name": drama_name,
            "description": description,
            "language": language,
            "labels": labels,
            "name_tag": name_tag,
            "free_episode_count": free_episode_count,
        }

    def add_drama_pool_items(
        self,
        drama_ids,
        validation_checks,
        actor=None,
    ):
        if not isinstance(drama_ids, list) or not drama_ids or len(drama_ids) > 100:
            raise XPostError(
                "invalid_request",
                "drama_ids必须是包含1到100项的数组",
                400,
            )
        if (
            not isinstance(validation_checks, list)
            or len(validation_checks) != len(drama_ids)
        ):
            raise XPostError(
                "invalid_request",
                "validation_checks必须与drama_ids逐项对应",
                400,
            )
        content_ids = []
        seen = set()
        for raw in drama_ids:
            content_id = _drama_content_id(raw)
            if content_id in seen:
                raise XPostError(
                    "x_post_drama_pool_item_exists",
                    "本次提交包含重复短剧%s" % content_id,
                    409,
                )
            seen.add(content_id)
            content_ids.append(content_id)
        checks = {}
        for raw in validation_checks:
            content_id = _drama_content_id(
                raw.get("content_id") if isinstance(raw, dict) else ""
            )
            if content_id not in seen or content_id in checks:
                raise XPostError(
                    "invalid_request",
                    "短剧校验结果ID无效或重复",
                    400,
                )
            checks[content_id] = self._drama_validation_check(
                raw,
                content_id,
            )
        if set(checks) != seen:
            raise XPostError(
                "invalid_request",
                "短剧校验结果未覆盖全部短剧ID",
                400,
            )
        actor = actor if isinstance(actor, dict) else {}
        created_by_user_id = str(actor.get("user_id", "") or "").strip()[:255]
        created_by_name = str(
            actor.get("name", "") or actor.get("email", "") or ""
        ).strip()[:255]
        timestamp = utc_now()
        created_ids = []
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for content_id in content_ids:
                if conn.execute(
                    "SELECT 1 FROM x_post_drama_pool WHERE content_id=?",
                    (content_id,),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_pool_item_exists",
                        "短剧%s已在短剧池中" % content_id,
                        409,
                    )
                if conn.execute(
                    "SELECT 1 FROM x_post_queue "
                    "WHERE source_type='drama' AND content_id=?",
                    (content_id,),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_already_used",
                        "短剧%s已有X发布历史，不能重新入池" % content_id,
                        409,
                    )
            try:
                for content_id in content_ids:
                    check = checks[content_id]
                    cursor = conn.execute(
                        "INSERT INTO x_post_drama_pool("
                        "content_id,app_id,drama_name,description,language,"
                        "labels,name_tag,status,free_episode_count,"
                        "next_sub_number,published_episode_count,last_checked_at,"
                        "last_error_code,last_error_message,created_by_user_id,"
                        "created_by_name,created_at,updated_at"
                        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            content_id,
                            1479,
                            check["drama_name"],
                            check["description"],
                            check["language"],
                            check["labels"],
                            check["name_tag"],
                            check["status"],
                            check["free_episode_count"],
                            1,
                            0,
                            timestamp,
                            check["error_code"],
                            check["error_message"],
                            created_by_user_id,
                            created_by_name,
                            timestamp,
                            timestamp,
                        ),
                    )
                    created_ids.append(int(cursor.lastrowid))
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_pool_item_exists",
                    "短剧池唯一约束冲突",
                    409,
                ) from exc
            rows = conn.execute(
                "SELECT * FROM x_post_drama_pool WHERE id IN (%s) "
                "ORDER BY created_at,id"
                % ",".join("?" for _item in created_ids),
                tuple(created_ids),
            ).fetchall()
            conn.commit()
        return {
            "items": [
                {
                    "id": int(row["id"]),
                    "content_id": str(row["content_id"]),
                    "status": str(row["status"]),
                    "free_episode_count": int(
                        row["free_episode_count"] or 0
                    ),
                    "last_error_code": str(
                        row["last_error_code"] or ""
                    ),
                    "last_error_message": redact_text(
                        row["last_error_message"],
                        500,
                    ),
                    "created_at": str(row["created_at"]),
                }
                for row in rows
            ],
            "created_count": len(rows),
            "available_count": sum(
                row["status"] == "pending" for row in rows
            ),
            "validation_failed_count": sum(
                row["status"] == "validation_failed" for row in rows
            ),
        }

    def schedule_account_blockers(self, account_ids):
        """Read scheduling holds without reconciling or modifying any ledger."""
        account_ids = _schedule_account_ids(account_ids, allow_empty=True)
        with contextlib.closing(_connect(self.db_path)) as conn:
            return read_account_publish_blockers(conn, account_ids)

    def drama_profile_scope(self, run_date, publish_time, config_version):
        """Resolve the server-frozen full day scope, never a caller's wider list."""
        run_date = _date_value(run_date, "run_date")
        publish_time = _schedule_publish_time(publish_time)
        config_version = _positive_int(config_version, "config_version")
        with contextlib.closing(_connect(self.db_path)) as conn:
            run = conn.execute("SELECT * FROM x_post_schedule_run WHERE source_type='drama' AND run_date=? AND publish_time=?", (run_date, publish_time)).fetchone()
            if run is None:
                config = conn.execute("SELECT * FROM x_post_schedule_config WHERE source_type='drama'", ()).fetchone()
                if not config or int(config['version']) != config_version:
                    raise XPostError('x_post_schedule_config_changed', '短剧画像计划配置已变化', 409)
                return _schedule_account_ids(json.loads(config['account_ids_json']))
            if int(run['config_version']) != config_version:
                raise XPostError('x_post_schedule_config_changed', '短剧画像计划版本不一致', 409)
            scope = _schedule_account_ids(json.loads(run['account_ids_json']))
            if run['schedule_policy'] == target_random.POLICY:
                day = target_random.get_day_plan(conn, 'x:pool:drama', run_date)
                if not day or int(day['config_version']) != config_version:
                    raise XPostError('x_post_schedule_config_changed', '短剧画像计划缺少冻结日范围', 409)
                full_scope = _schedule_account_ids(day['config']['account_ids'])
                if not _is_ordered_account_subset(scope, full_scope):
                    raise XPostError('x_post_schedule_config_changed', '短剧任务不属于冻结日范围', 409)
                scope = full_scope
            return scope

    def prepare_drama_profile_plan(self, run_date, publish_time, config_version,
                                   accounts, snapshot, *, limit=1000):
        from features.x_posts import drama_profile
        scope = self.drama_profile_scope(run_date, publish_time, config_version)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute('BEGIN IMMEDIATE')
            key = drama_profile.freeze_assignments(conn, run_date=run_date,
                config_version=config_version, configured_account_ids=scope,
                accounts=accounts, snapshot=snapshot,
                blocked_accounts=read_account_publish_blockers(conn, scope),
                timestamp=timestamp, limit=limit)
            conn.commit()
        return key

    @staticmethod
    def _drama_assignment_candidates(
        conn,
        account_ids,
        limit,
        account_languages=None,
        premium_account_ids=None,
        configured_account_ids=None,
        allow_reserved_successors=False,
        profile_scope_key=None,
    ):
        account_ids = _schedule_account_ids(account_ids)
        configured_account_ids = _schedule_account_ids(
            configured_account_ids if configured_account_ids is not None else account_ids
        )
        if not _is_ordered_account_subset(account_ids, configured_account_ids):
            raise XPostError("invalid_request", "短剧候选账号不属于冻结配置范围", 400)
        raw_account_languages = (
            account_languages if isinstance(account_languages, dict) else {}
        )
        normalized_account_languages = {}
        for account_id in account_ids:
            raw_language = raw_account_languages.get(
                account_id,
                raw_account_languages.get(str(account_id), DEFAULT_DRAMA_LANGUAGE),
            )
            try:
                normalized_account_languages[account_id] = (
                    canonical_drama_language(raw_language)
                )
            except ValueError as exc:
                raise XPostError(
                    "x_account_drama_language_invalid",
                    str(exc),
                    400,
                ) from None
        premium_account_ids = (
            set(_schedule_account_ids(premium_account_ids))
            if premium_account_ids
            else set()
        )
        if not premium_account_ids.issubset(set(account_ids)):
            raise XPostError(
                "invalid_request",
                "Premium账号必须属于当前短剧发布账号范围",
                400,
            )
        if limit < len(account_ids):
            raise XPostError(
                "invalid_request",
                "短剧池扫描上限不能小于发布账号数量",
                400,
            )
        blocked_accounts = read_account_publish_blockers(conn, account_ids)
        account_ids = [value for value in account_ids if value not in blocked_accounts]
        if not account_ids:
            return []
        placeholders = ",".join("?" for _item in account_ids)
        # Bound dramas outside this execution scope remain with their owners.
        # They cannot block independent accounts or enter the unassigned pool.
        bound_rows = conn.execute(
            "SELECT * FROM x_post_drama_pool "
            "WHERE status IN ('pending','active') "
            "AND free_episode_count>0 "
            "AND next_sub_number<=free_episode_count "
            "AND assigned_account_id IN (%s) "
            "ORDER BY created_at,id" % placeholders,
            tuple(account_ids),
        ).fetchall()
        owned_by_account = {}
        occupied_account_ids = set()
        for row in bound_rows:
            owner_id = int(row["assigned_account_id"])
            if owner_id in occupied_account_ids:
                raise XPostError(
                    "x_post_storage_conflict",
                    "同一X账号绑定了多部未完成短剧",
                    500,
                )
            occupied_account_ids.add(owner_id)
            # A known failure stays local to this bound drama. It occupies its
            # account (so no second drama can be bound there) but is not offered
            # as a candidate until an explicit revalidation clears last_error.
            if str(row["last_error_code"] or ""):
                continue
            # Every existing episode queue is a durable reservation, including
            # cancelled legacy rows without a log. Keep the bound account
            # occupied; never redraw its drama or advance its episode cursor.
            row = _row_dict(row)
            next_number = int(row["next_sub_number"])
            blocked = False
            while next_number <= int(row["free_episode_count"]):
                episode_key = _drama_episode_key(row["content_id"], next_number, row["replay_generation"])
                reserved = conn.execute(
                    "SELECT q.account_id,q.status,r.schedule_policy,COALESCE(l.unknown_outcome,0) AS unknown_outcome,COALESCE(l.status,'') AS log_status "
                    "FROM x_post_queue q LEFT JOIN x_post_schedule_run r ON r.id=q.schedule_run_id LEFT JOIN x_post_publish_log l ON l.queue_id=q.id WHERE q.episode_key=? LIMIT 1", (episode_key,)).fetchone()
                if not reserved:
                    break
                if (not allow_reserved_successors or reserved["schedule_policy"] != target_random.POLICY or int(reserved["account_id"]) != owner_id
                    or reserved["status"] in {"failed", "canceled", "skipped"} or reserved["unknown_outcome"] or reserved["log_status"] in {"post_creating", "repost_creating", "failed"}):
                    blocked = True
                    break
                next_number += 1
            if blocked or next_number > int(row["free_episode_count"]):
                continue
            # Reservation cursor only: confirmed publication progress is untouched.
            row["next_sub_number"] = next_number
            if not same_drama_language(
                row["language"],
                normalized_account_languages[owner_id],
            ):
                raise XPostError(
                    "x_post_drama_account_language_mismatch",
                    "Bound drama language does not match its X account language",
                    409,
                )
            owned_by_account[owner_id] = row
        free_account_ids = [
            account_id
            for account_id in account_ids
            if account_id not in occupied_account_ids
        ]
        unassigned_limit = max(0, limit)
        unassigned_rows = conn.execute(
            "SELECT * FROM x_post_drama_pool "
            "WHERE status IN ('pending','active') "
            "AND last_error_code IN ('','x_long_video_requires_premium') "
            "AND free_episode_count>0 "
            "AND next_sub_number<=free_episode_count "
            "AND assigned_account_id=0 "
            "AND NOT EXISTS(SELECT 1 FROM x_post_queue q WHERE q.episode_key="
            "x_post_drama_pool.content_id || CASE WHEN x_post_drama_pool.replay_generation>1 "
            "THEN ':replay' || x_post_drama_pool.replay_generation ELSE '' END || ':' || "
            "x_post_drama_pool.next_sub_number) "
            "ORDER BY CASE WHEN priority_at<>'' THEN 0 ELSE 1 END,"
            "priority_at DESC,created_at DESC,id DESC LIMIT ?",
            (unassigned_limit,),
        ).fetchall()
        selected_by_account = {}
        profile_assignments = {}
        if profile_scope_key is not None:
            from features.x_posts import drama_profile
            for assignment in drama_profile.load_assignments(conn, profile_scope_key):
                pool = conn.execute("SELECT * FROM x_post_drama_pool WHERE id=? AND assigned_account_id=0 AND status IN ('pending','active') AND last_error_code IN ('','x_long_video_requires_premium') AND next_sub_number<=free_episode_count", (assignment['pool_item_id'],)).fetchone()
                if pool is not None and drama_profile.assignment_matches(assignment, pool):
                    profile_assignments[int(pool['id'])] = assignment
            # Preserve the frozen candidate even if newer uploads push it
            # outside today's scan window. Its identity was already audited.
            unassigned_rows = [conn.execute('SELECT * FROM x_post_drama_pool WHERE id=?', (pool_id,)).fetchone() for pool_id in profile_assignments]
        remaining_accounts = list(free_account_ids)
        for row in unassigned_rows:
            if not remaining_accounts:
                break
            # A prior long-video entitlement rejection no longer pins this
            # drama to a Premium target. The target keeps normal FIFO affinity;
            # a distinct Premium relay source is selected later if needed.
            account_id = next(
                (
                    candidate_account_id
                    for candidate_account_id in remaining_accounts
                    if same_drama_language(
                        row["language"],
                        normalized_account_languages[candidate_account_id],
                    )
                ),
                None,
            )
            if profile_scope_key is not None:
                assignment = profile_assignments.get(int(row['id']))
                account_id = int(assignment['account_id']) if assignment else None
                if account_id not in remaining_accounts or not same_drama_language(row['language'], normalized_account_languages.get(account_id, '')):
                    continue
            if account_id is None:
                continue
            selected_by_account[account_id] = row
            remaining_accounts.remove(account_id)
        assignments = []
        for account_id in account_ids:
            row = owned_by_account.get(account_id)
            if row is None:
                row = selected_by_account.get(account_id)
            if row is None:
                continue
            item = _row_dict(row)
            item["candidate_account_id"] = account_id
            assignment = profile_assignments.get(int(item['id']))
            if assignment:
                item['channel_profile'] = json.loads(assignment['selection_json'])
            assignments.append(item)
        return assignments

    def available_drama_pool_items(
        self,
        limit=50,
        account_ids=None,
        account_languages=None,
        premium_account_ids=None,
        configured_account_ids=None,
        schedule_identity=None,
        profile_scope_key=None,
    ):
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            raise XPostError("invalid_request", "limit无效", 400) from None
        if limit <= 0 or limit > 1000:
            raise XPostError(
                "invalid_request",
                "limit必须在1到1000之间",
                400,
            )
        with contextlib.closing(_connect(self.db_path)) as conn:
            allow_ahead = False
            if schedule_identity is not None:
                identity = schedule_identity if isinstance(schedule_identity, dict) else {}
                frozen = conn.execute("SELECT * FROM x_post_schedule_run WHERE source_type='drama' AND run_date=? AND publish_time=?", (str(identity.get("run_date") or ""), str(identity.get("publish_time") or ""))).fetchone()
                if (not frozen or int(frozen["config_version"]) != int(identity.get("version") or 0)
                    or frozen["status"] != "claimed"
                    or not set(account_ids or []).issubset(set(json.loads(frozen["account_ids_json"])))):
                    raise XPostError("x_post_schedule_config_changed", "短剧提前准备计划与冻结任务不一致", 409)
                allow_ahead = frozen['schedule_policy'] == target_random.POLICY
            if account_ids is not None:
                return self._drama_assignment_candidates(
                    conn,
                    account_ids,
                    limit,
                    account_languages=account_languages,
                    premium_account_ids=premium_account_ids,
                    configured_account_ids=configured_account_ids,
                    allow_reserved_successors=allow_ahead,
                    profile_scope_key=profile_scope_key,
                )
            rows = conn.execute(
                "SELECT id,content_id,next_sub_number,created_at,"
                "assigned_account_id,assigned_at,assigned_source_queue_id "
                "FROM x_post_drama_pool "
                "WHERE status IN ('pending','active') "
                "AND last_error_code IN ('','x_long_video_requires_premium') "
                "AND free_episode_count>0 "
                "AND next_sub_number<=free_episode_count "
                "ORDER BY CASE WHEN priority_at<>'' THEN 0 ELSE 1 END,"
                "priority_at DESC,created_at DESC,id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [_row_dict(row) for row in rows]

    def assert_account_drama_language_change(self, account_id, drama_language):
        """Reject changes that would orphan an unfinished bound drama."""
        account_id = _positive_int(account_id, "account_id")
        try:
            normalized_language = canonical_drama_language(drama_language)
        except ValueError as exc:
            raise XPostError(
                "x_account_drama_language_invalid",
                str(exc),
                400,
            ) from None
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT content_id,language FROM x_post_drama_pool "
                "WHERE assigned_account_id=? "
                "AND status IN ('pending','active') "
                "AND next_sub_number<=free_episode_count "
                "ORDER BY created_at,id LIMIT 1",
                (account_id,),
            ).fetchone()
        if row and not same_drama_language(
            row["language"], normalized_language
        ):
            raise XPostError(
                "x_account_drama_language_conflict",
                "Account has an unfinished bound drama in another language",
                409,
            )
        return True

    def premium_relay_account_loads(self, run_date, account_ids):
        """Return eligible relay accounts ordered by durable lifetime load."""
        # Keep validating run_date because it is part of the internal route
        # contract, but deliberately do not reset balancing at midnight.  A
        # daily counter would repeatedly choose the lowest-id account when
        # there is only one long-video assignment per day.
        _date_value(run_date, "run_date")
        account_ids = _schedule_account_ids(account_ids, allow_empty=True)
        if not account_ids:
            return []
        placeholders = ",".join("?" for _item in account_ids)
        with contextlib.closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT relay_account_id,COUNT(*) AS assignment_count "
                "FROM x_post_repost_ledger WHERE relay_account_id IN (%s) "
                "GROUP BY relay_account_id"
                % placeholders,
                tuple(account_ids),
            ).fetchall()
            account_blockers = read_account_publish_blockers(conn, account_ids)
        counts = {
            int(row["relay_account_id"]): int(row["assignment_count"])
            for row in rows
        }
        account_ids = [
            account_id
            for account_id in account_ids
            if account_id not in account_blockers
        ]
        return [
            {
                "account_id": account_id,
                "relay_assignment_count": counts.get(account_id, 0),
            }
            for account_id in sorted(
                account_ids,
                key=lambda value: (counts.get(value, 0), value),
            )
        ]

    def sync_drama_pool_progress(self, payload):
        """Sync an audited source range without changing frozen delivery facts."""
        if not isinstance(payload, dict) or not isinstance(payload.get("expected"), dict):
            raise XPostError("invalid_request", "短剧进度同步缺少原始快照", 400)
        pool_id = _positive_int(payload.get("pool_item_id"), "pool_item_id")
        content_id = _drama_content_id(payload.get("content_id"))
        count = _positive_int(payload.get("free_episode_count"), "free_episode_count")
        if count > 10000:
            raise XPostError("invalid_request", "免费集数超出范围", 400)
        try:
            language = canonical_drama_language(payload.get("language"))
        except ValueError:
            raise XPostError("invalid_request", "短剧语言无效", 400) from None
        expected = {}
        for field in (
            "free_episode_count", "next_sub_number", "published_episode_count",
            "assigned_account_id", "replay_generation",
        ):
            value = payload["expected"].get(field)
            if field in {"published_episode_count", "assigned_account_id"} and value == 0 and not isinstance(value, bool):
                expected[field] = 0
            else:
                expected[field] = _positive_int(value, field)
        validate_only = payload.get("validate_only", False)
        if not isinstance(validate_only, bool):
            raise XPostError("invalid_request", "validate_only必须为布尔值", 400)

        def conflict(message):
            raise XPostError("x_post_drama_progress_sync_conflict", message, 409)

        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM x_post_drama_pool WHERE id=?", (pool_id,)).fetchone()
            if not row or row["content_id"] != content_id or not same_drama_language(row["language"], language):
                conflict("短剧进度同步身份或语言不匹配")
            for field, value in expected.items():
                if field != "free_episode_count" and int(row[field]) != value:
                    conflict("短剧发布进度或绑定已变化，未同步免费集数")
            if int(row["free_episode_count"]) == count:
                return {"updated_count": 0, "validated_count": 1, "validate_only": validate_only,
                        "completed": row["status"] == "completed"}
            if int(row["free_episode_count"]) != expected["free_episode_count"] or row["status"] not in {"active", "pending"}:
                conflict("短剧免费集数或状态已变化，未同步")
            queues = conn.execute(
                "SELECT q.episode_number,q.account_id,q.status,l.status AS log_status,"
                "l.x_post_id,l.unknown_outcome FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.drama_pool_item_id=? AND q.drama_replay_generation=?",
                (pool_id, expected["replay_generation"]),
            ).fetchall()
            if any(
                q["status"] != "published" or q["log_status"] != "published"
                or not q["x_post_id"] or q["unknown_outcome"]
                or q["account_id"] != expected["assigned_account_id"]
                for q in queues
            ):
                conflict("短剧仍有未完成或待核对的发布，未同步免费集数")
            published = expected["published_episode_count"]
            if (published != expected["next_sub_number"] - 1 or len(queues) != published
                    or sorted(q["episode_number"] for q in queues) != list(range(1, published + 1))):
                conflict("短剧已发布集数与账本不一致，未同步免费集数")
            if conn.execute(
                "SELECT 1 FROM x_post_queue q LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                "WHERE q.drama_pool_item_id=? AND (q.status<>'published' "
                "OR COALESCE(r.unknown_outcome,0)<>0 OR (r.id IS NOT NULL AND r.status<>'reposted')) LIMIT 1",
                (pool_id,),
            ).fetchone():
                conflict("短剧仍有待完成的转发，未同步免费集数")
            completed = expected["next_sub_number"] > count
            status = "completed" if completed else row["status"]
            if not validate_only:
                conn.execute(
                    "INSERT INTO x_post_drama_progress_sync_audit("
                    "pool_item_id,content_id,replay_generation,from_free_episode_count,"
                    "to_free_episode_count,next_sub_number,published_episode_count,"
                    "assigned_account_id,previous_status,new_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (pool_id,content_id,expected["replay_generation"],expected["free_episode_count"],
                     count,expected["next_sub_number"],published,expected["assigned_account_id"],
                     row["status"],status,timestamp),
                )
                conn.execute(
                    "UPDATE x_post_drama_pool SET free_episode_count=?,status=?,"
                    "completed_at=?,last_checked_at=?,updated_at=? WHERE id=?",
                    (count,status,timestamp if completed else row["completed_at"],timestamp,timestamp,pool_id),
                )
                conn.commit()
            else:
                conn.rollback()
        return {"updated_count": 0 if validate_only else 1, "validated_count": 1,
                "validate_only": validate_only, "completed": completed}

    def record_drama_pool_checks(self, checks, validate_only=False):
        if not isinstance(checks, list) or not checks or len(checks) > 100:
            raise XPostError(
                "invalid_request",
                "checks must contain 1 to 100 drama pool checks",
                400,
            )
        if not isinstance(validate_only, bool):
            raise XPostError(
                "invalid_request",
                "validate_only must be a boolean",
                400,
            )
        normalized = []
        seen = set()
        for raw in checks:
            if not isinstance(raw, dict):
                raise XPostError(
                    "invalid_request",
                    "drama pool check must be an object",
                    400,
                )
            pool_item_id = _positive_int(
                raw.get("pool_item_id"),
                "pool_item_id",
            )
            if pool_item_id in seen:
                raise XPostError(
                    "invalid_request",
                    "pool_item_id must be unique",
                    400,
                )
            seen.add(pool_item_id)
            content_id = _drama_content_id(raw.get("content_id"))
            raw_code = str(raw.get("error_code", "") or "").strip()
            if raw_code:
                try:
                    code = _clean_token(
                        raw_code,
                        "drama pool error code",
                        64,
                    )
                except ValueError:
                    raise XPostError(
                        "invalid_request",
                        "error_code is invalid",
                        400,
                    ) from None
                if code not in (
                    DRAMA_POOL_DETERMINISTIC_REJECTION_CODES
                    | DRAMA_POOL_RETRYABLE_VALIDATION_CODES
                ):
                    raise XPostError(
                        "invalid_request",
                        "error_code is not a deterministic drama rejection",
                        400,
                    )
                expected_error_code = ""
                expected_episode_number = 0
                message = redact_text(
                    raw.get("error_message")
                    or "Drama episode did not pass X media preflight",
                    500,
                )
            else:
                try:
                    expected_error_code = _clean_token(
                        raw.get("expected_error_code"),
                        "expected drama pool error code",
                        64,
                    )
                except ValueError:
                    raise XPostError(
                        "invalid_request",
                        "expected_error_code is invalid",
                        400,
                    ) from None
                if (
                    expected_error_code
                    not in DRAMA_POOL_DETERMINISTIC_REJECTION_CODES
                ):
                    raise XPostError(
                        "invalid_request",
                        "expected_error_code is not a deterministic drama rejection",
                        400,
                    )
                expected_episode_number = _positive_int(
                    raw.get("expected_episode_number"),
                    "expected_episode_number",
                )
                code = ""
                message = ""
            normalized.append(
                (
                    pool_item_id,
                    content_id,
                    code,
                    message,
                    expected_error_code,
                    expected_episode_number,
                )
            )

        timestamp = utc_now()
        updated = 0
        validated = 0
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for (
                pool_item_id,
                content_id,
                code,
                message,
                expected_error_code,
                expected_episode_number,
            ) in normalized:
                row = conn.execute(
                    "SELECT id,content_id,status,assigned_account_id,"
                    "next_sub_number,last_error_code "
                    "FROM x_post_drama_pool WHERE id=?",
                    (pool_item_id,),
                ).fetchone()
                if not row or str(row["content_id"]) != content_id:
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_pool_item_unavailable",
                        "Drama pool check does not match the stored drama",
                        409,
                    )
                has_history = bool(
                    conn.execute(
                        "SELECT 1 FROM x_post_queue "
                        "WHERE drama_pool_item_id=? OR "
                        "(source_type='drama' AND content_id=?) LIMIT 1",
                        (pool_item_id, content_id),
                    ).fetchone()
                )
                if int(row["assigned_account_id"] or 0) > 0 or has_history:
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_pool_item_bound",
                        "A bound drama cannot be rejected or reassigned",
                        409,
                    )
                if not code:
                    if (
                        str(row["status"]) != "validation_failed"
                        or str(row["last_error_code"] or "")
                        != expected_error_code
                        or int(row["next_sub_number"] or 0)
                        != expected_episode_number
                    ):
                        conn.rollback()
                        raise XPostError(
                            "x_post_drama_pool_revalidation_conflict",
                            "Drama pool state changed before successful revalidation",
                            409,
                        )
                    validated += 1
                    if validate_only:
                        continue
                    cursor = conn.execute(
                        "UPDATE x_post_drama_pool SET status='pending',"
                        "last_checked_at=?,last_error_code='',"
                        "last_error_message='',updated_at=? "
                        "WHERE id=? AND content_id=? "
                        "AND status='validation_failed' "
                        "AND assigned_account_id=0 "
                        "AND next_sub_number=? AND last_error_code=?",
                        (
                            timestamp,
                            timestamp,
                            pool_item_id,
                            content_id,
                            expected_episode_number,
                            expected_error_code,
                        ),
                    )
                    if int(cursor.rowcount or 0) != 1:
                        conn.rollback()
                        raise XPostError(
                            "x_post_drama_pool_revalidation_conflict",
                            "Drama pool state changed before successful revalidation",
                            409,
                        )
                    updated += 1
                    continue
                if str(row["status"]) == "completed":
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_pool_item_unavailable",
                        "Completed drama cannot be rejected",
                        409,
                    )
                validated += 1
                if validate_only:
                    continue
                if code in DRAMA_POOL_RETRYABLE_VALIDATION_CODES:
                    cursor = conn.execute(
                        "UPDATE x_post_drama_pool SET last_checked_at=?,"
                        "last_error_code=?,last_error_message=?,updated_at=? "
                        "WHERE id=? AND assigned_account_id=0 "
                        "AND status IN ('pending','active')",
                        (
                            timestamp,
                            code,
                            message,
                            timestamp,
                            pool_item_id,
                        ),
                    )
                    updated += int(cursor.rowcount or 0)
                    continue
                cursor = conn.execute(
                    "UPDATE x_post_drama_pool SET status='validation_failed',"
                    "priority_at='',priority_by_user_id='',priority_by_name='',"
                    "last_checked_at=?,last_error_code=?,"
                    "last_error_message=?,updated_at=? "
                    "WHERE id=? AND assigned_account_id=0 "
                    "AND status IN ('pending','active','validation_failed',"
                    "'needs_review')",
                    (
                        timestamp,
                        code,
                        message,
                        timestamp,
                        pool_item_id,
                    ),
                )
                updated += int(cursor.rowcount or 0)
            conn.commit()
        return {
            "updated_count": updated,
            "validated_count": validated,
            "validate_only": validate_only,
        }

    def query_drama_pool(self, payload=None):
        payload = payload if isinstance(payload, dict) else {}
        page, page_size = self._pagination(payload)
        clauses = []
        values = []
        content_id = str(
            payload.get("drama_id", payload.get("content_id", "")) or ""
        ).strip()
        if content_id:
            clauses.append("p.content_id=?")
            values.append(_drama_content_id(content_id))
        status = str(payload.get("status", "") or "").strip()
        if status:
            if status not in {
                "pending",
                "active",
                "completed",
                "validation_failed",
                "needs_review",
            }:
                raise XPostError(
                    "invalid_request",
                    "短剧状态筛选值无效",
                    400,
                )
            clauses.append("p.status=?")
            values.append(status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        offset = (page - 1) * page_size
        select_sql = (
            "SELECT p.*,"
            "COALESCE(aq.account_username,'') "
            "AS assigned_account_username,"
            "COALESCE(q.account_id,0) AS last_account_id,"
            "COALESCE(q.account_username,'') AS last_account_username,"
            "COALESCE(l.x_post_url,'') AS last_post_url,"
            "COALESCE(l.error_code,'') AS last_publish_error_code,"
            "COALESCE(l.error_message,'') AS last_publish_error_message,"
            "(SELECT COUNT(*) FROM x_post_queue qh "
            "WHERE qh.drama_pool_item_id=p.id OR "
            "(qh.source_type='drama' AND qh.content_id=p.content_id)"
            ") AS queue_count "
            "FROM x_post_drama_pool p "
            "LEFT JOIN x_post_queue aq "
            "ON aq.id=p.assigned_source_queue_id "
            "LEFT JOIN x_post_queue q ON q.id=("
            "SELECT q2.id FROM x_post_queue q2 "
            "WHERE q2.drama_pool_item_id=p.id "
            "AND q2.drama_replay_generation=p.replay_generation "
            "ORDER BY q2.episode_number DESC,q2.id DESC LIMIT 1"
            ") "
            "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id"
        )
        with contextlib.closing(_connect(self.db_path)) as conn:
            total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_post_drama_pool p" + where,
                    tuple(values),
                ).fetchone()[0]
            )
            rows = conn.execute(
                select_sql
                + where
                + " ORDER BY CASE WHEN p.assigned_account_id=0 "
                "AND p.status IN ('pending','active') "
                "AND p.last_error_code='' "
                "AND p.free_episode_count>0 "
                "AND p.next_sub_number<=p.free_episode_count "
                "AND p.priority_at<>'' THEN 0 ELSE 1 END,"
                "p.priority_at DESC,p.created_at DESC,p.id DESC "
                "LIMIT ? OFFSET ?",
                tuple(values) + (page_size, offset),
            ).fetchall()
            summary = conn.execute(
                "SELECT COUNT(*) AS total,"
                "SUM(CASE WHEN status='active' THEN 1 ELSE 0 END) AS active,"
                "SUM(published_episode_count) AS published_episodes,"
                "SUM(CASE WHEN status IN ('pending','active') "
                "THEN MAX(free_episode_count-published_episode_count,0) "
                "ELSE 0 END) AS remaining_episodes "
                "FROM x_post_drama_pool"
            ).fetchone()
        items = []
        for row in rows:
            item = _row_dict(row)
            item["queue_count"] = int(item["queue_count"] or 0)
            item["has_history"] = item["queue_count"] > 0
            item["delete_block_reason"] = _drama_pool_delete_block_reason(
                item["status"],
                item["has_history"],
            )
            item["deletable"] = not bool(item["delete_block_reason"])
            item["remaining_episode_count"] = max(
                int(item["free_episode_count"] or 0)
                - int(item["published_episode_count"] or 0),
                0,
            )
            item["next_sub_num"] = int(item["next_sub_number"] or 0)
            item["last_error_message"] = redact_text(
                item["last_error_message"],
                500,
            )
            item["last_publish_error_message"] = redact_text(
                item["last_publish_error_message"],
                500,
            )
            items.append(item)
        return {
            "items": items,
            "summary": {
                "total": int(summary["total"] or 0),
                "active": int(summary["active"] or 0),
                "published_episodes": int(
                    summary["published_episodes"] or 0
                ),
                "remaining_episodes": int(
                    summary["remaining_episodes"] or 0
                ),
            },
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "pages": (total + page_size - 1) // page_size,
            },
        }

    def set_drama_pool_priority(
        self,
        pool_item_id,
        high_priority,
        actor=None,
    ):
        pool_item_id = _positive_int(pool_item_id, "pool_item_id")
        if not isinstance(high_priority, bool):
            raise XPostError(
                "invalid_request",
                "high_priority必须是布尔值",
                400,
            )
        actor = actor if isinstance(actor, dict) else {}
        actor_user_id = str(actor.get("user_id", "") or "").strip()[:255]
        actor_name = str(
            actor.get("name", "") or actor.get("email", "") or ""
        ).strip()[:255]
        if (
            not actor_user_id
            or not actor_name
            or any(ord(char) < 32 for char in actor_user_id + actor_name)
        ):
            raise XPostError(
                "invalid_request",
                "短剧高优操作人无效",
                400,
            )
        # Priority ordering must preserve consecutive operator clicks that can
        # occur within the same second; the general ledger timestamp is only
        # second-granular for historical compatibility.
        timestamp = datetime.now(timezone.utc).isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z")
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM x_post_drama_pool WHERE id=?",
                (pool_item_id,),
            ).fetchone()
            if not row:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_pool_item_not_found",
                    "短剧池记录不存在",
                    404,
                )
            eligible = bool(
                str(row["status"]) in {"pending", "active"}
                and int(row["assigned_account_id"] or 0) == 0
                and not str(row["last_error_code"] or "")
                and int(row["free_episode_count"] or 0) > 0
                and int(row["next_sub_number"] or 0)
                <= int(row["free_episode_count"] or 0)
            )
            if high_priority and not eligible:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_priority_conflict",
                    "仅未分配、校验正常且仍有免费集数的短剧可设置高优",
                    409,
                )
            if high_priority:
                cursor = conn.execute(
                    "UPDATE x_post_drama_pool SET priority_at=?,"
                    "priority_by_user_id=?,priority_by_name=?,updated_at=? "
                    "WHERE id=? AND assigned_account_id=0 "
                    "AND status IN ('pending','active') "
                    "AND last_error_code='' "
                    "AND free_episode_count>0 "
                    "AND next_sub_number<=free_episode_count",
                    (
                        timestamp,
                        actor_user_id,
                        actor_name,
                        timestamp,
                        pool_item_id,
                    ),
                )
            else:
                cursor = conn.execute(
                    "UPDATE x_post_drama_pool SET priority_at='',"
                    "priority_by_user_id='',priority_by_name='',updated_at=? "
                    "WHERE id=?",
                    (timestamp, pool_item_id),
                )
            if int(cursor.rowcount or 0) != 1:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_priority_conflict",
                    "短剧状态已变化，请刷新后重试",
                    409,
                )
            conn.commit()
        result = self.query_drama_pool(
            {"drama_id": str(row["content_id"]), "page": 1, "page_size": 1}
        )
        if not result["items"]:
            raise XPostError(
                "x_post_storage_conflict",
                "短剧高优结果无法读取",
                500,
            )
        return result["items"][0]

    def query_drama_pool_episodes(self, pool_item_id, payload=None):
        pool_item_id = _positive_int(pool_item_id, "pool_item_id")
        payload = payload if isinstance(payload, dict) else {}
        page, page_size = self._pagination(payload)
        with contextlib.closing(_connect(self.db_path)) as conn:
            pool = conn.execute(
                "SELECT * FROM x_post_drama_pool WHERE id=?",
                (pool_item_id,),
            ).fetchone()
            if not pool:
                raise XPostError(
                    "x_post_drama_pool_item_not_found",
                    "短剧池记录不存在",
                    404,
                )
            rows = conn.execute(
                "SELECT q.id AS queue_id,q.episode_number,q.account_id,"
                "q.account_username,q.status AS queue_status,"
                "q.drama_replay_generation,"
                "q.delivery_mode,q.relay_account_id,"
                "q.relay_account_username,q.preflight_duration,"
                "COALESCE(d.route_version,0) AS route_version,"
                "COALESCE(d.route_state,'') AS route_state,"
                "COALESCE(d.resolved_delivery_mode,'') AS "
                "resolved_delivery_mode,"
                "COALESCE(d.preflight_width,0) AS preflight_width,"
                "COALESCE(d.preflight_height,0) AS preflight_height,"
                "COALESCE(d.resolved_at,'') AS resolved_at,"
                "COALESCE(rl.status,'') AS repost_status,"
                "COALESCE(r.run_date,'') AS run_date,"
                "COALESCE(r.publish_time,'') AS publish_time,"
                "COALESCE(l.status,'') AS publish_status,"
                "COALESCE(l.x_post_url,'') AS post_url,"
                "COALESCE(l.error_code,'') AS error_code,"
                "COALESCE(l.error_message,'') AS error_message,"
                "COALESCE(l.unknown_outcome,0) AS unknown_outcome "
                "FROM x_post_queue q "
                "LEFT JOIN x_post_schedule_run r ON r.id=q.schedule_run_id "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "LEFT JOIN x_post_repost_ledger rl ON rl.queue_id=q.id "
                "LEFT JOIN x_post_drama_delivery_route d ON d.queue_id=q.id "
                "WHERE q.drama_pool_item_id=? "
                "AND q.drama_replay_generation=? "
                "ORDER BY q.episode_number,q.id",
                (pool_item_id, pool["replay_generation"]),
            ).fetchall()
        by_episode = {int(row["episode_number"]): _row_dict(row) for row in rows}
        total = int(pool["free_episode_count"] or 0)
        start = (page - 1) * page_size + 1
        end = min(total, start + page_size - 1)
        items = []
        for episode_number in range(start, end + 1):
            item = by_episode.get(episode_number)
            if item is None:
                item = {
                    "queue_id": None,
                    "episode_number": episode_number,
                    "drama_replay_generation": int(
                        pool["replay_generation"]
                    ),
                    "account_id": 0,
                    "account_username": "",
                    "queue_status": "pending",
                    "delivery_mode": "",
                    "relay_account_id": 0,
                    "relay_account_username": "",
                    "preflight_duration": 0.0,
                    "route_version": 0,
                    "route_state": "",
                    "resolved_delivery_mode": "",
                    "preflight_width": 0,
                    "preflight_height": 0,
                    "resolved_at": "",
                    "repost_status": "",
                    "run_date": "",
                    "publish_time": "",
                    "publish_status": "",
                    "post_url": "",
                    "error_code": "",
                    "error_message": "",
                    "unknown_outcome": 0,
                }
            item["unknown_outcome"] = bool(item["unknown_outcome"])
            item["error_message"] = redact_text(
                item["error_message"],
                500,
            )
            items.append(_public_drama_delivery_route(item))
        return {
            "items": items,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "pages": (total + page_size - 1) // page_size,
            },
        }

    def delete_drama_pool_items(self, pool_item_ids):
        pool_item_ids = _drama_pool_item_ids(pool_item_ids)
        placeholders = ",".join("?" for _item in pool_item_ids)
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT * FROM x_post_drama_pool WHERE id IN (%s)"
                % placeholders,
                tuple(pool_item_ids),
            ).fetchall()
            rows_by_id = {
                int(row["id"]): row
                for row in rows
            }
            if len(rows_by_id) != len(pool_item_ids):
                conn.rollback()
                raise XPostError(
                    "x_post_drama_pool_item_not_found",
                    "部分短剧池记录不存在，未删除任何短剧",
                    404,
                )
            content_ids = [
                str(rows_by_id[pool_item_id]["content_id"])
                for pool_item_id in pool_item_ids
            ]
            content_placeholders = ",".join("?" for _item in content_ids)
            occupied = conn.execute(
                "SELECT 1 FROM x_post_queue "
                "WHERE drama_pool_item_id IN (%s) OR "
                "(source_type='drama' AND content_id IN (%s)) "
                "LIMIT 1"
                % (placeholders, content_placeholders),
                tuple(pool_item_ids) + tuple(content_ids),
            ).fetchone()
            if occupied:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_pool_item_occupied",
                    "所选短剧中存在发布队列或历史，未删除任何短剧",
                    409,
                )
            if any(
                str(rows_by_id[pool_item_id]["status"] or "").lower()
                not in DRAMA_POOL_DELETABLE_STATUSES
                for pool_item_id in pool_item_ids
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_drama_pool_item_occupied",
                    "所选短剧包含发布中、已完成或待核查记录，未删除任何短剧",
                    409,
                )
            try:
                cursor = conn.execute(
                    "DELETE FROM x_post_drama_pool WHERE id IN (%s)"
                    % placeholders,
                    tuple(pool_item_ids),
                )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_pool_item_occupied",
                    "所选短剧已被发布任务占用，未删除任何短剧",
                    409,
                ) from exc
            if int(cursor.rowcount or 0) != len(pool_item_ids):
                conn.rollback()
                raise XPostError(
                    "x_post_storage_conflict",
                    "短剧池批量删除数量异常，未删除任何短剧",
                    409,
                )
            conn.commit()
        items = []
        for pool_item_id in pool_item_ids:
            row = rows_by_id[pool_item_id]
            items.append(
                {
                    "id": int(row["id"]),
                    "content_id": str(row["content_id"]),
                    "deleted": True,
                }
            )
        return {
            "items": items,
            "deleted_count": len(items),
        }

    def delete_drama_pool_item(self, pool_item_id):
        pool_item_id = _positive_int(pool_item_id, "pool_item_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT * FROM x_post_drama_pool WHERE id=?",
                (pool_item_id,),
            ).fetchone()
        self.delete_drama_pool_items([pool_item_id])
        if row is None:
            raise XPostError(
                "x_post_drama_pool_item_not_found",
                "短剧池记录不存在",
                404,
            )
        item = _row_dict(row)
        item["deleted"] = True
        return item

    def reset_drama_pool_for_replay(
        self,
        pool_item_ids,
        *,
        actor,
        reason,
        expected_snapshots,
        validate_only=True,
    ):
        pool_item_ids = _drama_pool_item_ids(pool_item_ids)
        if len(pool_item_ids) > MAX_DRAMA_POOL_REPLAY_SIZE:
            raise XPostError(
                "invalid_request",
                "Too many drama pool items were requested for replay",
                400,
            )
        if reason != DRAMA_REPLAY_REASON:
            raise XPostError(
                "invalid_request",
                "Drama replay reason is not the approved policy version",
                400,
            )
        if not isinstance(validate_only, bool):
            raise XPostError(
                "invalid_request",
                "validate_only must be a boolean",
                400,
            )
        actor = actor if isinstance(actor, dict) else {}
        actor_user_id = str(actor.get("user_id", "") or "").strip()[:255]
        actor_name = str(
            actor.get("name", "") or actor.get("email", "") or ""
        ).strip()[:255]
        if (
            not actor_user_id
            or not actor_name
            or any(
                ord(char) < 32
                for value in (actor_user_id, actor_name)
                for char in value
            )
        ):
            raise XPostError(
                "invalid_request",
                "Drama replay actor is incomplete",
                400,
            )
        if not isinstance(expected_snapshots, list):
            raise XPostError(
                "invalid_request",
                "expected_snapshots must be a list",
                400,
            )
        expected_by_id = {}
        for raw in expected_snapshots:
            if not isinstance(raw, dict):
                raise XPostError(
                    "invalid_request",
                    "Replay snapshot must be an object",
                    400,
                )
            pool_item_id = _positive_int(
                raw.get("pool_item_id"),
                "pool_item_id",
            )
            if pool_item_id in expected_by_id:
                raise XPostError(
                    "invalid_request",
                    "Replay snapshots must be unique",
                    400,
                )
            expected_by_id[pool_item_id] = {
                "content_id": _drama_content_id(
                    raw.get("content_id")
                ),
                "status": str(raw.get("status", "") or "").strip(),
                "replay_generation": _positive_int(
                    raw.get("replay_generation"),
                    "replay_generation",
                ),
                "free_episode_count": _positive_int(
                    raw.get("free_episode_count"),
                    "free_episode_count",
                ),
                "published_episode_count": _nonnegative_int(
                    raw.get("published_episode_count"),
                    "published_episode_count",
                ),
                "next_sub_number": _positive_int(
                    raw.get("next_sub_number"),
                    "next_sub_number",
                ),
                "assigned_account_id": _positive_int(
                    raw.get("assigned_account_id"),
                    "assigned_account_id",
                ),
            }
        if set(expected_by_id) != set(pool_item_ids):
            raise XPostError(
                "invalid_request",
                "Replay snapshots do not match the selected drama rows",
                400,
            )

        timestamp = utc_now()
        placeholders = ",".join("?" for _item in pool_item_ids)
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            running = conn.execute(
                "SELECT id,status FROM x_post_schedule_run "
                "WHERE source_type='drama' "
                "AND status IN ('claimed','queued','running') "
                "ORDER BY id LIMIT 1"
            ).fetchone()
            if running:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_replay_run_in_progress",
                    "A drama schedule run is still active",
                    409,
                )
            unsettled = conn.execute(
                "SELECT q.id FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.source_type='drama' AND ("
                "q.status IN ('queued','waiting_relay','reserved','publishing') "
                "OR COALESCE(l.unknown_outcome,0)=1"
                ") ORDER BY q.id LIMIT 1"
            ).fetchone()
            if unsettled:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_replay_queue_in_progress",
                    "A drama queue is unsettled",
                    409,
                )
            rows = conn.execute(
                "SELECT * FROM x_post_drama_pool WHERE id IN (%s)"
                % placeholders,
                tuple(pool_item_ids),
            ).fetchall()
            rows_by_id = {int(row["id"]): row for row in rows}
            if set(rows_by_id) != set(pool_item_ids):
                conn.rollback()
                raise XPostError(
                    "x_post_drama_pool_item_not_found",
                    "A selected drama pool row does not exist",
                    404,
                )

            results = []
            for pool_item_id in pool_item_ids:
                row = rows_by_id[pool_item_id]
                expected = expected_by_id[pool_item_id]
                actual = {
                    "content_id": str(row["content_id"]),
                    "status": str(row["status"]),
                    "replay_generation": int(
                        row["replay_generation"]
                    ),
                    "free_episode_count": int(
                        row["free_episode_count"]
                    ),
                    "published_episode_count": int(
                        row["published_episode_count"]
                    ),
                    "next_sub_number": int(row["next_sub_number"]),
                    "assigned_account_id": int(
                        row["assigned_account_id"]
                    ),
                }
                if actual != expected:
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_replay_snapshot_conflict",
                        "Drama replay state changed after operator review",
                        409,
                    )
                if (
                    actual["published_episode_count"] <= 0
                    or actual["assigned_account_id"] <= 0
                    or str(row["status"]) not in {
                        "active",
                        "completed",
                    }
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_replay_not_eligible",
                        "Only confirmed previously published dramas can "
                        "start a replay generation",
                        409,
                    )
                queue_rows = conn.execute(
                    "SELECT q.id,q.status,l.status AS log_status,"
                    "q.episode_number,"
                    "COALESCE(l.unknown_outcome,0) AS unknown_outcome,"
                    "COALESCE(l.x_post_id,'') AS x_post_id,"
                    "COALESCE(l.x_post_url,'') AS x_post_url "
                    "FROM x_post_queue q "
                    "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                    "WHERE q.source_type='drama' "
                    "AND q.drama_pool_item_id=? "
                    "AND q.drama_replay_generation=? "
                    "ORDER BY q.episode_number,q.id",
                    (
                        pool_item_id,
                        actual["replay_generation"],
                    ),
                ).fetchall()
                if (
                    len(queue_rows)
                    != actual["published_episode_count"]
                    or [
                        int(queue["episode_number"])
                        for queue in queue_rows
                    ]
                    != list(
                        range(
                            1,
                            actual["published_episode_count"] + 1,
                        )
                    )
                    or actual["next_sub_number"]
                    != actual["published_episode_count"] + 1
                    or actual["published_episode_count"]
                    > actual["free_episode_count"]
                    or any(
                        str(queue["status"]) != "published"
                        or str(queue["log_status"] or "") != "published"
                        or int(queue["unknown_outcome"] or 0) != 0
                        or not str(queue["x_post_id"] or "")
                        or not str(queue["x_post_url"] or "")
                        for queue in queue_rows
                    )
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_replay_history_conflict",
                        "Drama replay requires complete confirmed history "
                        "with no failed or ambiguous queue",
                        409,
                    )
                to_generation = actual["replay_generation"] + 1
                results.append(
                    {
                        "pool_item_id": pool_item_id,
                        "content_id": str(row["content_id"]),
                        "from_generation": actual[
                            "replay_generation"
                        ],
                        "to_generation": to_generation,
                        "previous_published_episode_count": actual[
                            "published_episode_count"
                        ],
                        "previous_assigned_account_id": actual[
                            "assigned_account_id"
                        ],
                    }
                )
                if validate_only:
                    continue
                conn.execute(
                    "INSERT INTO x_post_drama_replay_audit("
                    "pool_item_id,content_id,from_generation,to_generation,"
                    "from_status,from_free_episode_count,"
                    "from_next_sub_number,"
                    "from_published_episode_count,"
                    "from_assigned_account_id,from_assigned_at,"
                    "from_assigned_source_queue_id,actor_user_id,"
                    "actor_name,reason,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        pool_item_id,
                        str(row["content_id"]),
                        actual["replay_generation"],
                        to_generation,
                        str(row["status"]),
                        actual["free_episode_count"],
                        actual["next_sub_number"],
                        actual["published_episode_count"],
                        actual["assigned_account_id"],
                        str(row["assigned_at"] or ""),
                        row["assigned_source_queue_id"],
                        actor_user_id,
                        actor_name,
                        reason,
                        timestamp,
                    ),
                )
                cursor = conn.execute(
                    "UPDATE x_post_drama_pool SET "
                    "replay_generation=?,status='pending',"
                    "next_sub_number=1,published_episode_count=0,"
                    "assigned_account_id=0,assigned_at='',"
                    "assigned_source_queue_id=NULL,completed_at='',"
                    "last_checked_at=?,last_error_code='',"
                    "last_error_message='',updated_at=? "
                    "WHERE id=? AND replay_generation=? "
                    "AND assigned_account_id=?",
                    (
                        to_generation,
                        timestamp,
                        timestamp,
                        pool_item_id,
                        actual["replay_generation"],
                        actual["assigned_account_id"],
                    ),
                )
                if cursor.rowcount != 1:
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_replay_snapshot_conflict",
                        "Drama replay state changed during reset",
                        409,
                    )
            if validate_only:
                conn.rollback()
            else:
                conn.commit()
        return {
            "items": results,
            "reset_count": 0 if validate_only else len(results),
            "validated_count": len(results),
            "validate_only": validate_only,
            "reason": reason,
        }

    @staticmethod
    def _manual_run_item(row):
        if not row:
            raise XPostError(
                "x_post_manual_run_not_found",
                "X手动发布任务不存在",
                404,
            )
        item = _row_dict(row)
        item["reuse_context"] = json.loads(item.pop("reuse_context_json", "{}"))
        item["trigger_source"] = _manual_trigger_source(
            item.get("trigger_source")
        )
        (
            item["publish_mode"],
            item["scheduled_at"],
            _scheduled_datetime,
        ) = _manual_publish_timing(
            item.get("publish_mode"),
            item.get("scheduled_at"),
            allow_seconds=int(item.get("copy_contract_version", 1)) == 2,
        )
        if str(item.get("scheduled_timezone") or "") != SCHEDULE_TIMEZONE:
            raise XPostError(
                "x_post_storage_conflict",
                "X手动发布任务时区无效",
                500,
            )
        item["scheduled_timezone"] = SCHEDULE_TIMEZONE
        item["account_ids"] = _schedule_account_ids(
            _json_array(item.pop("account_ids_json"), "account_ids"),
        )
        item["material_ids"] = _manual_material_ids(
            _json_array(item.pop("material_ids_json"), "material_ids"),
            allow_episode=int(item.get("copy_contract_version", 1)) == 2 and item["trigger_source"] == MANUAL_TRIGGER_SOURCE,
        )
        if int(item.get("copy_contract_version", 1)) == 2:
            from features.x_video_publish.templates import normalize_caption
            item["body_template"] = normalize_caption(item.get("body_template"))
        else:
            item["body_template"] = _normalize_post_template(
                item.get("body_template"),
                "material",
            )
        item["error_message"] = redact_text(item.get("error_message"), 500)
        return item

    def get_manual_run(
        self,
        run_id,
        trigger_source=MANUAL_TRIGGER_SOURCE,
    ):
        run_id = _positive_int(run_id, "run_id")
        trigger_source = _manual_trigger_source(trigger_source)
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT * FROM x_post_manual_run "
                "WHERE id=? AND trigger_source=?",
                (run_id, trigger_source),
            ).fetchone()
            queues = conn.execute(
                "SELECT q.id,q.manual_run_id,q.run_date,q.source_date,"
                "q.account_id,q.account_username,q.material_id,"
                "q.candidate_rank,q.status AS queue_status,"
                # The runner resumes from the queue state, while the log state
                # below supplies the no-retry marker.  A crash during media
                # upload or Post creation therefore remains ``publishing`` and
                # is stopped for review instead of becoming an unparseable
                # sidecar response or being published a second time.
                "q.status AS status,"
                "CASE WHEN l.status IN ('post_creating','repost_creating') "
                "OR COALESCE(l.unknown_outcome,0)=1 "
                "THEN 1 ELSE 0 END AS unknown_outcome,"
                "COALESCE(l.id,0) AS log_id,"
                "COALESCE(l.x_post_id,'') AS post_id,"
                "COALESCE(l.x_post_url,'') AS preview_url,"
                "COALESCE(l.error_code,'') AS error_code,"
                "COALESCE(l.error_message,'') AS error_message,"
                "q.created_at,q.updated_at "
                "FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.manual_run_id=? "
                "ORDER BY q.candidate_rank,q.id",
                (run_id,),
            ).fetchall()
            failures = conn.execute("SELECT account_id,material_id,error_code,error_message,created_at FROM x_post_manual_preflight_failure WHERE manual_run_id=? ORDER BY account_id", (run_id,)).fetchall()
            conn.commit()
        item = self._manual_run_item(row)
        item["preflight_failures"] = [dict(failure) for failure in failures]
        item["queues"] = []
        for queue in queues:
            queue_item = _row_dict(queue)
            queue_item["unknown_outcome"] = bool(
                queue_item["unknown_outcome"]
            )
            queue_item["error_message"] = redact_text(
                queue_item["error_message"],
                500,
            )
            item["queues"].append(queue_item)
        return item

    def create_manual_run(
        self,
        material_ids,
        account_ids,
        idempotency_key,
        actor=None,
        publish_mode="immediate",
        scheduled_at="",
        random_template_enabled=False,
    ):
        random_template_enabled = _random_template_enabled(random_template_enabled)
        material_ids = _manual_material_ids(material_ids)
        account_ids = _schedule_account_ids(account_ids)
        if len(material_ids) != len(account_ids):
            raise XPostError(
                "x_post_manual_scope_mismatch",
                "手动发布的素材数必须与目标账号数一致",
                400,
            )
        idempotency_key = _manual_idempotency_key(idempotency_key)
        publish_mode, scheduled_at, scheduled_datetime = _manual_publish_timing(
            publish_mode,
            scheduled_at,
        )
        actor = actor if isinstance(actor, dict) else {}
        actor_user_id = str(actor.get("user_id", "") or "").strip()[:255]
        actor_name = str(
            actor.get("name", "") or actor.get("email", "") or ""
        ).strip()[:255]
        if (
            not actor_user_id
            or not actor_name
            or any(ord(char) < 32 for char in actor_user_id + actor_name)
        ):
            raise XPostError(
                "invalid_request",
                "手动发布操作人无效",
                400,
            )
        timestamp = utc_now()
        current_datetime = datetime.fromisoformat(
            timestamp.replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        effective_datetime = scheduled_datetime or current_datetime
        run_date = effective_datetime.astimezone(BEIJING_TZ).strftime(
            "%Y-%m-%d"
        )
        source_date = (
            datetime.strptime(run_date, "%Y-%m-%d").date()
            - timedelta(days=1)
        ).isoformat()
        accounts_json = json.dumps(account_ids, separators=(",", ":"))
        materials_json = json.dumps(material_ids, separators=(",", ":"))
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM x_post_manual_run WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing:
                same = bool(
                    str(existing["trigger_source"])
                    == MANUAL_TRIGGER_SOURCE
                    and str(existing["publish_mode"]) == publish_mode
                    and str(existing["scheduled_at"]) == scheduled_at
                    and str(existing["scheduled_timezone"])
                    == SCHEDULE_TIMEZONE
                    and str(existing["run_date"]) == run_date
                    and str(existing["source_date"]) == source_date
                    and str(existing["account_ids_json"]) == accounts_json
                    and str(existing["material_ids_json"]) == materials_json
                    and bool(existing["random_template_enabled"]) == random_template_enabled
                    and str(existing["actor_user_id"]) == actor_user_id
                )
                if not same:
                    conn.rollback()
                    raise XPostError(
                        "x_post_idempotency_conflict",
                        "手动发布幂等键已对应其他任务",
                        409,
                    )
                run_id = int(existing["id"])
                conn.commit()
                result = self.get_manual_run(run_id)
                result["created"] = False
                return result

            if (
                publish_mode == "scheduled"
                and scheduled_datetime <= current_datetime
            ):
                conn.rollback()
                raise XPostError(
                    "invalid_request",
                    "定时发布时间必须晚于当前时间",
                    400,
                )

            placeholders = ",".join("?" for _item in material_ids)
            already_reserved = conn.execute(
                "SELECT material_key "
                "FROM x_post_manual_material_reservation "
                "WHERE state='active' AND material_key IN (%s) LIMIT 1"
                % placeholders,
                tuple(material_ids),
            ).fetchone()
            if already_reserved:
                conn.rollback()
                raise XPostError(
                    "x_post_manual_material_unavailable",
                    "所选素材已被其他待执行任务占用",
                    409,
                )
            config = conn.execute(
                "SELECT body_template FROM x_post_schedule_config "
                "WHERE source_type='material'",
            ).fetchone()
            if not config:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_not_found",
                    "素材发布文案设置不存在",
                    404,
                )
            body_template = _normalize_post_template(
                config["body_template"],
                "material",
            )
            try:
                cursor = conn.execute(
                    """INSERT INTO x_post_manual_run(idempotency_key,trigger_source,publish_mode,scheduled_at,scheduled_timezone,run_date,source_date,account_ids_json,material_ids_json,body_template,random_template_enabled,actor_user_id,actor_name,status,expected_count,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',?,?,?,2)""",
                    (
                        idempotency_key,
                        MANUAL_TRIGGER_SOURCE,
                        publish_mode,
                        scheduled_at,
                        SCHEDULE_TIMEZONE,
                        run_date,
                        source_date,
                        accounts_json,
                        materials_json,
                        body_template,
                        int(random_template_enabled),
                        actor_user_id,
                        actor_name,
                        len(account_ids),
                        timestamp,
                        timestamp,
                    ),
                )
                run_id = int(cursor.lastrowid)
                conn.execute("UPDATE x_post_manual_run SET actor_tenant_key=? WHERE id=?",
                             (str(actor.get("tenant_key") or "").strip()[:255], run_id))
                for material_key in material_ids:
                    conn.execute(
                        "INSERT INTO x_post_manual_material_reservation("
                        "manual_run_id,material_key,state,release_reason,"
                        "created_at,updated_at) VALUES(?,?,'active','',?,?)",
                        (run_id, material_key, timestamp, timestamp),
                    )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                if "x_post_manual_material_reservation" in str(exc):
                    raise XPostError(
                        "x_post_manual_material_unavailable",
                        "所选素材已被其他待执行任务占用",
                        409,
                    ) from exc
                raise XPostError(
                    "x_post_storage_conflict",
                    "手动发布任务唯一约束冲突",
                    409,
                ) from exc
            conn.commit()
        result = self.get_manual_run(run_id)
        result["created"] = True
        return result

    def create_auto_template_run(
        self,
        material_id,
        account_id,
        external_task_key,
        template_ref,
        template_version,
        body_template,
        actor=None,
        random_template_enabled=False,
        duration_policy_version=2,
        schedule_policy="",
        planned_publish_at_utc="",
        reuse_context=None,
    ):
        reuse_context = dict(reuse_context or {})
        duration_policy_version = duration_policy.version({"duration_policy_version": duration_policy_version})
        random_template_enabled = _random_template_enabled(random_template_enabled)
        material_ids = _manual_material_ids([material_id])
        account_ids = _schedule_account_ids([account_id])
        external_task_key = _auto_provenance_token(
            external_task_key,
            "external_task_key",
        )
        template_ref = _auto_provenance_token(
            template_ref,
            "template_ref",
        )
        template_version = _positive_int(
            template_version,
            "template_version",
        )
        body_template = _normalize_post_template(
            body_template,
            "material",
        )
        body_template_sha256 = hashlib.sha256(
            body_template.encode("utf-8")
        ).hexdigest()
        actor = actor if isinstance(actor, dict) else {}
        actor_user_id = str(actor.get("user_id", "") or "").strip()[:255]
        actor_name = str(
            actor.get("name", "") or actor.get("email", "") or ""
        ).strip()[:255]
        if (
            not actor_user_id
            or not actor_name
            or any(ord(char) < 32 for char in actor_user_id + actor_name)
        ):
            raise XPostError(
                "invalid_request",
                "auto template actor invalid",
                400,
            )
        run_date = _beijing_today()
        source_date = (
            datetime.strptime(run_date, "%Y-%m-%d").date()
            - timedelta(days=1)
        ).isoformat()
        timestamp = utc_now()
        if schedule_policy:
            if schedule_policy != target_random.POLICY:
                raise XPostError("invalid_request", "unknown schedule policy", 400)
            try:
                planned = datetime.fromisoformat(str(planned_publish_at_utc).replace("Z", "+00:00"))
                if planned.tzinfo is None:
                    raise ValueError("timezone required")
                planned_publish_at_utc = planned.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except (TypeError, ValueError):
                raise XPostError("invalid_request", "planned publication time is invalid", 400) from None
        accounts_json = json.dumps(account_ids, separators=(",", ":"))
        materials_json = json.dumps(material_ids, separators=(",", ":"))
        idempotency_key = "xpost:auto-template:v1:%s" % hashlib.sha256(
            external_task_key.encode("utf-8")
        ).hexdigest()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM x_post_manual_run "
                "WHERE external_task_key=?",
                (external_task_key,),
            ).fetchone()
            if existing:
                same = bool(
                    str(existing["trigger_source"])
                    == AUTO_TEMPLATE_TRIGGER_SOURCE
                    and str(existing["idempotency_key"]) == idempotency_key
                    and str(existing["account_ids_json"]) == accounts_json
                    and str(existing["material_ids_json"]) == materials_json
                    and str(existing["template_ref"]) == template_ref
                    and int(existing["template_version"])
                    == template_version
                    and str(existing["body_template"])
                    == body_template
                    and str(existing["body_template_sha256"])
                    == body_template_sha256
                    and bool(existing["random_template_enabled"]) == random_template_enabled
                    and str(existing["actor_user_id"]) == actor_user_id
                    and str(existing["schedule_policy"]) == schedule_policy
                    and str(existing["planned_publish_at_utc"]) == planned_publish_at_utc
                    and json.loads(existing["reuse_context_json"] or "{}") == reuse_context
                )
                if not same:
                    conn.rollback()
                    raise XPostError(
                        "x_post_auto_template_idempotency_conflict",
                        "auto template task key already identifies another run",
                        409,
                    )
                run_id = int(existing["id"])
                conn.commit()
                result = self.get_manual_run(
                    run_id,
                    AUTO_TEMPLATE_TRIGGER_SOURCE,
                )
                result["created"] = False
                return result

            idempotency_conflict = conn.execute(
                "SELECT 1 FROM x_post_manual_run WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if idempotency_conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_auto_template_idempotency_conflict",
                    "auto template task key hash conflicts with another run",
                    409,
                )

            material_key = material_ids[0]
            in_pool = conn.execute(
                "SELECT 1 FROM x_post_material_pool "
                "WHERE material_key=? LIMIT 1",
                (material_key,),
            ).fetchone()
            already_used = conn.execute(
                "SELECT 1 FROM x_post_queue "
                "WHERE material_key=? LIMIT 1",
                (material_key,),
            ).fetchone()
            already_reserved = conn.execute(
                "SELECT 1 FROM x_post_manual_material_reservation "
                "WHERE material_key=? AND state='active' LIMIT 1",
                (material_key,),
            ).fetchone()
            if reuse_context:
                from features.x_material_effects.reuse import local_conflict
                in_pool = local_conflict(conn, material_key, account_ids[0])
                already_used = False
            if in_pool or already_used or already_reserved:
                conn.rollback()
                raise XPostError(
                    "x_post_auto_template_material_unavailable",
                    "selected material is already reserved by the X ledger or pool",
                    409,
                )
            try:
                cursor = conn.execute(
                    "INSERT INTO x_post_manual_run("
                    "idempotency_key,trigger_source,external_task_key,"
                    "template_ref,template_version,body_template_sha256,"
                    "run_date,source_date,account_ids_json,material_ids_json,"
                    "body_template,random_template_enabled,actor_user_id,actor_name,status,"
                    "expected_count,created_at,updated_at,duration_policy_version,schedule_policy,planned_publish_at_utc,reuse_context_json"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',1,?,?,?,?,?,?)",
                    (
                        idempotency_key,
                        AUTO_TEMPLATE_TRIGGER_SOURCE,
                        external_task_key,
                        template_ref,
                        template_version,
                        body_template_sha256,
                        run_date,
                        source_date,
                        accounts_json,
                        materials_json,
                        body_template,
                        int(random_template_enabled),
                        actor_user_id,
                        actor_name,
                        timestamp,
                        timestamp,
                        duration_policy_version,
                        schedule_policy,
                        planned_publish_at_utc,
                        json.dumps(reuse_context, sort_keys=True),
                    ),
                )
                run_id = int(cursor.lastrowid)
                conn.execute(
                    "INSERT INTO x_post_manual_material_reservation("
                    "manual_run_id,material_key,state,release_reason,"
                    "created_at,updated_at) VALUES(?,?,'active','',?,?)",
                    (run_id, material_key, timestamp, timestamp),
                )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                if "x_post_manual_material_reservation" in str(exc):
                    raise XPostError(
                        "x_post_auto_template_material_unavailable",
                        "selected material is reserved by another X task",
                        409,
                    ) from exc
                raise XPostError(
                    "x_post_storage_conflict",
                    "auto template run unique constraint conflict",
                    409,
                ) from exc
            conn.commit()
        result = self.get_manual_run(
            run_id,
            AUTO_TEMPLATE_TRIGGER_SOURCE,
        )
        result["created"] = True
        return result

    def claim_manual_run(
        self,
        trigger_source=MANUAL_TRIGGER_SOURCE,
    ):
        trigger_source = _manual_trigger_source(trigger_source)
        timestamp = utc_now()
        from features.pipeline_dispatch.x_planning import enabled as dispatch_enabled, cutoff as dispatch_cutoff
        planning_sql, planning_values = "", []
        boundary = None
        if dispatch_enabled():
            planning_sql = " AND NOT EXISTS (SELECT 1 FROM x_post_queue pq WHERE pq.manual_run_id=x_post_manual_run.id) "
            boundary = dispatch_cutoff()
            if boundary:
                boundary = boundary.isoformat(timespec="seconds").replace("+00:00", "Z")
                planning_sql += " AND (created_at>? OR (publish_mode='scheduled' AND scheduled_at>?)) "
                planning_values = [boundary, boundary]
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if boundary:
                from features.pipeline_dispatch.x_manual_recovery import authorized_run_ids
                authorized = authorized_run_ids(conn)
                if authorized:
                    # A scoped audit bypasses only the deployment date cutoff.
                    # Queue ownership, future scheduling and unknown holds still
                    # use the same canonical claim conditions below.
                    planning_sql = planning_sql.replace(
                        "(created_at>? OR (publish_mode='scheduled' AND scheduled_at>?))",
                        "(created_at>? OR (publish_mode='scheduled' AND scheduled_at>?) "
                        "OR id IN (%s))" % ",".join("?" for _ in authorized),
                    )
                    planning_values.extend(authorized)
            row = conn.execute(
                "SELECT * FROM x_post_manual_run "
                "WHERE trigger_source=? "
                "AND (status IN ('queued','running') OR (status='needs_review' AND "
                + _independent_queued_sql("x_post_manual_run.id", "manual_run_id") + ")) "
                "AND (status='running' OR publish_mode='immediate' "
                "OR (publish_mode='scheduled' AND scheduled_at<>'' "
                "AND scheduled_at<=?)) "
                + planning_sql +
                "ORDER BY CASE WHEN status='running' THEN 0 ELSE 1 END,"
                "CASE WHEN publish_mode='scheduled' THEN scheduled_at "
                "ELSE created_at END,created_at,id LIMIT 1",
                (trigger_source, timestamp, *planning_values),
            ).fetchone()
            if not row:
                conn.commit()
                return {"found": False, "run": None}
            run_id = int(row["id"])
            if str(row["status"]) == "running":
                interrupted = conn.execute(
                    "SELECT q.id,COALESCE(l.status,'') AS log_status,"
                    "COALESCE(l.unknown_outcome,0) AS unknown_outcome "
                    "FROM x_post_queue q "
                    "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                    "WHERE q.manual_run_id=? AND q.status='publishing' "
                    "ORDER BY q.candidate_rank,q.id LIMIT 1",
                    (run_id,),
                ).fetchone()
                if interrupted:
                    unknown = bool(interrupted["unknown_outcome"]) or str(
                        interrupted["log_status"]
                    ) in {"post_creating", "repost_creating"}
                    status = "needs_review" if unknown else "stopped"
                    code = (
                        "x_post_unknown_outcome"
                        if unknown
                        else (
                            "x_post_auto_template_interrupted"
                            if trigger_source
                            == AUTO_TEMPLATE_TRIGGER_SOURCE
                            else "x_post_manual_interrupted"
                        )
                    )
                    message = (
                        "An X Post creation was interrupted and requires review"
                        if unknown
                        else "An X publish was interrupted before a confirmed Post result"
                    )
                    conn.execute(
                        "UPDATE x_post_manual_run SET status=?,"
                        "unknown_count=CASE WHEN ?=1 AND unknown_count<1 "
                        "THEN 1 ELSE unknown_count END,error_code=?,"
                        "error_message=?,finished_at=?,updated_at=? "
                        "WHERE id=? AND status='running'",
                        (
                            status,
                            1 if unknown else 0,
                            code,
                            message,
                            timestamp,
                            timestamp,
                            run_id,
                        ),
                    )
                    conn.commit()
                    return {
                        "found": True,
                        "run": self.get_manual_run(
                            run_id,
                            trigger_source,
                        ),
                    }
            if str(row["status"]) == "queued":
                cursor = conn.execute(
                    "UPDATE x_post_manual_run SET status='running',"
                    "started_at=CASE WHEN started_at='' THEN ? ELSE started_at END,"
                    "updated_at=? WHERE id=? AND status='queued'",
                    (timestamp, timestamp, run_id),
                )
                if int(cursor.rowcount or 0) != 1:
                    conn.rollback()
                    raise XPostError(
                        "x_post_storage_conflict",
                        "手动发布任务领取冲突",
                        409,
                    )
            conn.commit()
        return {
            "found": True,
            "run": self.get_manual_run(run_id, trigger_source),
        }

    def recover_auto_template_run(self, run_id):
        """Terminalize one stranded auto publish without selecting another run.

        The caller must separately prove that the account's in-process publish
        lock is free.  This transaction then rechecks the exact canonical run
        and installs a durable no-republish fence for a still-active exact
        queue, including the pre-request ``queued`` and log ``reserved``
        windows.  It never republishes or claims a different task.
        """
        run_id = _positive_int(run_id, "run_id")
        timestamp = utc_now()
        recovered = False
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM x_post_manual_run "
                "WHERE id=? AND trigger_source=?",
                (run_id, AUTO_TEMPLATE_TRIGGER_SOURCE),
            ).fetchone()
            if not row:
                conn.rollback()
                raise XPostError(
                    "x_post_manual_run_not_found",
                    "X auto template run does not exist",
                    404,
                )
            queue_rows = conn.execute(
                "SELECT q.*,l.id AS log_id,COALESCE(l.status,'') AS log_status,"
                "COALESCE(l.unknown_outcome,0) AS log_unknown_outcome "
                "FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.manual_run_id=? ORDER BY q.candidate_rank,q.id LIMIT 2",
                (run_id,),
            ).fetchall()
            if len(queue_rows) > 1:
                conn.rollback()
                raise XPostError(
                    "x_post_storage_conflict",
                    "auto template run has multiple queues",
                    500,
                )
            if str(row["status"]) in {"queued", "running"} and queue_rows:
                queue = queue_rows[0]
                log_status = str(queue["log_status"] or "")
                unknown = bool(queue["log_unknown_outcome"]) or (
                    log_status in {"post_creating", "repost_creating"}
                )
                if unknown:
                    cursor = conn.execute(
                        "UPDATE x_post_manual_run SET status='needs_review',"
                        "unknown_count=CASE WHEN unknown_count<1 THEN 1 "
                        "ELSE unknown_count END,error_code='x_post_unknown_outcome',"
                        "error_message=?,finished_at=?,updated_at=? "
                        "WHERE id=? AND trigger_source=? "
                        "AND status IN ('queued','running')",
                        (
                            "An X Post creation was interrupted and requires review",
                            timestamp,
                            timestamp,
                            run_id,
                            AUTO_TEMPLATE_TRIGGER_SOURCE,
                        ),
                    )
                    recovered = int(cursor.rowcount or 0) == 1
                elif str(queue["status"] or "") == "published" or (
                    log_status == "published"
                ):
                    # A confirmed Post is authoritative. Its normal completion
                    # transaction also synchronizes the parent run; recovery
                    # must never replace it with a failure fence.
                    pass
                elif str(queue["status"] or "") not in {
                    "queued",
                    "reserved",
                    "publishing",
                    "failed",
                }:
                    conn.rollback()
                    raise XPostError(
                        "x_post_storage_conflict",
                        "auto template queue recovery state is invalid",
                        500,
                    )
                else:
                    code = "x_post_auto_template_interrupted"
                    message = (
                        "An X publish was interrupted before a confirmed Post result"
                    )
                    log_id = int(queue["log_id"] or 0)
                    if log_id:
                        conn.execute(
                            "UPDATE x_post_publish_log SET status='failed',"
                            "error_code=?,error_message=?,unknown_outcome=0,"
                            "updated_at=? WHERE id=? "
                            "AND status IN ('reserved','media_uploading','failed')",
                            (code, message, timestamp, log_id),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO x_post_publish_log("
                            "queue_id,account_id,status,error_code,error_message,"
                            "unknown_outcome,created_at,updated_at"
                            ") VALUES(?,?,'failed',?,?,0,?,?)",
                            (
                                int(queue["id"]),
                                int(queue["account_id"]),
                                code,
                                message,
                                timestamp,
                                timestamp,
                            ),
                        )
                    conn.execute(
                        "UPDATE x_post_queue SET status='failed',updated_at=? "
                        "WHERE id=? AND status IN ('queued','reserved','publishing','failed')",
                        (timestamp, int(queue["id"])),
                    )
                    cursor = conn.execute(
                        "UPDATE x_post_manual_run SET status='stopped',"
                        "queued_count=1,published_count=0,failed_count=1,"
                        "unknown_count=0,error_code=?,error_message=?,"
                        "finished_at=?,updated_at=? WHERE id=? AND trigger_source=? "
                        "AND status IN ('queued','running')",
                        (
                            code,
                            message,
                            timestamp,
                            timestamp,
                            run_id,
                            AUTO_TEMPLATE_TRIGGER_SOURCE,
                        ),
                    )
                    recovered = int(cursor.rowcount or 0) == 1
            conn.commit()
        return {
            "recovered": recovered,
            "run": self.get_manual_run(
                run_id,
                AUTO_TEMPLATE_TRIGGER_SOURCE,
            ),
        }

    def assert_auto_template_publishable(self, queue_id, log_id):
        """Recheck the auto recovery fence while the account lock is held."""
        queue_id = _positive_int(queue_id, "queue_id")
        log_id = _positive_int(log_id, "log_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT q.id,q.status AS queue_status,q.manual_run_id,"
                "mr.trigger_source,mr.status AS run_status,l.id AS log_id,"
                "l.status AS log_status,COALESCE(l.unknown_outcome,0) "
                "AS unknown_outcome FROM x_post_queue q "
                "JOIN x_post_manual_run mr ON mr.id=q.manual_run_id "
                "JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.id=? AND l.id=?",
                (queue_id, log_id),
            ).fetchone()
        if (
            not row
            or str(row["trigger_source"]) != AUTO_TEMPLATE_TRIGGER_SOURCE
            or str(row["run_status"]) != "running"
            or str(row["queue_status"]) not in {"queued", "reserved"}
            or str(row["log_status"]) != "reserved"
            or bool(row["unknown_outcome"])
        ):
            raise XPostError(
                "x_post_auto_template_recovery_fenced",
                "auto template publish was stopped by canonical recovery",
                409,
            )
        return True

    def active_manual_account_ids(self):
        with contextlib.closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT account_ids_json FROM x_post_manual_run "
                "WHERE status IN ('queued','running') ORDER BY id"
            ).fetchall()
        result = []
        seen = set()
        for row in rows:
            for account_id in _schedule_account_ids(
                _json_array(row["account_ids_json"], "account_ids")
            ):
                if account_id not in seen:
                    seen.add(account_id)
                    result.append(account_id)
        return result

    def record_manual_failure(
        self,
        run_id,
        error_code,
        error_message,
        trigger_source=MANUAL_TRIGGER_SOURCE,
    ):
        run_id = _positive_int(run_id, "run_id")
        trigger_source = _manual_trigger_source(trigger_source)
        try:
            code = _clean_token(
                error_code
                or (
                    "x_post_auto_template_preflight_failed"
                    if trigger_source == AUTO_TEMPLATE_TRIGGER_SOURCE
                    else "x_post_manual_preflight_failed"
                ),
                "error code",
                64,
            )
        except ValueError:
            raise XPostError("invalid_request", "error_code无效", 400) from None
        message = redact_text(
            error_message or "X手动发布预检失败",
            500,
        )
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM x_post_manual_run "
                "WHERE id=? AND trigger_source=?",
                (run_id, trigger_source),
            ).fetchone()
            if not row:
                conn.rollback()
                raise XPostError(
                    "x_post_manual_run_not_found",
                    "X手动发布任务不存在",
                    404,
                )
            queue_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_post_queue WHERE manual_run_id=?",
                    (run_id,),
                ).fetchone()[0]
            )
            if queue_count:
                conn.rollback()
                raise XPostError(
                    "x_post_manual_plan_exists",
                    "手动发布任务已生成队列，不能记录为预检失败",
                    409,
                )
            if str(row["status"]) == "failed_preflight":
                conn.commit()
                result = self.get_manual_run(run_id, trigger_source)
                result["recorded"] = False
                return result
            if str(row["status"]) not in {"queued", "running"}:
                conn.rollback()
                raise XPostError(
                    "x_post_manual_run_terminal",
                    "手动发布任务已结束",
                    409,
                )
            from features.x_video_publish.core import personal_task, settle_personal_reservations
            if personal_task(conn, run_id) is None:
                conn.execute(
                    "UPDATE x_post_manual_material_reservation "
                    "SET state='released',release_reason=?,updated_at=? "
                    "WHERE manual_run_id=? AND state='active'",
                    (code, timestamp, run_id),
                )
            conn.execute(
                "UPDATE x_post_manual_run SET status='failed_preflight',"
                "queued_count=0,published_count=0,failed_count=0,"
                "unknown_count=0,error_code=?,error_message=?,"
                "finished_at=?,updated_at=? WHERE id=?",
                (code, message, timestamp, timestamp, run_id),
            )
            settle_personal_reservations(conn, run_id, timestamp)
            conn.commit()
        result = self.get_manual_run(run_id, trigger_source)
        result["recorded"] = True
        return result

    def create_manual_plan(
        self,
        run_id,
        candidates,
        trigger_source=MANUAL_TRIGGER_SOURCE,
        preflight_failures=None,
    ):
        run_id = _positive_int(run_id, "run_id")
        trigger_source = _manual_trigger_source(trigger_source)
        if not isinstance(candidates, list):
            raise XPostError("invalid_request", "candidates必须是数组", 400)
        frozen = self.get_manual_run(run_id, trigger_source)
        reuse_context = frozen.get('reuse_context') or {}
        if reuse_context:
            from features.x_material_effects.reuse import client
            client('execution', **reuse_context, account_id=str(frozen['account_ids'][0]),
                material_id=str(frozen['material_ids'][0]), external_task_key=frozen['external_task_key'])
        personal = None
        if int(frozen.get("copy_contract_version", 1)) == 2:
            from features.x_video_publish.core import personal_task, personal_batch_held
            with contextlib.closing(_connect(self.db_path)) as personal_conn:
                personal = personal_task(personal_conn, run_id)
                if personal is None or personal_batch_held(personal_conn, personal["batch_id"], personal["account_id"], run_id=run_id):
                    raise XPostError("x_post_unknown_outcome", "个人发布批次不存在或已暂停", 409, True)
        account_ids = list(frozen["account_ids"])
        material_ids = list(frozen["material_ids"])
        if trigger_source == AUTO_TEMPLATE_TRIGGER_SOURCE and (
            len(account_ids) != 1
            or len(material_ids) != 1
            or len(candidates) != 1
        ):
            raise XPostError(
                "x_post_auto_template_scope_mismatch",
                "auto template execution requires exactly one account and material",
                409,
            )
        partial = preflight_failures is not None
        failures = []
        if partial:
            if trigger_source != MANUAL_TRIGGER_SOURCE:
                raise XPostError("invalid_request", "Only manual batches accept partial preflight", 400)
            from features.x_posts.manual_preflight import validate_partition
            failures = validate_partition(account_ids, material_ids, candidates, preflight_failures)
        elif len(candidates) != len(account_ids):
            raise XPostError("x_post_manual_candidate_shortage", "手动发布候选数量与冻结账号数量不一致", 409)
        prepared = []
        seen_materials = set()
        for index, candidate in enumerate(candidates, 1):
            if partial:
                index = account_ids.index(candidate["account_id"]) + 1
            if not isinstance(candidate, dict):
                raise XPostError("invalid_request", "candidate必须是对象", 400)
            payload = dict(candidate)
            payload.update(
                {
                    "source_type": "material",
                    "body_template": frozen["body_template"],
                    "random_template_enabled": frozen["random_template_enabled"],
                    "manual_run_id": run_id,
                }
            )
            if personal is not None:
                payload["account_drama_language"] = personal["drama_language"]
                from features.x_video_publish.templates import render_caption
                snapshot = json.loads(personal["source_snapshot_json"])
                from features.x_video_publish.core import validate_episode_snapshot
                validate_episode_snapshot(personal["material_id"], payload, snapshot)
                frozen_copy = render_caption(
                    personal["caption"], snapshot.get("drama_name"),
                    snapshot.get("drama_description", snapshot.get("description")),
                    "https://preview.invalid/0.html",
                )
                current_copy = render_caption(
                    personal["caption"], payload.get("drama_name"),
                    payload.get("description"), "https://preview.invalid/0.html",
                )
                if frozen_copy != current_copy or (
                    snapshot.get("content_id") is not None
                    and str(snapshot["content_id"]) != str(payload.get("content_id") or "")
                ):
                    raise XPostError("x_video_material_changed", "素材归属或文案数据已变更，请重新核对发布", 409)
            values = self._queue_payload(
                payload,
                run_date=frozen["run_date"],
                candidate_rank=index,
                require_compliance=True,
                duration_policy_version=duration_policy.version(frozen),
                copy_contract_version=int(frozen.get("copy_contract_version", 1)),
                allow_free_episode=personal is not None,
                allow_deferred_media=os.environ.get("PIPELINE_X_DISPATCH_ENABLED") == "1",
            )
            if (
                trigger_source == AUTO_TEMPLATE_TRIGGER_SOURCE
                and not (os.environ.get("PIPELINE_X_DISPATCH_ENABLED") == "1" and values["media_validation_mode"] == MEDIA_VALIDATION_DEFERRED)
                and (
                    float(values["preflight_duration"]) <= 0
                    or float(values["preflight_duration"])
                    > AUTO_TEMPLATE_MAX_DURATION_SECONDS
                )
            ):
                raise XPostError(
                    "x_post_auto_template_duration_exceeded",
                    "automatic X material exceeds the supported upload duration",
                    409,
                )
            if values["source_date"] != frozen["source_date"]:
                raise XPostError(
                    "x_post_manual_source_mismatch",
                    "手动发布候选来源日期与冻结任务不一致",
                    409,
                )
            if values["account_id"] != account_ids[index - 1]:
                raise XPostError(
                    "x_post_manual_account_mismatch",
                    "手动发布候选账号顺序与冻结任务不一致",
                    409,
                )
            if values["pool_item_id"] is not None:
                raise XPostError(
                    "x_post_manual_pool_forbidden",
                    "手动发布候选不能绑定素材池记录",
                    409,
                )
            if values["material_key"] in seen_materials:
                raise XPostError(
                    "invalid_request",
                    "手动发布候选素材不能重复",
                    400,
                )
            seen_materials.add(values["material_key"])
            values["idempotency_key"] = "xpost:%s:v1:%s:%s" % (
                (
                    "auto-template"
                    if trigger_source == AUTO_TEMPLATE_TRIGGER_SOURCE
                    else "manual"
                ),
                run_id,
                values["account_id"],
            )
            prepared.append(values)
        if seen_materials | {failure["material_id"] for failure in failures} != set(material_ids):
            raise XPostError(
                "x_post_manual_material_mismatch",
                "手动发布候选素材与冻结任务不一致",
                409,
            )

        timestamp = utc_now()
        columns = ("idempotency_key",) + QUEUE_LEDGER_FIELDS + QUEUE_FIELDS
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM x_post_manual_run "
                "WHERE id=? AND trigger_source=?",
                (run_id, trigger_source),
            ).fetchone()
            if personal is not None:
                from features.x_video_publish.core import personal_batch_held
                if personal_batch_held(conn, personal["batch_id"], personal["account_id"], run_id=run_id):
                    raise XPostError("x_post_unknown_outcome", "个人发布批次已暂停", 409, True)
            if not run:
                conn.rollback()
                raise XPostError(
                    "x_post_manual_run_not_found",
                    "X手动发布任务不存在",
                    404,
                )
            stored_accounts = _schedule_account_ids(
                _json_array(run["account_ids_json"], "account_ids")
            )
            stored_materials = _manual_material_ids(
                _json_array(run["material_ids_json"], "material_ids"),
                allow_episode=personal is not None,
            )
            if stored_accounts != account_ids or stored_materials != material_ids:
                conn.rollback()
                raise XPostError(
                    "x_post_storage_conflict",
                    "手动发布冻结任务在建队列前发生变化",
                    500,
                )
            existing_queues = conn.execute(
                "SELECT * FROM x_post_queue WHERE manual_run_id=? "
                "ORDER BY candidate_rank,id",
                (run_id,),
            ).fetchall()
            if existing_queues:
                expected = [
                    (values["account_id"], values["material_key"])
                    for values in prepared
                ]
                actual = [
                    (int(row["account_id"]), str(row["material_key"]))
                    for row in existing_queues
                ]
                if actual != expected:
                    conn.rollback()
                    raise XPostError(
                        "x_post_manual_plan_exists",
                        "手动发布任务已存在不同的冻结队列",
                        409,
                    )
                conn.commit()
                result = self.get_manual_run(run_id, trigger_source)
                result["created"] = False
                return result
            reservation_rows = conn.execute(
                "SELECT material_key,state "
                "FROM x_post_manual_material_reservation "
                "WHERE manual_run_id=? ORDER BY material_key",
                (run_id,),
            ).fetchall()
            recovered_reservation_admission = None
            if reservation_rows and (
                {str(item["material_key"]) for item in reservation_rows}
                != set(material_ids)
                or any(str(item["state"]) != "active" for item in reservation_rows)
            ):
                from features.x_video_publish.recovery_1389 import validate_admission
                recovered_reservation_admission = validate_admission(conn, run_id, prepared, failures)
                if recovered_reservation_admission is None:
                    conn.rollback()
                    raise XPostError(
                        "x_post_storage_conflict",
                        "手动发布素材占用状态与冻结任务不一致",
                        500,
                    )
            if str(run["status"]) not in {"queued", "running"}:
                conn.rollback()
                raise XPostError(
                    "x_post_manual_run_terminal",
                    "手动发布任务已结束，不能再生成队列",
                    409,
                )

            if reuse_context:
                from features.x_material_effects.reuse import local_conflict
                if local_conflict(conn, material_ids[0], account_ids[0]):
                    raise XPostError('x_post_auto_template_material_unavailable', '素材已被同账号使用或在途任务占用', 409)
            if trigger_source == AUTO_TEMPLATE_TRIGGER_SOURCE and not json.loads(run['reuse_context_json'] or '{}'):
                material_placeholders = ",".join("?" for _item in material_ids)
                if conn.execute(
                    "SELECT 1 FROM x_post_material_pool "
                    "WHERE material_key IN (%s) LIMIT 1"
                    % material_placeholders,
                    tuple(material_ids),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_auto_template_material_unavailable",
                        "selected material is already reserved by the X pool",
                        409,
                    )
                if conn.execute(
                    "SELECT 1 FROM x_post_queue "
                    "WHERE material_key IN (%s) LIMIT 1"
                    % material_placeholders,
                    tuple(material_ids),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_material_already_used",
                        "selected material is already used by another X queue",
                        409,
                    )
            pair_predicate = " OR ".join("(q.account_id=? AND q.material_key=?)" for _item in prepared) or "0"
            pair_values = tuple(value for item in prepared for value in (item["account_id"], item["material_key"]))
            if conn.execute(
                "SELECT 1 FROM x_post_publish_log l "
                "JOIN x_post_queue q ON q.id=l.queue_id "
                "WHERE (%s) "
                "AND (COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('post_creating','repost_creating')) LIMIT 1"
                % pair_predicate,
                pair_values,
            ).fetchone():
                conn.rollback()
                raise XPostError(
                    "x_post_unknown_outcome",
                    "该账号与素材已有待核对发布结果，禁止重复提交",
                    409,
                    True,
                )
            conn.execute(
                "UPDATE x_post_manual_run SET status='running',"
                "queued_count=?,published_count=0,failed_count=?,"
                "unknown_count=0,error_code='',error_message=?,"
                "started_at=CASE WHEN started_at='' THEN ? ELSE started_at END,"
                "finished_at='',updated_at=? WHERE id=?",
                (len(prepared), len(failures), "；".join("账号%s：%s" % (f["account_id"], f["error_message"] or f["error_code"]) for f in failures)[:500], timestamp, timestamp, run_id),
            )
            for failure in failures:
                conn.execute("INSERT INTO x_post_manual_preflight_failure(manual_run_id,account_id,material_id,error_code,error_message,created_at) VALUES(?,?,?,?,?,?)",
                             (run_id, failure["account_id"], failure["material_id"], failure["error_code"], failure["error_message"], timestamp))
            if not prepared:
                conn.execute("UPDATE x_post_manual_run SET status='failed_preflight',error_code=?,finished_at=? WHERE id=?",
                             (failures[0]["error_code"], timestamp, run_id))
            placeholders = ",".join("?" for _field in columns)
            try:
                for values in prepared:
                    conn.execute(
                        "INSERT INTO x_post_queue("
                        + ",".join(columns)
                        + ",status,created_at,updated_at) VALUES("
                        + placeholders
                        + ",'queued',?,?)",
                        tuple(values[field] for field in columns)
                        + (timestamp, timestamp),
                    )
                if reservation_rows and personal is None:
                    consumed = conn.execute(
                        "UPDATE x_post_manual_material_reservation "
                        "SET state=CASE WHEN material_key IN (SELECT material_key FROM x_post_queue WHERE manual_run_id=?) THEN 'consumed' ELSE 'released' END,"
                        "release_reason=CASE WHEN material_key IN (SELECT material_key FROM x_post_queue WHERE manual_run_id=?) THEN '' ELSE 'manual_item_preflight_failed' END,updated_at=? "
                        "WHERE manual_run_id=? AND state='active'",
                        (run_id, run_id, timestamp, run_id),
                    )
                    if int(consumed.rowcount or 0) != len(material_ids):
                        raise sqlite3.IntegrityError(
                            "x_post_manual_material_reservation consume mismatch"
                        )
                if personal is not None:
                    from features.x_video_publish.core import settle_personal_reservations
                    settle_personal_reservations(conn, run_id, timestamp)
                if recovered_reservation_admission is not None:
                    from features.x_video_publish.recovery_1389 import consume
                    consume(conn, recovered_reservation_admission, timestamp)
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError(
                    "x_post_storage_conflict",
                    "手动发布原子建队列唯一约束冲突",
                    409,
                ) from exc
            conn.commit()
        result = self.get_manual_run(run_id, trigger_source)
        result["created"] = True
        return result

    def get_schedule_run(self, run_id):
        run_id = _positive_int(run_id, "run_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT * FROM x_post_schedule_run WHERE id=?",
                (run_id,),
            ).fetchone()
        if not row:
            raise XPostError(
                "x_post_schedule_run_not_found",
                "X定时发布批次不存在",
                404,
            )
        item = _row_dict(row)
        item["account_ids"] = _schedule_account_ids(
            _json_array(item.pop("account_ids_json"), "account_ids"),
            allow_empty=True,
        )
        item["body_template"] = _normalize_post_template(
            item.get("body_template"),
            item["source_type"],
        )
        return item

    def query_schedule_plan(self, source_type, run_date, publish_time):
        source_type = _schedule_source_type(source_type)
        run_date = _date_value(run_date, "run_date")
        publish_time = _schedule_publish_time(publish_time)
        run_fields = (
            "schedule_policy",
            "planned_publish_at_utc",
            "duration_policy_version",
            "id",
            "slot_key",
            "source_type",
            "run_date",
            "publish_time",
            "timezone",
            "config_version",
            "account_ids_json",
            "schedule_mode",
            "body_template",
            "random_template_enabled",
            "status",
            "expected_count",
            "queued_count",
            "published_count",
            "failed_count",
            "unknown_count",
            "error_code",
            "error_message",
            "started_at",
            "finished_at",
            "plan_attempted_at",
            "material_pool_snapshot_max_id",
            "created_at",
            "updated_at",
        )
        queue_fields = (
            "duration_policy_version",
            "id",
            "schedule_run_id",
            "source_type",
            "run_date",
            "source_date",
            "account_id",
            "candidate_rank",
            "episode_number",
            "material_url",
            "delivery_mode",
            "relay_account_id",
            "relay_account_username",
            "media_validation_mode",
            "preflight_sha256",
            "preflight_size",
            "preflight_duration",
            "route_version",
            "route_state",
            "resolved_delivery_mode",
            "preflight_width",
            "preflight_height",
            "resolved_at",
            "repost_status",
            "status",
            "error_code",
            "unknown_outcome",
            "created_at",
            "updated_at",
        )
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN")
            run = conn.execute(
                "SELECT %s FROM x_post_schedule_run "
                "WHERE source_type=? AND run_date=? AND publish_time=?"
                % ",".join(run_fields),
                (source_type, run_date, publish_time),
            ).fetchone()
            queues = (
                conn.execute(
                    "SELECT q.id,q.schedule_run_id,q.source_type,q.run_date,"
                    "q.source_date,q.account_id,q.candidate_rank,"
                    "q.episode_number,q.material_url,q.delivery_mode,"
                    "q.relay_account_id,q.relay_account_username,"
                    "q.media_validation_mode,q.preflight_sha256,"
                    "q.preflight_size,q.preflight_duration,q.duration_policy_version,"
                    "COALESCE(d.route_version,0) AS route_version,"
                    "COALESCE(d.route_state,'') AS route_state,"
                    "COALESCE(d.resolved_delivery_mode,'') AS "
                    "resolved_delivery_mode,"
                    "COALESCE(d.preflight_width,0) AS preflight_width,"
                    "COALESCE(d.preflight_height,0) AS preflight_height,"
                    "COALESCE(d.resolved_at,'') AS resolved_at,"
                    "COALESCE(r.status,'') AS repost_status,"
                    "q.status,COALESCE(l.error_code,'') AS error_code,"
                    "CASE WHEN l.status IN ('post_creating','repost_creating') "
                    "OR COALESCE(l.unknown_outcome,0)=1 "
                    "OR COALESCE(r.unknown_outcome,0)=1 "
                    "OR r.status IN ('reposting','needs_review') "
                    "THEN 1 ELSE 0 END AS unknown_outcome,"
                    "q.created_at,q.updated_at "
                    "FROM x_post_queue q "
                    "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                    "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                    "LEFT JOIN x_post_drama_delivery_route d "
                    "ON d.queue_id=q.id "
                    "WHERE q.schedule_run_id=? "
                    "ORDER BY q.candidate_rank,q.id",
                    (run["id"],),
                ).fetchall()
                if run
                else []
            )
            conn.commit()
        if not run:
            return {"found": False, "run": None, "queues": []}
        run_item = {field: run[field] for field in run_fields}
        run_item["random_template_enabled"] = bool(run_item["random_template_enabled"])
        run_item["account_ids"] = _schedule_account_ids(
            _json_array(
                run_item.pop("account_ids_json"),
                "account_ids",
            ),
            allow_empty=True,
        )
        run_item["error_message"] = redact_text(
            run_item["error_message"],
            500,
        )
        return {
            "found": True,
            "run": run_item,
            "queues": [
                _overlay_drama_delivery_route({
                    field: (
                        bool(row[field])
                        if field == "unknown_outcome"
                        else row[field]
                    )
                    for field in queue_fields
                })
                for row in queues
            ],
        }

    def heartbeat_schedule_run(
        self,
        source_type,
        run_date,
        publish_time,
        config_version,
        account_ids,
        *,
        plan_attempt=False,
    ):
        """Renew only the active planner lease; never mutate FIFO evidence."""
        source_type = _schedule_source_type(source_type)
        run_date = _date_value(run_date, "run_date")
        publish_time = _schedule_publish_time(publish_time)
        config_version = _positive_int(config_version, "config_version")
        account_ids = _schedule_account_ids(account_ids)
        if not isinstance(plan_attempt, bool):
            raise XPostError("invalid_request", "plan_attempt无效", 400)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT id,config_version,account_ids_json,status,"
                "plan_attempted_at "
                "FROM x_post_schedule_run "
                "WHERE source_type=? AND run_date=? AND publish_time=?",
                (source_type, run_date, publish_time),
            ).fetchone()
            if (
                not run
                or int(run["config_version"]) != config_version
                or _schedule_account_ids(
                    _json_array(run["account_ids_json"], "account_ids")
                )
                != account_ids
                or str(run["status"]) not in {"claimed", "running"}
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_lease_conflict",
                    "冻结批次已结束或执行租约范围不一致",
                    409,
                )
            if plan_attempt:
                queue_exists = conn.execute(
                    "SELECT 1 FROM x_post_queue WHERE schedule_run_id=? LIMIT 1",
                    (int(run["id"]),),
                ).fetchone()
                if str(run["plan_attempted_at"] or "") or queue_exists:
                    conn.rollback()
                    raise XPostError(
                        "x_post_schedule_plan_attempt_conflict",
                        "冻结批次已登记过计划写入尝试",
                        409,
                    )
                cursor = conn.execute(
                    "UPDATE x_post_schedule_run SET lease_heartbeat_at=?,"
                    "plan_attempted_at=? WHERE id=? AND status='claimed' "
                    "AND plan_attempted_at=''",
                    (timestamp, timestamp, int(run["id"])),
                )
            else:
                cursor = conn.execute(
                    "UPDATE x_post_schedule_run SET lease_heartbeat_at=? "
                    "WHERE id=? AND status IN ('claimed','running')",
                    (timestamp, int(run["id"])),
                )
            if cursor.rowcount != 1:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_lease_conflict",
                    "冻结批次执行租约续期失败",
                    409,
                )
            conn.commit()
        item = self.get_schedule_run(int(run["id"]))
        item["heartbeat_recorded"] = True
        item["plan_attempt_recorded"] = bool(plan_attempt)
        return item

    def record_schedule_failure(
        self,
        source_type,
        run_date,
        publish_time,
        config_version,
        account_ids,
        error_code,
        error_message,
        *,
        drama_pool_item_id=None,
        content_id="",
    ):
        source_type = _schedule_source_type(source_type)
        run_date = _date_value(run_date, "run_date")
        publish_time = _schedule_publish_time(publish_time)
        config_version = _positive_int(config_version, "config_version")
        account_ids = _schedule_account_ids(account_ids)
        binding_requested = (
            drama_pool_item_id is not None
            or bool(str(content_id or "").strip())
        )
        bound_pool_item_id = None
        bound_content_id = ""
        if binding_requested:
            if (
                source_type != "drama"
                or drama_pool_item_id is None
                or not str(content_id or "").strip()
            ):
                raise XPostError(
                    "invalid_request",
                    "短剧失败记录必须同时携带短剧池ID和短剧ID",
                    400,
                )
            bound_pool_item_id = _positive_int(
                drama_pool_item_id,
                "drama_pool_item_id",
            )
            bound_content_id = _drama_content_id(content_id)
        try:
            code = _clean_token(
                error_code or "x_post_schedule_preflight_failed",
                "error code",
                64,
            )
        except ValueError:
            raise XPostError(
                "invalid_request",
                "error_code无效",
                400,
            ) from None
        message = redact_text(
            error_message or "X定时发布预检失败",
            500,
        )
        timestamp = utc_now()
        slot_key = "xpost:schedule:v1:%s:%s:%s" % (
            source_type,
            run_date,
            publish_time.replace(":", ""),
        )
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if bound_pool_item_id is not None:
                bound_pool = conn.execute(
                    "SELECT id,content_id,assigned_account_id "
                    "FROM x_post_drama_pool WHERE id=?",
                    (bound_pool_item_id,),
                ).fetchone()
                if (
                    not bound_pool
                    or str(bound_pool["content_id"]) != bound_content_id
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_pool_item_unavailable",
                        "短剧失败记录与短剧池记录不一致",
                        409,
                    )

                if (
                    int(bound_pool["assigned_account_id"] or 0) > 0
                    and int(bound_pool["assigned_account_id"])
                    not in account_ids
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_schedule_failure_scope_mismatch",
                        "Drama pool owner is outside the failed schedule scope",
                        409,
                    )

            def mark_drama_pool_failure():
                if bound_pool_item_id is None:
                    return
                if code in {
                    "x_long_video_requires_premium",
                    "x_post_premium_relay_unavailable",
                }:
                    # These are deterministic pre-X capability misses. They
                    # remain retryable and must never poison the whole pool as
                    # a possible unknown publish outcome.
                    return
                has_history = bool(
                    conn.execute(
                        "SELECT 1 FROM x_post_queue "
                        "WHERE drama_pool_item_id=? OR "
                        "(source_type='drama' AND content_id=?) LIMIT 1",
                        (bound_pool_item_id, bound_content_id),
                    ).fetchone()
                )
                if (
                    int(bound_pool["assigned_account_id"] or 0) <= 0
                    and not has_history
                ):
                    return
                conn.execute(
                    "UPDATE x_post_drama_pool SET status='needs_review',"
                    "last_checked_at=?,last_error_code=?,"
                    "last_error_message=?,updated_at=? "
                    "WHERE id=? AND status<>'completed'",
                    (
                        timestamp,
                        code,
                        message,
                        timestamp,
                        bound_pool_item_id,
                    ),
                )

            existing = conn.execute(
                "SELECT * FROM x_post_schedule_run "
                "WHERE source_type=? AND run_date=? AND publish_time=?",
                (source_type, run_date, publish_time),
            ).fetchone()
            if existing:
                queue_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM x_post_queue "
                        "WHERE schedule_run_id=?",
                        (existing["id"],),
                    ).fetchone()[0]
                )
                if queue_count:
                    if bound_pool_item_id is not None and not conn.execute(
                        "SELECT 1 FROM x_post_queue "
                        "WHERE schedule_run_id=? AND source_type='drama' "
                        "AND drama_pool_item_id=? AND content_id=? LIMIT 1",
                        (
                            existing["id"],
                            bound_pool_item_id,
                            bound_content_id,
                        ),
                    ).fetchone():
                        conn.rollback()
                        raise XPostError(
                            "x_post_schedule_failure_scope_mismatch",
                            "Drama pool item does not belong to this "
                            "schedule run",
                            409,
                        )
                    if bound_pool_item_id is not None and (
                        int(existing["config_version"]) != config_version
                        or _schedule_account_ids(
                            _json_array(
                                existing["account_ids_json"],
                                "account_ids",
                            )
                        )
                        != account_ids
                    ):
                        conn.rollback()
                        raise XPostError(
                            "x_post_schedule_run_exists",
                            "该时间点已存在不同范围的发布批次",
                            409,
                        )
                    mark_drama_pool_failure()
                    conn.commit()
                    item = self.get_schedule_run(existing["id"])
                    item["recorded"] = False
                    return item
                if (
                    int(existing["config_version"]) != config_version
                    or _schedule_account_ids(
                        _json_array(
                            existing["account_ids_json"],
                            "account_ids",
                        )
                    )
                    != account_ids
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_schedule_run_exists",
                        "该时间点已存在不同范围的发布批次",
                        409,
                    )
                conn.execute(
                    "UPDATE x_post_schedule_run SET status='failed_preflight',"
                    "queued_count=0,published_count=0,failed_count=0,"
                    "unknown_count=0,error_code=?,error_message=?,"
                    "finished_at=?,updated_at=? WHERE id=?",
                    (
                        code,
                        message,
                        timestamp,
                        timestamp,
                        existing["id"],
                    ),
                )
                run_id = int(existing["id"])
            else:
                cursor = conn.execute(
                    """INSERT INTO x_post_schedule_run(slot_key,source_type,run_date,publish_time,timezone,config_version,account_ids_json,random_template_enabled,status,expected_count,queued_count,error_code,error_message,started_at,finished_at,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,?,?,?,?,?,COALESCE((SELECT json_extract(snapshot_json,'$.random_template_enabled') FROM x_post_schedule_config_audit WHERE source_type=? AND config_version=?),0),'failed_preflight',?,0,?,?,?,?,?,?,2)""",
                    (
                        slot_key,
                        source_type,
                        run_date,
                        publish_time,
                        SCHEDULE_TIMEZONE,
                        config_version,
                        json.dumps(account_ids, separators=(",", ":")),
                        source_type,
                        config_version,
                        len(account_ids),
                        code,
                        message,
                        timestamp,
                        timestamp,
                        timestamp,
                        timestamp,
                    ),
                )
                run_id = int(cursor.lastrowid)
            mark_drama_pool_failure()
            conn.commit()
        item = self.get_schedule_run(run_id)
        item["recorded"] = True
        return item

    def recover_previous_day_stale_claim_schedule_run(
        self,
        run_id,
        *,
        actor,
        deployed_commit,
        validate_only=False,
        now=None,
    ):
        """Re-arm one exact previous-day stale claim without calling X.

        This is intentionally narrower than ordinary failed-preflight recovery:
        only yesterday's system-stopped run is eligible, all durable queue/log
        counts must reconcile, and no unresolved X outcome may exist.
        """
        run_id = _positive_int(run_id, "run_id")
        if not isinstance(validate_only, bool):
            raise XPostError("invalid_request", "validate_only must be a boolean", 400)
        try:
            actor = _clean_token(actor, "recovery actor", 128)
            deployed_commit = _clean_token(
                deployed_commit, "deployed commit", 40
            ).lower()
        except ValueError:
            raise XPostError(
                "invalid_request",
                "Previous-day recovery arguments are invalid",
                400,
            ) from None
        if not re.fullmatch(r"[a-f0-9]{40}", deployed_commit):
            raise XPostError(
                "x_post_previous_day_recovery_not_allowed",
                "Previous-day recovery requires an exact deployed commit",
                409,
            )

        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        expected_run_date = (current.date() - timedelta(days=1)).isoformat()
        timestamp = utc_now()

        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM x_post_schedule_run WHERE id=?", (run_id,)
            ).fetchone()
            if not run:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_run_not_found",
                    "X schedule run was not found",
                    404,
                )

            account_ids = _schedule_account_ids(
                _json_array(run["account_ids_json"], "account_ids")
            )
            queue_rows = conn.execute(
                "SELECT status,COUNT(*) AS count FROM x_post_queue "
                "WHERE schedule_run_id=? GROUP BY status",
                (run_id,),
            ).fetchall()
            queue_counts = {
                str(row["status"]): int(row["count"]) for row in queue_rows
            }
            queue_count = sum(queue_counts.values())
            published_queue_count = queue_counts.get("published", 0)
            queued_queue_count = queue_counts.get("queued", 0)
            log_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_post_publish_log l "
                    "JOIN x_post_queue q ON q.id=l.queue_id "
                    "WHERE q.schedule_run_id=?",
                    (run_id,),
                ).fetchone()[0]
            )
            unresolved = conn.execute(
                "SELECT 1 FROM x_post_publish_log l "
                "JOIN x_post_queue q ON q.id=l.queue_id "
                "WHERE q.schedule_run_id=? AND (COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('reserved','media_uploading','post_creating',"
                "'repost_creating')) LIMIT 1",
                (run_id,),
            ).fetchone()
            non_published_log = conn.execute(
                "SELECT 1 FROM x_post_publish_log l "
                "JOIN x_post_queue q ON q.id=l.queue_id "
                "WHERE q.schedule_run_id=? AND l.status!='published' LIMIT 1",
                (run_id,),
            ).fetchone()
            prior_audit = conn.execute(
                "SELECT * FROM x_post_schedule_previous_day_recovery_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            resume_audit = conn.execute(
                "SELECT id FROM x_post_schedule_previous_day_resume_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            prior_audit_matches = bool(
                prior_audit is None
                or (
                    str(prior_audit["deployed_commit"]) == deployed_commit
                    and str(prior_audit["run_date"]) == str(run["run_date"])
                    and int(prior_audit["validated_queue_count"])
                    == queue_count
                    and int(prior_audit["validated_log_count"])
                    == log_count
                    and int(prior_audit["validated_published_count"])
                    == published_queue_count
                    and int(prior_audit["validated_queued_count"])
                    == queued_queue_count
                )
            )

            placeholders = ",".join("?" for _item in account_ids)
            accounts = conn.execute(
                "SELECT id,status,publish_approved,token_store_key "
                "FROM x_authorized_account WHERE id IN (%s)" % placeholders,
                tuple(account_ids),
            ).fetchall()
            ready_ids = {
                int(row["id"])
                for row in accounts
                if str(row["status"]) == "active"
                and int(row["publish_approved"] or 0) == 1
                and bool(str(row["token_store_key"] or "").strip())
            }
            expected_count = int(run["expected_count"] or 0)

            conflict = bool(
                str(run["run_date"]) != expected_run_date
                or str(run["status"]) != "stopped"
                or str(run["error_code"]) != "x_post_schedule_stale_claim"
                or not 1 <= expected_count <= len(account_ids)
                or int(run["queued_count"] or 0) != queue_count
                or int(run["published_count"] or 0) != published_queue_count
                or int(run["failed_count"] or 0) != 0
                or int(run["unknown_count"] or 0) != 0
                or set(queue_counts).difference({"queued", "published"})
                or queue_count not in {0, expected_count}
                or queued_queue_count + published_queue_count != queue_count
                or log_count != published_queue_count
                or unresolved is not None
                or non_published_log is not None
                or not prior_audit_matches
                or (prior_audit is not None and resume_audit is not None)
                or ready_ids != set(account_ids)
            )
            if conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_previous_day_recovery_conflict",
                    "Run, account, queue, log, or audit state is not an exact previous-day stale claim",
                    409,
                )

            result = {
                "run_id": run_id,
                "source_type": str(run["source_type"]),
                "run_date": str(run["run_date"]),
                "publish_time": str(run["publish_time"]),
                "expected_count": int(run["expected_count"]),
                "reason": PREVIOUS_DAY_STALE_CLAIM_RECOVERY_REASON,
                "actor": actor,
                "deployed_commit": deployed_commit,
                "validated_queue_count": queue_count,
                "validated_log_count": log_count,
                "validated_published_count": published_queue_count,
                "validated_queued_count": queued_queue_count,
                "validate_only": validate_only,
                "validated_count": 1,
                "updated_count": 0,
                "recovery_mode": (
                    "claim_race_resume"
                    if prior_audit is not None
                    else "initial"
                ),
            }
            if validate_only:
                conn.rollback()
                return result

            if prior_audit is None:
                conn.execute(
                    "INSERT INTO x_post_schedule_previous_day_recovery_audit("
                    "schedule_run_id,recovery_reason,actor,deployed_commit,"
                    "previous_status,previous_error_code,previous_error_message,"
                    "run_date,validated_queue_count,validated_log_count,"
                    "validated_published_count,validated_queued_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        PREVIOUS_DAY_STALE_CLAIM_RECOVERY_REASON,
                        actor,
                        deployed_commit,
                        str(run["status"]),
                        str(run["error_code"]),
                        str(run["error_message"] or ""),
                        str(run["run_date"]),
                        queue_count,
                        log_count,
                        published_queue_count,
                        queued_queue_count,
                        timestamp,
                    ),
                )
            else:
                conn.execute(
                    "INSERT INTO x_post_schedule_previous_day_resume_audit("
                    "schedule_run_id,recovery_audit_id,recovery_reason,actor,"
                    "deployed_commit,previous_status,previous_error_code,"
                    "validated_queue_count,validated_log_count,"
                    "validated_published_count,validated_queued_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(prior_audit["id"]),
                        PREVIOUS_DAY_STALE_CLAIM_RECOVERY_REASON,
                        actor,
                        deployed_commit,
                        str(run["status"]),
                        str(run["error_code"]),
                        queue_count,
                        log_count,
                        published_queue_count,
                        queued_queue_count,
                        timestamp,
                    ),
                )
            next_status = "running" if queue_count else "claimed"
            cursor = conn.execute(
                "UPDATE x_post_schedule_run SET status=?,error_code='',"
                "error_message='',finished_at='',updated_at=? "
                "WHERE id=? AND status='stopped' "
                "AND error_code='x_post_schedule_stale_claim'",
                (next_status, timestamp, run_id),
            )
            if int(cursor.rowcount or 0) != 1:
                conn.rollback()
                raise XPostError(
                    "x_post_previous_day_recovery_conflict",
                    "Previous-day stale claim changed during recovery",
                    409,
                )
            conn.commit()
            result["updated_count"] = 1
            result["next_status"] = next_status
            return result

    def recover_failed_preflight_schedule_run(
        self,
        run_id,
        expected_error_code,
        *,
        reason,
        actor,
        verified_repair_job_key="",
        deployed_commit="",
        compensation_publish_time="",
        validate_only=False,
        now=None,
    ):
        """Re-arm one exact same-day zero-write preflight failure.

        The original terminal evidence is copied into an append-only audit row
        before the frozen schedule run returns to ``claimed``.  The method does
        not select candidates, create queues, or call X.
        """
        run_id = _positive_int(run_id, "run_id")
        if not isinstance(validate_only, bool):
            raise XPostError(
                "invalid_request",
                "validate_only must be a boolean",
                400,
            )
        try:
            expected_error_code = _clean_token(
                expected_error_code,
                "expected error code",
                64,
            )
            reason = _clean_token(reason, "recovery reason", 128)
            actor = _clean_token(actor, "recovery actor", 128)
        except ValueError:
            raise XPostError(
                "invalid_request",
                "Failed-preflight recovery arguments are invalid",
                400,
            ) from None
        initial_recovery = reason == FAILED_PREFLIGHT_RECOVERY_REASON
        corrective_recovery = (
            reason == FAILED_PREFLIGHT_CORRECTIVE_RECOVERY_REASON
        )
        capacity_recovery = (
            reason == FAILED_PREFLIGHT_CAPACITY_RECOVERY_REASON
        )
        post_capacity_recovery = (
            reason == FAILED_PREFLIGHT_POST_CAPACITY_RECOVERY_REASON
        )
        verified_repair_recovery = (
            reason == FAILED_PREFLIGHT_VERIFIED_REPAIR_RECOVERY_REASON
        )
        codefix_compensation = (
            reason == FAILED_PREFLIGHT_CODEFIX_COMPENSATION_REASON
        )
        drama_capability_recovery = (
            reason == FAILED_PREFLIGHT_DRAMA_CAPABILITY_RECOVERY_REASON
        )
        token_refresh_recovery = (
            reason == FAILED_PREFLIGHT_TOKEN_REFRESH_RECOVERY_REASON
        )
        transient_media_recovery = (
            reason == FAILED_PREFLIGHT_TRANSIENT_MEDIA_RECOVERY_REASON
        )
        verified_repair_job_key = str(
            verified_repair_job_key or ""
        ).strip().lower()
        deployed_commit = str(deployed_commit or "").strip().lower()
        try:
            normalized_compensation_time = (
                _schedule_publish_time(compensation_publish_time)
                if codefix_compensation
                else ""
            )
        except XPostError:
            normalized_compensation_time = ""
        if not (
            (
                initial_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_RECOVERABLE_ERROR_CODES
            )
            or (
                corrective_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_CORRECTIVE_ERROR_MESSAGES
            )
            or (
                capacity_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_CAPACITY_ERROR_MESSAGES
            )
            or (
                post_capacity_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_POST_CAPACITY_ERROR_MESSAGES
                and re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
            )
            or (
                verified_repair_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_VERIFIED_REPAIR_ERROR_MESSAGES
                and re.fullmatch(
                    r"[a-f0-9]{64}",
                    verified_repair_job_key,
                )
            )
            or (
                codefix_compensation
                and expected_error_code
                in FAILED_PREFLIGHT_VERIFIED_REPAIR_ERROR_MESSAGES
                and re.fullmatch(r"[a-f0-9]{64}", verified_repair_job_key)
                and re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
                and bool(normalized_compensation_time)
            )
            or (
                drama_capability_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_DRAMA_CAPABILITY_ERROR_MESSAGES
                and re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
            )
            or (
                token_refresh_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_TOKEN_REFRESH_ERROR_MESSAGES
                and re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
            )
            or (
                transient_media_recovery
                and expected_error_code
                in FAILED_PREFLIGHT_TRANSIENT_MEDIA_ERROR_MESSAGES
                and re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
            )
        ):
            raise XPostError(
                "x_post_failed_preflight_recovery_not_allowed",
                "This failed preflight is not eligible for guarded recovery",
                409,
            )

        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        current_date = current.date().isoformat()
        timestamp = utc_now()

        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM x_post_schedule_run WHERE id=?",
                (run_id,),
            ).fetchone()
            if not run:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_run_not_found",
                    "X schedule run was not found",
                    404,
                )

            account_ids = _schedule_account_ids(
                _json_array(run["account_ids_json"], "account_ids")
            )
            queue_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_post_queue "
                    "WHERE schedule_run_id=?",
                    (run_id,),
                ).fetchone()[0]
            )
            log_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_post_publish_log l "
                    "JOIN x_post_queue q ON q.id=l.queue_id "
                    "WHERE q.schedule_run_id=?",
                    (run_id,),
                ).fetchone()[0]
            )
            prior_audit = conn.execute(
                "SELECT id FROM x_post_schedule_recovery_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            corrective_audit = conn.execute(
                "SELECT id FROM x_post_schedule_corrective_retry_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            capacity_audit = conn.execute(
                "SELECT id FROM x_post_schedule_capacity_retry_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            post_capacity_audit = conn.execute(
                "SELECT id FROM x_post_schedule_post_capacity_retry_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            verified_repair_audit = conn.execute(
                "SELECT id,verified_repair_job_key "
                "FROM x_post_schedule_verified_repair_retry_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            codefix_compensation_audit = conn.execute(
                "SELECT id FROM x_post_schedule_codefix_compensation_audit "
                "WHERE original_schedule_run_id=?",
                (run_id,),
            ).fetchone()
            drama_capability_audit = conn.execute(
                "SELECT id FROM x_post_schedule_drama_capability_recovery_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            token_refresh_audit = conn.execute(
                "SELECT id FROM x_post_schedule_token_refresh_recovery_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            transient_media_audit = conn.execute(
                "SELECT id FROM x_post_schedule_transient_media_recovery_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            scope_compensation_audit = conn.execute(
                "SELECT * FROM "
                "x_post_schedule_drama_scope_compensation_audit "
                "WHERE compensation_schedule_run_id=?",
                (run_id,),
            ).fetchone()
            previous_error_message = str(run["error_message"] or "")
            initial_recovery_message_matches = bool(
                initial_recovery
                and (
                    expected_error_code
                    not in FAILED_PREFLIGHT_PROVEN_CONFIG_ERROR_MESSAGES
                    or any(
                        fragment in previous_error_message
                        for fragment in FAILED_PREFLIGHT_PROVEN_CONFIG_ERROR_MESSAGES[
                            expected_error_code
                        ]
                    )
                )
            )
            corrective_message_matches = bool(
                corrective_recovery
                and any(
                    fragment in previous_error_message
                    for fragment in FAILED_PREFLIGHT_CORRECTIVE_ERROR_MESSAGES.get(
                        expected_error_code,
                        (),
                    )
                )
            )
            capacity_message_matches = bool(
                capacity_recovery
                and any(
                    fragment in previous_error_message
                    for fragment in FAILED_PREFLIGHT_CAPACITY_ERROR_MESSAGES.get(
                        expected_error_code,
                        (),
                    )
                )
            )
            post_capacity_message_matches = bool(
                post_capacity_recovery
                and any(
                    fragment in previous_error_message
                    for fragment in FAILED_PREFLIGHT_POST_CAPACITY_ERROR_MESSAGES.get(
                        expected_error_code,
                        (),
                    )
                )
            )
            verified_repair_message_matches = bool(
                (verified_repair_recovery or codefix_compensation)
                and any(
                    fragment in previous_error_message
                    for fragment in FAILED_PREFLIGHT_VERIFIED_REPAIR_ERROR_MESSAGES.get(
                        expected_error_code,
                        (),
                    )
                )
            )
            drama_capability_message_matches = bool(
                drama_capability_recovery
                and any(
                    fragment in previous_error_message
                    for fragment in FAILED_PREFLIGHT_DRAMA_CAPABILITY_ERROR_MESSAGES.get(
                        expected_error_code,
                        (),
                    )
                )
            )
            token_refresh_message_matches = bool(
                token_refresh_recovery
                and any(
                    fragment in previous_error_message
                    for fragment in FAILED_PREFLIGHT_TOKEN_REFRESH_ERROR_MESSAGES.get(
                        expected_error_code,
                        (),
                    )
                )
            )
            transient_media_message_matches = bool(
                transient_media_recovery
                and any(
                    fragment in previous_error_message
                    for fragment in FAILED_PREFLIGHT_TRANSIENT_MEDIA_ERROR_MESSAGES.get(
                        expected_error_code,
                        (),
                    )
                )
            )

            scheduled_at = datetime.strptime(
                "%s %s" % (run["run_date"], run["publish_time"]),
                "%Y-%m-%d %H:%M",
            ).replace(tzinfo=BEIJING_TZ)
            compensation_scheduled_at = None
            target_run = None
            if codefix_compensation:
                compensation_scheduled_at = datetime.strptime(
                    "%s %s"
                    % (run["run_date"], normalized_compensation_time),
                    "%Y-%m-%d %H:%M",
                ).replace(tzinfo=BEIJING_TZ)
                target_run = conn.execute(
                    "SELECT id FROM x_post_schedule_run "
                    "WHERE source_type=? AND run_date=? AND publish_time=?",
                    (
                        run["source_type"],
                        run["run_date"],
                        normalized_compensation_time,
                    ),
                ).fetchone()
            conflict = bool(
                str(run["run_date"]) != current_date
                or scheduled_at > current
                or str(run["status"]) != "failed_preflight"
                or str(run["error_code"]) != expected_error_code
                or int(run["expected_count"] or 0) != len(account_ids)
                or int(run["queued_count"] or 0) != 0
                or int(run["published_count"] or 0) != 0
                or int(run["failed_count"] or 0) != 0
                or int(run["unknown_count"] or 0) != 0
                or queue_count != 0
                or log_count != 0
                or (
                    (verified_repair_recovery or codefix_compensation)
                    and str(run["source_type"]) != "drama"
                )
                or (
                    (
                        drama_capability_recovery
                        or token_refresh_recovery
                        or transient_media_recovery
                    )
                    and str(run["source_type"]) != "drama"
                )
                or (
                    initial_recovery
                    and (
                        prior_audit is not None
                        or corrective_audit is not None
                        or capacity_audit is not None
                        or post_capacity_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is not None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not initial_recovery_message_matches
                    )
                )
                or (
                    corrective_recovery
                    and (
                        prior_audit is None
                        or corrective_audit is not None
                        or capacity_audit is not None
                        or post_capacity_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is not None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not corrective_message_matches
                    )
                )
                or (
                    capacity_recovery
                    and (
                        prior_audit is None
                        or corrective_audit is None
                        or capacity_audit is not None
                        or post_capacity_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is not None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not capacity_message_matches
                        or str(run["source_type"]) != "material"
                    )
                )
                or (
                    post_capacity_recovery
                    and (
                        prior_audit is None
                        or corrective_audit is None
                        or capacity_audit is None
                        or post_capacity_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is not None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not post_capacity_message_matches
                        or str(run["source_type"]) != "material"
                    )
                )
                or (
                    verified_repair_recovery
                    and (
                        prior_audit is None
                        or corrective_audit is None
                        or capacity_audit is not None
                        or post_capacity_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is not None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not verified_repair_message_matches
                    )
                )
                or (
                    codefix_compensation
                    and (
                        prior_audit is None
                        or corrective_audit is None
                        or capacity_audit is not None
                        or post_capacity_audit is not None
                        or verified_repair_audit is None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is not None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not verified_repair_message_matches
                        or str(
                            verified_repair_audit[
                                "verified_repair_job_key"
                            ]
                        )
                        != verified_repair_job_key
                        or normalized_compensation_time
                        == str(run["publish_time"])
                        or compensation_scheduled_at > current
                        or target_run is not None
                    )
                )
                or (
                    drama_capability_recovery
                    and (
                        prior_audit is not None
                        or corrective_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is not None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not drama_capability_message_matches
                    )
                )
                or (
                    token_refresh_recovery
                    and (
                        prior_audit is not None
                        or corrective_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is None
                        or token_refresh_audit is not None
                        or transient_media_audit is not None
                        or not token_refresh_message_matches
                    )
                )
                or (
                    transient_media_recovery
                    and (
                        prior_audit is not None
                        or corrective_audit is not None
                        or verified_repair_audit is not None
                        or codefix_compensation_audit is not None
                        or drama_capability_audit is None
                        or token_refresh_audit is None
                        or transient_media_audit is not None
                        or not transient_media_message_matches
                    )
                )
            )

            mode = _schedule_mode(run["schedule_mode"])
            if mode == "random":
                plan_row = conn.execute(
                    "SELECT * FROM x_post_schedule_random_plan "
                    "WHERE source_type=? AND run_date=?",
                    (run["source_type"], run["run_date"]),
                ).fetchone()
                plan = (
                    self._random_schedule_plan_item(plan_row)
                    if plan_row
                    else None
                )
                scope_compensation_matches = False
                if plan and scope_compensation_audit is not None:
                    try:
                        scope_compensation_matches = bool(
                            str(run["source_type"]) == "drama"
                            and int(
                                scope_compensation_audit[
                                    "new_config_version"
                                ]
                            )
                            == int(run["config_version"])
                            and _schedule_account_ids(
                                _json_array(
                                    scope_compensation_audit[
                                        "new_account_ids_json"
                                    ],
                                    "new_account_ids",
                                )
                            )
                            == account_ids
                            and str(
                                scope_compensation_audit[
                                    "compensation_publish_time"
                                ]
                            )
                            == str(run["publish_time"])
                            and _schedule_publish_times(
                                _json_array(
                                    scope_compensation_audit[
                                        "publish_times_json"
                                    ],
                                    "publish_times",
                                )
                            )
                            == plan["publish_times"]
                        )
                    except XPostError:
                        scope_compensation_matches = False
                conflict = conflict or not bool(
                    plan
                    and int(plan["config_version"])
                    == int(run["config_version"])
                    and plan["account_ids"] == account_ids
                    and (
                        str(run["publish_time"]) in plan["publish_times"]
                        or scope_compensation_matches
                    )
                    and str(plan["body_template"])
                    == str(run["body_template"])
                )
            else:
                config_row = conn.execute(
                    "SELECT * FROM x_post_schedule_config "
                    "WHERE source_type=?",
                    (run["source_type"],),
                ).fetchone()
                config = (
                    self._schedule_config_item(config_row, now=current)
                    if config_row
                    else None
                )
                conflict = conflict or not bool(
                    config
                    and config["enabled"]
                    and config["schedule_mode"] == "fixed"
                    and int(config["version"])
                    == int(run["config_version"])
                    and config["account_ids"] == account_ids
                    and str(run["publish_time"])
                    in config["publish_times"]
                    and str(config["body_template"])
                    == str(run["body_template"])
                )

            placeholders = ",".join("?" for _item in account_ids)
            accounts = conn.execute(
                "SELECT id,status,publish_approved,token_store_key "
                "FROM x_authorized_account WHERE id IN (%s)" % placeholders,
                tuple(account_ids),
            ).fetchall()
            ready_ids = {
                int(row["id"])
                for row in accounts
                if str(row["status"]) == "active"
                and int(row["publish_approved"] or 0) == 1
                and bool(str(row["token_store_key"] or "").strip())
            }
            conflict = conflict or ready_ids != set(account_ids)
            unresolved = conn.execute(
                "SELECT 1 FROM x_post_publish_log l "
                "JOIN x_post_queue q ON q.id=l.queue_id "
                "WHERE q.account_id IN (%s) "
                "AND (COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('post_creating','repost_creating')) LIMIT 1" % placeholders,
                tuple(account_ids),
            ).fetchone()
            conflict = conflict or unresolved is not None

            if conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_failed_preflight_recovery_conflict",
                    "Run, account, plan, queue, or audit state is not an exact zero-write failure",
                    409,
                )

            result = {
                "run_id": run_id,
                "source_type": str(run["source_type"]),
                "run_date": str(run["run_date"]),
                "publish_time": str(run["publish_time"]),
                "expected_count": int(run["expected_count"]),
                "expected_error_code": expected_error_code,
                "reason": reason,
                "recovery_mode": (
                    "initial"
                    if initial_recovery
                    else (
                        "corrective"
                        if corrective_recovery
                        else (
                            "capacity"
                            if capacity_recovery
                            else (
                                "post_capacity_transient"
                                if post_capacity_recovery
                                else (
                                    "verified_repair"
                                    if verified_repair_recovery
                                    else (
                                        "codefix_compensation"
                                        if codefix_compensation
                                        else (
                                            "drama_capability_fallback"
                                            if drama_capability_recovery
                                            else (
                                                "preflight_token_refresh"
                                                if token_refresh_recovery
                                                else "transient_media_retry"
                                            )
                                        )
                                    )
                                )
                            )
                        )
                    )
                ),
                "initial_recovery_audit_id": (
                    int(prior_audit["id"])
                    if prior_audit is not None
                    else None
                ),
                "corrective_retry_audit_id": (
                    int(corrective_audit["id"])
                    if corrective_audit is not None
                    else None
                ),
                "capacity_retry_audit_id": (
                    int(capacity_audit["id"])
                    if capacity_audit is not None
                    else None
                ),
                "post_capacity_retry_audit_id": (
                    int(post_capacity_audit["id"])
                    if post_capacity_audit is not None
                    else None
                ),
                "verified_repair_job_key": (
                    verified_repair_job_key
                    if (
                        verified_repair_recovery
                        or codefix_compensation
                    )
                    else ""
                ),
                "deployed_commit": (
                    deployed_commit
                    if (
                        codefix_compensation
                        or drama_capability_recovery
                        or token_refresh_recovery
                        or transient_media_recovery
                        or post_capacity_recovery
                    )
                    else ""
                ),
                "compensation_publish_time": (
                    normalized_compensation_time
                    if codefix_compensation
                    else ""
                ),
                "actor": actor,
                "validated_queue_count": queue_count,
                "validated_log_count": log_count,
                "validate_only": validate_only,
                "validated_count": 1,
                "updated_count": 0,
            }
            if validate_only:
                conn.rollback()
                return result

            if codefix_compensation:
                compensation_slot_key = (
                    "xpost:schedule:v1:%s:%s:%s"
                    % (
                        str(run["source_type"]),
                        str(run["run_date"]),
                        normalized_compensation_time.replace(":", ""),
                    )
                )
                cursor = conn.execute(
                    """INSERT INTO x_post_schedule_run(slot_key,source_type,run_date,publish_time,timezone,config_version,account_ids_json,schedule_mode,body_template,random_template_enabled,status,expected_count,queued_count,published_count,failed_count,unknown_count,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,?,?,?,?,?,?,?,?,'claimed',?,0,0,0,0,?,?,2)""",
                    (
                        compensation_slot_key,
                        str(run["source_type"]),
                        str(run["run_date"]),
                        normalized_compensation_time,
                        SCHEDULE_TIMEZONE,
                        int(run["config_version"]),
                        str(run["account_ids_json"]),
                        str(run["schedule_mode"]),
                        str(run["body_template"]),
                        int(run["random_template_enabled"]),
                        int(run["expected_count"]),
                        timestamp,
                        timestamp,
                    ),
                )
                compensation_run_id = int(cursor.lastrowid)
                conn.execute(
                    "INSERT INTO x_post_schedule_codefix_compensation_audit("
                    "original_schedule_run_id,compensation_schedule_run_id,"
                    "verified_repair_retry_audit_id,recovery_reason,actor,"
                    "deployed_commit,verified_repair_job_key,"
                    "previous_status,previous_error_code,"
                    "previous_error_message,validated_queue_count,"
                    "validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        compensation_run_id,
                        int(verified_repair_audit["id"]),
                        reason,
                        actor,
                        deployed_commit,
                        verified_repair_job_key,
                        str(run["status"]),
                        str(run["error_code"]),
                        redact_text(run["error_message"], 500),
                        queue_count,
                        log_count,
                        timestamp,
                    ),
                )
                conn.commit()
                result["updated_count"] = 1
                result["compensation_run_id"] = compensation_run_id
                return result

            audit_values = (
                run_id,
                reason,
                actor,
                str(run["status"]),
                str(run["error_code"]),
                redact_text(run["error_message"], 500),
                str(run["started_at"]),
                str(run["finished_at"]),
                queue_count,
                log_count,
                timestamp,
            )
            if transient_media_recovery:
                conn.execute(
                    "INSERT INTO x_post_schedule_transient_media_recovery_audit("
                    "schedule_run_id,token_refresh_recovery_audit_id,"
                    "recovery_reason,actor,deployed_commit,previous_status,"
                    "previous_error_code,previous_error_message,"
                    "previous_started_at,previous_finished_at,"
                    "validated_queue_count,validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(token_refresh_audit["id"]),
                        reason,
                        actor,
                        deployed_commit,
                        str(run["status"]),
                        str(run["error_code"]),
                        redact_text(run["error_message"], 500),
                        str(run["started_at"]),
                        str(run["finished_at"]),
                        queue_count,
                        log_count,
                        timestamp,
                    ),
                )
            elif token_refresh_recovery:
                conn.execute(
                    "INSERT INTO x_post_schedule_token_refresh_recovery_audit("
                    "schedule_run_id,drama_capability_recovery_audit_id,"
                    "recovery_reason,actor,deployed_commit,previous_status,"
                    "previous_error_code,previous_error_message,"
                    "previous_started_at,previous_finished_at,"
                    "validated_queue_count,validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(drama_capability_audit["id"]),
                        reason,
                        actor,
                        deployed_commit,
                        str(run["status"]),
                        str(run["error_code"]),
                        redact_text(run["error_message"], 500),
                        str(run["started_at"]),
                        str(run["finished_at"]),
                        queue_count,
                        log_count,
                        timestamp,
                    ),
                )
            elif drama_capability_recovery:
                conn.execute(
                    "INSERT INTO x_post_schedule_drama_capability_recovery_audit("
                    "schedule_run_id,recovery_reason,actor,deployed_commit,"
                    "previous_status,previous_error_code,"
                    "previous_error_message,previous_started_at,"
                    "previous_finished_at,validated_queue_count,"
                    "validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        reason,
                        actor,
                        deployed_commit,
                        str(run["status"]),
                        str(run["error_code"]),
                        redact_text(run["error_message"], 500),
                        str(run["started_at"]),
                        str(run["finished_at"]),
                        queue_count,
                        log_count,
                        timestamp,
                    ),
                )
            elif initial_recovery:
                conn.execute(
                    "INSERT INTO x_post_schedule_recovery_audit("
                    "schedule_run_id,recovery_reason,actor,previous_status,"
                    "previous_error_code,previous_error_message,"
                    "previous_started_at,previous_finished_at,"
                    "validated_queue_count,validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    audit_values,
                )
            elif corrective_recovery:
                conn.execute(
                    "INSERT INTO x_post_schedule_corrective_retry_audit("
                    "schedule_run_id,initial_recovery_audit_id,"
                    "recovery_reason,actor,previous_status,"
                    "previous_error_code,previous_error_message,"
                    "previous_started_at,previous_finished_at,"
                    "validated_queue_count,validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(prior_audit["id"]),
                    )
                    + audit_values[1:],
                )
            elif capacity_recovery:
                conn.execute(
                    "INSERT INTO x_post_schedule_capacity_retry_audit("
                    "schedule_run_id,initial_recovery_audit_id,"
                    "corrective_retry_audit_id,recovery_reason,actor,"
                    "previous_status,previous_error_code,"
                    "previous_error_message,previous_started_at,"
                    "previous_finished_at,validated_queue_count,"
                    "validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(prior_audit["id"]),
                        int(corrective_audit["id"]),
                    )
                    + audit_values[1:],
                )
            elif post_capacity_recovery:
                conn.execute(
                    "INSERT INTO x_post_schedule_post_capacity_retry_audit("
                    "schedule_run_id,initial_recovery_audit_id,"
                    "corrective_retry_audit_id,capacity_retry_audit_id,"
                    "recovery_reason,actor,deployed_commit,previous_status,"
                    "previous_error_code,previous_error_message,"
                    "previous_started_at,previous_finished_at,"
                    "validated_queue_count,validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(prior_audit["id"]),
                        int(corrective_audit["id"]),
                        int(capacity_audit["id"]),
                        reason,
                        actor,
                        deployed_commit,
                        str(run["status"]),
                        str(run["error_code"]),
                        redact_text(run["error_message"], 500),
                        str(run["started_at"]),
                        str(run["finished_at"]),
                        queue_count,
                        log_count,
                        timestamp,
                    ),
                )
            else:
                conn.execute(
                    "INSERT INTO x_post_schedule_verified_repair_retry_audit("
                    "schedule_run_id,initial_recovery_audit_id,"
                    "corrective_retry_audit_id,recovery_reason,actor,"
                    "verified_repair_job_key,previous_status,"
                    "previous_error_code,previous_error_message,"
                    "previous_started_at,previous_finished_at,"
                    "validated_queue_count,validated_log_count,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(prior_audit["id"]),
                        int(corrective_audit["id"]),
                        reason,
                        actor,
                        verified_repair_job_key,
                    )
                    + audit_values[3:],
                )
            cursor = conn.execute(
                "UPDATE x_post_schedule_run SET status='claimed',"
                "queued_count=0,published_count=0,failed_count=0,"
                "unknown_count=0,error_code='',error_message='',"
                "started_at='',finished_at='',updated_at=? "
                "WHERE id=? AND status='failed_preflight' "
                "AND error_code=? AND queued_count=0 "
                "AND published_count=0 AND failed_count=0 "
                "AND unknown_count=0",
                (timestamp, run_id, expected_error_code),
            )
            if int(cursor.rowcount or 0) != 1:
                conn.rollback()
                raise XPostError(
                    "x_post_failed_preflight_recovery_conflict",
                    "Failed-preflight recovery state changed during the transaction",
                    409,
                )
            conn.commit()
            result["updated_count"] = 1
            return result

    def create_same_day_drama_scope_compensation(
        self,
        original_run_id,
        expected_error_code,
        *,
        actor,
        deployed_commit,
        compensation_publish_time,
        validate_only=False,
        now=None,
    ):
        """Create one audited same-day child after a zero-write language shortage.

        The original run and its frozen random plan evidence remain intact in
        the audit row.  Only unclaimed future slots adopt the already-saved
        replacement drama scope; the missed slot receives one separately keyed
        claimed compensation run.  This method never selects media or calls X.
        """
        original_run_id = _positive_int(original_run_id, "original run id")
        try:
            expected_error_code = _clean_token(
                expected_error_code, "expected error code", 64
            )
            actor = _clean_token(actor, "compensation actor", 128)
        except ValueError:
            raise XPostError(
                "invalid_request",
                "Drama scope compensation arguments are invalid",
                400,
            ) from None
        deployed_commit = str(deployed_commit or "").strip().lower()
        compensation_publish_time = _schedule_publish_time(
            compensation_publish_time
        )
        if (
            expected_error_code != "x_post_schedule_drama_shortage"
            or not re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
            or not isinstance(validate_only, bool)
        ):
            raise XPostError(
                "x_post_drama_scope_compensation_not_allowed",
                "This drama failure is not eligible for scope compensation",
                409,
            )

        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        current_date = current.date().isoformat()
        tomorrow = (current.date() + timedelta(days=1)).isoformat()
        compensation_at = datetime.strptime(
            "%s %s" % (current_date, compensation_publish_time),
            "%Y-%m-%d %H:%M",
        ).replace(tzinfo=BEIJING_TZ)
        if compensation_at > current:
            raise XPostError(
                "x_post_drama_scope_compensation_not_allowed",
                "Compensation publish time must already be due",
                409,
            )
        timestamp = utc_now()

        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM x_post_schedule_run WHERE id=?",
                (original_run_id,),
            ).fetchone()
            if not run:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_run_not_found",
                    "X schedule run was not found",
                    404,
                )
            old_account_ids = _schedule_account_ids(
                _json_array(run["account_ids_json"], "account_ids")
            )
            queue_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_post_queue WHERE schedule_run_id=?",
                    (original_run_id,),
                ).fetchone()[0]
            )
            log_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM x_post_publish_log l "
                    "JOIN x_post_queue q ON q.id=l.queue_id "
                    "WHERE q.schedule_run_id=?",
                    (original_run_id,),
                ).fetchone()[0]
            )
            plan_row = conn.execute(
                "SELECT * FROM x_post_schedule_random_plan "
                "WHERE source_type='drama' AND run_date=?",
                (current_date,),
            ).fetchone()
            config_row = conn.execute(
                "SELECT * FROM x_post_schedule_config WHERE source_type='drama'"
            ).fetchone()
            prior_audit = conn.execute(
                "SELECT id FROM x_post_schedule_drama_scope_compensation_audit "
                "WHERE original_schedule_run_id=?",
                (original_run_id,),
            ).fetchone()
            existing_compensation = conn.execute(
                "SELECT id FROM x_post_schedule_run "
                "WHERE source_type='drama' AND run_date=? AND publish_time=?",
                (current_date, compensation_publish_time),
            ).fetchone()
            if not plan_row or not config_row:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_scope_compensation_conflict",
                    "Drama random plan or replacement config is unavailable",
                    409,
                )

            plan_account_ids = _schedule_account_ids(
                _json_array(plan_row["account_ids_json"], "account_ids")
            )
            plan_times = _schedule_publish_times(
                _json_array(plan_row["publish_times_json"], "publish_times")
            )
            new_account_ids = _schedule_account_ids(
                _json_array(config_row["account_ids_json"], "account_ids")
            )
            old_template = _normalize_post_template(
                plan_row["body_template"], "drama"
            )
            new_template = _normalize_post_template(
                config_row["body_template"], "drama"
            )
            new_id_set = set(new_account_ids)
            removed_account_ids = [
                account_id
                for account_id in old_account_ids
                if account_id not in new_id_set
            ]
            is_ordered_subset = new_account_ids == [
                account_id
                for account_id in old_account_ids
                if account_id in new_id_set
            ]

            placeholders = ",".join("?" for _item in old_account_ids)
            account_rows = conn.execute(
                "SELECT id,status,publish_approved,token_store_key,drama_language "
                "FROM x_authorized_account WHERE id IN (%s)" % placeholders,
                tuple(old_account_ids),
            ).fetchall()
            account_by_id = {int(row["id"]): row for row in account_rows}
            available_language_rows = conn.execute(
                "SELECT language,SUM(free_episode_count) AS episode_count "
                "FROM x_post_drama_pool "
                "WHERE status IN ('pending','active') "
                "AND free_episode_count>0 AND last_error_code='' "
                "GROUP BY language"
            ).fetchall()
            available_by_language = {
                canonical_drama_language(row["language"]): int(
                    row["episode_count"] or 0
                )
                for row in available_language_rows
            }
            expected_new_ids = []
            for account_id in old_account_ids:
                row = account_by_id.get(account_id)
                if row and available_by_language.get(
                    canonical_drama_language(row["drama_language"]), 0
                ) > 0:
                    expected_new_ids.append(account_id)
            all_ready = all(
                account_id in account_by_id
                and str(account_by_id[account_id]["status"]) == "active"
                and int(account_by_id[account_id]["publish_approved"] or 0) == 1
                and bool(str(account_by_id[account_id]["token_store_key"] or "").strip())
                for account_id in new_account_ids
            )
            removed_have_no_inventory = all(
                account_id in account_by_id
                and available_by_language.get(
                    canonical_drama_language(
                        account_by_id[account_id]["drama_language"]
                    ),
                    0,
                )
                == 0
                for account_id in removed_account_ids
            )
            kept_account_counts_by_language = {}
            for account_id in new_account_ids:
                kept_language = canonical_drama_language(
                    account_by_id[account_id]["drama_language"]
                )
                kept_account_counts_by_language[kept_language] = (
                    kept_account_counts_by_language.get(kept_language, 0) + 1
                )
            insufficient_kept_inventory = any(
                available_by_language.get(language, 0) < required_count
                for language, required_count in
                kept_account_counts_by_language.items()
            )
            future_times = [
                publish_time
                for publish_time in plan_times
                if datetime.strptime(
                    "%s %s" % (current_date, publish_time),
                    "%Y-%m-%d %H:%M",
                ).replace(tzinfo=BEIJING_TZ)
                > current
            ]
            future_run_count = 0
            if future_times:
                future_placeholders = ",".join("?" for _item in future_times)
                future_run_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM x_post_schedule_run "
                        "WHERE source_type='drama' AND run_date=? "
                        "AND publish_time IN (%s)" % future_placeholders,
                        (current_date, *future_times),
                    ).fetchone()[0]
                )
            unresolved = conn.execute(
                "SELECT 1 FROM x_post_publish_log l "
                "JOIN x_post_queue q ON q.id=l.queue_id "
                "WHERE q.account_id IN (%s) "
                "AND (COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('post_creating','repost_creating')) LIMIT 1"
                % ",".join("?" for _item in new_account_ids),
                tuple(new_account_ids),
            ).fetchone()
            conflict = bool(
                str(run["source_type"]) != "drama"
                or str(run["run_date"]) != current_date
                or str(run["status"]) != "failed_preflight"
                or str(run["error_code"]) != expected_error_code
                or "short-drama pool has fewer free episodes"
                not in str(run["error_message"] or "")
                or any(
                    int(run[field] or 0) != 0
                    for field in (
                        "queued_count",
                        "published_count",
                        "failed_count",
                        "unknown_count",
                    )
                )
                or queue_count != 0
                or log_count != 0
                or prior_audit is not None
                or existing_compensation is not None
                or int(plan_row["config_version"]) != int(run["config_version"])
                or plan_account_ids != old_account_ids
                or str(run["publish_time"]) not in plan_times
                or _schedule_mode(run["schedule_mode"]) != "random"
                or _schedule_mode(config_row["schedule_mode"]) != "random"
                or not bool(config_row["enabled"])
                or int(config_row["version"]) <= int(plan_row["config_version"])
                or str(config_row["random_effective_date"])
                not in {current_date, tomorrow}
                or old_template != new_template
                or not new_account_ids
                or not removed_account_ids
                or not is_ordered_subset
                or new_account_ids != expected_new_ids
                or not all_ready
                or not removed_have_no_inventory
                or insufficient_kept_inventory
                or future_run_count != 0
                or unresolved is not None
            )
            if conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_scope_compensation_conflict",
                    "Run, plan, replacement scope, inventory, or ledger state changed",
                    409,
                )

            result = {
                "original_run_id": original_run_id,
                "run_date": current_date,
                "previous_config_version": int(plan_row["config_version"]),
                "new_config_version": int(config_row["version"]),
                "previous_account_count": len(old_account_ids),
                "new_account_count": len(new_account_ids),
                "removed_account_ids": removed_account_ids,
                "future_publish_times": future_times,
                "compensation_publish_time": compensation_publish_time,
                "reason": DRAMA_SCOPE_COMPENSATION_REASON,
                "actor": actor,
                "deployed_commit": deployed_commit,
                "validated_queue_count": queue_count,
                "validated_log_count": log_count,
                "validate_only": validate_only,
                "validated_count": 1,
                "updated_count": 0,
            }
            if validate_only:
                conn.rollback()
                return result

            new_account_json = json.dumps(
                new_account_ids, separators=(",", ":")
            )
            removed_account_json = json.dumps(
                removed_account_ids, separators=(",", ":")
            )
            plan_cursor = conn.execute(
                "UPDATE x_post_schedule_random_plan SET config_version=?,"
                "account_ids_json=?,body_template=? "
                "WHERE source_type='drama' AND run_date=? "
                "AND config_version=? AND account_ids_json=?",
                (
                    int(config_row["version"]),
                    new_account_json,
                    new_template,
                    current_date,
                    int(plan_row["config_version"]),
                    str(plan_row["account_ids_json"]),
                ),
            )
            if int(plan_cursor.rowcount or 0) != 1:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_scope_compensation_conflict",
                    "Drama random plan changed during compensation",
                    409,
                )
            slot_key = "xpost:schedule:drama-scope-comp:v1:%s:%s" % (
                original_run_id,
                compensation_publish_time.replace(":", ""),
            )
            cursor = conn.execute(
                """INSERT INTO x_post_schedule_run(slot_key,source_type,run_date,publish_time,timezone,config_version,account_ids_json,schedule_mode,body_template,random_template_enabled,status,expected_count,queued_count,published_count,failed_count,unknown_count,created_at,updated_at,duration_policy_version)
                VALUES(?,'drama',?,?,?,?,?,'random',?,?,'claimed',?,0,0,0,0,?,?,2)""",
                (
                    slot_key,
                    current_date,
                    compensation_publish_time,
                    SCHEDULE_TIMEZONE,
                    int(config_row["version"]),
                    new_account_json,
                    new_template,
                    int(plan_row["random_template_enabled"]),
                    len(new_account_ids),
                    timestamp,
                    timestamp,
                ),
            )
            compensation_run_id = int(cursor.lastrowid)
            conn.execute(
                "INSERT INTO x_post_schedule_drama_scope_compensation_audit("
                "original_schedule_run_id,compensation_schedule_run_id,"
                "recovery_reason,actor,deployed_commit,previous_config_version,"
                "previous_account_ids_json,new_config_version,"
                "new_account_ids_json,removed_account_ids_json,"
                "publish_times_json,compensation_publish_time,created_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    original_run_id,
                    compensation_run_id,
                    DRAMA_SCOPE_COMPENSATION_REASON,
                    actor,
                    deployed_commit,
                    int(plan_row["config_version"]),
                    str(plan_row["account_ids_json"]),
                    int(config_row["version"]),
                    new_account_json,
                    removed_account_json,
                    str(plan_row["publish_times_json"]),
                    compensation_publish_time,
                    timestamp,
                ),
            )
            conn.commit()
            result["compensation_run_id"] = compensation_run_id
            result["updated_count"] = 1
            return result

    def create_schedule_plan(
        self,
        source_type,
        run_date,
        publish_time,
        config_version,
        candidates,
        premium_account_ids=None,
        premium_relay_accounts=None,
        fifo_capacity_skips=None,
        material_language_capacities=None,
        account_languages=None,
        drama_profile_scope_key=None,
    ):
        source_type = _schedule_source_type(source_type)
        run_date = _date_value(run_date, "run_date")
        publish_time = _schedule_publish_time(publish_time)
        config_version = _positive_int(config_version, "config_version")
        if not isinstance(candidates, list):
            raise XPostError("invalid_request", "candidates必须是数组", 400)
        if fifo_capacity_skips is None:
            fifo_capacity_skips = []
        if (
            not isinstance(fifo_capacity_skips, list)
            or len(fifo_capacity_skips) > 1000
        ):
            raise XPostError(
                "invalid_request", "fifo_capacity_skips无效", 400
            )
        if material_language_capacities is None:
            material_language_capacities = {}
        if not isinstance(material_language_capacities, dict):
            raise XPostError(
                "invalid_request",
                "material_language_capacities无效",
                400,
            )
        if premium_relay_accounts is None:
            premium_relay_accounts = []
        if not isinstance(premium_relay_accounts, list):
            raise XPostError(
                "invalid_request", "premium_relay_accounts must be an array", 400
            )
        relay_options = []
        relay_ids = set()
        for raw in premium_relay_accounts:
            if not isinstance(raw, dict):
                raise XPostError(
                    "invalid_request", "Premium relay account is invalid", 400
                )
            relay_id = _positive_int(raw.get("id"), "relay account id")
            relay_username = str(
                raw.get("username", "") or ""
            ).strip().lstrip("@")
            if (
                relay_id in relay_ids
                or not re.fullmatch(
                    r"[A-Za-z0-9_]{1,50}", relay_username
                )
            ):
                raise XPostError(
                    "invalid_request", "Premium relay account is invalid", 400
                )
            relay_language = None
            if raw.get("drama_language") not in (None, ""):
                try:
                    relay_language = canonical_drama_language(
                        raw.get("drama_language")
                    )
                except ValueError as exc:
                    raise XPostError(
                        "x_account_drama_language_invalid",
                        str(exc),
                        400,
                    ) from None
            elif source_type == "material":
                raise XPostError(
                    "x_account_drama_language_invalid",
                    "Material relay account drama_language is required",
                    400,
                )
            relay_ids.add(relay_id)
            relay_options.append(
                (relay_id, relay_username, relay_language)
            )
        frozen = self.query_schedule_plan(
            source_type,
            run_date,
            publish_time,
        )
        if frozen["found"]:
            frozen_run = frozen["run"]
            if int(frozen_run["config_version"]) != config_version:
                raise XPostError(
                    "x_post_schedule_run_exists",
                    "该时间点已存在其他版本的冻结计划",
                    409,
                )
            random_template_enabled = bool(frozen_run["random_template_enabled"])
            account_ids = list(frozen_run["account_ids"])
            schedule_mode = _schedule_mode(
                frozen_run.get("schedule_mode", "fixed")
            )
            body_template = _normalize_post_template(
                frozen_run.get("body_template"),
                source_type,
            )
        else:
            config = self.get_schedule_config(source_type)
            schedule_mode = config["schedule_mode"]
            slot = config
            if schedule_mode == "random":
                with contextlib.closing(_connect(self.db_path)) as conn:
                    plan_row = conn.execute(
                        "SELECT * FROM x_post_schedule_random_plan "
                        "WHERE source_type=? AND run_date=?",
                        (source_type, run_date),
                    ).fetchone()
                slot = self._random_schedule_plan_item(plan_row)
            if not config["enabled"] or not slot:
                raise XPostError(
                    "x_post_schedule_config_changed",
                    "自动发布设置已变更，本时间点不再创建新队列",
                    409,
                )
            account_ids = list(slot["account_ids"])
            body_template = slot["body_template"]
            random_template_enabled = bool(slot["random_template_enabled"])
            valid_version = (
                int(slot["config_version"])
                if schedule_mode == "random"
                else int(config["version"])
            )
            if (
                valid_version != config_version
                or publish_time not in slot["publish_times"]
            ):
                raise XPostError(
                    "x_post_schedule_config_changed",
                    "自动发布设置已变更，本时间点不再创建新队列",
                    409,
                )
        if not candidates or len(candidates) > len(account_ids):
            raise XPostError(
                "x_post_schedule_candidate_shortage",
                "定时发布计划至少需要一个候选且不能超过配置账号数量",
                409,
            )
        prepared = []
        seen_accounts = set()
        publication_keys = set()
        for index, candidate in enumerate(candidates, 1):
            payload = dict(candidate) if isinstance(candidate, dict) else candidate
            if not isinstance(payload, dict):
                raise XPostError("invalid_request", "candidate必须是对象", 400)
            payload["source_type"] = source_type
            payload["body_template"] = body_template
            payload["random_template_enabled"] = random_template_enabled
            values = self._queue_payload(
                payload,
                run_date=run_date,
                candidate_rank=index,
                duration_policy_version=duration_policy.version(frozen["run"]) if frozen["found"] else 2,
                require_compliance=True,
                allow_material_relay=(source_type == "material"),
                allow_deferred_media=True,
                allow_duration_pending=(source_type == "drama"),
            )
            raw_deploy_time = payload.get("drama_deploy_time")
            if raw_deploy_time not in (None, ""):
                if isinstance(raw_deploy_time, bool):
                    raise XPostError(
                        "invalid_request",
                        "drama_deploy_time无效",
                        400,
                    )
                try:
                    drama_deploy_time = int(raw_deploy_time)
                except (TypeError, ValueError, OverflowError):
                    raise XPostError(
                        "invalid_request",
                        "drama_deploy_time无效",
                        400,
                    ) from None
                if (
                    drama_deploy_time < 0
                    or drama_deploy_time > MAX_SUPPORTED_EPOCH_SECONDS
                ):
                    raise XPostError(
                        "invalid_request",
                        "drama_deploy_time无效",
                        400,
                    )
                # This source-only preflight proof is deliberately not added
                # to the queue schema. It is consumed by the atomic FIFO gate.
                values["drama_deploy_time"] = drama_deploy_time
            if values["account_id"] in seen_accounts:
                raise XPostError(
                    "invalid_request",
                    "定时发布计划账号不能重复",
                    400,
                )
            publication_key = (
                values["material_key"]
                if source_type == "material"
                else values["episode_key"]
            )
            if publication_key in publication_keys:
                raise XPostError(
                    "invalid_request",
                    "定时发布计划内容不能重复",
                    400,
                )
            if source_type == "material" and values["pool_item_id"] is None:
                raise XPostError(
                    "x_post_pool_required",
                    "素材定时发布候选必须来自素材池",
                    409,
                )
            if source_type == "drama" and values["drama_pool_item_id"] is None:
                raise XPostError(
                    "x_post_drama_pool_required",
                    "短剧定时发布候选必须来自短剧池",
                    409,
                )
            values["idempotency_key"] = (
                "xpost:schedule:v1:%s:%s:%s:%s"
                % (
                    source_type,
                    run_date,
                    publish_time.replace(":", ""),
                    values["account_id"],
                )
            )
            seen_accounts.add(values["account_id"])
            publication_keys.add(publication_key)
            prepared.append(values)

        prepared_account_ids = [
            int(values["account_id"]) for values in prepared
        ]
        if not _is_ordered_account_subset(prepared_account_ids, account_ids):
            raise XPostError(
                "x_post_schedule_account_mismatch",
                "候选账号必须保持自动发布设置中的相对顺序",
                409,
            )

        account_blockers = self.schedule_account_blockers(account_ids)
        eligible_account_ids = [value for value in account_ids if value not in account_blockers]
        normalized_capacity_skips = []
        seen_capacity_pool_ids = set()
        for raw_skip in fifo_capacity_skips:
            if not isinstance(raw_skip, dict):
                raise XPostError(
                    "invalid_request", "fifo_capacity_skip必须是对象", 400
                )
            pool_item_id = _positive_int(
                raw_skip.get("pool_item_id"), "pool_item_id"
            )
            material_id = _clean_text(
                raw_skip.get("material_id"), "material_id", 64
            )
            try:
                material_language = canonical_drama_language(
                    raw_skip.get("material_language")
                )
            except ValueError as exc:
                raise XPostError(
                    "x_account_drama_language_invalid", str(exc), 400
                ) from None
            if (
                source_type != "material"
                or pool_item_id in seen_capacity_pool_ids
                or str(raw_skip.get("reason", "") or "")
                != "language_capacity_full"
            ):
                raise XPostError(
                    "invalid_request", "fifo_capacity_skip无效", 400
                )
            seen_capacity_pool_ids.add(pool_item_id)
            normalized_capacity_skips.append(
                {
                    "pool_item_id": pool_item_id,
                    "material_id": material_id,
                    "material_language": material_language,
                    "reason": "language_capacity_full",
                }
            )

        normalized_capacities = {}
        for raw_language, raw_count in material_language_capacities.items():
            try:
                language = canonical_drama_language(raw_language)
            except ValueError as exc:
                raise XPostError(
                    "x_account_drama_language_invalid", str(exc), 400
                ) from None
            count = _positive_int(raw_count, "material language capacity")
            if language in normalized_capacities:
                raise XPostError(
                    "invalid_request",
                    "material_language_capacities重复",
                    400,
                )
            normalized_capacities[language] = count
        if normalized_capacity_skips:
            if (
                not frozen["found"]
                or sum(normalized_capacities.values()) != len(eligible_account_ids)
            ):
                raise XPostError(
                    "x_post_pool_fifo_conflict",
                    "素材语言容量证据必须绑定冻结配置中的当前可用账号范围",
                    409,
                )
            selected_language_counts = {}
            for values in prepared:
                try:
                    language = canonical_drama_language(
                        values["material_language"]
                    )
                except ValueError as exc:
                    raise XPostError(
                        "x_account_drama_language_invalid", str(exc), 400
                    ) from None
                selected_language_counts[language] = (
                    selected_language_counts.get(language, 0) + 1
                )
            skipped_languages = {
                item["material_language"]
                for item in normalized_capacity_skips
            }
            if any(
                selected_language_counts.get(language, 0)
                != normalized_capacities.get(language, 0)
                for language in skipped_languages
            ):
                raise XPostError(
                    "x_post_pool_fifo_conflict",
                    "素材语言尚未达到冻结批次容量",
                    409,
                )

        timestamp = utc_now()
        slot_key = "xpost:schedule:v1:%s:%s:%s" % (
            source_type,
            run_date,
            publish_time.replace(":", ""),
        )
        columns = ("idempotency_key",) + QUEUE_LEDGER_FIELDS + QUEUE_FIELDS
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM x_post_schedule_run "
                "WHERE source_type=? AND run_date=? AND publish_time=?",
                (source_type, run_date, publish_time),
            ).fetchone()
            if existing:
                existing_account_ids = _schedule_account_ids(
                    _json_array(
                        existing["account_ids_json"],
                        "account_ids",
                    )
                )
                if (
                    int(existing["config_version"]) != config_version
                    or existing_account_ids != account_ids
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_schedule_run_exists",
                        "该时间点已存在不同范围的冻结计划",
                        409,
                    )
                existing_queues = conn.execute(
                    "SELECT q.*,COALESCE(d.route_version,0) AS route_version,"
                    "COALESCE(d.route_state,'') AS route_state,"
                    "COALESCE(d.resolved_delivery_mode,'') AS "
                    "resolved_delivery_mode,"
                    "COALESCE(d.preflight_width,0) AS preflight_width,"
                    "COALESCE(d.preflight_height,0) AS preflight_height,"
                    "COALESCE(d.resolved_at,'') AS resolved_at "
                    "FROM x_post_queue q LEFT JOIN "
                    "x_post_drama_delivery_route d ON d.queue_id=q.id "
                    "WHERE q.schedule_run_id=? "
                    "ORDER BY q.candidate_rank,q.id",
                    (existing["id"],),
                ).fetchall()
                if existing_queues:
                    if int(existing["expected_count"]) != len(prepared):
                        conn.rollback()
                        raise XPostError(
                            "x_post_schedule_run_exists",
                            "该时间点已存在不同数量的发布计划",
                            409,
                        )
                    replay_conflict = False
                    for row, values in zip(existing_queues, prepared):
                        if (
                            int(row["account_id"])
                            != int(values["account_id"])
                            or str(row["material_key"])
                            != str(values["material_key"])
                            or str(row["episode_key"])
                            != str(values["episode_key"])
                        ):
                            replay_conflict = True
                            continue
                        expected_mode = str(
                            values.get(
                                "_logical_delivery_mode",
                                values["delivery_mode"],
                            )
                        )
                        if (
                            source_type == "drama"
                            and expected_mode
                            == DURATION_PENDING_DELIVERY_MODE
                        ):
                            try:
                                route = self._assert_drama_duration_route_consistency(
                                    conn,
                                    row,
                                )
                            except XPostError:
                                replay_conflict = True
                                continue
                            if (
                                not route
                                or int(route["route_version"])
                                != DRAMA_DURATION_ROUTE_VERSION
                            ):
                                replay_conflict = True
                        elif (
                            str(row["delivery_mode"])
                            != str(values["delivery_mode"])
                            or int(row["relay_account_id"] or 0)
                            != int(values["relay_account_id"] or 0)
                            or str(row["relay_account_username"] or "")
                            != str(values["relay_account_username"] or "")
                        ):
                            replay_conflict = True
                    if replay_conflict:
                        conn.rollback()
                        raise XPostError(
                            "x_post_schedule_run_exists",
                            "该时间点已存在不同的发布计划",
                            409,
                        )
                    conn.commit()
                    item = self.get_schedule_run(existing["id"])
                    item["queues"] = [
                        _overlay_drama_delivery_route(_row_dict(row))
                        for row in existing_queues
                    ]
                    item["created"] = False
                    return item
                if int(existing["expected_count"]) != len(account_ids):
                    conn.rollback()
                    raise XPostError(
                        "x_post_storage_conflict",
                        "待建队列批次的冻结账号数量不一致",
                        500,
                    )
                if existing["status"] == "failed_preflight":
                    conn.rollback()
                    raise XPostError(
                        "x_post_schedule_run_exists",
                        "已失败批次不能补建发布计划",
                        409,
                    )
                if existing["status"] != "claimed":
                    conn.rollback()
                    raise XPostError(
                        "x_post_storage_conflict",
                        "已有时间点批次缺少冻结队列",
                        500,
                    )
                schedule_run_id = int(existing["id"])
            else:
                current_config = conn.execute(
                    "SELECT * FROM x_post_schedule_config "
                    "WHERE source_type=?",
                    (source_type,),
                ).fetchone()
                valid_current_slot = False
                if current_config and bool(current_config["enabled"]):
                    current_mode = _schedule_mode(
                        current_config["schedule_mode"]
                    )
                    if current_mode == "fixed":
                        valid_current_slot = bool(
                            schedule_mode == "fixed"
                            and int(current_config["version"])
                            == config_version
                            and _schedule_account_ids(
                                _json_array(
                                    current_config["account_ids_json"],
                                    "account_ids",
                                )
                            )
                            == account_ids
                            and publish_time
                            in _schedule_publish_times(
                                _json_array(
                                    current_config["publish_times_json"],
                                    "publish_times",
                                )
                            )
                        )
                    else:
                        plan_row = conn.execute(
                            "SELECT * FROM x_post_schedule_random_plan "
                            "WHERE source_type=? AND run_date=?",
                            (source_type, run_date),
                        ).fetchone()
                        plan = self._random_schedule_plan_item(plan_row)
                        valid_current_slot = bool(
                            schedule_mode == "random"
                            and plan
                            and plan["config_version"] == config_version
                            and plan["account_ids"] == account_ids
                            and publish_time in plan["publish_times"]
                        )
                if not valid_current_slot:
                    conn.rollback()
                    raise XPostError(
                        "x_post_schedule_config_changed",
                        "自动发布设置已变更，本时间点不再创建新队列",
                        409,
                    )
                schedule_run_id = None

            # The full configured scope is retained for audit. Only the actual
            # new plan's accounts must pass the write fence. A hold on an omitted
            # account must not poison healthy accounts in every later batch.
            account_blockers = read_account_publish_blockers(conn, account_ids)
            current_eligible_ids = [value for value in account_ids if value not in account_blockers]
            for account_id in prepared_account_ids:
                if account_id in account_blockers:
                    blocker = account_blockers[account_id]
                    conn.rollback()
                    raise XPostError(blocker["code"], blocker["message"], 409)
            if normalized_capacity_skips and current_eligible_ids != eligible_account_ids:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_account_state_changed",
                    "账号暂停状态在预检期间变化，未创建发布队列", 409,
                )

            if source_type == "material":
                snapshot_max_id = (
                    existing["material_pool_snapshot_max_id"]
                    if existing is not None else None
                )
                expected_pools = conn.execute(
                    "SELECT p.* FROM x_post_material_pool p "
                    "WHERE p.status='unpublished' "
                    "AND (? IS NULL OR p.id<=?) "
                    "AND (p.last_error_code='' OR p.last_error_code IN %s "
                    "OR p.last_error_code IN %s) "
                    "AND NOT EXISTS("
                    "SELECT 1 FROM x_post_queue q "
                    "WHERE q.pool_item_id=p.id "
                    "OR q.material_key=p.material_key"
                    ") "
                    "AND NOT EXISTS(SELECT 1 FROM x_post_manual_material_reservation r "
                    "WHERE r.material_key=p.material_key AND r.state='active') "
                    "ORDER BY p.created_at DESC,p.id DESC LIMIT 1000"
                    % (
                        _NONBLOCKING_MATERIAL_VALIDATION_SQL,
                        _REVALIDATABLE_MATERIAL_VALIDATION_SQL,
                    ),
                    (snapshot_max_id, snapshot_max_id),
                ).fetchall()
                if not _material_fifo_selection_matches(
                    expected_pools,
                    prepared,
                    current_eligible_ids,
                    premium_account_ids,
                    validation_cutoff=(
                        str(existing["updated_at"] or "")
                        if existing is not None
                        else ""
                    ),
                    capacity_skips=normalized_capacity_skips,
                    material_language_capacities=normalized_capacities,
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_pool_fifo_conflict",
                        "素材计划必须使用当前素材池最新的可用记录",
                        409,
                    )
                for values in prepared:
                    pool = conn.execute(
                        "SELECT * FROM x_post_material_pool WHERE id=?",
                        (values["pool_item_id"],),
                    ).fetchone()
                    if (
                        not pool
                        or pool["status"] != "unpublished"
                        or str(pool["material_key"]) != values["material_key"]
                        or str(pool["created_at"]) != values["pool_created_at"]
                    ):
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_unavailable",
                            "候选素材池记录已发布、已变更或不可用",
                            409,
                        )
                    if conn.execute(
                        "SELECT 1 FROM x_post_queue "
                        "WHERE pool_item_id=? OR material_key=?",
                        (
                            values["pool_item_id"],
                            values["material_key"],
                        ),
                    ).fetchone():
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_occupied",
                            "候选素材已被其他发布队列占用",
                            409,
                        )
                    pool_error_code = str(pool["last_error_code"] or "")
                    if pool_error_code in REVALIDATABLE_MATERIAL_VALIDATION_CODES:
                        cleared = conn.execute(
                            "UPDATE x_post_material_pool SET "
                            "last_checked_at=?,last_error_code='',"
                            "last_error_message='',updated_at=? "
                            "WHERE id=? AND status='unpublished' "
                            "AND last_error_code=?",
                            (
                                timestamp,
                                timestamp,
                                values["pool_item_id"],
                                pool_error_code,
                            ),
                        )
                        if int(cleared.rowcount or 0) != 1:
                            conn.rollback()
                            raise XPostError(
                                "x_post_pool_item_unavailable",
                                "候选素材复检状态已变更，请重试",
                                409,
                            )
            else:
                assignments = self._drama_assignment_candidates(
                    conn,
                    current_eligible_ids,
                    1000,
                    account_languages=account_languages or {
                        int(item["account_id"]): item["account_drama_language"]
                        for item in prepared
                    },
                    premium_account_ids=premium_account_ids,
                    configured_account_ids=account_ids,
                    allow_reserved_successors=bool(existing and existing["schedule_policy"] == target_random.POLICY),
                    profile_scope_key=drama_profile_scope_key,
                )
                expected_by_pool = {
                    int(item["id"]): item for item in assignments
                }
                expected_by_account = {
                    int(item["candidate_account_id"]): item
                    for item in assignments
                }
                free_assignment_account_ids = {
                    account_id
                    for account_id, item in expected_by_account.items()
                    if int(item["assigned_account_id"] or 0) == 0
                }
                actual_pool_ids = [
                    int(values["drama_pool_item_id"])
                    for values in prepared
                ]
                assignment_conflict = bool(
                    len(set(actual_pool_ids)) != len(actual_pool_ids)
                )
                for values in prepared:
                    pool_id = int(values["drama_pool_item_id"])
                    account_id = int(values["account_id"])
                    expected = expected_by_pool.get(pool_id)
                    account_assignment = expected_by_account.get(account_id)
                    if not expected or not account_assignment:
                        assignment_conflict = True
                        continue
                    owner_id = int(expected["assigned_account_id"] or 0)
                    if (
                        int(values["episode_number"])
                        != int(expected["next_sub_number"])
                        or (
                            owner_id > 0
                            and account_id != owner_id
                        )
                        or (
                            owner_id == 0
                            and account_id not in free_assignment_account_ids
                        )
                        or (
                            owner_id == 0 and drama_profile_scope_key is not None
                            and int(expected['candidate_account_id']) != account_id
                        )
                        or (
                            int(account_assignment["assigned_account_id"] or 0)
                            > 0
                            and int(account_assignment["id"]) != pool_id
                        )
                    ):
                        assignment_conflict = True
                if assignment_conflict:
                    conn.rollback()
                    raise XPostError(
                        "x_post_drama_assignment_conflict",
                        "短剧候选与当前账号固定归属或入池顺序不一致",
                        409,
                    )
                pool_by_id = expected_by_pool
                for values in prepared:
                    pool = pool_by_id.get(
                        int(values["drama_pool_item_id"])
                    )
                    if (
                        not pool
                        or str(pool["content_id"]) != values["content_id"]
                        or str(pool["created_at"])
                        != values["drama_pool_created_at"]
                        or int(pool["replay_generation"])
                        != int(values["drama_replay_generation"])
                        or int(values["episode_number"])
                        > int(pool["free_episode_count"])
                        or int(pool["assigned_account_id"] or 0)
                        not in (0, int(values["account_id"]))
                    ):
                        conn.rollback()
                        raise XPostError(
                            "x_post_drama_pool_item_unavailable",
                            "短剧池记录或免费剧集范围已变更",
                            409,
                        )
                    if conn.execute(
                        "SELECT 1 FROM x_post_queue WHERE episode_key=?",
                        (values["episode_key"],),
                    ).fetchone():
                        conn.rollback()
                        raise XPostError(
                            "x_post_drama_episode_already_used",
                            "短剧集数已被其他发布队列占用",
                            409,
                        )

            relay_values = [
                values
                for values in prepared
                if values["delivery_mode"] == PREMIUM_RELAY_REPOST_MODE
            ]
            if relay_values:
                if not relay_options:
                    conn.rollback()
                    raise XPostError(
                        "x_post_premium_relay_unavailable",
                        "No currently eligible Premium relay account is available",
                        409,
                    )
                relay_blockers = read_account_publish_blockers(
                    conn, [option[0] for option in relay_options]
                )
                relay_options = [option for option in relay_options if option[0] not in relay_blockers]
                if not relay_options:
                    conn.rollback()
                    raise XPostError(
                        "x_post_premium_relay_unavailable",
                        "同语言Premium转发源均被暂停，未创建发布队列", 409,
                    )
                relay_placeholders = ",".join("?" for _ in relay_options)
                relay_counts = {
                    account_id: 0
                    for account_id, _username, _language in relay_options
                }
                for row in conn.execute(
                    "SELECT relay_account_id,COUNT(*) AS assignment_count "
                    "FROM x_post_repost_ledger WHERE relay_account_id IN (%s) "
                    "GROUP BY relay_account_id"
                    % relay_placeholders,
                    tuple(
                        account_id
                        for account_id, _username, _language in relay_options
                    ),
                ).fetchall():
                    relay_counts[int(row["relay_account_id"])] = int(
                        row["assignment_count"]
                    )
                for values in relay_values:
                    selectable = [
                        option
                        for option in relay_options
                        if option[0] != int(values["account_id"])
                        and (
                            option[2] is None
                            or same_drama_language(
                                option[2], values["account_drama_language"]
                            )
                        )
                    ]
                    if not selectable:
                        conn.rollback()
                        raise XPostError(
                            "x_post_premium_relay_unavailable",
                            "No same-language eligible Premium relay account is available",
                            409,
                        )
                    if source_type == "material":
                        requested_relay_id = int(
                            values["relay_account_id"] or 0
                        )
                        selected = next(
                            (
                                option
                                for option in selectable
                                if option[0] == requested_relay_id
                            ),
                            None,
                        )
                        if selected is None:
                            conn.rollback()
                            raise XPostError(
                                "x_post_premium_relay_unavailable",
                                "Frozen material relay account is no longer eligible",
                                409,
                            )
                    else:
                        selected = min(
                            selectable,
                            key=lambda option: (
                                relay_counts[option[0]],
                                option[0],
                            ),
                        )
                    relay_account_id, relay_username, _relay_language = selected
                    values["relay_account_id"] = relay_account_id
                    values["relay_account_username"] = relay_username
                    relay_counts[relay_account_id] += 1

            partial_capacity = len(prepared) < len(account_ids)
            partial_capacity_message = (
                "配置账号%d个，本次已为%d个有正常可用%s的账号建队列，"
                "其余账号在本时间点跳过"
                % (
                    len(account_ids),
                    len(prepared),
                    "素材" if source_type == "material" else "短剧",
                )
            )
            if account_blockers:
                reasons = [value["message"] for value in account_blockers.values()]
                partial_capacity_message += "；" + "；".join(reasons)
                partial_capacity_message = partial_capacity_message[:240]
            if schedule_run_id is None:
                cursor = conn.execute(
                    """INSERT INTO x_post_schedule_run(slot_key,source_type,run_date,publish_time,timezone,config_version,account_ids_json,schedule_mode,body_template,random_template_enabled,status,expected_count,queued_count,started_at,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,?,?,?,?,?,?,?,?,'queued',?,?,?,?,?,2)""",
                    (
                        slot_key,
                        source_type,
                        run_date,
                        publish_time,
                        SCHEDULE_TIMEZONE,
                        config_version,
                        json.dumps(account_ids, separators=(",", ":")),
                        schedule_mode,
                        body_template,
                        int(random_template_enabled),
                        len(prepared),
                        len(prepared),
                        timestamp,
                        timestamp,
                        timestamp,
                    ),
                )
                schedule_run_id = int(cursor.lastrowid)
            else:
                conn.execute(
                    "UPDATE x_post_schedule_run SET status='queued',"
                    "config_version=?,account_ids_json=?,expected_count=?,"
                    "queued_count=?,published_count=0,failed_count=0,"
                    "unknown_count=0,error_code='',error_message='',"
                    "started_at=?,finished_at='',updated_at=? "
                    "WHERE id=? AND status='claimed'",
                    (
                        config_version,
                        json.dumps(account_ids, separators=(",", ":")),
                        len(prepared),
                        len(prepared),
                        timestamp,
                        timestamp,
                        schedule_run_id,
                    ),
                )
            if partial_capacity:
                conn.execute(
                    "UPDATE x_post_schedule_run SET error_code='',"
                    "error_message=?,updated_at=? WHERE id=?",
                    (
                        partial_capacity_message,
                        timestamp,
                        schedule_run_id,
                    ),
                )
            queue_ids = []
            placeholders = ",".join("?" for _field in columns)
            try:
                for values in prepared:
                    values["schedule_run_id"] = schedule_run_id
                    cursor = conn.execute(
                        "INSERT INTO x_post_queue("
                        + ",".join(columns)
                        + ",status,created_at,updated_at"
                        ") VALUES("
                        + placeholders
                        + ",'queued',?,?)",
                        tuple(values[field] for field in columns)
                        + (timestamp, timestamp),
                    )
                    queue_ids.append(int(cursor.lastrowid))
                    if (
                        values.get("_logical_delivery_mode")
                        == DURATION_PENDING_DELIVERY_MODE
                    ):
                        conn.execute(
                            "INSERT INTO x_post_drama_delivery_route("
                            "queue_id,route_version,route_state,"
                            "resolved_delivery_mode,preflight_width,"
                            "preflight_height,resolved_at,created_at,updated_at"
                            ") VALUES(?,?,'duration_pending','',0,0,'',?,?)",
                            (
                                int(cursor.lastrowid),
                                DRAMA_DURATION_ROUTE_VERSION,
                                timestamp,
                                timestamp,
                            ),
                        )
                    elif (
                        values["delivery_mode"]
                        == PREMIUM_RELAY_REPOST_MODE
                    ):
                        conn.execute(
                            "INSERT INTO x_post_repost_ledger("
                            "queue_id,run_date,target_account_id,"
                            "relay_account_id,status,created_at,updated_at"
                            ") VALUES(?,?,?,?,'reserved',?,?)",
                            (
                                int(cursor.lastrowid),
                                run_date,
                                int(values["account_id"]),
                                int(values["relay_account_id"]),
                                timestamp,
                                timestamp,
                            ),
                        )
                    if source_type == "material":
                        conn.execute(
                            "UPDATE x_post_material_pool SET "
                            "last_checked_at=?,last_error_code='',"
                            "last_error_message='',updated_at=? "
                            "WHERE id=? AND status='unpublished'",
                            (
                                timestamp,
                                timestamp,
                                values["pool_item_id"],
                            ),
                        )
                    else:
                        pool = pool_by_id[
                            int(values["drama_pool_item_id"])
                        ]
                        if int(pool["assigned_account_id"] or 0) == 0:
                            if drama_profile_scope_key is not None:
                                conn.execute("UPDATE x_post_drama_profile_assignment SET queue_id=? WHERE scope_key=? AND pool_item_id=? AND replay_generation=? AND account_id=? AND queue_id IS NULL",
                                    (int(cursor.lastrowid), drama_profile_scope_key, int(pool['id']), int(pool['replay_generation']), int(values['account_id'])))
                            assignment_cursor = conn.execute(
                                "UPDATE x_post_drama_pool SET status='active',"
                                "assigned_account_id=?,assigned_at=?,"
                                "assigned_source_queue_id=?,drama_name=?,"
                                "description=?,language=?,labels=?,name_tag=?,"
                                "priority_at='',priority_by_user_id='',"
                                "priority_by_name='',"
                                "last_checked_at=?,last_error_code='',"
                                "last_error_message='',updated_at=? "
                                "WHERE id=? AND assigned_account_id=0 "
                                "AND replay_generation=?",
                                (
                                    values["account_id"],
                                    timestamp,
                                    int(cursor.lastrowid),
                                    values["drama_name"],
                                    values["description"],
                                    values["material_language"],
                                    values["tag"],
                                    values["name_tag"],
                                    timestamp,
                                    timestamp,
                                    values["drama_pool_item_id"],
                                    values["drama_replay_generation"],
                                ),
                            )
                            if assignment_cursor.rowcount != 1:
                                raise XPostError(
                                    "x_post_drama_assignment_conflict",
                                    "短剧已被其他账号绑定",
                                    409,
                                )
                        else:
                            conn.execute(
                                "UPDATE x_post_drama_pool SET status='active',"
                                "drama_name=?,description=?,language=?,labels=?,"
                                "name_tag=?,last_checked_at=?,last_error_code='',"
                                "last_error_message='',updated_at=? WHERE id=?",
                                (
                                    values["drama_name"],
                                    values["description"],
                                    values["material_language"],
                                    values["tag"],
                                    values["name_tag"],
                                    timestamp,
                                    timestamp,
                                    values["drama_pool_item_id"],
                                ),
                            )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError(
                    "x_post_storage_conflict",
                    "X定时发布计划唯一约束冲突",
                    409,
                ) from exc
            conn.commit()
        item = self.get_schedule_run(schedule_run_id)
        item["queues"] = [
            self.get_queue(queue_id) for queue_id in queue_ids
        ]
        item["created"] = True
        return item

    def create_daily_plan(
        self, run_date, source_date, candidates, require_pool=False
    ):
        run_date = _date_value(run_date, "run_date")
        source_date = _date_value(source_date, "source_date")
        if (
            datetime.strptime(run_date, "%Y-%m-%d").date()
            - datetime.strptime(source_date, "%Y-%m-%d").date()
        ).days != 1:
            raise XPostError("invalid_request", "source_date必须是run_date前一天", 400)
        batch_size = len(candidates) if isinstance(candidates, list) else 0
        if batch_size < 1 or batch_size > MAX_DAILY_BATCH_SIZE:
            raise XPostError(
                "x_post_daily_candidate_shortage",
                "每日计划必须一次提交1到%s个候选" % MAX_DAILY_BATCH_SIZE,
                409,
            )
        policy_run = self.get_run_by_date(run_date)
        prepared = []
        account_ids = set()
        material_keys = set()
        pool_item_ids = set()
        for index, candidate in enumerate(candidates, 1):
            payload = dict(candidate) if isinstance(candidate, dict) else candidate
            if isinstance(payload, dict) and _date_value(payload.get("source_date"), "source_date") != source_date:
                raise XPostError("invalid_request", "候选source_date与每日批次不一致", 400)
            values = self._queue_payload(
                payload,
                run_date=run_date,
                candidate_rank=index,
                duration_policy_version=duration_policy.version(policy_run or None),
                require_compliance=True,
            )
            values["idempotency_key"] = "xpost:daily:%s:%s" % (run_date, values["account_id"])
            if values["account_id"] in account_ids:
                raise XPostError("invalid_request", "每日计划账号必须互不相同", 400)
            if values["material_key"] in material_keys:
                raise XPostError("invalid_request", "每日计划素材必须互不相同", 400)
            if require_pool and values["pool_item_id"] is None:
                raise XPostError(
                    "x_post_pool_required",
                    "正式每日计划候选必须来自素材池",
                    409,
                )
            if values["pool_item_id"] is not None:
                if values["pool_item_id"] in pool_item_ids:
                    raise XPostError("invalid_request", "每日计划素材池记录必须互不相同", 400)
                pool_item_ids.add(values["pool_item_id"])
            account_ids.add(values["account_id"])
            material_keys.add(values["material_key"])
            prepared.append(values)
        if pool_item_ids and len(pool_item_ids) != len(prepared):
            raise XPostError(
                "invalid_request",
                "每日计划候选必须全部来自素材池或全部不关联素材池",
                400,
            )

        timestamp = utc_now()
        columns = ("idempotency_key",) + QUEUE_LEDGER_FIELDS + QUEUE_FIELDS
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing_run = conn.execute(
                "SELECT * FROM x_post_daily_run WHERE run_date=?",
                (run_date,),
            ).fetchone()
            run_id = None
            if existing_run:
                if (
                    str(existing_run["source_date"]) != source_date
                    or int(existing_run["expected_count"]) != batch_size
                ):
                    conn.rollback()
                    raise XPostError("x_post_daily_run_exists", "该日期已存在不同的X发布批次", 409)
                existing_queues = conn.execute(
                    "SELECT * FROM x_post_queue WHERE run_id=? ORDER BY candidate_rank,id",
                    (existing_run["id"],),
                ).fetchall()
                if len(existing_queues) == batch_size:
                    expected = [
                        (
                            int(values["account_id"]),
                            values["material_key"],
                            values["pool_item_id"],
                        )
                        for values in prepared
                    ]
                    actual = [
                        (
                            int(row["account_id"]),
                            str(row["material_key"]),
                            int(row["pool_item_id"])
                            if row["pool_item_id"] is not None
                            else None,
                        )
                        for row in existing_queues
                    ]
                    if actual != expected:
                        conn.rollback()
                        raise XPostError(
                            "x_post_daily_run_exists",
                            "该日期已存在不同的X发布批次",
                            409,
                        )
                    conn.commit()
                    item = _row_dict(existing_run)
                    item["queues"] = [_row_dict(row) for row in existing_queues]
                    item["created"] = False
                    return item
                if existing_queues or existing_run["status"] != "failed_preflight":
                    conn.rollback()
                    raise XPostError("x_post_storage_conflict", "已有每日批次队列数量异常", 500)
                run_id = int(existing_run["id"])

            previous_pool_order = None
            for values in prepared:
                if values["pool_item_id"] is not None:
                    pool = conn.execute(
                        "SELECT * FROM x_post_material_pool WHERE id=?",
                        (values["pool_item_id"],),
                    ).fetchone()
                    if not pool:
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_not_found",
                            "候选素材池记录不存在",
                            404,
                        )
                    if (
                        pool["status"] != "unpublished"
                        or str(pool["material_key"]) != values["material_key"]
                        or str(pool["created_at"]) != values["pool_created_at"]
                    ):
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_unavailable",
                            "候选素材池记录已发布、已变更或与素材不一致",
                            409,
                        )
                    if conn.execute(
                        "SELECT 1 FROM x_post_queue "
                        "WHERE pool_item_id=? OR material_key=?",
                        (values["pool_item_id"], values["material_key"]),
                    ).fetchone():
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_occupied",
                            "候选素材池记录已被发布队列占用",
                            409,
                        )
                    pool_order = (str(pool["created_at"]), int(pool["id"]))
                    if previous_pool_order is not None and pool_order >= previous_pool_order:
                        conn.rollback()
                        raise XPostError(
                            "invalid_request",
                            "每日计划必须按素材池创建时间倒序提交",
                            400,
                        )
                    previous_pool_order = pool_order
                elif conn.execute(
                    "SELECT 1 FROM x_post_material_pool WHERE material_key=?",
                    (values["material_key"],),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_pool_item_occupied",
                        "候选素材已进入素材池，正式队列必须绑定对应素材池记录",
                        409,
                    )
                if conn.execute(
                    "SELECT id FROM x_post_queue WHERE material_key=?",
                    (values["material_key"],),
                ).fetchone():
                    conn.rollback()
                    raise XPostError("x_post_material_already_used", "候选素材已被X发布队列占用", 409)
                if conn.execute(
                    "SELECT id FROM x_post_queue WHERE account_id=? AND run_date=?",
                    (values["account_id"], run_date),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_account_day_already_reserved",
                        "候选X账号当日已有发布队列",
                        409,
                    )

            if run_id is None:
                cursor = conn.execute(
                    """INSERT INTO x_post_daily_run(run_date,source_date,status,expected_count,queued_count,started_at,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,'queued',?,?,?,?,?,2)""",
                    (
                        run_date,
                        source_date,
                        batch_size,
                        batch_size,
                        timestamp,
                        timestamp,
                        timestamp,
                    ),
                )
                run_id = int(cursor.lastrowid)
            else:
                conn.execute(
                    "UPDATE x_post_daily_run SET status='queued',expected_count=?,queued_count=?,published_count=0,"
                    "failed_count=0,unknown_count=0,error_code='',error_message='',started_at=?,"
                    "finished_at='',updated_at=? WHERE id=? AND status='failed_preflight'",
                    (batch_size, batch_size, timestamp, timestamp, run_id),
                )
            queue_ids = []
            placeholders = ",".join("?" for _field in columns)
            try:
                for values in prepared:
                    values["run_id"] = run_id
                    queue_cursor = conn.execute(
                        "INSERT INTO x_post_queue(%s,status,created_at,updated_at) "
                        "VALUES(%s,'queued',?,?)" % (",".join(columns), placeholders),
                        tuple(values[field] for field in columns) + (timestamp, timestamp),
                    )
                    queue_ids.append(int(queue_cursor.lastrowid))
                    if values["pool_item_id"] is not None:
                        conn.execute(
                            "UPDATE x_post_material_pool SET last_checked_at=?,"
                            "last_error_code='',last_error_message='',updated_at=? "
                            "WHERE id=? AND status='unpublished'",
                            (timestamp, timestamp, values["pool_item_id"]),
                        )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError("x_post_storage_conflict", "每日X发布计划唯一约束冲突", 409) from exc
            conn.commit()
        item = self.get_run(run_id)
        item["queues"] = [self.get_queue(queue_id) for queue_id in queue_ids]
        item["created"] = True
        return item

    @staticmethod
    def _catchup_parent_context(
        conn,
        run_date,
        source_date,
        parent_run_id,
        configured_account_ids,
        exclude_catchup_run_id=None,
    ):
        parent = conn.execute(
            "SELECT * FROM x_post_daily_run WHERE id=?",
            (parent_run_id,),
        ).fetchone()
        if (
            not parent
            or str(parent["run_date"]) != run_date
            or str(parent["source_date"]) != source_date
            or str(parent["status"]) != "completed"
            or int(parent["expected_count"]) != 3
            or int(parent["queued_count"]) != 3
            or int(parent["published_count"]) != 3
            or int(parent["failed_count"]) != 0
            or int(parent["unknown_count"]) != 0
        ):
            raise XPostError(
                "x_post_catchup_parent_not_ready",
                "原每日批次必须为无失败、无未知结果的3/3已完成批次",
                409,
            )
        parent_queues = conn.execute(
            """
            SELECT q.account_id,q.status AS queue_status,
                   l.status AS log_status,COALESCE(l.unknown_outcome,0) AS unknown_outcome
              FROM x_post_queue q
              LEFT JOIN x_post_publish_log l ON l.queue_id=q.id
             WHERE q.run_id=?
             ORDER BY q.candidate_rank,q.id
            """,
            (parent_run_id,),
        ).fetchall()
        parent_accounts = tuple(int(row["account_id"]) for row in parent_queues)
        if (
            len(parent_queues) != 3
            or len(set(parent_accounts)) != 3
            or any(account_id not in configured_account_ids for account_id in parent_accounts)
            or any(
                str(row["queue_status"]) != "published"
                or str(row["log_status"]) != "published"
                or int(row["unknown_outcome"] or 0) != 0
                for row in parent_queues
            )
        ):
            raise XPostError(
                "x_post_catchup_parent_not_ready",
                "原每日批次队列必须全部确认发布且属于当前配置",
                409,
            )
        if exclude_catchup_run_id is None:
            occupied_rows = conn.execute(
                "SELECT account_id FROM x_post_queue WHERE run_date=?",
                (run_date,),
            ).fetchall()
        else:
            occupied_rows = conn.execute(
                "SELECT account_id FROM x_post_queue WHERE run_date=? "
                "AND (catchup_run_id IS NULL OR catchup_run_id<>?)",
                (run_date, exclude_catchup_run_id),
            ).fetchall()
        occupied_accounts = {
            int(row["account_id"])
            for row in occupied_rows
        }
        missing_accounts = tuple(
            account_id
            for account_id in configured_account_ids
            if account_id not in occupied_accounts
        )
        return parent, parent_accounts, missing_accounts

    @staticmethod
    def _catchup_item(row):
        item = _row_dict(row)
        if item is None:
            return None
        item["account_ids"] = list(
            _stored_account_ids(
                item.pop("account_ids_json", ""),
                item.get("expected_count"),
            )
        )
        item["batch_kind"] = "catchup"
        return item

    @staticmethod
    def _catchup_key(run_date, parent_run_id, reason):
        return "xpost:catchup:%s:%s:%s" % (
            reason,
            run_date,
            parent_run_id,
        )

    def get_catchup_run(self, catchup_run_id):
        catchup_run_id = _positive_int(catchup_run_id, "catchup_run_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT * FROM x_post_catchup_run WHERE id=?",
                (catchup_run_id,),
            ).fetchone()
        if not row:
            raise XPostError(
                "x_post_catchup_run_not_found",
                "补发批次不存在",
                404,
            )
        return self._catchup_item(row)

    def query_catchup_plan(
        self,
        run_date,
        parent_run_id,
        reason="scope_expansion_v1",
    ):
        run_date = _date_value(run_date, "run_date")
        parent_run_id = _positive_int(parent_run_id, "parent_run_id")
        reason = _catchup_reason(reason)
        run_fields = (
            "duration_policy_version",
            "id",
            "parent_run_id",
            "catchup_key",
            "run_date",
            "source_date",
            "reason",
            "account_ids_json",
            "status",
            "expected_count",
            "queued_count",
            "published_count",
            "failed_count",
            "unknown_count",
            "error_code",
            "error_message",
            "started_at",
            "finished_at",
            "created_at",
            "updated_at",
        )
        queue_fields = (
            "duration_policy_version",
            "id",
            "run_id",
            "catchup_run_id",
            "run_date",
            "source_date",
            "account_id",
            "candidate_rank",
            "status",
            "created_at",
            "updated_at",
        )
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN")
            run_row = conn.execute(
                "SELECT %s FROM x_post_catchup_run "
                "WHERE parent_run_id=? AND run_date=? AND reason=?"
                % ",".join(run_fields),
                (parent_run_id, run_date, reason),
            ).fetchone()
            if run_row:
                queue_rows = conn.execute(
                    "SELECT %s FROM x_post_queue WHERE catchup_run_id=? "
                    "ORDER BY candidate_rank,id"
                    % ",".join(queue_fields),
                    (run_row["id"],),
                ).fetchall()
            else:
                queue_rows = []
            conn.commit()
        if not run_row:
            return {"found": False, "run": None, "queues": []}
        run_item = self._catchup_item(run_row)
        return {
            "found": True,
            "run": run_item,
            "queues": [
                dict(_row_dict(row), batch_kind="catchup")
                for row in queue_rows
            ],
        }

    def create_catchup_plan(
        self,
        run_date,
        source_date,
        parent_run_id,
        reason,
        candidates,
        configured_account_ids,
        require_pool=True,
    ):
        run_date = _date_value(run_date, "run_date")
        source_date = _date_value(source_date, "source_date")
        parent_run_id = _positive_int(parent_run_id, "parent_run_id")
        reason = _catchup_reason(reason)
        configured_account_ids = _configured_account_scope(
            configured_account_ids
        )
        if (
            datetime.strptime(run_date, "%Y-%m-%d").date()
            - datetime.strptime(source_date, "%Y-%m-%d").date()
        ).days != 1:
            raise XPostError(
                "invalid_request",
                "source_date必须是run_date前一天",
                400,
            )
        batch_size = len(candidates) if isinstance(candidates, list) else 0
        if batch_size < 1 or batch_size > MAX_DAILY_BATCH_SIZE:
            raise XPostError(
                "x_post_catchup_candidate_shortage",
                "补发计划必须一次提交1到%s个候选"
                % MAX_DAILY_BATCH_SIZE,
                409,
            )

        with contextlib.closing(_connect(self.db_path)) as policy_conn:
            policy_run = policy_conn.execute(
                "SELECT duration_policy_version FROM x_post_catchup_run WHERE run_date=? AND parent_run_id=? AND reason=?",
                (run_date, parent_run_id, reason),
            ).fetchone()
        prepared = []
        account_ids = set()
        material_keys = set()
        pool_item_ids = set()
        for index, candidate in enumerate(candidates, 1):
            payload = (
                dict(candidate)
                if isinstance(candidate, dict)
                else candidate
            )
            if (
                isinstance(payload, dict)
                and _date_value(
                    payload.get("source_date"),
                    "source_date",
                )
                != source_date
            ):
                raise XPostError(
                    "invalid_request",
                    "候选source_date与补发批次不一致",
                    400,
                )
            values = self._queue_payload(
                payload,
                run_date=run_date,
                candidate_rank=index,
                duration_policy_version=duration_policy.version(policy_run),
                require_compliance=True,
            )
            values["run_id"] = None
            values["catchup_run_id"] = None
            values["idempotency_key"] = (
                "xpost:catchup:v1:%s:%s"
                % (run_date, values["account_id"])
            )
            if values["account_id"] in account_ids:
                raise XPostError(
                    "invalid_request",
                    "补发计划账号必须互不相同",
                    400,
                )
            if values["material_key"] in material_keys:
                raise XPostError(
                    "invalid_request",
                    "补发计划素材必须互不相同",
                    400,
                )
            if require_pool and values["pool_item_id"] is None:
                raise XPostError(
                    "x_post_pool_required",
                    "正式补发计划候选必须来自素材池",
                    409,
                )
            if values["pool_item_id"] is not None:
                if values["pool_item_id"] in pool_item_ids:
                    raise XPostError(
                        "invalid_request",
                        "补发计划素材池记录必须互不相同",
                        400,
                    )
                pool_item_ids.add(values["pool_item_id"])
            account_ids.add(values["account_id"])
            material_keys.add(values["material_key"])
            prepared.append(values)
        if pool_item_ids and len(pool_item_ids) != len(prepared):
            raise XPostError(
                "invalid_request",
                "补发计划候选必须全部来自素材池或全部不关联素材池",
                400,
            )

        timestamp = utc_now()
        columns = (
            ("idempotency_key",)
            + QUEUE_LEDGER_FIELDS
            + QUEUE_FIELDS
        )
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing_run = conn.execute(
                "SELECT * FROM x_post_catchup_run WHERE parent_run_id=?",
                (parent_run_id,),
            ).fetchone()
            exclude_id = (
                int(existing_run["id"])
                if existing_run
                else None
            )
            _parent, _parent_accounts, missing_accounts = (
                self._catchup_parent_context(
                    conn,
                    run_date,
                    source_date,
                    parent_run_id,
                    configured_account_ids,
                    exclude_catchup_run_id=exclude_id,
                )
            )
            requested_accounts = tuple(
                int(values["account_id"])
                for values in prepared
            )
            if (
                not missing_accounts
                or requested_accounts != missing_accounts
                or batch_size != len(missing_accounts)
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_catchup_scope_mismatch",
                    "补发候选账号必须严格等于当前配置减去当日已有队列",
                    409,
                )
            expected_key = self._catchup_key(
                run_date,
                parent_run_id,
                reason,
            )
            account_ids_json = json.dumps(
                list(missing_accounts),
                separators=(",", ":"),
            )
            catchup_run_id = None
            if existing_run:
                stored_accounts = _stored_account_ids(
                    existing_run["account_ids_json"],
                    existing_run["expected_count"],
                )
                if (
                    str(existing_run["catchup_key"]) != expected_key
                    or str(existing_run["run_date"]) != run_date
                    or str(existing_run["source_date"]) != source_date
                    or str(existing_run["reason"]) != reason
                    or stored_accounts != missing_accounts
                    or int(existing_run["expected_count"])
                    != batch_size
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_catchup_run_exists",
                        "该每日批次已存在不同范围的补发批次",
                        409,
                    )
                existing_queues = conn.execute(
                    "SELECT * FROM x_post_queue "
                    "WHERE catchup_run_id=? "
                    "ORDER BY candidate_rank,id",
                    (existing_run["id"],),
                ).fetchall()
                if len(existing_queues) == batch_size:
                    expected = [
                        (
                            int(values["account_id"]),
                            values["material_key"],
                            values["pool_item_id"],
                        )
                        for values in prepared
                    ]
                    actual = [
                        (
                            int(row["account_id"]),
                            str(row["material_key"]),
                            int(row["pool_item_id"])
                            if row["pool_item_id"] is not None
                            else None,
                        )
                        for row in existing_queues
                    ]
                    if actual != expected:
                        conn.rollback()
                        raise XPostError(
                            "x_post_catchup_run_exists",
                            "该每日批次已存在不同的补发计划",
                            409,
                        )
                    conn.commit()
                    item = self._catchup_item(existing_run)
                    item["queues"] = [
                        _row_dict(row)
                        for row in existing_queues
                    ]
                    item["created"] = False
                    return item
                if (
                    existing_queues
                    or existing_run["status"] != "failed_preflight"
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_storage_conflict",
                        "已有补发批次队列数量异常",
                        500,
                    )
                catchup_run_id = int(existing_run["id"])

            previous_pool_order = None
            for values in prepared:
                if values["pool_item_id"] is not None:
                    pool = conn.execute(
                        "SELECT * FROM x_post_material_pool WHERE id=?",
                        (values["pool_item_id"],),
                    ).fetchone()
                    if not pool:
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_not_found",
                            "候选素材池记录不存在",
                            404,
                        )
                    if (
                        pool["status"] != "unpublished"
                        or str(pool["material_key"])
                        != values["material_key"]
                        or str(pool["created_at"])
                        != values["pool_created_at"]
                    ):
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_unavailable",
                            "候选素材池记录已发布、已变更或与素材不一致",
                            409,
                        )
                    if conn.execute(
                        "SELECT 1 FROM x_post_queue "
                        "WHERE pool_item_id=? OR material_key=?",
                        (
                            values["pool_item_id"],
                            values["material_key"],
                        ),
                    ).fetchone():
                        conn.rollback()
                        raise XPostError(
                            "x_post_pool_item_occupied",
                            "候选素材池记录已被发布队列占用",
                            409,
                        )
                    pool_order = (
                        str(pool["created_at"]),
                        int(pool["id"]),
                    )
                    if (
                        previous_pool_order is not None
                        and pool_order >= previous_pool_order
                    ):
                        conn.rollback()
                        raise XPostError(
                            "invalid_request",
                            "补发计划必须按素材池创建时间倒序提交",
                            400,
                        )
                    previous_pool_order = pool_order
                elif conn.execute(
                    "SELECT 1 FROM x_post_material_pool "
                    "WHERE material_key=?",
                    (values["material_key"],),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_pool_item_occupied",
                        "候选素材已进入素材池，正式队列必须绑定对应素材池记录",
                        409,
                    )
                if conn.execute(
                    "SELECT id FROM x_post_queue WHERE material_key=?",
                    (values["material_key"],),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_material_already_used",
                        "候选素材已被X发布队列占用",
                        409,
                    )
                if conn.execute(
                    "SELECT id FROM x_post_queue "
                    "WHERE account_id=? AND run_date=?",
                    (values["account_id"], run_date),
                ).fetchone():
                    conn.rollback()
                    raise XPostError(
                        "x_post_account_day_already_reserved",
                        "候选X账号当日已有发布队列",
                        409,
                    )

            if catchup_run_id is None:
                cursor = conn.execute(
                    """INSERT INTO x_post_catchup_run(parent_run_id,catchup_key,run_date,source_date,reason,account_ids_json,status,expected_count,queued_count,started_at,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,?,?,?,?,'queued',?,?,?,?,?,2)""",
                    (
                        parent_run_id,
                        expected_key,
                        run_date,
                        source_date,
                        reason,
                        account_ids_json,
                        batch_size,
                        batch_size,
                        timestamp,
                        timestamp,
                        timestamp,
                    ),
                )
                catchup_run_id = int(cursor.lastrowid)
            else:
                conn.execute(
                    "UPDATE x_post_catchup_run SET status='queued',"
                    "expected_count=?,queued_count=?,published_count=0,"
                    "failed_count=0,unknown_count=0,error_code='',"
                    "error_message='',started_at=?,finished_at='',"
                    "updated_at=? WHERE id=? AND status='failed_preflight'",
                    (
                        batch_size,
                        batch_size,
                        timestamp,
                        timestamp,
                        catchup_run_id,
                    ),
                )

            queue_ids = []
            placeholders = ",".join("?" for _field in columns)
            try:
                for values in prepared:
                    values["catchup_run_id"] = catchup_run_id
                    queue_cursor = conn.execute(
                        "INSERT INTO x_post_queue("
                        "%s,status,created_at,updated_at"
                        ") VALUES(%s,'queued',?,?)"
                        % (",".join(columns), placeholders),
                        tuple(values[field] for field in columns)
                        + (timestamp, timestamp),
                    )
                    queue_ids.append(int(queue_cursor.lastrowid))
                    if values["pool_item_id"] is not None:
                        conn.execute(
                            "UPDATE x_post_material_pool "
                            "SET last_checked_at=?,last_error_code='',"
                            "last_error_message='',updated_at=? "
                            "WHERE id=? AND status='unpublished'",
                            (
                                timestamp,
                                timestamp,
                                values["pool_item_id"],
                            ),
                        )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError(
                    "x_post_storage_conflict",
                    "补发计划唯一约束冲突",
                    409,
                ) from exc
            conn.commit()
        item = self.get_catchup_run(catchup_run_id)
        item["queues"] = [
            self.get_queue(queue_id)
            for queue_id in queue_ids
        ]
        item["created"] = True
        return item

    def record_catchup_failure(
        self,
        run_date,
        source_date,
        parent_run_id,
        reason,
        expected_missing_count,
        configured_account_ids,
        error_code,
        error_message,
    ):
        run_date = _date_value(run_date, "run_date")
        source_date = _date_value(source_date, "source_date")
        parent_run_id = _positive_int(parent_run_id, "parent_run_id")
        reason = _catchup_reason(reason)
        expected_missing_count = _positive_int(
            expected_missing_count,
            "expected_missing_count",
        )
        if expected_missing_count > MAX_DAILY_BATCH_SIZE:
            raise XPostError(
                "invalid_request",
                "expected_missing_count不能超过%s"
                % MAX_DAILY_BATCH_SIZE,
                400,
            )
        configured_account_ids = _configured_account_scope(
            configured_account_ids
        )
        if (
            datetime.strptime(run_date, "%Y-%m-%d").date()
            - datetime.strptime(source_date, "%Y-%m-%d").date()
        ).days != 1:
            raise XPostError(
                "invalid_request",
                "source_date必须是run_date前一天",
                400,
            )
        try:
            code = _clean_token(
                error_code or "x_post_catchup_preflight_failed",
                "error code",
                64,
            )
        except ValueError:
            raise XPostError(
                "invalid_request",
                "error_code无效",
                400,
            ) from None
        message = redact_text(error_message, 500)
        if not message:
            message = "X补发批次预检失败"
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM x_post_catchup_run WHERE parent_run_id=?",
                (parent_run_id,),
            ).fetchone()
            exclude_id = int(existing["id"]) if existing else None
            _parent, _parent_accounts, missing_accounts = (
                self._catchup_parent_context(
                    conn,
                    run_date,
                    source_date,
                    parent_run_id,
                    configured_account_ids,
                    exclude_catchup_run_id=exclude_id,
                )
            )
            if (
                not missing_accounts
                or len(missing_accounts) != expected_missing_count
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_catchup_scope_mismatch",
                    "补发失败记录数量与当日缺失账号范围不一致",
                    409,
                )
            expected_key = self._catchup_key(
                run_date,
                parent_run_id,
                reason,
            )
            account_ids_json = json.dumps(
                list(missing_accounts),
                separators=(",", ":"),
            )
            if existing:
                stored_accounts = _stored_account_ids(
                    existing["account_ids_json"],
                    existing["expected_count"],
                )
                if (
                    str(existing["catchup_key"]) != expected_key
                    or str(existing["run_date"]) != run_date
                    or str(existing["source_date"]) != source_date
                    or str(existing["reason"]) != reason
                    or stored_accounts != missing_accounts
                    or int(existing["expected_count"])
                    != expected_missing_count
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_catchup_run_exists",
                        "该每日批次已存在不同范围的补发批次",
                        409,
                    )
                queue_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM x_post_queue "
                        "WHERE catchup_run_id=?",
                        (existing["id"],),
                    ).fetchone()[0]
                )
                if queue_count:
                    conn.commit()
                    item = self._catchup_item(existing)
                    item["recorded"] = False
                    return item
                if (
                    existing["status"] == "failed_preflight"
                    and existing["error_code"] == code
                    and existing["error_message"] == message
                ):
                    conn.commit()
                    item = self._catchup_item(existing)
                    item["recorded"] = False
                    return item
                conn.execute(
                    "UPDATE x_post_catchup_run "
                    "SET status='failed_preflight',queued_count=0,"
                    "published_count=0,failed_count=0,unknown_count=0,"
                    "error_code=?,error_message=?,finished_at=?,updated_at=? "
                    "WHERE id=?",
                    (
                        code,
                        message,
                        timestamp,
                        timestamp,
                        existing["id"],
                    ),
                )
                catchup_run_id = int(existing["id"])
                recorded = True
            else:
                cursor = conn.execute(
                    """INSERT INTO x_post_catchup_run(parent_run_id,catchup_key,run_date,source_date,reason,account_ids_json,status,expected_count,queued_count,error_code,error_message,started_at,finished_at,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,?,?,?,?,'failed_preflight',?,0,?,?,?,?,?,?,2)""",
                    (
                        parent_run_id,
                        expected_key,
                        run_date,
                        source_date,
                        reason,
                        account_ids_json,
                        expected_missing_count,
                        code,
                        message,
                        timestamp,
                        timestamp,
                        timestamp,
                        timestamp,
                    ),
                )
                catchup_run_id = int(cursor.lastrowid)
                recorded = True
            conn.commit()
        item = self.get_catchup_run(catchup_run_id)
        item["recorded"] = recorded
        return item

    def get_queue(self, queue_id):
        queue_id = _positive_int(queue_id, "queue_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT q.*,COALESCE(r.status,'') AS repost_status,"
                "COALESCE(d.route_version,0) AS route_version,"
                "COALESCE(d.route_state,'') AS route_state,"
                "COALESCE(d.resolved_delivery_mode,'') AS "
                "resolved_delivery_mode,"
                "COALESCE(d.preflight_width,0) AS preflight_width,"
                "COALESCE(d.preflight_height,0) AS preflight_height,"
                "COALESCE(d.resolved_at,'') AS resolved_at "
                "FROM x_post_queue q LEFT JOIN x_post_repost_ledger r "
                "ON r.queue_id=q.id LEFT JOIN "
                "x_post_drama_delivery_route d ON d.queue_id=q.id "
                "WHERE q.id=?",
                (queue_id,),
            ).fetchone()
        if not row:
            raise XPostError("x_post_queue_not_found", "发布队列记录不存在", 404)
        return _overlay_drama_delivery_route(_row_dict(row))

    def get_repost_ledger(self, queue_id):
        queue_id = _positive_int(queue_id, "queue_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT * FROM x_post_repost_ledger WHERE queue_id=?",
                (queue_id,),
            ).fetchone()
        if not row:
            raise XPostError(
                "x_post_repost_ledger_not_found",
                "X repost ledger was not found",
                404,
            )
        return _row_dict(row)

    @staticmethod
    def _assert_drama_duration_route_consistency(conn, queue):
        if not queue:
            raise XPostError(
                "x_post_storage_conflict",
                "短剧发布队列不存在",
                500,
            )
        route = conn.execute(
            "SELECT * FROM x_post_drama_delivery_route WHERE queue_id=?",
            (int(queue["id"]),),
        ).fetchone()
        if route is None:
            return None
        log = conn.execute(
            "SELECT * FROM x_post_publish_log WHERE queue_id=?",
            (int(queue["id"]),),
        ).fetchone()
        ledger = conn.execute(
            "SELECT * FROM x_post_repost_ledger WHERE queue_id=?",
            (int(queue["id"]),),
        ).fetchone()
        state = str(route["route_state"] or "")
        mode = str(route["resolved_delivery_mode"] or "")
        width = int(route["preflight_width"] or 0)
        height = int(route["preflight_height"] or 0)
        raw_mode = str(queue["delivery_mode"] or "")
        common_invalid = bool(
            int(route["route_version"] or 0)
            != DRAMA_DURATION_ROUTE_VERSION
            or str(queue["source_type"] or "") != "drama"
            or queue["schedule_run_id"] is None
            or state not in DRAMA_ROUTE_STATES
        )
        if state == DRAMA_ROUTE_PENDING:
            invalid = bool(
                common_invalid
                or mode
                or str(route["resolved_at"] or "")
                or width != 0
                or height != 0
                or raw_mode != DIRECT_DELIVERY_MODE
                or int(queue["relay_account_id"] or 0) != 0
                or str(queue["relay_account_username"] or "")
                or str(queue["status"] or "") != "queued"
                or str(queue["media_validation_mode"] or "")
                != MEDIA_VALIDATION_DEFERRED
                or str(queue["original_material_url"] or "")
                or str(queue["media_repair_trigger_code"] or "")
                or str(queue["media_repair_job_key"] or "")
                or str(queue["media_repair_profile"] or "")
                or str(queue["media_repair_source_sha256"] or "")
                or str(queue["preflight_sha256"] or "")
                or int(queue["preflight_size"] or 0) != 0
                or float(queue["preflight_duration"] or 0) != 0
                or log is not None
                or ledger is not None
            )
        elif state == DRAMA_ROUTE_WAITING_RELAY:
            invalid = bool(
                common_invalid
                or mode
                or str(route["resolved_at"] or "")
                or width <= 0
                or height <= 0
                or raw_mode != DIRECT_DELIVERY_MODE
                or int(queue["relay_account_id"] or 0) != 0
                or str(queue["relay_account_username"] or "")
                or str(queue["status"] or "") != "waiting_relay"
                or str(queue["media_validation_mode"] or "")
                != MEDIA_VALIDATION_PREFLIGHT
                or not re.fullmatch(
                    r"[0-9a-f]{64}",
                    str(queue["preflight_sha256"] or ""),
                )
                or int(queue["preflight_size"] or 0) <= 0
                or float(queue["preflight_duration"] or 0)
                <= duration_policy.standard_limit(queue)
                or log is not None
                or ledger is not None
            )
        else:
            resolved_direct = bool(
                mode == DIRECT_DELIVERY_MODE
                and raw_mode == DIRECT_DELIVERY_MODE
                and int(queue["relay_account_id"] or 0) == 0
                and not str(queue["relay_account_username"] or "")
                and ledger is None
            )
            resolved_relay = bool(
                mode == PREMIUM_RELAY_REPOST_MODE
                and raw_mode == PREMIUM_RELAY_REPOST_MODE
                and ledger is not None
                and int(queue["relay_account_id"] or 0) > 0
                and int(queue["relay_account_id"])
                != int(queue["account_id"])
                and str(queue["relay_account_username"] or "")
                and int(ledger["target_account_id"])
                == int(queue["account_id"])
                and int(ledger["relay_account_id"])
                == int(queue["relay_account_id"])
            )
            invalid = bool(
                common_invalid
                or not str(route["resolved_at"] or "")
                or width <= 0
                or height <= 0
                or str(queue["status"] or "") == "waiting_relay"
                or str(queue["media_validation_mode"] or "")
                != MEDIA_VALIDATION_PREFLIGHT
                or not re.fullmatch(
                    r"[0-9a-f]{64}",
                    str(queue["preflight_sha256"] or ""),
                )
                or int(queue["preflight_size"] or 0) <= 0
                or float(queue["preflight_duration"] or 0) <= 0
                or not (resolved_direct or resolved_relay)
                or (
                    resolved_relay
                    and float(queue["preflight_duration"] or 0)
                    <= duration_policy.standard_limit(queue)
                )
            )
        if invalid:
            raise XPostError(
                "x_post_storage_conflict",
                "短剧时长路线账本与发布队列不一致",
                500,
            )
        return route

    def resolve_drama_duration_route(
        self,
        queue_id,
        media_evidence,
        target_long_video_eligible,
        eligible_relay_accounts,
    ):
        queue_id = _positive_int(queue_id, "queue_id")
        if not isinstance(target_long_video_eligible, bool):
            raise XPostError(
                "invalid_request",
                "target_long_video_eligible必须为布尔值",
                400,
            )
        if not isinstance(eligible_relay_accounts, list):
            raise XPostError(
                "invalid_request",
                "eligible_relay_accounts必须是数组",
                400,
            )
        relay_options = []
        seen_relay_ids = set()
        for raw in eligible_relay_accounts:
            if not isinstance(raw, dict):
                raise XPostError(
                    "invalid_request",
                    "Premium relay account is invalid",
                    400,
                )
            relay_id = _positive_int(raw.get("id"), "relay account id")
            relay_username = str(
                raw.get("username", "") or ""
            ).strip().lstrip("@")
            if (
                relay_id in seen_relay_ids
                or not re.fullmatch(
                    r"[A-Za-z0-9_]{1,50}", relay_username
                )
            ):
                raise XPostError(
                    "invalid_request",
                    "Premium relay account is invalid",
                    400,
                )
            try:
                relay_language = canonical_drama_language(
                    raw.get(
                        "drama_language",
                        raw.get("account_drama_language"),
                    )
                )
            except ValueError as exc:
                raise XPostError(
                    "x_account_drama_language_invalid",
                    str(exc),
                    400,
                ) from None
            seen_relay_ids.add(relay_id)
            relay_options.append(
                (relay_id, relay_username, relay_language)
            )

        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?",
                (queue_id,),
            ).fetchone()
            if not queue:
                conn.rollback()
                raise XPostError(
                    "x_post_queue_not_found",
                    "发布队列记录不存在",
                    404,
                )
            route = self._assert_drama_duration_route_consistency(
                conn,
                queue,
            )
            if route is None:
                conn.rollback()
                raise XPostError(
                    "x_post_drama_route_not_pending",
                    "该短剧队列不属于时长待解析路线",
                    409,
                )
            if str(route["route_state"]) == DRAMA_ROUTE_RESOLVED:
                conn.commit()
                return self.get_queue(queue_id)

            self._assert_drama_queue_assignment(conn, queue)
            state = str(route["route_state"])
            if state == DRAMA_ROUTE_PENDING:
                evidence = _normalize_drama_duration_media_evidence(
                    media_evidence
                )
                source_url = str(queue["material_url"])
                if evidence["original_material_url"]:
                    if evidence["original_material_url"] != source_url:
                        conn.rollback()
                        raise XPostError(
                            "media_preflight_changed",
                            "短剧修复证据与冻结源媒体不一致",
                            409,
                        )
                elif evidence["material_url"] != source_url:
                    conn.rollback()
                    raise XPostError(
                        "media_preflight_changed",
                        "短剧最终媒体与冻结源媒体不一致",
                        409,
                    )
            else:
                evidence = {
                    "material_url": str(queue["material_url"]),
                    "original_material_url": str(
                        queue["original_material_url"] or ""
                    ),
                    "media_repair_trigger_code": str(
                        queue["media_repair_trigger_code"] or ""
                    ),
                    "media_repair_job_key": str(
                        queue["media_repair_job_key"] or ""
                    ),
                    "media_repair_profile": str(
                        queue["media_repair_profile"] or ""
                    ),
                    "media_repair_source_sha256": str(
                        queue["media_repair_source_sha256"] or ""
                    ),
                    "media_validation_mode": MEDIA_VALIDATION_PREFLIGHT,
                    "preflight_sha256": str(
                        queue["preflight_sha256"]
                    ),
                    "preflight_size": int(queue["preflight_size"]),
                    "preflight_duration": float(
                        queue["preflight_duration"]
                    ),
                    "preflight_width": int(route["preflight_width"]),
                    "preflight_height": int(route["preflight_height"]),
                }
                if media_evidence is not None:
                    supplied = _normalize_drama_duration_media_evidence(
                        media_evidence
                    )
                    if supplied != evidence:
                        conn.rollback()
                        raise XPostError(
                            "media_preflight_changed",
                            "短剧最终媒体证据与等待队列不一致",
                            409,
                        )

            duration = float(evidence["preflight_duration"])
            direct_delivery = bool(
                duration <= duration_policy.standard_limit(queue)
                or target_long_video_eligible
            )
            selected_relay = None
            if not direct_delivery:
                target_language = canonical_drama_language(
                    queue["account_drama_language"]
                )
                selectable = [
                    option
                    for option in relay_options
                    if option[0] != int(queue["account_id"])
                    and same_drama_language(
                        option[2],
                        target_language,
                    )
                ]
                blockers = read_account_publish_blockers(
                    conn,
                    [option[0] for option in selectable],
                )
                selectable = [
                    option
                    for option in selectable
                    if option[0] not in blockers
                ]
                if selectable:
                    placeholders = ",".join(
                        "?" for _option in selectable
                    )
                    counts = {
                        option[0]: 0 for option in selectable
                    }
                    for row in conn.execute(
                        "SELECT relay_account_id,COUNT(*) AS "
                        "assignment_count FROM x_post_repost_ledger "
                        "WHERE relay_account_id IN (%s) "
                        "GROUP BY relay_account_id" % placeholders,
                        tuple(option[0] for option in selectable),
                    ).fetchall():
                        counts[int(row["relay_account_id"])] = int(
                            row["assignment_count"]
                        )
                    selected_relay = min(
                        selectable,
                        key=lambda option: (
                            counts[option[0]],
                            option[0],
                        ),
                    )

            media_values = (
                evidence["material_url"],
                evidence["original_material_url"],
                evidence["media_repair_trigger_code"],
                evidence["media_repair_job_key"],
                evidence["media_repair_profile"],
                evidence["media_repair_source_sha256"],
                evidence["media_validation_mode"],
                evidence["preflight_sha256"],
                evidence["preflight_size"],
                evidence["preflight_duration"],
            )
            try:
                if direct_delivery:
                    conn.execute(
                        "UPDATE x_post_queue SET delivery_mode='direct',"
                        "relay_account_id=0,relay_account_username='',"
                        "material_url=?,original_material_url=?,"
                        "media_repair_trigger_code=?,"
                        "media_repair_job_key=?,media_repair_profile=?,"
                        "media_repair_source_sha256=?,"
                        "media_validation_mode=?,preflight_sha256=?,"
                        "preflight_size=?,preflight_duration=?,"
                        "status='queued',updated_at=? WHERE id=?",
                        media_values + (timestamp, queue_id),
                    )
                    conn.execute(
                        "UPDATE x_post_drama_delivery_route SET "
                        "route_state='resolved',"
                        "resolved_delivery_mode='direct',"
                        "preflight_width=?,preflight_height=?,"
                        "resolved_at=?,updated_at=? WHERE queue_id=?",
                        (
                            evidence["preflight_width"],
                            evidence["preflight_height"],
                            timestamp,
                            timestamp,
                            queue_id,
                        ),
                    )
                elif selected_relay is None:
                    if state == DRAMA_ROUTE_PENDING:
                        conn.execute(
                            "UPDATE x_post_queue SET delivery_mode='direct',"
                            "relay_account_id=0,relay_account_username='',"
                            "material_url=?,original_material_url=?,"
                            "media_repair_trigger_code=?,"
                            "media_repair_job_key=?,"
                            "media_repair_profile=?,"
                            "media_repair_source_sha256=?,"
                            "media_validation_mode=?,preflight_sha256=?,"
                            "preflight_size=?,preflight_duration=?,"
                            "status='waiting_relay',updated_at=? WHERE id=?",
                            media_values + (timestamp, queue_id),
                        )
                        conn.execute(
                            "UPDATE x_post_drama_delivery_route SET "
                            "route_state='waiting_relay',"
                            "preflight_width=?,preflight_height=?,"
                            "updated_at=? WHERE queue_id=?",
                            (
                                evidence["preflight_width"],
                                evidence["preflight_height"],
                                timestamp,
                                queue_id,
                            ),
                        )
                else:
                    relay_id, relay_username, _relay_language = (
                        selected_relay
                    )
                    conn.execute(
                        "UPDATE x_post_queue SET "
                        "delivery_mode='premium_relay_repost',"
                        "relay_account_id=?,relay_account_username=?,"
                        "material_url=?,original_material_url=?,"
                        "media_repair_trigger_code=?,"
                        "media_repair_job_key=?,media_repair_profile=?,"
                        "media_repair_source_sha256=?,"
                        "media_validation_mode=?,preflight_sha256=?,"
                        "preflight_size=?,preflight_duration=?,"
                        "status='queued',updated_at=? WHERE id=?",
                        (relay_id, relay_username)
                        + media_values
                        + (timestamp, queue_id),
                    )
                    conn.execute(
                        "INSERT INTO x_post_repost_ledger("
                        "queue_id,run_date,target_account_id,"
                        "relay_account_id,status,created_at,updated_at"
                        ") VALUES(?,?,?,?,'reserved',?,?)",
                        (
                            queue_id,
                            str(queue["run_date"]),
                            int(queue["account_id"]),
                            relay_id,
                            timestamp,
                            timestamp,
                        ),
                    )
                    conn.execute(
                        "UPDATE x_post_drama_delivery_route SET "
                        "route_state='resolved',"
                        "resolved_delivery_mode="
                        "'premium_relay_repost',"
                        "preflight_width=?,preflight_height=?,"
                        "resolved_at=?,updated_at=? WHERE queue_id=?",
                        (
                            evidence["preflight_width"],
                            evidence["preflight_height"],
                            timestamp,
                            timestamp,
                            queue_id,
                        ),
                    )
                self._sync_run(conn, queue_id, timestamp)
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise XPostError(
                    "x_post_storage_conflict",
                    "短剧时长路线原子解析冲突",
                    409,
                ) from exc
        return self.get_queue(queue_id)

    @staticmethod
    def _assert_relay_queue_binding(conn, queue):
        if (
            not queue
            or str(queue["delivery_mode"] or "")
            != PREMIUM_RELAY_REPOST_MODE
        ):
            raise XPostError(
                "x_post_relay_binding_conflict",
                "Queue is not a Premium relay delivery",
                409,
            )
        ledger = conn.execute(
            "SELECT * FROM x_post_repost_ledger WHERE queue_id=?",
            (queue["id"],),
        ).fetchone()
        if (
            not ledger
            or int(ledger["target_account_id"])
            != int(queue["account_id"])
            or int(ledger["relay_account_id"])
            != int(queue["relay_account_id"])
            or int(queue["relay_account_id"] or 0) <= 0
            or int(queue["relay_account_id"]) == int(queue["account_id"])
        ):
            raise XPostError(
                "x_post_relay_binding_conflict",
                "Premium relay queue and ledger do not match",
                409,
            )
        return ledger

    @staticmethod
    def _assert_account_publish_fence(conn, queue):
        """Fence only an unresolved duplicate material/episode delivery."""
        publishing_account_ids = {
            int(queue["account_id"]),
        }
        if int(queue["relay_account_id"] or 0) > 0:
            publishing_account_ids.add(int(queue["relay_account_id"]))
        # Independent queues on this account keep moving. The same frozen
        # material or episode remains protected against an ambiguous duplicate.
        ordered_account_ids = tuple(sorted(publishing_account_ids))
        account_placeholders = ",".join(
            "?" for _item in ordered_account_ids
        )
        from features.x_video_publish.material_identity import is_episode_id
        resource_id = str(queue["material_id"] or "")
        resource_id = resource_id.lower() if is_episode_id(resource_id) else ""
        unresolved = conn.execute(
            "SELECT 1 FROM x_post_queue q "
            "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
            "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
            "WHERE q.id<>? AND ((q.material_key<>'' AND q.material_key=?) "
            "OR (q.episode_key<>'' AND q.episode_key=?) "
            "OR (?<>'' AND q.material_id=? COLLATE NOCASE)) AND (q.account_id IN (%s) "
            "OR COALESCE(q.relay_account_id,0) IN (%s) "
            "OR COALESCE(r.relay_account_id,0) IN (%s)) "
            "AND (q.status='publishing' "
            "OR COALESCE(l.unknown_outcome,0)=1 "
            "OR l.status IN ('media_uploading','post_creating','repost_creating') "
            "OR COALESCE(r.unknown_outcome,0)=1 "
            "OR r.status IN ('source_publishing','reposting','needs_review')) "
            "LIMIT 1"
            % (
                account_placeholders,
                account_placeholders,
                account_placeholders,
            ),
            (int(queue["id"]), str(queue["material_key"] or ""), str(queue["episode_key"] or ""), resource_id, resource_id) + ordered_account_ids * 3,
        ).fetchone()
        if unresolved is not None:
            raise XPostError(
                "x_post_unknown_outcome",
                "该素材或剧集已有待核对发布结果，禁止重复发布",
                409,
                True,
            )

    def reassign_premium_relay(self, queue_id, eligible_accounts):
        queue_id = _positive_int(queue_id, "queue_id")
        if not isinstance(eligible_accounts, list):
            raise XPostError("invalid_request", "eligible_accounts is invalid", 400)
        options = []
        seen = set()
        for raw in eligible_accounts:
            if not isinstance(raw, dict):
                raise XPostError("invalid_request", "eligible account is invalid", 400)
            account_id = _positive_int(raw.get("id"), "relay account id")
            username = str(raw.get("username", "") or "").strip().lstrip("@")
            if account_id in seen or not re.fullmatch(r"[A-Za-z0-9_]{1,50}", username):
                raise XPostError("invalid_request", "eligible account is invalid", 400)
            relay_language = None
            if raw.get("drama_language") not in (None, ""):
                try:
                    relay_language = canonical_drama_language(
                        raw.get("drama_language")
                    )
                except ValueError as exc:
                    raise XPostError(
                        "x_account_drama_language_invalid", str(exc), 400
                    ) from None
            seen.add(account_id)
            options.append((account_id, username, relay_language))
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?", (queue_id,)
            ).fetchone()
            route = (
                self._assert_drama_duration_route_consistency(conn, queue)
                if queue is not None
                else None
            )
            if route is not None:
                conn.rollback()
                raise XPostError(
                    "x_post_relay_reassignment_fenced",
                    "Duration-routed drama relay assignment is immutable",
                    409,
                )
            ledger = self._assert_relay_queue_binding(conn, queue)
            if str(queue["source_type"] or "") == "material" and any(
                option[2] is None for option in options
            ):
                conn.rollback()
                raise XPostError(
                    "x_account_drama_language_invalid",
                    "Material relay account drama_language is required",
                    400,
                )
            log = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE queue_id=?",
                (queue_id,),
            ).fetchone()
            if (
                str(ledger["status"]) != "reserved"
                or int(ledger["source_attempt_count"] or 0) != 0
                or str(queue["status"]) not in {"queued", "reserved"}
                or (
                    log
                    and (
                        str(log["status"]) != "reserved"
                        or int(log["attempt_count"] or 0) != 0
                    )
                )
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_relay_reassignment_fenced",
                    "Premium relay source can no longer be reassigned",
                    409,
                )
            options = [
                option
                for option in options
                if option[0] != int(queue["account_id"])
                and (
                    option[2] is None
                    or same_drama_language(
                        option[2], queue["account_drama_language"]
                    )
                )
            ]
            if not options:
                conn.rollback()
                raise XPostError(
                    "x_post_premium_relay_unavailable",
                    "No currently eligible Premium relay account is available",
                    409,
                )
            placeholders = ",".join("?" for _item in options)
            counts = {
                account_id: 0
                for account_id, _username, _language in options
            }
            for row in conn.execute(
                "SELECT relay_account_id,COUNT(*) AS assignment_count "
                "FROM x_post_repost_ledger WHERE id<>? "
                "AND relay_account_id IN (%s) GROUP BY relay_account_id"
                % placeholders,
                (ledger["id"],)
                + tuple(
                    account_id
                    for account_id, _username, _language in options
                ),
            ).fetchall():
                counts[int(row["relay_account_id"])] = int(
                    row["assignment_count"]
                )
            if str(queue["source_type"] or "") == "material":
                selection_key = "|".join(
                    (
                        MATERIAL_RELAY_ASSIGNMENT_VERSION,
                        str(queue["run_date"]),
                        str(queue["schedule_run_id"] or 0),
                        str(queue["id"]),
                        str(queue["account_drama_language"]),
                    )
                )
                selected = min(
                    options,
                    key=lambda option: hashlib.sha256(
                        (selection_key + "|" + str(option[0])).encode("utf-8")
                    ).digest(),
                )
            else:
                selected = min(
                    options,
                    key=lambda option: (counts[option[0]], option[0]),
                )
            selected_id, selected_username, _selected_language = selected
            conn.execute(
                "UPDATE x_post_queue SET relay_account_id=?,"
                "relay_account_username=?,updated_at=? WHERE id=?",
                (selected_id, selected_username, timestamp, queue_id),
            )
            conn.execute(
                "UPDATE x_post_repost_ledger SET relay_account_id=?,"
                "updated_at=? WHERE id=?",
                (selected_id, timestamp, ledger["id"]),
            )
            conn.commit()
        return self.get_queue(queue_id)

    def mark_relay_source_published(
        self, log_id, media_id, post_id, post_url
    ):
        log_id = _positive_int(log_id, "log_id")
        media_id = _clean_token(media_id, "media id", 128)
        post_id = _clean_token(post_id, "post id", 128)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            log = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)
            ).fetchone()
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?",
                (log["queue_id"],) if log else (0,),
            ).fetchone()
            ledger = self._assert_relay_queue_binding(conn, queue)
            if str(log["status"]) == "source_published":
                if str(log["x_post_id"]) != post_id:
                    conn.rollback()
                    raise XPostError(
                        "x_post_log_conflict", "Relay source Post differs", 409
                    )
                conn.commit()
                return _row_dict(log)
            if (
                str(log["status"]) != "post_creating"
                or str(ledger["status"]) != "source_publishing"
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_state_conflict", "Relay source state conflicts", 409
                )
            conn.execute(
                "UPDATE x_post_publish_log SET status='source_published',"
                "x_media_id=?,x_post_id=?,x_post_url=?,published_at=?,"
                "error_code='',error_message='',unknown_outcome=0,updated_at=? "
                "WHERE id=?",
                (media_id, post_id, str(post_url), timestamp, timestamp, log_id),
            )
            conn.execute(
                "UPDATE x_post_repost_ledger SET status='source_published',"
                "source_post_id=?,source_post_url=?,source_published_at=?,"
                "error_code='',error_message='',unknown_outcome=0,updated_at=? "
                "WHERE id=?",
                (post_id, str(post_url), timestamp, timestamp, ledger["id"]),
            )
            self._sync_run(conn, queue["id"], timestamp)
            conn.commit()
        return self.get_log(log_id)

    def mark_reposting(self, queue_id):
        queue_id = _positive_int(queue_id, "queue_id")
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?", (queue_id,)
            ).fetchone()
            ledger = self._assert_relay_queue_binding(conn, queue)
            log = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE queue_id=?",
                (queue_id,),
            ).fetchone()
            if str(ledger["status"]) == "reposted":
                self._mark_pool_published(conn, queue_id, timestamp)
                conn.commit()
                return _row_dict(ledger)
            if (
                not log
                or str(log["status"]) != "source_published"
                or str(ledger["status"]) != "source_published"
                or not str(ledger["source_post_id"] or "")
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_repost_state_conflict",
                    "Relay source is not ready for Repost",
                    409,
                )
            self._assert_account_publish_fence(conn, queue)
            conn.execute(
                "UPDATE x_post_repost_ledger SET status='reposting',"
                "repost_attempt_count=repost_attempt_count+1,updated_at=? "
                "WHERE id=?",
                (timestamp, ledger["id"]),
            )
            conn.execute(
                "UPDATE x_post_publish_log SET status='repost_creating',"
                "updated_at=? WHERE id=?",
                (timestamp, log["id"]),
            )
            self._sync_run(conn, queue_id, timestamp)
            conn.commit()
        return self.get_repost_ledger(queue_id)

    def mark_reposted(self, queue_id, repost_id=""):
        queue_id = _positive_int(queue_id, "queue_id")
        repost_id = str(repost_id or "").strip()
        if repost_id and not re.fullmatch(r"[0-9]{1,32}", repost_id):
            raise XPostError("invalid_request", "repost_id is invalid", 400)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?", (queue_id,)
            ).fetchone()
            ledger = self._assert_relay_queue_binding(conn, queue)
            log = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE queue_id=?",
                (queue_id,),
            ).fetchone()
            if str(ledger["status"]) == "reposted":
                self._mark_pool_published(conn, queue_id, timestamp)
                conn.commit()
                return _row_dict(ledger)
            if (
                not log
                or str(log["status"]) != "repost_creating"
                or str(ledger["status"]) != "reposting"
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_repost_state_conflict", "Repost state conflicts", 409
                )
            conn.execute(
                "UPDATE x_post_repost_ledger SET status='reposted',"
                "repost_id=?,reposted_at=?,error_code='',error_message='',"
                "unknown_outcome=0,updated_at=? WHERE id=?",
                (repost_id, timestamp, timestamp, ledger["id"]),
            )
            conn.execute(
                "UPDATE x_post_publish_log SET status='published',"
                "published_at=?,error_code='',error_message='',"
                "unknown_outcome=0,updated_at=? "
                "WHERE id=?",
                (timestamp, timestamp, log["id"]),
            )
            conn.execute(
                "UPDATE x_post_queue SET status='published',updated_at=? "
                "WHERE id=?",
                (timestamp, queue_id),
            )
            self._mark_pool_published(conn, queue_id, timestamp)
            self._mark_drama_episode_published(conn, queue_id, timestamp)
            self._sync_run(conn, queue_id, timestamp)
            conn.commit()
        return self.get_repost_ledger(queue_id)

    def mark_repost_failed(
        self, queue_id, error_code, error_message, unknown_outcome=False
    ):
        queue_id = _positive_int(queue_id, "queue_id")
        code = _clean_token(error_code or "x_repost_failed", "error code", 64)
        message = redact_text(error_message, 500)
        unknown_outcome = bool(unknown_outcome)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?", (queue_id,)
            ).fetchone()
            ledger = self._assert_relay_queue_binding(conn, queue)
            log = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE queue_id=?",
                (queue_id,),
            ).fetchone()
            if str(ledger["status"]) == "reposted":
                conn.commit()
                return _row_dict(ledger)
            if (
                not log
                or str(log["status"]) != "repost_creating"
                or str(ledger["status"]) != "reposting"
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_repost_state_conflict", "Repost state conflicts", 409
                )
            ledger_status = "needs_review" if unknown_outcome else "failed"
            conn.execute(
                "UPDATE x_post_repost_ledger SET status=?,error_code=?,"
                "error_message=?,unknown_outcome=?,updated_at=? WHERE id=?",
                (
                    ledger_status,
                    code,
                    message,
                    1 if unknown_outcome else 0,
                    timestamp,
                    ledger["id"],
                ),
            )
            conn.execute(
                "UPDATE x_post_publish_log SET status='failed',error_code=?,"
                "error_message=?,unknown_outcome=?,updated_at=? WHERE id=?",
                (
                    code,
                    message,
                    1 if unknown_outcome else 0,
                    timestamp,
                    log["id"],
                ),
            )
            conn.execute(
                "UPDATE x_post_queue SET status='failed',updated_at=? WHERE id=?",
                (timestamp, queue_id),
            )
            self._mark_drama_failure(
                conn,
                queue_id,
                timestamp,
                code,
                message,
                unknown_outcome=unknown_outcome,
            )
            self._sync_run(conn, queue_id, timestamp)
            conn.commit()
        return self.get_repost_ledger(queue_id)

    def get_run(self, run_id):
        run_id = _positive_int(run_id, "run_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute("SELECT * FROM x_post_daily_run WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise XPostError("x_post_run_not_found", "每日发布批次不存在", 404)
        return _row_dict(row)

    def get_run_by_date(self, run_date):
        run_date = _date_value(run_date, "run_date")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute("SELECT * FROM x_post_daily_run WHERE run_date=?", (run_date,)).fetchone()
        return _row_dict(row)

    def query_daily_plan(self, run_date):
        """Return one atomic, identity-only snapshot for daily-run recovery."""
        run_date = _date_value(run_date, "run_date")
        run_fields = (
            "duration_policy_version",
            "id",
            "run_date",
            "source_date",
            "status",
            "expected_count",
            "queued_count",
            "published_count",
            "failed_count",
            "unknown_count",
            "started_at",
            "finished_at",
            "created_at",
            "updated_at",
        )
        queue_fields = (
            "duration_policy_version",
            "id",
            "run_id",
            "run_date",
            "source_date",
            "account_id",
            "candidate_rank",
            "status",
            "created_at",
            "updated_at",
        )
        with contextlib.closing(_connect(self.db_path)) as conn:
            # Keep the run and queue reads in one SQLite snapshot. This route is
            # deliberately read-only and never returns copy, URLs, or log data.
            conn.execute("BEGIN")
            run_row = conn.execute(
                "SELECT %s FROM x_post_daily_run WHERE run_date=?"
                % ",".join(run_fields),
                (run_date,),
            ).fetchone()
            if run_row:
                queue_rows = conn.execute(
                    "SELECT %s FROM x_post_queue WHERE run_id=? "
                    "ORDER BY candidate_rank,id"
                    % ",".join(queue_fields),
                    (run_row["id"],),
                ).fetchall()
            else:
                queue_rows = []
            conn.commit()
        if not run_row:
            return {"found": False, "run": None, "queues": []}
        return {
            "found": True,
            "run": {field: run_row[field] for field in run_fields},
            "queues": [
                {field: row[field] for field in queue_fields}
                for row in queue_rows
            ],
        }

    def record_run_failure(
        self,
        run_date,
        source_date,
        error_code,
        error_message,
        expected_count,
    ):
        run_date = _date_value(run_date, "run_date")
        source_date = _date_value(source_date, "source_date")
        expected_count = _positive_int(expected_count, "expected_count")
        if expected_count > MAX_DAILY_BATCH_SIZE:
            raise XPostError(
                "invalid_request",
                "expected_count不能超过%s" % MAX_DAILY_BATCH_SIZE,
                400,
            )
        if (
            datetime.strptime(run_date, "%Y-%m-%d").date()
            - datetime.strptime(source_date, "%Y-%m-%d").date()
        ).days != 1:
            raise XPostError("invalid_request", "source_date必须是run_date前一天", 400)
        try:
            code = _clean_token(error_code or "x_post_daily_preflight_failed", "error code", 64)
        except ValueError:
            raise XPostError("invalid_request", "error_code无效", 400) from None
        message = redact_text(error_message, 500)
        if not message:
            message = "X每日发布预检失败"
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM x_post_daily_run WHERE run_date=?",
                (run_date,),
            ).fetchone()
            if existing:
                if (
                    str(existing["source_date"]) != source_date
                    or int(existing["expected_count"]) != expected_count
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_daily_run_exists",
                        "该日期已存在不同范围的X发布批次",
                        409,
                    )
                queue_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM x_post_queue WHERE run_id=?",
                        (existing["id"],),
                    ).fetchone()[0]
                )
                if queue_count:
                    conn.commit()
                    item = _row_dict(existing)
                    item["recorded"] = False
                    return item
                if (
                    existing["status"] == "failed_preflight"
                    and existing["error_code"] == code
                    and existing["error_message"] == message
                ):
                    conn.commit()
                    item = _row_dict(existing)
                    item["recorded"] = False
                    return item
                conn.execute(
                    "UPDATE x_post_daily_run SET status='failed_preflight',queued_count=0,"
                    "published_count=0,failed_count=0,unknown_count=0,error_code=?,error_message=?,"
                    "finished_at=?,updated_at=? WHERE id=?",
                    (code, message, timestamp, timestamp, existing["id"]),
                )
                run_id = int(existing["id"])
                recorded = True
            else:
                cursor = conn.execute(
                    """INSERT INTO x_post_daily_run(run_date,source_date,status,expected_count,queued_count,error_code,error_message,started_at,finished_at,created_at,updated_at,duration_policy_version)
                    VALUES(?,?,'failed_preflight',?,0,?,?,?,?,?,?,2)""",
                    (
                        run_date,
                        source_date,
                        expected_count,
                        code,
                        message,
                        timestamp,
                        timestamp,
                        timestamp,
                        timestamp,
                    ),
                )
                run_id = int(cursor.lastrowid)
                recorded = True
            conn.commit()
        item = self.get_run(run_id)
        item["recorded"] = recorded
        return item

    def query_material_keys(self, material_keys, *, include_pool=False):
        if not isinstance(material_keys, list) or not material_keys or len(material_keys) > 1000:
            raise XPostError(
                "invalid_request",
                "material_keys必须是包含1到1000项的数组",
                400,
            )
        normalized = []
        seen = set()
        for value in material_keys:
            material_key = normalize_material_key(value)
            if material_key not in seen:
                seen.add(material_key)
                normalized.append(material_key)
        occupied = set()
        with contextlib.closing(_connect(self.db_path)) as conn:
            for offset in range(0, len(normalized), SQLITE_QUERY_BATCH_SIZE):
                batch = normalized[offset : offset + SQLITE_QUERY_BATCH_SIZE]
                placeholders = ",".join("?" for _item in batch)
                occupied.update(
                    str(row["material_key"])
                    for row in conn.execute(
                        "SELECT material_key FROM x_post_queue WHERE material_key IN (%s)"
                        % placeholders,
                        tuple(batch),
                    ).fetchall()
                )
                occupied.update(
                    str(row["material_key"])
                    for row in conn.execute(
                        "SELECT material_key "
                        "FROM x_post_manual_material_reservation "
                        "WHERE state='active' AND material_key IN (%s)"
                        % placeholders,
                        tuple(batch),
                    ).fetchall()
                )
                if include_pool:
                    occupied.update(
                        str(row["material_key"])
                        for row in conn.execute(
                            "SELECT material_key FROM x_post_material_pool "
                            "WHERE material_key IN (%s)" % placeholders,
                            tuple(batch),
                        ).fetchall()
                    )
        return [material_key for material_key in normalized if material_key in occupied]

    @staticmethod
    def _pagination(payload):
        payload = payload if isinstance(payload, dict) else {}
        page = _positive_int(payload.get("page", 1), "page")
        page_size = _positive_int(payload.get("page_size", 20), "page_size")
        if page_size > 100:
            raise XPostError("invalid_request", "page_size不能超过100", 400)
        return page, page_size

    def query_logs(self, payload=None):
        payload = payload if isinstance(payload, dict) else {}
        page, page_size = self._pagination(payload)
        clauses = []
        values = []
        run_date = str(payload.get("run_date", "") or "").strip()
        if run_date:
            clauses.append("q.run_date=?")
            values.append(_date_value(run_date, "run_date"))
        source_date = str(payload.get("source_date", "") or "").strip()
        if source_date:
            clauses.append("q.source_date=?")
            values.append(_date_value(source_date, "source_date"))
        raw_account_id = payload.get("account_id")
        if raw_account_id not in (None, ""):
            clauses.append("q.account_id=?")
            values.append(_positive_int(raw_account_id, "account_id"))
        status = str(payload.get("status", "") or "").strip()
        if status:
            allowed_statuses = {
                "queued", "waiting_relay", "reserved", "publishing", "media_uploading",
                "post_creating", "source_published", "repost_creating",
                "published", "failed",
            }
            if status not in allowed_statuses:
                raise XPostError("invalid_request", "status筛选值无效", 400)
            clauses.append("COALESCE(l.status,q.status)=?")
            values.append(status)
        material_id = str(payload.get("material_id", "") or "").strip()
        if material_id:
            if re.fullmatch(r"[0-9]+", material_id):
                clauses.append("q.material_key=?")
                values.append(normalize_material_key(material_id))
            else:
                clauses.append("q.content_id=?")
                values.append(_drama_content_id(material_id))
        source_type = str(payload.get("source_type", "") or "").strip()
        if source_type:
            clauses.append("q.source_type=?")
            values.append(_schedule_source_type(source_type))
        task_source_sql = (
            "CASE WHEN q.manual_run_id IS NOT NULL "
            "AND COALESCE(mr.trigger_source,'manual')='auto_template' "
            "THEN 'auto_publish' "
            "WHEN q.source_type='drama' THEN 'drama_pool' "
            "ELSE 'material_pool' END"
        )
        task_source = str(payload.get("task_source", "") or "").strip().lower()
        if task_source:
            if task_source not in {
                "drama_pool",
                "material_pool",
                "auto_publish",
            }:
                raise XPostError("invalid_request", "task_source筛选值无效", 400)
            clauses.append("(%s)=?" % task_source_sql)
            values.append(task_source)
        if "unknown_outcome" in payload and payload.get("unknown_outcome") not in (None, ""):
            raw_unknown = payload.get("unknown_outcome")
            if isinstance(raw_unknown, bool):
                unknown_outcome = 1 if raw_unknown else 0
            elif str(raw_unknown).strip() in {"0", "1"}:
                unknown_outcome = int(str(raw_unknown).strip())
            else:
                raise XPostError("invalid_request", "unknown_outcome必须为0或1", 400)
            clauses.append(
                "CASE WHEN l.status IN ('post_creating','repost_creating') OR COALESCE(l.unknown_outcome,0)=1 "
                "THEN 1 ELSE 0 END=?"
            )
            values.append(unknown_outcome)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        from_sql = (
            " FROM x_post_queue q "
            "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
            "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
            "LEFT JOIN x_post_drama_delivery_route d ON d.queue_id=q.id "
            "LEFT JOIN x_post_manual_run mr ON mr.id=q.manual_run_id"
        )
        select = (
            "SELECT q.id AS queue_id,q.run_id,q.catchup_run_id,"
            "q.schedule_run_id,q.manual_run_id,"
            "CASE WHEN q.run_id IS NOT NULL THEN 'daily' "
            "WHEN q.catchup_run_id IS NOT NULL THEN 'catchup' "
            "WHEN q.schedule_run_id IS NOT NULL THEN 'schedule' "
            "WHEN q.manual_run_id IS NOT NULL "
            "AND COALESCE(mr.trigger_source,'manual')='auto_template' "
            "THEN 'auto_template' "
            "WHEN q.manual_run_id IS NOT NULL THEN 'manual' "
            "ELSE 'canary' END AS batch_kind,"
            + task_source_sql
            + " AS task_source,"
            "q.source_type,q.run_date,q.source_date,q.account_id,"
            "q.delivery_mode,q.relay_account_id,q.relay_account_username,"
            "q.preflight_duration,"
            "COALESCE(d.route_version,0) AS route_version,"
            "COALESCE(d.route_state,'') AS route_state,"
            "COALESCE(d.resolved_delivery_mode,'') AS "
            "resolved_delivery_mode,"
            "COALESCE(d.preflight_width,0) AS preflight_width,"
            "COALESCE(d.preflight_height,0) AS preflight_height,"
            "COALESCE(d.resolved_at,'') AS resolved_at,"
            "COALESCE(r.status,'') AS repost_status,"
            "q.pool_item_id,q.pool_created_at,q.drama_pool_item_id,"
            "q.drama_pool_created_at,q.episode_number,q.episode_key,q.name_tag,"
            "q.account_username,q.page_name,q.page_id,q.material_id,q.material_name,q.content_id,"
            "q.material_language,q.drama_name,q.tag,q.candidate_rank,q.spend,"
            "q.media_repair_trigger_code,q.media_repair_job_key,q.media_repair_profile,"
            "q.facebook_violation_count,q.tiktok_violation_count,q.twitter_violation_count,"
            "q.resource_audit_count,q.dangerous_tag_count,q.status AS queue_status,"
            "l.id AS log_id,COALESCE(l.status,q.status) AS status,COALESCE(l.attempt_count,0) AS attempt_count,"
            "CASE WHEN l.status IN ('post_creating','repost_creating') OR COALESCE(l.unknown_outcome,0)=1 "
            "THEN 1 ELSE 0 END AS unknown_outcome,COALESCE(l.short_url,'') AS short_url,"
            "COALESCE(l.x_post_id,'') AS post_id,COALESCE(l.x_post_url,'') AS preview_url,"
            "COALESCE(l.error_code,'') AS error_code,COALESCE(l.error_message,'') AS error_message,"
            "COALESCE(l.started_at,'') AS started_at,COALESCE(l.published_at,'') AS published_at,"
            "q.created_at,q.updated_at"
            + from_sql
        )
        offset = (page - 1) * page_size
        with contextlib.closing(_connect(self.db_path)) as conn:
            total = int(
                conn.execute(
                    "SELECT COUNT(*)" + from_sql + where,
                    tuple(values),
                ).fetchone()[0]
            )
            rows = conn.execute(
                select + where + " ORDER BY q.id DESC LIMIT ? OFFSET ?",
                tuple(values) + (page_size, offset),
            ).fetchall()
        items = []
        for row in rows:
            item = _row_dict(row)
            item["unknown_outcome"] = bool(item["unknown_outcome"])
            item["error_message"] = redact_text(item["error_message"], 500)
            items.append(_public_drama_delivery_route(item))
        return {
            "items": items,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "pages": (total + page_size - 1) // page_size,
            },
        }

    def query_runs(self, payload=None):
        payload = payload if isinstance(payload, dict) else {}
        page, page_size = self._pagination(payload)
        clauses = []
        values = []
        for field in ("run_date", "source_date"):
            raw = str(payload.get(field, "") or "").strip()
            if raw:
                clauses.append("%s=?" % field)
                values.append(_date_value(raw, field))
        status = str(payload.get("status", "") or "").strip()
        if status:
            allowed = {
                "queued", "running", "stopped", "failed_preflight", "completed",
                "completed_with_errors", "needs_review",
            }
            if status not in allowed:
                raise XPostError("invalid_request", "status筛选值无效", 400)
            clauses.append("status=?")
            values.append(status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        offset = (page - 1) * page_size
        combined_runs = """
            WITH combined_runs AS (
                SELECT
                    'daily' AS batch_kind,
                    id,
                    run_date,
                    source_date,
                    '' AS source_type,
                    '' AS publish_time,
                    status,
                    expected_count,
                    queued_count,
                    published_count,
                    failed_count,
                    unknown_count,
                    error_code,
                    error_message,
                    started_at,
                    finished_at,
                    created_at,
                    updated_at
                FROM x_post_daily_run
                UNION ALL
                SELECT
                    'schedule' AS batch_kind,
                    r.id,
                    r.run_date,
                    COALESCE(NULLIF(MIN(q.source_date),''),date(r.run_date,'-1 day'))
                        AS source_date,
                    r.source_type,
                    r.publish_time,
                    r.status,
                    r.expected_count,
                    r.queued_count,
                    r.published_count,
                    r.failed_count,
                    r.unknown_count,
                    r.error_code,
                    r.error_message,
                    r.started_at,
                    r.finished_at,
                    r.created_at,
                    r.updated_at
                FROM x_post_schedule_run r
                LEFT JOIN x_post_queue q ON q.schedule_run_id=r.id
                GROUP BY r.id
            )
        """
        with contextlib.closing(_connect(self.db_path)) as conn:
            total = int(
                conn.execute(
                    combined_runs + "SELECT COUNT(*) FROM combined_runs" + where,
                    tuple(values),
                ).fetchone()[0]
            )
            rows = conn.execute(
                combined_runs
                + "SELECT * FROM combined_runs"
                + where
                + " ORDER BY run_date DESC,"
                "CASE WHEN publish_time='' THEN '23:59' ELSE publish_time END DESC,"
                "updated_at DESC,batch_kind DESC,id DESC LIMIT ? OFFSET ?",
                tuple(values) + (page_size, offset),
            ).fetchall()
        items = []
        for row in rows:
            item = _row_dict(row)
            item["error_message"] = redact_text(item["error_message"], 500)
            items.append(item)
        return {
            "items": items,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "pages": (total + page_size - 1) // page_size,
            },
        }

    @staticmethod
    def _sync_run(conn, queue_id, timestamp):
        queue = conn.execute(
            "SELECT run_id,catchup_run_id,schedule_run_id,manual_run_id "
            "FROM x_post_queue WHERE id=?",
            (queue_id,),
        ).fetchone()
        if not queue:
            return
        if sum(
            value is not None
            for value in (
                queue["run_id"],
                queue["catchup_run_id"],
                queue["schedule_run_id"],
                queue["manual_run_id"],
            )
        ) > 1:
            raise XPostError(
                "x_post_storage_conflict",
                "发布队列关联了多个批次",
                500,
            )
        if queue["catchup_run_id"]:
            table_name = "x_post_catchup_run"
            queue_column = "catchup_run_id"
            batch_id = int(queue["catchup_run_id"])
        elif queue["run_id"]:
            table_name = "x_post_daily_run"
            queue_column = "run_id"
            batch_id = int(queue["run_id"])
        elif queue["schedule_run_id"]:
            table_name = "x_post_schedule_run"
            queue_column = "schedule_run_id"
            batch_id = int(queue["schedule_run_id"])
        elif queue["manual_run_id"]:
            table_name = "x_post_manual_run"
            queue_column = "manual_run_id"
            batch_id = int(queue["manual_run_id"])
        else:
            return
        counts = conn.execute(
            (
                """
            SELECT
                COUNT(q.id) AS queued_count,
                SUM(CASE WHEN l.status='published' THEN 1 ELSE 0 END) AS published_count,
                SUM(CASE WHEN l.status='failed' AND COALESCE(l.unknown_outcome,0)=0 THEN 1 ELSE 0 END) AS failed_count,
                SUM(CASE WHEN COALESCE(l.unknown_outcome,0)=1 OR l.status IN ('post_creating','repost_creating') THEN 1 ELSE 0 END) AS unknown_count,
                SUM(CASE WHEN COALESCE(l.attempt_count,0)>0 OR q.status='publishing' THEN 1 ELSE 0 END) AS started_count,
                SUM(CASE WHEN l.error_code='x_post_rate_limited' THEN 1 ELSE 0 END) AS rate_limited_count
            FROM x_post_queue q
            LEFT JOIN x_post_publish_log l ON l.queue_id=q.id
            WHERE q.%s=?
            """
                % queue_column
            ),
            (batch_id,),
        ).fetchone()
        run = conn.execute(
            "SELECT * FROM %s WHERE id=?" % table_name,
            (batch_id,),
        ).fetchone()
        if not run:
            raise XPostError("x_post_storage_conflict", "发布队列关联批次不存在", 500)
        queued_count = int(counts["queued_count"] or 0)
        published_count = int(counts["published_count"] or 0)
        failed_count = int(counts["failed_count"] or 0)
        if table_name == "x_post_manual_run":
            failed_count += conn.execute("SELECT COUNT(*) FROM x_post_manual_preflight_failure WHERE manual_run_id=?", (batch_id,)).fetchone()[0]
        unknown_count = int(counts["unknown_count"] or 0)
        terminal_count = published_count + failed_count + unknown_count
        expected_count = int(run["expected_count"])
        if unknown_count:
            status = "needs_review"
        elif int(counts["rate_limited_count"] or 0):
            status = "stopped"
        elif terminal_count >= expected_count and published_count == expected_count:
            status = "completed"
        elif terminal_count >= expected_count:
            status = "completed_with_errors"
        elif int(counts["started_count"] or 0):
            status = "running"
        else:
            status = "queued"
        finished_at = timestamp if status in {"completed", "completed_with_errors", "needs_review", "stopped"} else ""
        conn.execute(
            "UPDATE %s SET status=?,queued_count=?,published_count=?,failed_count=?,"
            "unknown_count=?,finished_at=?,updated_at=? WHERE id=?"
            % table_name,
            (
                status,
                queued_count,
                published_count,
                failed_count,
                unknown_count,
                finished_at,
                timestamp,
                batch_id,
            ),
        )

    @staticmethod
    def _mark_drama_episode_published(conn, queue_id, timestamp):
        queue = conn.execute(
            "SELECT source_type,drama_pool_item_id,content_id,"
            "episode_number,episode_key,drama_replay_generation,"
            "account_id "
            "FROM x_post_queue WHERE id=?",
            (queue_id,),
        ).fetchone()
        if not queue or queue["source_type"] != "drama":
            return
        pool = conn.execute(
            "SELECT * FROM x_post_drama_pool WHERE id=?",
            (queue["drama_pool_item_id"],),
        ).fetchone()
        expected_key = _drama_episode_key(
            queue["content_id"],
            queue["episode_number"],
            queue["drama_replay_generation"],
        )
        if (
            not pool
            or str(pool["content_id"]) != str(queue["content_id"])
            or str(queue["episode_key"]) != expected_key
            or int(pool["replay_generation"])
            != int(queue["drama_replay_generation"])
            or int(pool["assigned_account_id"] or 0)
            != int(queue["account_id"])
        ):
            raise XPostError(
                "x_post_storage_conflict",
                "发布队列与短剧池记录不一致",
                500,
                True,
            )
        episode_number = int(queue["episode_number"])
        next_sub_number = int(pool["next_sub_number"])
        if episode_number < next_sub_number:
            return
        if episode_number != next_sub_number:
            raise XPostError(
                "x_post_storage_conflict",
                "短剧发布进度不是连续集数",
                500,
                True,
            )
        published_count = int(pool["published_episode_count"]) + 1
        next_number = episode_number + 1
        completed = next_number > int(pool["free_episode_count"])
        cursor = conn.execute(
            "UPDATE x_post_drama_pool SET status=?,next_sub_number=?,"
            "published_episode_count=?,completed_at=?,last_checked_at=?,"
            "last_error_code='',last_error_message='',updated_at=? "
            "WHERE id=? AND replay_generation=? "
            "AND next_sub_number=?",
            (
                "completed" if completed else "active",
                next_number,
                published_count,
                timestamp if completed else "",
                timestamp,
                timestamp,
                pool["id"],
                queue["drama_replay_generation"],
                episode_number,
            ),
        )
        if cursor.rowcount != 1:
            raise XPostError(
                "x_post_storage_conflict",
                "短剧发布进度写入冲突",
                500,
                True,
            )

    @staticmethod
    def _mark_drama_failure(
        conn,
        queue_id,
        timestamp,
        error_code,
        error_message,
        *,
        unknown_outcome,
    ):
        queue = conn.execute(
            "SELECT source_type,drama_pool_item_id FROM x_post_queue WHERE id=?",
            (queue_id,),
        ).fetchone()
        if (
            not queue
            or queue["source_type"] != "drama"
            or queue["drama_pool_item_id"] is None
        ):
            return
        status = "needs_review" if unknown_outcome else "active"
        conn.execute(
            "UPDATE x_post_drama_pool SET status=?,"
            "last_checked_at=?,last_error_code=?,last_error_message=?,"
            "updated_at=? WHERE id=? AND status<>'completed'",
            (
                status,
                timestamp,
                str(error_code or "x_post_failed")[:64],
                redact_text(error_message, 500),
                timestamp,
                queue["drama_pool_item_id"],
            ),
        )

    @staticmethod
    def _mark_pool_published(conn, queue_id, timestamp):
        queue = conn.execute(
            "SELECT pool_item_id,material_key FROM x_post_queue WHERE id=?",
            (queue_id,),
        ).fetchone()
        if not queue or queue["pool_item_id"] is None:
            return
        pool = conn.execute(
            "SELECT id,material_key,status,published_at FROM x_post_material_pool WHERE id=?",
            (queue["pool_item_id"],),
        ).fetchone()
        if not pool or str(pool["material_key"]) != str(queue["material_key"]):
            raise XPostError(
                "x_post_storage_conflict",
                "发布队列与素材池记录不一致",
                500,
                True,
            )
        if pool["status"] == "published" and pool["published_at"]:
            return
        cursor = conn.execute(
            "UPDATE x_post_material_pool SET status='published',published_at=?,"
            "last_checked_at=?,last_error_code='',last_error_message='',updated_at=? "
            "WHERE id=? AND status='unpublished'",
            (timestamp, timestamp, timestamp, pool["id"]),
        )
        if cursor.rowcount != 1:
            raise XPostError(
                "x_post_storage_conflict",
                "素材池发布状态写入冲突",
                500,
                True,
            )

    def get_log(self, log_id):
        log_id = _positive_int(log_id, "log_id")
        with contextlib.closing(_connect(self.db_path)) as conn:
            row = conn.execute("SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)).fetchone()
        if not row:
            raise XPostError("x_post_log_not_found", "发布日志不存在", 404)
        return _row_dict(row)

    @staticmethod
    def _assert_drama_queue_assignment(conn, queue):
        if not queue or str(queue["source_type"] or "") != "drama":
            return
        pool = None
        if queue["drama_pool_item_id"] is not None:
            pool = conn.execute(
                "SELECT id,content_id,replay_generation,"
                "assigned_account_id "
                "FROM x_post_drama_pool WHERE id=?",
                (queue["drama_pool_item_id"],),
            ).fetchone()
        if pool is None:
            pool = conn.execute(
                "SELECT id,content_id,replay_generation,"
                "assigned_account_id "
                "FROM x_post_drama_pool WHERE content_id=?",
                (queue["content_id"],),
            ).fetchone()
        if (
            not pool
            or str(pool["content_id"]) != str(queue["content_id"])
            or int(pool["replay_generation"])
            != int(queue["drama_replay_generation"])
            or int(pool["assigned_account_id"] or 0) <= 0
            or int(pool["assigned_account_id"]) != int(queue["account_id"])
        ):
            raise XPostError(
                "x_post_drama_account_binding_conflict",
                "短剧发布队列与固定发布账号不一致，已阻止发布",
                409,
            )

    def reserve_log(self, queue_id):
        queue_id = _positive_int(queue_id, "queue_id")
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            queue = conn.execute("SELECT * FROM x_post_queue WHERE id=?", (queue_id,)).fetchone()
            if not queue:
                conn.rollback()
                raise XPostError("x_post_queue_not_found", "发布队列记录不存在", 404)
            # A planner may have read the queue before the owner stopped it.
            if queue["status"] == "cancelled" and queue["manual_run_id"]:
                raise XPostError("x_post_queue_cancelled", "该发布任务已终止", 409)
            route = self._assert_drama_duration_route_consistency(conn, queue)
            if (
                route is not None
                and str(route["route_state"] or "") != DRAMA_ROUTE_RESOLVED
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_drama_route_pending",
                    "短剧最终成片路线尚未解析，已阻止创建发布日志",
                    409,
                )
            row = conn.execute("SELECT * FROM x_post_publish_log WHERE queue_id=?", (queue_id,)).fetchone()
            if not row or str(row["status"]) != "published":
                self._assert_drama_queue_assignment(conn, queue)
            created = False
            if not row:
                cursor = conn.execute(
                    "INSERT INTO x_post_publish_log(queue_id,account_id,status,created_at,updated_at) "
                    "VALUES(?,?,'reserved',?,?)",
                    (queue_id, queue["account_id"], timestamp, timestamp),
                )
                row = conn.execute("SELECT * FROM x_post_publish_log WHERE id=?", (cursor.lastrowid,)).fetchone()
                created = True
            conn.commit()
        item = _row_dict(row)
        item["created"] = created
        return item

    def prepare_log(self, log_id, long_url, short_url, post_text, *, story_product_url=None):
        log_id = _positive_int(log_id, "log_id")
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)).fetchone()
            if not row:
                conn.rollback()
                raise XPostError("x_post_log_not_found", "发布日志不存在", 404)
            if row["status"] != "reserved" or row["attempt_count"] or row["unknown_outcome"]:
                same = row["long_url"] == long_url and row["short_url"] == short_url and row["post_text"] == post_text
                if not same:
                    conn.rollback()
                    raise XPostError("x_post_log_conflict", "发布日志已进入执行阶段", 409)
            else:
                try:
                    from features.story_copy.bridge import x_final
                    post_text=x_final(conn,row,post_text,short_url,self.db_path,story_product_url)
                except Exception as story_error:
                    __import__('logging').getLogger(__name__).warning('story_copy.fallback %s',type(story_error).__name__)
                conn.execute(
                    "UPDATE x_post_publish_log SET long_url=?,short_url=?,post_text=?,updated_at=? WHERE id=?",
                    (long_url, short_url, post_text, timestamp, log_id),
                )
            conn.commit()
        return self.get_log(log_id)

    @staticmethod
    def _assert_scheduled_publishable(conn, queue, now=None):
        if not queue:
            raise XPostError("x_post_queue_not_found", "发布队列不存在", 404)
        parent = None
        for key, table in (("schedule_run_id", "x_post_schedule_run"), ("manual_run_id", "x_post_manual_run")):
            if queue[key]:
                parent = conn.execute("SELECT schedule_policy,planned_publish_at_utc FROM " + table + " WHERE id=?", (queue[key],)).fetchone()
                break
        if not parent or parent["schedule_policy"] != target_random.POLICY:
            return
        planned = datetime.fromisoformat(parent["planned_publish_at_utc"].replace("Z", "+00:00"))
        current = now or datetime.now(timezone.utc)
        if current < planned:
            raise XPostError("x_post_schedule_not_due", "素材已备好，等待计划发布时间", 409)
        if queue["source_type"] == "drama":
            pool = conn.execute("SELECT next_sub_number FROM x_post_drama_pool WHERE id=? AND replay_generation=?", (queue["drama_pool_item_id"], queue["drama_replay_generation"])).fetchone()
            if pool and int(queue["episode_number"]) > int(pool["next_sub_number"]):
                raise XPostError("x_post_drama_previous_episode_pending", "前一集尚未确认发布，当前集等待后继续", 409)

    def assert_scheduled_publishable(self, queue_id, now=None):
        with contextlib.closing(_connect(self.db_path)) as conn:
            queue = conn.execute("SELECT * FROM x_post_queue WHERE id=?", (_positive_int(queue_id, "queue_id"),)).fetchone()
            self._assert_scheduled_publishable(conn, queue, now=now)
        return True

    def mark_publishing(self, log_id):
        log_id = _positive_int(log_id, "log_id")
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)).fetchone()
            if not row:
                conn.rollback()
                raise XPostError("x_post_log_not_found", "发布日志不存在", 404)
            if row["status"] == "published":
                conn.commit()
                return _row_dict(row)
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?",
                (row["queue_id"],),
            ).fetchone()
            self._assert_scheduled_publishable(conn, queue)
            self._assert_drama_queue_assignment(conn, queue)
            relay_ledger = None
            if (
                str(queue["delivery_mode"] or "")
                == PREMIUM_RELAY_REPOST_MODE
            ):
                relay_ledger = self._assert_relay_queue_binding(conn, queue)
                if str(relay_ledger["status"]) != "reserved":
                    conn.rollback()
                    relay_unknown = bool(
                        relay_ledger["unknown_outcome"]
                    ) or str(relay_ledger["status"]) in {
                        "source_publishing",
                        "reposting",
                        "needs_review",
                    }
                    raise XPostError(
                        (
                            "x_post_unknown_outcome"
                            if relay_unknown
                            else "x_post_retry_requires_review"
                        ),
                        "Premium relay delivery has already started",
                        409,
                        relay_unknown,
                    )
            if row["status"] != "reserved" or row["attempt_count"] or row["unknown_outcome"]:
                conn.rollback()
                code = "x_post_unknown_outcome" if row["unknown_outcome"] else "x_post_retry_requires_review"
                raise XPostError(code, "发布日志已执行，禁止自动重复发帖", 409, bool(row["unknown_outcome"]))
            if not row["long_url"] or not row["short_url"] or not row["post_text"]:
                conn.rollback()
                raise XPostError("x_post_log_not_prepared", "发布日志尚未准备完成", 409)
            self._assert_account_publish_fence(conn, queue)
            conn.execute(
                "UPDATE x_post_publish_log SET status='media_uploading',attempt_count=attempt_count+1,"
                "started_at=?,error_code='',error_message='',unknown_outcome=0,updated_at=? WHERE id=?",
                (timestamp, timestamp, log_id),
            )
            conn.execute("UPDATE x_post_queue SET status='publishing',updated_at=? WHERE id=?", (timestamp, row["queue_id"]))
            if relay_ledger is not None:
                conn.execute(
                    "UPDATE x_post_repost_ledger SET "
                    "status='source_publishing',"
                    "source_attempt_count=source_attempt_count+1,"
                    "error_code='',error_message='',unknown_outcome=0,"
                    "updated_at=? WHERE id=?",
                    (timestamp, relay_ledger["id"]),
                )
            self._sync_run(conn, row["queue_id"], timestamp)
            conn.commit()
        return self.get_log(log_id)

    def mark_media_uploaded(self, log_id, media_id):
        media_id = _clean_token(media_id, "media id", 128)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            cursor = conn.execute(
                "UPDATE x_post_publish_log SET status='post_creating',x_media_id=?,updated_at=? "
                "WHERE id=? AND status='media_uploading'",
                (media_id, timestamp, _positive_int(log_id, "log_id")),
            )
            if cursor.rowcount != 1:
                raise XPostError("x_post_state_conflict", "发布日志状态冲突", 409)
            row = conn.execute("SELECT queue_id FROM x_post_publish_log WHERE id=?", (log_id,)).fetchone()
            self._sync_run(conn, row["queue_id"], timestamp)
            conn.commit()
        return self.get_log(log_id)

    def mark_published(self, log_id, media_id, post_id, post_url):
        log_id = _positive_int(log_id, "log_id")
        media_id = _clean_token(media_id, "media id", 128)
        post_id = _clean_token(post_id, "post id", 128)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)).fetchone()
            if not row:
                conn.rollback()
                raise XPostError("x_post_log_not_found", "发布日志不存在", 404)
            if row["status"] == "published":
                if row["x_post_id"] != post_id:
                    conn.rollback()
                    raise XPostError("x_post_log_conflict", "发布日志已对应其他Post", 409)
                self._mark_pool_published(conn, row["queue_id"], timestamp)
                self._mark_drama_episode_published(
                    conn,
                    row["queue_id"],
                    timestamp,
                )
                conn.commit()
                return _row_dict(row)
            if row["status"] != "post_creating":
                conn.rollback()
                raise XPostError("x_post_state_conflict", "发布日志状态冲突", 409)
            conn.execute(
                "UPDATE x_post_publish_log SET status='published',x_media_id=?,x_post_id=?,x_post_url=?,"
                "published_at=?,error_code='',error_message='',unknown_outcome=0,updated_at=? WHERE id=?",
                (media_id, post_id, str(post_url), timestamp, timestamp, log_id),
            )
            conn.execute("UPDATE x_post_queue SET status='published',updated_at=? WHERE id=?", (timestamp, row["queue_id"]))
            self._mark_pool_published(conn, row["queue_id"], timestamp)
            self._mark_drama_episode_published(
                conn,
                row["queue_id"],
                timestamp,
            )
            self._sync_run(conn, row["queue_id"], timestamp)
            conn.commit()
        return self.get_log(log_id)

    def mark_post_commit_unknown(
        self, log_id, media_id, post_id, post_url, error_message
    ):
        """Persist the known Post identity when the final ledger commit fails."""
        log_id = _positive_int(log_id, "log_id")
        media_id = _clean_token(media_id, "media id", 128)
        post_id = _clean_token(post_id, "post id", 128)
        post_url = str(post_url or "")
        message = redact_text(error_message, 500)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)
            ).fetchone()
            if not row:
                conn.rollback()
                raise XPostError("x_post_log_not_found", "发布日志不存在", 404)
            if row["status"] == "published":
                if row["x_post_id"] != post_id:
                    conn.rollback()
                    raise XPostError(
                        "x_post_log_conflict", "发布日志已对应其他Post", 409, True
                    )
                conn.commit()
                return _row_dict(row)
            if row["status"] != "post_creating":
                conn.rollback()
                raise XPostError(
                    "x_post_state_conflict",
                    "Post已创建但发布日志状态冲突",
                    409,
                    True,
                )
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?",
                (row["queue_id"],),
            ).fetchone()
            conn.execute(
                "UPDATE x_post_publish_log SET status='failed',x_media_id=?,x_post_id=?,"
                "x_post_url=?,error_code='x_post_outcome_unknown',error_message=?,"
                "unknown_outcome=1,updated_at=? WHERE id=?",
                (media_id, post_id, post_url, message, timestamp, log_id),
            )
            conn.execute(
                "UPDATE x_post_queue SET status='failed',updated_at=? WHERE id=?",
                (timestamp, row["queue_id"]),
            )
            if (
                queue
                and str(queue["delivery_mode"] or "")
                == PREMIUM_RELAY_REPOST_MODE
            ):
                relay = self._assert_relay_queue_binding(conn, queue)
                conn.execute(
                    "UPDATE x_post_repost_ledger SET "
                    "status='needs_review',source_post_id=?,"
                    "source_post_url=?,source_published_at=?,"
                    "error_code='x_post_outcome_unknown',error_message=?,"
                    "unknown_outcome=1,updated_at=? WHERE id=?",
                    (
                        post_id,
                        post_url,
                        timestamp,
                        message,
                        timestamp,
                        relay["id"],
                    ),
                )
            self._mark_drama_failure(
                conn,
                row["queue_id"],
                timestamp,
                "x_post_outcome_unknown",
                message,
                unknown_outcome=True,
            )
            self._sync_run(conn, row["queue_id"], timestamp)
            conn.commit()
        return self.get_log(log_id)

    def mark_failed(self, log_id, error_code, error_message, unknown_outcome=False):
        log_id = _positive_int(log_id, "log_id")
        code = _clean_token(error_code or "x_post_failed", "error code", 64)
        message = redact_text(error_message, 500)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)).fetchone()
            if not row:
                conn.rollback()
                raise XPostError("x_post_log_not_found", "发布日志不存在", 404)
            # A late preparation failure cannot undo an earlier pre-upload stop.
            if row["status"] in {"published", "cancelled"}:
                conn.commit()
                return _row_dict(row)
            # A handled X response (including an explicit 4xx/429 during Post
            # creation) is a known failure. Only the caller can mark the
            # outcome unknown. A process crash leaves ``post_creating`` intact,
            # and _sync_run/replay already treats that residual state as
            # unknown without rewriting an explicit response.
            unknown_outcome = bool(unknown_outcome)
            # An account fence can refer to a different queue. If this log has
            # not crossed the durable upload boundary, it is a known no-write
            # failure; propagating the other queue's unknown flag self-blocks
            # this account even after the original uncertainty is resolved.
            if (
                unknown_outcome
                and code == "x_post_unknown_outcome"
                and message == "该素材或剧集已有待核对发布结果，禁止重复发布"
                and row["status"] == "reserved"
                and int(row["attempt_count"] or 0) == 0
                and not any(row[key] for key in (
                    "x_media_id", "x_post_id", "x_post_url", "started_at", "published_at"
                ))
                and not conn.execute(
                    "SELECT 1 FROM x_post_repost_ledger WHERE queue_id=?",
                    (row["queue_id"],),
                ).fetchone()
            ):
                unknown_outcome = False
                code = "x_post_account_needs_review"
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?",
                (row["queue_id"],),
            ).fetchone()
            conn.execute(
                "UPDATE x_post_publish_log SET status='failed',error_code=?,error_message=?,unknown_outcome=?,updated_at=? WHERE id=?",
                (code, message, 1 if unknown_outcome else 0, timestamp, log_id),
            )
            conn.execute("UPDATE x_post_queue SET status='failed',updated_at=? WHERE id=?", (timestamp, row["queue_id"]))
            if (
                queue
                and str(queue["delivery_mode"] or "")
                == PREMIUM_RELAY_REPOST_MODE
            ):
                relay = self._assert_relay_queue_binding(conn, queue)
                conn.execute(
                    "UPDATE x_post_repost_ledger SET status=?,"
                    "error_code=?,error_message=?,unknown_outcome=?,"
                    "updated_at=? WHERE id=?",
                    (
                        "needs_review" if unknown_outcome else "failed",
                        code,
                        message,
                        1 if unknown_outcome else 0,
                        timestamp,
                        relay["id"],
                    ),
                )
            self._mark_drama_failure(
                conn,
                row["queue_id"],
                timestamp,
                code,
                message,
                unknown_outcome=unknown_outcome,
            )
            self._sync_run(conn, row["queue_id"], timestamp)
            conn.commit()
        return self.get_log(log_id)

    def mark_failed_if_reserved(self, log_id, error_code, error_message):
        """Persist a known pre-X failure without overwriting a started attempt."""
        log_id = _positive_int(log_id, "log_id")
        code = _clean_token(error_code or "x_post_failed", "error code", 64)
        message = redact_text(error_message, 500)
        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE id=?", (log_id,)
            ).fetchone()
            if not row:
                conn.rollback()
                raise XPostError("x_post_log_not_found", "发布日志不存在", 404)
            if row["status"] != "reserved":
                conn.commit()
                return _row_dict(row)
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?",
                (row["queue_id"],),
            ).fetchone()
            conn.execute(
                "UPDATE x_post_publish_log SET status='failed',error_code=?,"
                "error_message=?,unknown_outcome=0,updated_at=? WHERE id=? AND status='reserved'",
                (code, message, timestamp, log_id),
            )
            conn.execute(
                "UPDATE x_post_queue SET status='failed',updated_at=? WHERE id=?",
                (timestamp, row["queue_id"]),
            )
            if (
                queue
                and str(queue["delivery_mode"] or "")
                == PREMIUM_RELAY_REPOST_MODE
            ):
                relay = self._assert_relay_queue_binding(conn, queue)
                conn.execute(
                    "UPDATE x_post_repost_ledger SET status='failed',"
                    "error_code=?,error_message=?,unknown_outcome=0,"
                    "updated_at=? WHERE id=?",
                    (code, message, timestamp, relay["id"]),
                )
            self._mark_drama_failure(
                conn,
                row["queue_id"],
                timestamp,
                code,
                message,
                unknown_outcome=False,
            )
            self._sync_run(conn, row["queue_id"], timestamp)
            conn.commit()
        return self.get_log(log_id)

    def recover_failed_drama_schedule_queues(
        self,
        run_id,
        prepared_queues,
        *,
        reason,
        actor,
        deployed_commit,
        validate_only=False,
        now=None,
    ):
        """Re-arm one exact bound-drama pre-X media-failure manifest.

        Historical schedule runs are accepted because the frozen queue, drama
        binding, and zero-attempt log are the authority.  The method never
        creates a queue or calls X; it only appends audit evidence and returns
        the original queues to the reserved pre-X state in one transaction.
        """
        run_id = _positive_int(run_id, "run_id")
        if (
            not isinstance(prepared_queues, list)
            or not prepared_queues
            or len(prepared_queues) > MAX_DAILY_BATCH_SIZE
        ):
            raise XPostError(
                "invalid_request",
                "prepared_queues必须包含1到%s项" % MAX_DAILY_BATCH_SIZE,
                400,
            )
        if not isinstance(validate_only, bool):
            raise XPostError("invalid_request", "validate_only无效", 400)
        if str(reason or "") != BOUND_DRAMA_FAILED_MEDIA_RECOVERY_REASON:
            raise XPostError("invalid_request", "短剧媒体恢复原因无效", 400)
        try:
            actor = _clean_token(actor, "actor", 128)
            deployed_commit = _clean_token(
                deployed_commit, "deployed commit", 40
            ).lower()
        except ValueError:
            raise XPostError(
                "invalid_request", "恢复执行人或部署commit无效", 400
            ) from None
        if not re.fullmatch(r"[a-f0-9]{40}", deployed_commit):
            raise XPostError("invalid_request", "部署commit无效", 400)

        prepared = {}
        seen_pool_ids = set()
        for raw in prepared_queues:
            if not isinstance(raw, dict):
                raise XPostError(
                    "invalid_request", "短剧媒体恢复项必须是对象", 400
                )
            queue_id = _positive_int(raw.get("queue_id"), "queue_id")
            pool_item_id = _positive_int(
                raw.get("pool_item_id"), "pool_item_id"
            )
            episode_number = _positive_int(
                raw.get("episode_number"), "episode_number"
            )
            content_id = _drama_content_id(raw.get("content_id"))
            try:
                expected_error_code = _clean_token(
                    raw.get("expected_error_code"),
                    "expected error code",
                    64,
                )
                repair_trigger = _clean_token(
                    raw.get("media_repair_trigger_code"),
                    "repair trigger",
                    64,
                )
                repair_profile = _clean_token(
                    raw.get("media_repair_profile"),
                    "repair profile",
                    128,
                )
            except ValueError:
                raise XPostError(
                    "invalid_request", "媒体恢复错误码或配置无效", 400
                ) from None
            if (
                expected_error_code
                not in BOUND_DRAMA_FAILED_MEDIA_ERROR_CODES
                or repair_trigger != expected_error_code
            ):
                raise XPostError(
                    "invalid_request", "仅允许恢复指定的短剧媒体预检错误", 400
                )
            material_url = str(raw.get("material_url", "") or "").strip()
            parsed_url = urllib.parse.urlsplit(material_url)
            if (
                len(material_url) > 4096
                or any(ord(char) < 32 for char in material_url)
                or parsed_url.scheme != "https"
                or not parsed_url.hostname
                or parsed_url.username
                or parsed_url.password
                or parsed_url.fragment
            ):
                raise XPostError(
                    "invalid_media_url", "修复后的素材地址必须是HTTPS URL", 400
                )
            repair_job_key = str(
                raw.get("media_repair_job_key", "") or ""
            ).lower()
            repair_source_sha = str(
                raw.get("media_repair_source_sha256", "") or ""
            ).lower()
            final_sha = str(raw.get("preflight_sha256", "") or "").lower()
            if not all(
                re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (repair_job_key, repair_source_sha, final_sha)
            ):
                raise XPostError(
                    "invalid_request", "媒体恢复指纹或job key无效", 400
                )
            if isinstance(raw.get("preflight_size"), bool):
                raise XPostError("invalid_request", "preflight_size无效", 400)
            try:
                preflight_size = int(raw.get("preflight_size"))
                preflight_duration = float(raw.get("preflight_duration"))
            except (TypeError, ValueError, OverflowError):
                raise XPostError(
                    "invalid_request", "媒体恢复预检值无效", 400
                ) from None
            if (
                preflight_size <= 0
                or preflight_size > DEFAULT_MAX_MEDIA_BYTES
                or not math.isfinite(preflight_duration)
                or preflight_duration <= 0
                or preflight_duration > PREMIUM_MAX_DURATION_SECONDS
            ):
                raise XPostError(
                    "invalid_request", "媒体恢复预检值超出范围", 400
                )
            if queue_id in prepared or pool_item_id in seen_pool_ids:
                raise XPostError(
                    "invalid_request", "queue_id和pool_item_id必须互不重复", 400
                )
            seen_pool_ids.add(pool_item_id)
            prepared[queue_id] = {
                "queue_id": queue_id,
                "pool_item_id": pool_item_id,
                "content_id": content_id,
                "episode_number": episode_number,
                "expected_error_code": expected_error_code,
                "material_url": material_url,
                "preflight_sha256": final_sha,
                "preflight_size": preflight_size,
                "preflight_duration": preflight_duration,
                "media_repair_trigger_code": repair_trigger,
                "media_repair_job_key": repair_job_key,
                "media_repair_profile": repair_profile,
                "media_repair_source_sha256": repair_source_sha,
            }

        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        timestamp = current.astimezone(timezone.utc).isoformat(
            timespec="seconds"
        ).replace("+00:00", "Z")
        queue_ids = tuple(sorted(prepared))
        placeholders = ",".join("?" for _queue_id in queue_ids)

        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM x_post_schedule_run WHERE id=?", (run_id,)
            ).fetchone()
            rows = conn.execute(
                "SELECT q.*,l.id AS log_id,l.status AS log_status,"
                "l.attempt_count,l.x_media_id,l.x_post_id,l.x_post_url,"
                "l.error_code AS log_error_code,"
                "l.unknown_outcome AS log_unknown_outcome,l.started_at,"
                "l.published_at,p.id AS bound_pool_id,"
                "p.content_id AS pool_content_id,p.status AS pool_status,"
                "p.free_episode_count,p.next_sub_number,"
                "p.published_episode_count,p.replay_generation AS pool_generation,"
                "p.assigned_account_id,p.assigned_at AS pool_assigned_at,"
                "p.assigned_source_queue_id,"
                "p.last_error_code AS pool_error_code,p.completed_at,"
                "p.created_at AS bound_pool_created_at,"
                "b.id AS binding_queue_id,b.source_type AS binding_source_type,"
                "b.drama_pool_item_id AS binding_pool_item_id,"
                "b.content_id AS binding_content_id,"
                "b.episode_number AS binding_episode_number,"
                "b.drama_replay_generation AS binding_generation,"
                "b.account_id AS binding_account_id,"
                "r.id AS relay_ledger_id,r.status AS relay_status,"
                "r.source_attempt_count,r.repost_attempt_count,"
                "r.source_post_id,r.source_post_url,r.repost_id,"
                "r.error_code AS relay_error_code,"
                "r.unknown_outcome AS relay_unknown_outcome,"
                "r.source_published_at,r.reposted_at "
                "FROM x_post_queue q "
                "JOIN x_post_publish_log l ON l.queue_id=q.id "
                "LEFT JOIN x_post_drama_pool p ON p.id=q.drama_pool_item_id "
                "LEFT JOIN x_post_queue b ON b.id=p.assigned_source_queue_id "
                "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                "WHERE q.id IN (%s) ORDER BY q.id" % placeholders,
                queue_ids,
            ).fetchall()
            all_failed = conn.execute(
                "SELECT q.id FROM x_post_queue q "
                "JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.schedule_run_id=? AND q.status='failed' "
                "AND l.status='failed' ORDER BY q.id",
                (run_id,),
            ).fetchall()
            prior = conn.execute(
                "SELECT 1 FROM "
                "x_post_schedule_bound_drama_failed_media_recovery_audit "
                "WHERE schedule_run_id=? OR queue_id IN (%s) LIMIT 1"
                % placeholders,
                (run_id,) + queue_ids,
            ).fetchone()
            frozen_account_ids = []
            if run:
                try:
                    frozen_account_ids = _schedule_account_ids(
                        _json_array(run["account_ids_json"], "account_ids")
                    )
                except XPostError:
                    frozen_account_ids = []
            conflict = bool(
                not run
                or str(run["source_type"] or "") != "drama"
                or str(run["timezone"] or "") != SCHEDULE_TIMEZONE
                or str(run["status"] or "") != "completed_with_errors"
                or int(run["unknown_count"] or 0) != 0
                or int(run["failed_count"] or 0) != len(queue_ids)
                or int(run["published_count"] or 0) + len(queue_ids)
                != int(run["expected_count"] or 0)
                or int(run["queued_count"] or 0)
                != int(run["expected_count"] or 0)
                or tuple(int(row["id"]) for row in all_failed) != queue_ids
                or len(rows) != len(queue_ids)
                or prior is not None
            )
            normalized = []
            queue_account_ids = set()
            relay_count = 0
            for row in rows:
                item = prepared[int(row["id"])]
                error_code = str(row["log_error_code"] or "")
                is_relay = str(row["delivery_mode"] or "") == (
                    PREMIUM_RELAY_REPOST_MODE
                )
                if is_relay:
                    relay_count += 1
                queue_generation = int(row["drama_replay_generation"] or 0)
                expected_episode_key = (
                    _drama_episode_key(
                        item["content_id"],
                        item["episode_number"],
                        queue_generation,
                    )
                    if queue_generation > 0
                    else ""
                )
                queue_account_ids.add(int(row["account_id"] or 0))
                row_conflict = bool(
                    int(row["schedule_run_id"] or 0) != run_id
                    or str(row["source_type"] or "") != "drama"
                    or str(row["status"] or "") != "failed"
                    or int(row["drama_pool_item_id"] or 0)
                    != item["pool_item_id"]
                    or str(row["content_id"] or "") != item["content_id"]
                    or int(row["episode_number"] or 0)
                    != item["episode_number"]
                    or queue_generation <= 0
                    or str(row["episode_key"] or "") != expected_episode_key
                    or int(row["account_id"] or 0) not in frozen_account_ids
                    or str(row["media_validation_mode"] or "")
                    != MEDIA_VALIDATION_DEFERRED
                    or str(row["original_material_url"] or "")
                    or str(row["media_repair_trigger_code"] or "")
                    or str(row["media_repair_job_key"] or "")
                    or str(row["media_repair_profile"] or "")
                    or str(row["media_repair_source_sha256"] or "")
                    or str(row["preflight_sha256"] or "")
                    or int(row["preflight_size"] or 0) != 0
                    or item["material_url"] == str(row["material_url"] or "")
                    or str(row["log_status"] or "") != "failed"
                    or int(row["attempt_count"] or 0) != 0
                    or int(row["log_unknown_outcome"] or 0) != 0
                    or error_code != item["expected_error_code"]
                    or any(
                        str(row[field] or "")
                        for field in (
                            "x_media_id",
                            "x_post_id",
                            "x_post_url",
                            "started_at",
                            "published_at",
                        )
                    )
                    or row["bound_pool_id"] is None
                    or str(row["pool_content_id"] or "")
                    != item["content_id"]
                    or str(row["pool_status"] or "") != "active"
                    or int(row["next_sub_number"] or 0)
                    != item["episode_number"]
                    or int(row["published_episode_count"] or 0)
                    != item["episode_number"] - 1
                    or int(row["free_episode_count"] or 0)
                    < item["episode_number"]
                    or int(row["pool_generation"] or 0)
                    != int(row["drama_replay_generation"] or 0)
                    or int(row["assigned_account_id"] or 0)
                    != int(row["account_id"] or 0)
                    or not str(row["pool_assigned_at"] or "")
                    or str(row["pool_error_code"] or "") != error_code
                    or str(row["completed_at"] or "")
                    or str(row["bound_pool_created_at"] or "")
                    != str(row["drama_pool_created_at"] or "")
                    or row["assigned_source_queue_id"] is None
                    or row["binding_queue_id"] is None
                    or str(row["binding_source_type"] or "") != "drama"
                    or int(row["binding_pool_item_id"] or 0)
                    != item["pool_item_id"]
                    or str(row["binding_content_id"] or "")
                    != item["content_id"]
                    or int(row["binding_generation"] or 0)
                    != int(row["drama_replay_generation"] or 0)
                    or int(row["binding_account_id"] or 0)
                    != int(row["account_id"] or 0)
                    or int(row["binding_episode_number"] or 0)
                    > item["episode_number"]
                )
                if is_relay:
                    row_conflict = bool(
                        row_conflict
                        or row["relay_ledger_id"] is None
                        or str(row["relay_status"] or "") != "failed"
                        or int(row["source_attempt_count"] or 0) != 0
                        or int(row["repost_attempt_count"] or 0) != 0
                        or int(row["relay_unknown_outcome"] or 0) != 0
                        or str(row["relay_error_code"] or "") != error_code
                        or any(
                            str(row[field] or "")
                            for field in (
                                "source_post_id",
                                "source_post_url",
                                "repost_id",
                                "source_published_at",
                                "reposted_at",
                            )
                        )
                    )
                else:
                    row_conflict = bool(
                        row_conflict or row["relay_ledger_id"] is not None
                    )
                if row_conflict:
                    conflict = True
                normalized.append((row, item, error_code, is_relay))
            if len(queue_account_ids) != len(queue_ids):
                conflict = True
            if conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_bound_drama_failed_media_recovery_conflict",
                    "批次、短剧绑定、队列或重制证据不满足一次性零X写入恢复条件",
                    409,
                )

            result = {
                "run_id": run_id,
                "queue_ids": list(queue_ids),
                "validated_queue_count": len(rows),
                "validated_log_count": len(rows),
                "validated_relay_count": relay_count,
                "validate_only": validate_only,
                "updated_count": 0,
                "next_status": "running",
            }
            if validate_only:
                conn.rollback()
                return result

            audit_ids = []
            for row, item, error_code, is_relay in normalized:
                audit_values = (
                    run_id,
                    int(row["id"]),
                    item["pool_item_id"],
                    item["content_id"],
                    item["episode_number"],
                    int(row["drama_replay_generation"]),
                    int(row["account_id"]),
                    int(row["assigned_source_queue_id"]),
                    reason,
                    actor,
                    deployed_commit,
                    "completed_with_errors",
                    "failed",
                    "failed",
                    "active",
                    error_code,
                    str(row["material_url"]),
                    item["material_url"],
                    item["preflight_sha256"],
                    item["preflight_size"],
                    item["preflight_duration"],
                    item["media_repair_trigger_code"],
                    item["media_repair_job_key"],
                    item["media_repair_profile"],
                    item["media_repair_source_sha256"],
                    1 if is_relay else 0,
                    timestamp,
                )
                audit_cursor = conn.execute(
                    "INSERT INTO "
                    "x_post_schedule_bound_drama_failed_media_recovery_audit("
                    "schedule_run_id,queue_id,drama_pool_item_id,content_id,"
                    "episode_number,replay_generation,account_id,"
                    "assigned_source_queue_id,recovery_reason,actor,"
                    "deployed_commit,previous_run_status,previous_queue_status,"
                    "previous_log_status,previous_pool_status,"
                    "previous_error_code,previous_material_url,"
                    "final_material_url,preflight_sha256,preflight_size,"
                    "preflight_duration,media_repair_trigger_code,"
                    "media_repair_job_key,media_repair_profile,"
                    "media_repair_source_sha256,validated_relay_count,created_at) "
                    "VALUES(%s)" % ",".join("?" for _value in audit_values),
                    audit_values,
                )
                audit_ids.append(int(audit_cursor.lastrowid))
                queue_cursor = conn.execute(
                    "UPDATE x_post_queue SET material_url=?,"
                    "original_material_url=?,media_repair_trigger_code=?,"
                    "media_repair_job_key=?,media_repair_profile=?,"
                    "media_repair_source_sha256=?,"
                    "media_validation_mode='preflight',preflight_sha256=?,"
                    "preflight_size=?,preflight_duration=?,status='queued',"
                    "updated_at=? WHERE id=? AND schedule_run_id=? "
                    "AND source_type='drama' AND status='failed' "
                    "AND drama_pool_item_id=? AND content_id=? "
                    "AND episode_number=? AND account_id=? "
                    "AND media_validation_mode='deferred' AND material_url=?",
                    (
                        item["material_url"],
                        str(row["material_url"]),
                        item["media_repair_trigger_code"],
                        item["media_repair_job_key"],
                        item["media_repair_profile"],
                        item["media_repair_source_sha256"],
                        item["preflight_sha256"],
                        item["preflight_size"],
                        item["preflight_duration"],
                        timestamp,
                        int(row["id"]),
                        run_id,
                        item["pool_item_id"],
                        item["content_id"],
                        item["episode_number"],
                        int(row["account_id"]),
                        str(row["material_url"]),
                    ),
                )
                log_cursor = conn.execute(
                    "UPDATE x_post_publish_log SET status='reserved',"
                    "error_code='',error_message='',unknown_outcome=0,updated_at=? "
                    "WHERE id=? AND status='failed' AND attempt_count=0 "
                    "AND unknown_outcome=0 AND error_code=?",
                    (timestamp, int(row["log_id"]), error_code),
                )
                relay_cursor_count = 0
                if is_relay:
                    relay_cursor = conn.execute(
                        "UPDATE x_post_repost_ledger SET status='reserved',"
                        "error_code='',error_message='',unknown_outcome=0,updated_at=? "
                        "WHERE id=? AND status='failed' "
                        "AND source_attempt_count=0 AND repost_attempt_count=0 "
                        "AND unknown_outcome=0 AND error_code=?",
                        (timestamp, int(row["relay_ledger_id"]), error_code),
                    )
                    relay_cursor_count = int(relay_cursor.rowcount or 0)
                pool_cursor = conn.execute(
                    "UPDATE x_post_drama_pool SET status='active',"
                    "last_checked_at=?,last_error_code='',"
                    "last_error_message='',updated_at=? "
                    "WHERE id=? AND content_id=? AND status='active' "
                    "AND replay_generation=? AND next_sub_number=? "
                    "AND assigned_account_id=? AND assigned_source_queue_id=? "
                    "AND last_error_code=?",
                    (
                        timestamp,
                        timestamp,
                        item["pool_item_id"],
                        item["content_id"],
                        int(row["drama_replay_generation"]),
                        item["episode_number"],
                        int(row["account_id"]),
                        int(row["assigned_source_queue_id"]),
                        error_code,
                    ),
                )
                if (
                    int(queue_cursor.rowcount or 0) != 1
                    or int(log_cursor.rowcount or 0) != 1
                    or int(pool_cursor.rowcount or 0) != 1
                    or relay_cursor_count != (1 if is_relay else 0)
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_bound_drama_failed_media_recovery_conflict",
                        "短剧媒体失败恢复期间目标状态发生变化",
                        409,
                    )
            self._sync_run(conn, queue_ids[0], timestamp)
            run_cursor = conn.execute(
                "UPDATE x_post_schedule_run SET status='running',"
                "error_code='',error_message='',finished_at='',"
                "lease_heartbeat_at=?,updated_at=? "
                "WHERE id=? AND status IN ('queued','running') "
                "AND failed_count=0 AND unknown_count=0",
                (timestamp, timestamp, run_id),
            )
            updated_run = conn.execute(
                "SELECT status,queued_count,published_count,failed_count,"
                "unknown_count,lease_heartbeat_at "
                "FROM x_post_schedule_run WHERE id=?",
                (run_id,),
            ).fetchone()
            if (
                int(run_cursor.rowcount or 0) != 1
                or not updated_run
                or str(updated_run["status"] or "") != "running"
                or int(updated_run["queued_count"] or 0)
                != int(run["queued_count"] or 0)
                or int(updated_run["published_count"] or 0)
                != int(run["published_count"] or 0)
                or int(updated_run["failed_count"] or 0) != 0
                or int(updated_run["unknown_count"] or 0) != 0
                or str(updated_run["lease_heartbeat_at"] or "") != timestamp
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_bound_drama_failed_media_recovery_conflict",
                    "恢复后的短剧批次未进入预期运行状态",
                    409,
                )
            conn.commit()
            result["audit_ids"] = audit_ids
            result["updated_count"] = len(rows)
            return result

    def recover_failed_material_schedule_queues(
        self,
        run_id,
        prepared_queues,
        *,
        reason,
        actor,
        deployed_commit,
        validate_only=False,
        now=None,
    ):
        """Re-arm one exact same-day set of repaired pre-X media failures."""
        run_id = _positive_int(run_id, "run_id")
        if not isinstance(prepared_queues, (list, tuple)) or not prepared_queues:
            raise XPostError("invalid_request", "prepared_queues无效", 400)
        if not isinstance(validate_only, bool):
            raise XPostError("invalid_request", "validate_only无效", 400)
        try:
            reason = _clean_token(reason, "recovery reason", 128)
            actor = _clean_token(actor, "recovery actor", 128)
            deployed_commit = _clean_token(
                deployed_commit, "deployed commit", 40
            ).lower()
        except ValueError:
            raise XPostError(
                "invalid_request", "媒体失败恢复参数无效", 400
            ) from None
        if (
            reason != FAILED_MEDIA_PREFLIGHT_RECOVERY_REASON
            or not re.fullmatch(r"[a-f0-9]{40}", deployed_commit)
        ):
            raise XPostError(
                "x_post_failed_media_recovery_not_allowed",
                "媒体失败恢复缺少精确原因或部署提交",
                409,
            )

        prepared = {}
        for raw in prepared_queues:
            if not isinstance(raw, dict):
                raise XPostError("invalid_request", "prepared queue必须是对象", 400)
            queue_id = _positive_int(raw.get("queue_id"), "queue_id")
            if queue_id in prepared:
                raise XPostError("invalid_request", "queue_id不能重复", 400)
            material_url = _clean_text(
                raw.get("material_url"), "material_url", 4096
            )
            parsed_url = urllib.parse.urlsplit(material_url)
            if (
                parsed_url.scheme != "https"
                or not parsed_url.hostname
                or parsed_url.username is not None
                or parsed_url.password is not None
                or parsed_url.fragment
            ):
                raise XPostError(
                    "invalid_media_url", "重制素材地址必须是HTTPS URL", 400
                )
            try:
                trigger = _clean_token(
                    raw.get("media_repair_trigger_code"), "repair trigger", 64
                )
                profile = _clean_token(
                    raw.get("media_repair_profile"), "repair profile", 128
                )
            except ValueError:
                raise XPostError(
                    "invalid_request", "媒体恢复触发原因或配置无效", 400
                ) from None
            job_key = str(raw.get("media_repair_job_key", "") or "").lower()
            source_sha = str(
                raw.get("media_repair_source_sha256", "") or ""
            ).lower()
            final_sha = str(raw.get("preflight_sha256", "") or "").lower()
            if not all(
                re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (job_key, source_sha, final_sha)
            ):
                raise XPostError(
                    "invalid_request", "媒体恢复指纹或job key无效", 400
                )
            if isinstance(raw.get("preflight_size"), bool):
                raise XPostError("invalid_request", "preflight_size无效", 400)
            try:
                preflight_size = int(raw.get("preflight_size"))
                preflight_duration = float(raw.get("preflight_duration"))
            except (TypeError, ValueError, OverflowError):
                raise XPostError(
                    "invalid_request", "媒体恢复预检值无效", 400
                ) from None
            if (
                preflight_size <= 0
                or preflight_size > DEFAULT_MAX_MEDIA_BYTES
                or not math.isfinite(preflight_duration)
                or preflight_duration < 0
                or preflight_duration > PREMIUM_MAX_DURATION_SECONDS
            ):
                raise XPostError(
                    "invalid_request", "媒体恢复预检值超出范围", 400
                )
            prepared[queue_id] = {
                "queue_id": queue_id,
                "material_url": material_url,
                "media_repair_trigger_code": trigger,
                "media_repair_job_key": job_key,
                "media_repair_profile": profile,
                "media_repair_source_sha256": source_sha,
                "preflight_sha256": final_sha,
                "preflight_size": preflight_size,
                "preflight_duration": preflight_duration,
            }

        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        current_date = current.date().isoformat()
        timestamp = utc_now()
        queue_ids = tuple(sorted(prepared))
        placeholders = ",".join("?" for _item in queue_ids)

        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM x_post_schedule_run WHERE id=?", (run_id,)
            ).fetchone()
            rows = conn.execute(
                "SELECT q.*,l.id AS log_id,l.status AS log_status,"
                "l.attempt_count,l.long_url,l.short_url,l.post_text,"
                "l.x_media_id,l.x_post_id,l.x_post_url,"
                "l.error_code AS log_error_code,"
                "l.unknown_outcome AS log_unknown_outcome,l.started_at,"
                "l.published_at,r.id AS relay_ledger_id,"
                "r.status AS relay_status,r.source_attempt_count,"
                "r.repost_attempt_count,r.source_post_id,r.source_post_url,"
                "r.repost_id,r.error_code AS relay_error_code,"
                "r.unknown_outcome AS relay_unknown_outcome,"
                "r.source_published_at,r.reposted_at "
                "FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                "WHERE q.id IN (%s) ORDER BY q.id" % placeholders,
                queue_ids,
            ).fetchall()
            all_failed = conn.execute(
                "SELECT q.id FROM x_post_queue q "
                "JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.schedule_run_id=? AND q.status='failed' "
                "AND l.status='failed' ORDER BY q.id",
                (run_id,),
            ).fetchall()
            prior = conn.execute(
                "SELECT 1 FROM x_post_schedule_failed_media_recovery_audit "
                "WHERE schedule_run_id=? OR queue_id IN (%s) LIMIT 1"
                % placeholders,
                (run_id,) + queue_ids,
            ).fetchone()
            unresolved = conn.execute(
                "SELECT 1 FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                "WHERE q.status='publishing' "
                "OR COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('media_uploading','post_creating','repost_creating') "
                "OR COALESCE(r.unknown_outcome,0)=1 "
                "OR r.status IN ('source_publishing','reposting','needs_review') "
                "LIMIT 1"
            ).fetchone()
            material_conflict = conn.execute(
                "SELECT 1 FROM x_post_queue target "
                "JOIN x_post_queue other ON other.material_key=target.material_key "
                "AND other.id<>target.id "
                "WHERE target.id IN (%s) LIMIT 1" % placeholders,
                queue_ids,
            ).fetchone()
            reservation_conflict = conn.execute(
                "SELECT 1 FROM x_post_manual_material_reservation m "
                "JOIN x_post_queue q ON q.material_key=m.material_key "
                "WHERE q.id IN (%s) AND m.state='active' LIMIT 1"
                % placeholders,
                queue_ids,
            ).fetchone()
            conflict = bool(
                not run
                or str(run["source_type"] or "") != "material"
                or str(run["run_date"] or "") != current_date
                or str(run["timezone"] or "") != SCHEDULE_TIMEZONE
                or str(run["status"] or "") != "completed_with_errors"
                or int(run["unknown_count"] or 0) != 0
                or int(run["failed_count"] or 0) != len(queue_ids)
                or int(run["published_count"] or 0) + len(queue_ids)
                != int(run["expected_count"] or 0)
                or int(run["queued_count"] or 0)
                != int(run["expected_count"] or 0)
                or tuple(int(row["id"]) for row in all_failed) != queue_ids
                or len(rows) != len(queue_ids)
                or prior is not None
                or unresolved is not None
                or material_conflict is not None
                or reservation_conflict is not None
            )
            relay_count = 0
            normalized = []
            for row in rows:
                item = prepared[int(row["id"])]
                error_code = str(row["log_error_code"] or "")
                is_relay = str(row["delivery_mode"] or "") == (
                    PREMIUM_RELAY_REPOST_MODE
                )
                row_conflict = bool(
                    int(row["schedule_run_id"] or 0) != run_id
                    or str(row["source_type"] or "") != "material"
                    or str(row["status"] or "") != "failed"
                    or str(row["media_validation_mode"] or "")
                    != MEDIA_VALIDATION_DEFERRED
                    or str(row["original_material_url"] or "")
                    or str(row["media_repair_trigger_code"] or "")
                    or str(row["media_repair_job_key"] or "")
                    or str(row["media_repair_profile"] or "")
                    or str(row["media_repair_source_sha256"] or "")
                    or str(row["preflight_sha256"] or "")
                    or int(row["preflight_size"] or 0) != 0
                    or row["log_id"] is None
                    or str(row["log_status"] or "") != "failed"
                    or int(row["attempt_count"] or 0) != 0
                    or int(row["log_unknown_outcome"] or 0) != 0
                    or error_code not in FAILED_MEDIA_PREFLIGHT_ERROR_CODES
                    or item["media_repair_trigger_code"] != error_code
                    or item["material_url"] == str(row["material_url"] or "")
                    or any(
                        str(row[field] or "")
                        for field in (
                            "long_url", "short_url", "post_text", "x_media_id",
                            "x_post_id", "x_post_url", "started_at", "published_at",
                        )
                    )
                )
                if error_code in {"invalid_media_codec", "invalid_media_dimensions"} and item[
                    "preflight_duration"
                ] <= 0:
                    row_conflict = True
                if is_relay:
                    relay_count += 1
                    row_conflict = bool(
                        row_conflict
                        or row["relay_ledger_id"] is None
                        or str(row["relay_status"] or "") != "failed"
                        or int(row["source_attempt_count"] or 0) != 0
                        or int(row["repost_attempt_count"] or 0) != 0
                        or int(row["relay_unknown_outcome"] or 0) != 0
                        or str(row["relay_error_code"] or "") != error_code
                        or any(
                            str(row[field] or "")
                            for field in (
                                "source_post_id", "source_post_url", "repost_id",
                                "source_published_at", "reposted_at",
                            )
                        )
                    )
                else:
                    row_conflict = bool(
                        row_conflict or row["relay_ledger_id"] is not None
                    )
                if row_conflict:
                    conflict = True
                normalized.append((row, item, error_code, is_relay))
            if conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_failed_media_recovery_conflict",
                    "批次、队列或重制证据不满足一次性零X写入恢复条件",
                    409,
                )

            result = {
                "run_id": run_id,
                "queue_ids": list(queue_ids),
                "validated_queue_count": len(rows),
                "validated_log_count": len(rows),
                "validated_relay_count": relay_count,
                "validate_only": validate_only,
                "updated_count": 0,
                "next_status": "running",
            }
            if validate_only:
                conn.rollback()
                return result

            for row, item, error_code, is_relay in normalized:
                conn.execute(
                    "INSERT INTO x_post_schedule_failed_media_recovery_audit("
                    "schedule_run_id,queue_id,recovery_reason,actor,deployed_commit,"
                    "previous_run_status,previous_queue_status,previous_log_status,"
                    "previous_error_code,previous_material_url,final_material_url,"
                    "preflight_sha256,preflight_size,preflight_duration,"
                    "media_repair_trigger_code,media_repair_job_key,"
                    "media_repair_profile,media_repair_source_sha256,"
                    "validated_relay_count,created_at) "
                    "VALUES(?,?,?,?,?,'completed_with_errors','failed','failed',"
                    "?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        int(row["id"]),
                        reason,
                        actor,
                        deployed_commit,
                        error_code,
                        str(row["material_url"]),
                        item["material_url"],
                        item["preflight_sha256"],
                        item["preflight_size"],
                        item["preflight_duration"],
                        item["media_repair_trigger_code"],
                        item["media_repair_job_key"],
                        item["media_repair_profile"],
                        item["media_repair_source_sha256"],
                        1 if is_relay else 0,
                        timestamp,
                    ),
                )
                queue_cursor = conn.execute(
                    "UPDATE x_post_queue SET material_url=?,original_material_url=?,"
                    "media_repair_trigger_code=?,media_repair_job_key=?,"
                    "media_repair_profile=?,media_repair_source_sha256=?,"
                    "media_validation_mode='preflight',preflight_sha256=?,"
                    "preflight_size=?,preflight_duration=?,status='queued',updated_at=? "
                    "WHERE id=? AND status='failed' AND media_validation_mode='deferred'",
                    (
                        item["material_url"],
                        str(row["material_url"]),
                        item["media_repair_trigger_code"],
                        item["media_repair_job_key"],
                        item["media_repair_profile"],
                        item["media_repair_source_sha256"],
                        item["preflight_sha256"],
                        item["preflight_size"],
                        item["preflight_duration"],
                        timestamp,
                        int(row["id"]),
                    ),
                )
                log_cursor = conn.execute(
                    "UPDATE x_post_publish_log SET status='reserved',error_code='',"
                    "error_message='',unknown_outcome=0,updated_at=? "
                    "WHERE id=? AND status='failed' AND attempt_count=0 "
                    "AND unknown_outcome=0 AND error_code=?",
                    (timestamp, int(row["log_id"]), error_code),
                )
                relay_cursor_count = 0
                if is_relay:
                    relay_cursor = conn.execute(
                        "UPDATE x_post_repost_ledger SET status='reserved',"
                        "error_code='',error_message='',unknown_outcome=0,updated_at=? "
                        "WHERE id=? AND status='failed' AND source_attempt_count=0 "
                        "AND repost_attempt_count=0 AND unknown_outcome=0 "
                        "AND error_code=?",
                        (timestamp, int(row["relay_ledger_id"]), error_code),
                    )
                    relay_cursor_count = int(relay_cursor.rowcount or 0)
                if (
                    int(queue_cursor.rowcount or 0) != 1
                    or int(log_cursor.rowcount or 0) != 1
                    or relay_cursor_count != (1 if is_relay else 0)
                ):
                    conn.rollback()
                    raise XPostError(
                        "x_post_failed_media_recovery_conflict",
                        "媒体失败恢复期间目标状态发生变化",
                        409,
                    )
            self._sync_run(conn, queue_ids[0], timestamp)
            updated_run = conn.execute(
                "SELECT status,queued_count,published_count,failed_count,unknown_count "
                "FROM x_post_schedule_run WHERE id=?",
                (run_id,),
            ).fetchone()
            if (
                not updated_run
                or str(updated_run["status"] or "") != "running"
                or int(updated_run["queued_count"] or 0)
                != int(run["queued_count"] or 0)
                or int(updated_run["published_count"] or 0)
                != int(run["published_count"] or 0)
                or int(updated_run["failed_count"] or 0) != 0
                or int(updated_run["unknown_count"] or 0) != 0
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_failed_media_recovery_conflict",
                    "恢复后的批次未进入预期运行状态",
                    409,
                )
            conn.commit()
            result["updated_count"] = len(rows)
            return result

    def recover_operator_stopped_material_schedule_queues(
        self,
        run_id,
        queue_ids,
        expected_error_code,
        *,
        reason,
        actor,
        validate_only=False,
        now=None,
    ):
        """Requeue one audited same-day material subset stopped before X.

        This recovery is deliberately separate from drama retry logic.  It
        accepts only the explicit operator-stop code and only rows whose queue,
        log, and optional relay ledger prove that no X operation started.
        """
        run_id = _positive_int(run_id, "run_id")
        if not isinstance(queue_ids, (list, tuple)):
            raise XPostError(
                "invalid_request",
                "queue_ids must be an array",
                400,
            )
        if not isinstance(validate_only, bool):
            raise XPostError(
                "invalid_request",
                "validate_only must be a boolean",
                400,
            )
        try:
            normalized_queue_ids = tuple(
                sorted(_positive_int(value, "queue_id") for value in queue_ids)
            )
            expected_error_code = _clean_token(
                expected_error_code,
                "expected error code",
                64,
            )
            reason = _clean_token(reason, "recovery reason", 128)
            actor = _clean_token(actor, "recovery actor", 128)
        except (TypeError, ValueError):
            raise XPostError(
                "invalid_request",
                "Material operator-stop recovery arguments are invalid",
                400,
            ) from None
        if (
            not normalized_queue_ids
            or len(normalized_queue_ids) > MAX_SCHEDULE_ACCOUNTS
            or len(set(normalized_queue_ids)) != len(normalized_queue_ids)
        ):
            raise XPostError(
                "invalid_request",
                "queue_ids must contain unique schedule queue ids",
                400,
            )
        if (
            expected_error_code != MATERIAL_OPERATOR_STOP_ERROR_CODE
            or reason != MATERIAL_OPERATOR_STOP_RECOVERY_REASON
        ):
            raise XPostError(
                "x_post_material_operator_stop_recovery_not_allowed",
                "This failure is not eligible for material operator-stop recovery",
                409,
            )

        current = now or datetime.now(BEIJING_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BEIJING_TZ)
        else:
            current = current.astimezone(BEIJING_TZ)
        current_date = current.date().isoformat()
        timestamp = utc_now()
        placeholders = ",".join("?" for _item in normalized_queue_ids)

        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM x_post_schedule_run WHERE id=?",
                (run_id,),
            ).fetchone()
            if not run:
                conn.rollback()
                raise XPostError(
                    "x_post_schedule_run_not_found",
                    "X schedule run was not found",
                    404,
                )

            aggregate = conn.execute(
                "SELECT COUNT(q.id) AS queue_count,COUNT(l.id) AS log_count,"
                "SUM(CASE WHEN l.status='published' THEN 1 ELSE 0 END) "
                "AS published_count,"
                "SUM(CASE WHEN l.status='failed' "
                "AND COALESCE(l.unknown_outcome,0)=0 THEN 1 ELSE 0 END) "
                "AS failed_count,"
                "SUM(CASE WHEN COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('post_creating','repost_creating') "
                "THEN 1 ELSE 0 END) AS unknown_count,"
                "SUM(CASE WHEN COALESCE(l.attempt_count,0)>0 "
                "OR q.status='publishing' THEN 1 ELSE 0 END) "
                "AS started_count "
                "FROM x_post_queue q LEFT JOIN x_post_publish_log l "
                "ON l.queue_id=q.id WHERE q.schedule_run_id=?",
                (run_id,),
            ).fetchone()
            unresolved = conn.execute(
                "SELECT 1 FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                "WHERE q.schedule_run_id=? AND ("
                "q.status='publishing' "
                "OR COALESCE(l.unknown_outcome,0)=1 "
                "OR l.status IN ('media_uploading','post_creating','repost_creating') "
                "OR COALESCE(r.unknown_outcome,0)=1 "
                "OR r.status IN ('source_publishing','reposting','needs_review')) "
                "LIMIT 1",
                (run_id,),
            ).fetchone()
            prior_audit = conn.execute(
                "SELECT id FROM "
                "x_post_schedule_material_operator_stop_recovery_audit "
                "WHERE schedule_run_id=?",
                (run_id,),
            ).fetchone()
            exact_error_rows = conn.execute(
                "SELECT q.id FROM x_post_queue q "
                "JOIN x_post_publish_log l ON l.queue_id=q.id "
                "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                "WHERE q.schedule_run_id=? "
                "AND (l.error_code=? OR COALESCE(r.error_code,'')=?) "
                "ORDER BY q.id",
                (
                    run_id,
                    expected_error_code,
                    expected_error_code,
                ),
            ).fetchall()
            target_rows = conn.execute(
                "SELECT q.id AS queue_id,q.schedule_run_id,q.run_date,"
                "q.source_type,q.status AS queue_status,q.account_id,"
                "q.material_key,"
                "q.delivery_mode,q.relay_account_id,"
                "l.id AS log_id,l.account_id AS log_account_id,"
                "l.status AS log_status,l.attempt_count,l.long_url,"
                "l.short_url,l.post_text,l.x_media_id,l.x_post_id,"
                "l.x_post_url,l.error_code AS log_error_code,"
                "l.unknown_outcome AS log_unknown_outcome,l.started_at,"
                "l.published_at,r.id AS relay_ledger_id,"
                "r.target_account_id,r.relay_account_id AS ledger_relay_account_id,"
                "r.status AS relay_status,r.source_attempt_count,"
                "r.repost_attempt_count,r.source_post_id,r.source_post_url,"
                "r.repost_id,r.error_code AS relay_error_code,"
                "r.unknown_outcome AS relay_unknown_outcome,"
                "r.source_published_at,r.reposted_at "
                "FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                "WHERE q.id IN (%s) ORDER BY q.id" % placeholders,
                normalized_queue_ids,
            ).fetchall()

            expected_slot_key = (
                "xpost:schedule:v1:material:%s:%s"
                % (
                    str(run["run_date"]),
                    str(run["publish_time"]).replace(":", ""),
                )
            )
            queue_count = int(aggregate["queue_count"] or 0)
            log_count = int(aggregate["log_count"] or 0)
            published_count = int(aggregate["published_count"] or 0)
            failed_count = int(aggregate["failed_count"] or 0)
            unknown_count = int(aggregate["unknown_count"] or 0)
            started_count = int(aggregate["started_count"] or 0)
            try:
                frozen_account_ids = _schedule_account_ids(
                    _json_array(run["account_ids_json"], "account_ids")
                )
            except XPostError:
                frozen_account_ids = []
            recovery_account_ids = set(frozen_account_ids)
            recovery_account_ids.update(
                int(row["relay_account_id"] or 0)
                for row in target_rows
                if int(row["relay_account_id"] or 0) > 0
            )
            account_unresolved = None
            if recovery_account_ids:
                ordered_recovery_account_ids = tuple(
                    sorted(recovery_account_ids)
                )
                account_placeholders = ",".join(
                    "?" for _item in ordered_recovery_account_ids
                )
                account_unresolved = conn.execute(
                    "SELECT 1 FROM x_post_queue q "
                    "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                    "LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id "
                    "WHERE (q.account_id IN (%s) "
                    "OR COALESCE(q.relay_account_id,0) IN (%s) "
                    "OR COALESCE(r.relay_account_id,0) IN (%s)) "
                    "AND (q.status='publishing' "
                    "OR COALESCE(l.unknown_outcome,0)=1 "
                    "OR l.status IN ('media_uploading','post_creating','repost_creating') "
                    "OR COALESCE(r.unknown_outcome,0)=1 "
                    "OR r.status IN ('source_publishing','reposting','needs_review')) "
                    "LIMIT 1"
                    % (
                        account_placeholders,
                        account_placeholders,
                        account_placeholders,
                    ),
                    ordered_recovery_account_ids * 3,
                ).fetchone()
            target_material_keys = tuple(
                str(row["material_key"] or "") for row in target_rows
            )
            material_reuse_conflict = None
            active_reservation_conflict = None
            if target_material_keys and all(target_material_keys):
                material_placeholders = ",".join(
                    "?" for _item in target_material_keys
                )
                material_reuse_conflict = conn.execute(
                    "SELECT 1 FROM x_post_queue "
                    "WHERE material_key IN (%s) AND id NOT IN (%s) LIMIT 1"
                    % (material_placeholders, placeholders),
                    target_material_keys + normalized_queue_ids,
                ).fetchone()
                active_reservation_conflict = conn.execute(
                    "SELECT 1 FROM x_post_manual_material_reservation "
                    "WHERE material_key IN (%s) AND state='active' LIMIT 1"
                    % material_placeholders,
                    target_material_keys,
                ).fetchone()
            conflict = bool(
                str(run["source_type"]) != "material"
                or str(run["run_date"]) != current_date
                or str(run["timezone"]) != SCHEDULE_TIMEZONE
                or str(run["slot_key"]) != expected_slot_key
                or str(run["status"]) != "completed_with_errors"
                or int(run["expected_count"] or 0) != queue_count
                or int(run["queued_count"] or 0) != queue_count
                or int(run["published_count"] or 0) != published_count
                or int(run["failed_count"] or 0) != failed_count
                or int(run["unknown_count"] or 0) != 0
                or queue_count != log_count
                or published_count + failed_count != queue_count
                or unknown_count != 0
                or started_count == 0
                or unresolved is not None
                or account_unresolved is not None
                or material_reuse_conflict is not None
                or active_reservation_conflict is not None
                or not all(target_material_keys)
                or len(set(target_material_keys)) != len(target_material_keys)
                or prior_audit is not None
                or not frozen_account_ids
                or tuple(int(row["id"]) for row in exact_error_rows)
                != normalized_queue_ids
                or len(target_rows) != len(normalized_queue_ids)
            )

            target_state = []
            relay_ids = []
            for row in target_rows:
                delivery_mode = str(row["delivery_mode"] or "")
                relay_ledger_id = (
                    int(row["relay_ledger_id"])
                    if row["relay_ledger_id"] is not None
                    else None
                )
                row_conflict = bool(
                    int(row["schedule_run_id"] or 0) != run_id
                    or str(row["run_date"]) != str(run["run_date"])
                    or str(row["source_type"]) != "material"
                    or int(row["account_id"] or 0)
                    not in frozen_account_ids
                    or str(row["queue_status"]) != "failed"
                    or row["log_id"] is None
                    or int(row["log_account_id"] or 0)
                    != int(row["account_id"] or 0)
                    or str(row["log_status"] or "") != "failed"
                    or int(row["attempt_count"] or 0) != 0
                    or int(row["log_unknown_outcome"] or 0) != 0
                    or str(row["log_error_code"] or "")
                    != expected_error_code
                    or any(
                        str(row[field] or "")
                        for field in (
                            "long_url",
                            "short_url",
                            "post_text",
                            "x_media_id",
                            "x_post_id",
                            "x_post_url",
                            "started_at",
                            "published_at",
                        )
                    )
                    or delivery_mode not in DELIVERY_MODES
                )
                if delivery_mode == DIRECT_DELIVERY_MODE:
                    row_conflict = bool(
                        row_conflict
                        or relay_ledger_id is not None
                        or int(row["relay_account_id"] or 0) != 0
                    )
                elif delivery_mode == PREMIUM_RELAY_REPOST_MODE:
                    row_conflict = bool(
                        row_conflict
                        or relay_ledger_id is None
                        or int(row["target_account_id"] or 0)
                        != int(row["account_id"] or 0)
                        or int(row["ledger_relay_account_id"] or 0)
                        != int(row["relay_account_id"] or 0)
                        or int(row["relay_account_id"] or 0) <= 0
                        or int(row["relay_account_id"] or 0)
                        == int(row["account_id"] or 0)
                        or str(row["relay_status"] or "") != "failed"
                        or int(row["source_attempt_count"] or 0) != 0
                        or int(row["repost_attempt_count"] or 0) != 0
                        or int(row["relay_unknown_outcome"] or 0) != 0
                        or str(row["relay_error_code"] or "")
                        != expected_error_code
                        or any(
                            str(row[field] or "")
                            for field in (
                                "source_post_id",
                                "source_post_url",
                                "repost_id",
                                "source_published_at",
                                "reposted_at",
                            )
                        )
                    )
                    if relay_ledger_id is not None:
                        relay_ids.append(relay_ledger_id)
                if row_conflict:
                    conflict = True
                target_state.append(
                    {
                        "queue_id": int(row["queue_id"]),
                        "log_id": int(row["log_id"] or 0),
                        "relay_ledger_id": relay_ledger_id,
                        "delivery_mode": delivery_mode,
                        "log_status": str(row["log_status"] or ""),
                        "log_error_code": str(row["log_error_code"] or ""),
                        "relay_status": str(row["relay_status"] or ""),
                        "relay_error_code": str(row["relay_error_code"] or ""),
                    }
                )

            if conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_material_operator_stop_recovery_conflict",
                    "Run or target queue evidence is not an exact zero-X operator stop",
                    409,
                )

            result = {
                "run_id": run_id,
                "queue_ids": list(normalized_queue_ids),
                "expected_error_code": expected_error_code,
                "reason": reason,
                "actor": actor,
                "validated_queue_count": len(target_rows),
                "validated_log_count": len(target_rows),
                "validated_relay_count": len(relay_ids),
                "validate_only": validate_only,
                "validated_count": len(target_rows),
                "updated_count": 0,
                "next_status": "running",
            }
            if validate_only:
                conn.rollback()
                return result

            target_state_json = json.dumps(
                target_state,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            audit_cursor = conn.execute(
                "INSERT INTO "
                "x_post_schedule_material_operator_stop_recovery_audit("
                "schedule_run_id,recovery_reason,actor,previous_status,"
                "expected_error_code,target_queue_ids_json,target_state_json,"
                "target_count,validated_queue_count,validated_log_count,"
                "validated_relay_count,previous_queued_count,"
                "previous_published_count,previous_failed_count,"
                "previous_unknown_count,created_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    reason,
                    actor,
                    str(run["status"]),
                    expected_error_code,
                    json.dumps(list(normalized_queue_ids), separators=(",", ":")),
                    target_state_json,
                    len(target_rows),
                    len(target_rows),
                    len(target_rows),
                    len(relay_ids),
                    int(run["queued_count"] or 0),
                    int(run["published_count"] or 0),
                    int(run["failed_count"] or 0),
                    int(run["unknown_count"] or 0),
                    timestamp,
                ),
            )
            log_cursor = conn.execute(
                "UPDATE x_post_publish_log SET status='reserved',"
                "long_url='',short_url='',post_text='',x_media_id='',"
                "x_post_id='',x_post_url='',error_code='',error_message='',"
                "unknown_outcome=0,started_at='',published_at='',updated_at=? "
                "WHERE queue_id IN (%s) AND status='failed' "
                "AND attempt_count=0 AND unknown_outcome=0 AND error_code=? "
                "AND long_url='' AND short_url='' AND post_text='' "
                "AND x_media_id='' AND x_post_id='' AND x_post_url='' "
                "AND started_at='' AND published_at=''" % placeholders,
                (timestamp,) + normalized_queue_ids + (expected_error_code,),
            )
            relay_cursor_count = 0
            if relay_ids:
                relay_placeholders = ",".join("?" for _item in relay_ids)
                relay_cursor = conn.execute(
                    "UPDATE x_post_repost_ledger SET status='reserved',"
                    "source_post_id='',source_post_url='',repost_id='',"
                    "error_code='',error_message='',unknown_outcome=0,"
                    "source_published_at='',reposted_at='',updated_at=? "
                    "WHERE id IN (%s) AND status='failed' "
                    "AND source_attempt_count=0 AND repost_attempt_count=0 "
                    "AND unknown_outcome=0 AND error_code=? "
                    "AND source_post_id='' AND source_post_url='' "
                    "AND repost_id='' AND source_published_at='' "
                    "AND reposted_at=''" % relay_placeholders,
                    (timestamp,) + tuple(relay_ids) + (expected_error_code,),
                )
                relay_cursor_count = int(relay_cursor.rowcount or 0)
            queue_cursor = conn.execute(
                "UPDATE x_post_queue SET status='queued',updated_at=? "
                "WHERE id IN (%s) AND schedule_run_id=? "
                "AND source_type='material' AND status='failed'" % placeholders,
                (timestamp,) + normalized_queue_ids + (run_id,),
            )
            if (
                int(log_cursor.rowcount or 0) != len(target_rows)
                or relay_cursor_count != len(relay_ids)
                or int(queue_cursor.rowcount or 0) != len(target_rows)
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_material_operator_stop_recovery_conflict",
                    "Material operator-stop target state changed during recovery",
                    409,
                )

            self._sync_run(conn, normalized_queue_ids[0], timestamp)
            updated_run = conn.execute(
                "SELECT status,queued_count,published_count,failed_count,"
                "unknown_count FROM x_post_schedule_run WHERE id=?",
                (run_id,),
            ).fetchone()
            if (
                not updated_run
                or str(updated_run["status"]) != "running"
                or int(updated_run["queued_count"] or 0) != queue_count
                or int(updated_run["published_count"] or 0) != published_count
                or int(updated_run["failed_count"] or 0)
                != failed_count - len(target_rows)
                or int(updated_run["unknown_count"] or 0) != 0
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_material_operator_stop_recovery_conflict",
                    "Recovered material schedule did not return to running",
                    409,
                )
            conn.commit()
            result["audit_id"] = int(audit_cursor.lastrowid)
            result["updated_count"] = len(target_rows)
            result["updated_queue_count"] = len(target_rows)
            result["updated_log_count"] = len(target_rows)
            result["updated_relay_count"] = len(relay_ids)
            return result

    def recover_pre_x_schedule_failure(
        self,
        queue_id,
        expected_error_code,
        *,
        validate_only=False,
    ):
        """Requeue one exact, proven pre-X drama failure without publishing."""
        queue_id = _positive_int(queue_id, "queue_id")
        if not isinstance(validate_only, bool):
            raise XPostError(
                "invalid_request",
                "validate_only must be a boolean",
                400,
            )
        try:
            expected_error_code = _clean_token(
                expected_error_code,
                "expected error code",
                64,
            )
        except ValueError:
            raise XPostError(
                "invalid_request",
                "expected_error_code is invalid",
                400,
            ) from None
        if expected_error_code not in PRE_X_RECOVERABLE_ERROR_CODES:
            raise XPostError(
                "x_post_pre_x_recovery_not_allowed",
                "This failure code is not eligible for guarded recovery",
                409,
            )

        timestamp = utc_now()
        with contextlib.closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            queue = conn.execute(
                "SELECT * FROM x_post_queue WHERE id=?",
                (queue_id,),
            ).fetchone()
            log = conn.execute(
                "SELECT * FROM x_post_publish_log WHERE queue_id=?",
                (queue_id,),
            ).fetchone()
            run = (
                conn.execute(
                    "SELECT * FROM x_post_schedule_run WHERE id=?",
                    (queue["schedule_run_id"],),
                ).fetchone()
                if queue and queue["schedule_run_id"] is not None
                else None
            )
            pool = (
                conn.execute(
                    "SELECT * FROM x_post_drama_pool WHERE id=?",
                    (queue["drama_pool_item_id"],),
                ).fetchone()
                if queue and queue["drama_pool_item_id"] is not None
                else None
            )
            binding_queue = (
                conn.execute(
                    "SELECT id,source_type,drama_pool_item_id,content_id,"
                    "drama_replay_generation,account_id,episode_number,"
                    "status "
                    "FROM x_post_queue WHERE id=?",
                    (pool["assigned_source_queue_id"],),
                ).fetchone()
                if pool and pool["assigned_source_queue_id"] is not None
                else None
            )
            expected_slot_key = (
                "xpost:schedule:v1:%s:%s:%s"
                % (
                    str(run["source_type"]),
                    str(run["run_date"]),
                    str(run["publish_time"]).replace(":", ""),
                )
                if run
                else ""
            )
            try:
                frozen_account_ids = (
                    _stored_account_ids(
                        run["account_ids_json"],
                        run["expected_count"],
                    )
                    if run
                    else ()
                )
            except XPostError:
                frozen_account_ids = ()
            conflict = (
                not queue
                or not log
                or not run
                or not pool
                or not binding_queue
                or str(queue["source_type"]) != "drama"
                or str(run["source_type"]) != "drama"
                or str(run["timezone"]) != SCHEDULE_TIMEZONE
                or str(run["slot_key"]) != expected_slot_key
                or str(queue["run_date"]) != str(run["run_date"])
                or not frozen_account_ids
                or str(queue["status"]) != "failed"
                or int(queue["candidate_rank"] or 0) != 1
                or str(log["status"]) != "failed"
                or int(log["account_id"] or 0)
                != int(queue["account_id"])
                or str(log["error_code"]) != expected_error_code
                or int(log["attempt_count"] or 0) != 0
                or int(log["unknown_outcome"] or 0) != 0
                or any(
                    str(log[field] or "")
                    for field in (
                        "long_url",
                        "short_url",
                        "post_text",
                        "x_media_id",
                        "x_post_id",
                        "x_post_url",
                        "started_at",
                        "published_at",
                    )
                )
                or str(run["status"]) != "stopped"
                or int(run["expected_count"] or 0)
                != int(run["queued_count"] or 0)
                or int(run["published_count"] or 0) != 0
                or int(run["failed_count"] or 0) != 1
                or int(run["unknown_count"] or 0) != 0
                or str(pool["status"]) != "needs_review"
                or str(pool["last_error_code"]) != expected_error_code
                or int(pool["assigned_account_id"] or 0)
                != int(queue["account_id"])
                or int(pool["assigned_source_queue_id"] or 0) <= 0
                or int(binding_queue["id"]) == queue_id
                or str(binding_queue["source_type"]) != "drama"
                or int(binding_queue["drama_pool_item_id"] or 0)
                != int(pool["id"])
                or str(binding_queue["content_id"])
                != str(pool["content_id"])
                or int(binding_queue["account_id"] or 0)
                != int(queue["account_id"])
                or str(binding_queue["status"]) != "published"
                or int(binding_queue["episode_number"] or 0)
                >= int(queue["episode_number"] or 0)
                or str(pool["content_id"])
                != str(queue["content_id"])
                or int(pool["replay_generation"] or 0)
                != int(queue["drama_replay_generation"] or 0)
                or int(binding_queue["drama_replay_generation"] or 0)
                != int(queue["drama_replay_generation"] or 0)
                or int(pool["next_sub_number"] or 0)
                != int(queue["episode_number"] or 0)
            )
            if conflict:
                conn.rollback()
                raise XPostError(
                    "x_post_pre_x_recovery_conflict",
                    "Queue, log, run, or drama state is not an exact pre-X failure",
                    409,
                )

            siblings = conn.execute(
                "SELECT q.id,q.status,q.candidate_rank,q.account_id,"
                "q.source_type,l.id AS log_id "
                "FROM x_post_queue q "
                "LEFT JOIN x_post_publish_log l ON l.queue_id=q.id "
                "WHERE q.schedule_run_id=? ORDER BY q.candidate_rank,q.id",
                (run["id"],),
            ).fetchall()
            if (
                len(siblings) != int(run["expected_count"])
                or int(siblings[0]["id"]) != queue_id
                or int(siblings[0]["log_id"] or 0) != int(log["id"])
                or [
                    int(row["candidate_rank"] or 0)
                    for row in siblings
                ]
                != list(range(1, len(siblings) + 1))
                or tuple(
                    int(row["account_id"] or 0)
                    for row in siblings
                )
                != frozen_account_ids
                or any(
                    str(row["source_type"]) != "drama"
                    for row in siblings
                )
                or any(
                    str(row["status"]) != "queued"
                    or row["log_id"] is not None
                    for row in siblings[1:]
                )
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_pre_x_recovery_conflict",
                    "Frozen schedule siblings changed before recovery",
                    409,
                )

            result = {
                "queue_id": queue_id,
                "log_id": int(log["id"]),
                "schedule_run_id": int(run["id"]),
                "drama_pool_item_id": int(pool["id"]),
                "expected_error_code": expected_error_code,
                "validate_only": validate_only,
                "validated_count": 1,
                "updated_count": 0,
            }
            if validate_only:
                conn.commit()
                return result

            log_cursor = conn.execute(
                "UPDATE x_post_publish_log SET status='reserved',"
                "long_url='',short_url='',post_text='',x_media_id='',"
                "x_post_id='',x_post_url='',error_code='',error_message='',"
                "unknown_outcome=0,started_at='',published_at='',updated_at=? "
                "WHERE id=? AND status='failed' AND attempt_count=0 "
                "AND unknown_outcome=0 AND error_code=?",
                (
                    timestamp,
                    log["id"],
                    expected_error_code,
                ),
            )
            queue_cursor = conn.execute(
                "UPDATE x_post_queue SET status='queued',updated_at=? "
                "WHERE id=? AND status='failed'",
                (timestamp, queue_id),
            )
            pool_cursor = conn.execute(
                "UPDATE x_post_drama_pool SET status='active',"
                "last_checked_at=?,last_error_code='',last_error_message='',"
                "updated_at=? WHERE id=? AND status='needs_review' "
                "AND assigned_account_id=? AND next_sub_number=? "
                "AND last_error_code=?",
                (
                    timestamp,
                    timestamp,
                    pool["id"],
                    queue["account_id"],
                    queue["episode_number"],
                    expected_error_code,
                ),
            )
            if (
                int(log_cursor.rowcount or 0) != 1
                or int(queue_cursor.rowcount or 0) != 1
                or int(pool_cursor.rowcount or 0) != 1
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_pre_x_recovery_conflict",
                    "Pre-X recovery state changed during the transaction",
                    409,
                )
            self._sync_run(conn, queue_id, timestamp)
            updated_run = conn.execute(
                "SELECT status,failed_count,unknown_count "
                "FROM x_post_schedule_run WHERE id=?",
                (run["id"],),
            ).fetchone()
            if (
                not updated_run
                or str(updated_run["status"]) != "queued"
                or int(updated_run["failed_count"] or 0) != 0
                or int(updated_run["unknown_count"] or 0) != 0
            ):
                conn.rollback()
                raise XPostError(
                    "x_post_pre_x_recovery_conflict",
                    "Frozen schedule did not return to queued state",
                    409,
                )
            conn.commit()
            result["updated_count"] = 1
            return result


class HttpResponse:
    """Small response wrapper used by the injectable HTTP client contract."""

    def __init__(self, status, headers=None, body=b"", stream=None):
        self.status = int(status)
        self.headers = {str(key).lower(): str(value) for key, value in (headers or {}).items()}
        self.body = bytes(body or b"")
        self._stream = stream

    def iter_bytes(self, chunk_size=64 * 1024):
        if self._stream is not None:
            while True:
                chunk = self._stream.read(chunk_size)
                if not chunk:
                    break
                yield chunk
            return
        for offset in range(0, len(self.body), chunk_size):
            yield self.body[offset : offset + chunk_size]

    def close(self):
        if self._stream is not None:
            self._stream.close()

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc, _traceback):
        self.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, _req, _fp, _code, _msg, _headers, _newurl):
        return None


class UrllibHttpClient:
    """No-redirect stdlib HTTP transport. Tests should inject a fake instead."""

    def __init__(self):
        self.opener = urllib.request.build_opener(_NoRedirect())

    def request(
        self, method, url, headers=None, body=None, timeout=30, stream=False,
        max_response_bytes=MAX_HTTP_RESPONSE_BYTES,
    ):
        request = urllib.request.Request(str(url), data=body, method=str(method), headers=headers or {})
        try:
            response = self.opener.open(request, timeout=timeout)
            if stream:
                return HttpResponse(response.status, response.headers, stream=response)
            try:
                raw = response.read(int(max_response_bytes) + 1)
                if len(raw) > int(max_response_bytes):
                    raise XPostError("http_response_too_large", "HTTP响应过大", 502)
                return HttpResponse(response.status, response.headers, raw)
            finally:
                response.close()
        except urllib.error.HTTPError as exc:
            try:
                # Media can be GiB-sized; an HTTP error must remain a small
                # diagnostic response rather than a media-sized memory read.
                error_limit = min(int(max_response_bytes), MAX_HTTP_RESPONSE_BYTES)
                raw = exc.read(error_limit + 1)
                if len(raw) > error_limit:
                    raw = raw[:error_limit]
                return HttpResponse(exc.code, exc.headers, raw)
            finally:
                exc.close()


def _allowed_host(hostname, allowed_hosts):
    hostname = str(hostname or "").lower().rstrip(".")
    for raw in allowed_hosts or ():
        allowed = str(raw or "").strip().lower().rstrip(".")
        if not allowed:
            continue
        if allowed.startswith("*."):
            suffix = allowed[1:]
            if hostname.endswith(suffix) and hostname != suffix[1:]:
                return True
        elif secrets.compare_digest(hostname, allowed):
            return True
    return False


class _IncompleteMediaDownload(XPostError):
    """A clean EOF with fewer bytes than a valid Content-Length declared."""

    def __init__(self, declared, actual):
        super().__init__(
            "media_download_incomplete",
            "素材下载不完整（声明%s字节，实际%s字节）" % (declared, actual),
            502,
        )


def download_media(
    url, destination, allowed_hosts, max_bytes=DEFAULT_MAX_MEDIA_BYTES, timeout=30, http_client=None,
):
    """Download complete media; retry only explicit clean-EOF truncation.

    Each of at most three attempts is a fresh full GET of the original URL.
    The single-attempt helper retains all URL/type/size gates and only replaces
    the destination after complete validation. No other HTTP call is retried.
    """
    for attempt in range(1, 4):
        try:
            return _download_media_once(
                url, destination, allowed_hosts, max_bytes=max_bytes,
                timeout=timeout, http_client=http_client,
            )
        except _IncompleteMediaDownload as exc:
            if attempt == 3:
                raise XPostError(
                    exc.code, "%s，已尝试3次，停止下载" % exc, 502,
                ) from None


def _download_media_once(
    url, destination, allowed_hosts, max_bytes=DEFAULT_MAX_MEDIA_BYTES, timeout=30, http_client=None,
):
    """Download one HTTPS image/video after strict host/type/size checks."""
    parsed = urllib.parse.urlsplit(str(url or ""))
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
        or parsed.password is not None or parsed.fragment or parsed.port not in {None, 443}
    ):
        raise XPostError("invalid_media_url", "素材地址必须是允许域名的HTTPS URL", 400)
    if not _allowed_host(parsed.hostname, allowed_hosts):
        raise XPostError("media_host_not_allowed", "素材域名不在允许列表", 400)
    max_bytes = _positive_int(max_bytes, "素材大小上限")
    timeout = max(1, min(_positive_int(timeout, "下载超时"), 120))
    client = http_client or UrllibHttpClient()
    try:
        response = client.request(
            "GET",
            str(url),
            headers={
                "Accept": "image/*,video/*,application/octet-stream;q=0.8"
            },
            timeout=timeout, stream=True, max_response_bytes=max_bytes,
        )
    except XPostError:
        raise
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
    ) as exc:
        raise XPostError("media_download_failed", "素材下载网络失败: %s" % exc, 502) from None
    with response:
        if response.status != 200:
            raise XPostError("media_download_failed", "素材下载失败(HTTP %s)" % response.status, 502)
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        path_suffix = Path(parsed.path).suffix.lower()
        suffix_types = {
            ".mp4": "video/mp4",
            ".mov": "video/quicktime",
            ".webm": "video/webm",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }
        if content_type == "application/octet-stream" and path_suffix in suffix_types:
            content_type = suffix_types[path_suffix]
        if content_type in {"image/jpg", "image/pjpeg"}:
            content_type = "image/jpeg"
        if content_type in SUPPORTED_IMAGE_MEDIA_TYPES:
            media_limit = (
                DEFAULT_MAX_GIF_BYTES
                if content_type == "image/gif"
                else DEFAULT_MAX_IMAGE_BYTES
            )
            effective_max_bytes = min(max_bytes, media_limit)
        elif content_type.startswith("video/"):
            effective_max_bytes = max_bytes
        else:
            raise XPostError(
                "invalid_media_type", "素材响应不是支持的图片或视频", 415
            )
        length = response.headers.get("content-length", "").strip()
        declared = None
        if length:
            try:
                declared = int(length)
            except ValueError:
                raise XPostError("invalid_media_response", "素材Content-Length无效", 502) from None
            if declared <= 0 or declared > effective_max_bytes:
                raise XPostError("media_too_large", "素材大小超过限制", 413)
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(".%s.%s.part" % (destination.name, secrets.token_hex(8)))
        size = 0
        digest = hashlib.sha256()
        try:
            with temporary.open("xb") as handle:
                try:
                    for chunk in response.iter_bytes():
                        if not isinstance(chunk, (bytes, bytearray)):
                            raise XPostError("invalid_media_response", "素材响应分片无效", 502)
                        size += len(chunk)
                        if size > effective_max_bytes:
                            raise XPostError("media_too_large", "素材大小超过限制", 413)
                        if declared is not None and size > declared:
                            raise XPostError(
                                "media_download_length_mismatch",
                                "素材响应超过声明长度（声明%s字节，实际至少%s字节）"
                                % (declared, size),
                                502,
                            )
                        handle.write(chunk)
                        digest.update(chunk)
                except XPostError:
                    raise
                except (
                    urllib.error.URLError,
                    http.client.HTTPException,
                    TimeoutError,
                    OSError,
                ) as exc:
                    raise XPostError(
                        "media_download_failed",
                        "素材下载响应中断: %s" % exc,
                        502,
                    ) from None
                handle.flush()
                os.fsync(handle.fileno())
            if declared is not None and size < declared:
                raise _IncompleteMediaDownload(declared, size)
            if size <= 0:
                raise XPostError("invalid_media_response", "素材为空", 502)
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()
    return {
        "path": destination,
        "size": size,
        "sha256": digest.hexdigest(),
        "media_type": content_type,
        "media_kind": (
            "image" if content_type in SUPPORTED_IMAGE_MEDIA_TYPES else "video"
        ),
    }


def _frame_rate(value):
    value = str(value or "").strip()
    try:
        if "/" in value:
            numerator, denominator = value.split("/", 1)
            denominator = float(denominator)
            return float(numerator) / denominator if denominator else 0.0
        return float(value)
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        return 0.0


def image_media_category(media_type):
    media_type = str(media_type or "").strip().lower()
    if media_type == "image/gif":
        return GIF_MEDIA_CATEGORY
    if media_type in SUPPORTED_IMAGE_MEDIA_TYPES:
        return IMAGE_MEDIA_CATEGORY
    raise XPostError("invalid_media_type", "素材不是支持的图片格式", 415)


def probe_image(path, media_type, max_bytes=DEFAULT_MAX_MEDIA_BYTES, timeout=30, runner=None):
    """Use ffprobe to verify that downloaded bytes decode as the claimed image."""
    media_type = str(media_type or "").strip().lower()
    category = image_media_category(media_type)
    file_limit = (
        DEFAULT_MAX_GIF_BYTES
        if media_type == "image/gif"
        else DEFAULT_MAX_IMAGE_BYTES
    )
    path = Path(path)
    try:
        file_size = path.stat().st_size
    except OSError:
        raise XPostError("invalid_media", "图片文件不存在", 400) from None
    effective_limit = min(_positive_int(max_bytes, "素材大小上限"), file_limit)
    if file_size <= 0 or file_size > effective_limit:
        raise XPostError("media_too_large", "图片为空或超过X大小限制", 413)

    ffprobe_bin = str(
        os.environ.get("X_POST_FFPROBE_BIN", "/usr/bin/ffprobe")
        or "/usr/bin/ffprobe"
    ).strip()
    if (
        not ffprobe_bin
        or "\x00" in ffprobe_bin
        or not (Path(ffprobe_bin).is_absolute() or ffprobe_bin.startswith("/"))
    ):
        raise XPostError("media_probe_failed", "ffprobe路径配置无效", 500)
    run = runner or subprocess.run
    try:
        completed = run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                str(path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=max(1, min(int(timeout), 120)),
            check=False,
            close_fds=True,
            env={
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            },
        )
    except (OSError, subprocess.SubprocessError, TimeoutError) as exc:
        raise XPostError(
            "image_probe_failed", "图片解析失败: %s" % exc, 422
        ) from None
    if int(getattr(completed, "returncode", 1)) != 0:
        raise XPostError("image_probe_failed", "图片无法解码", 422)
    try:
        payload = json.loads(str(getattr(completed, "stdout", "") or ""))
    except (ValueError, json.JSONDecodeError):
        raise XPostError("image_probe_failed", "图片解析结果无效", 422) from None
    streams = payload.get("streams") if isinstance(payload, dict) else None
    streams = streams if isinstance(streams, list) else []
    image_streams = [
        stream
        for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "video"
    ]
    if len(image_streams) != 1:
        raise XPostError("invalid_image", "图片流数量无效", 422)
    stream = image_streams[0]
    expected_codecs = {
        "image/jpeg": {"mjpeg"},
        "image/png": {"png"},
        "image/webp": {"webp"},
        "image/gif": {"gif"},
    }[media_type]
    codec = str(stream.get("codec_name", "") or "").strip().lower()
    if codec not in expected_codecs:
        raise XPostError("invalid_image", "图片格式与响应类型不一致", 422)
    try:
        width = int(stream.get("width", 0) or 0)
        height = int(stream.get("height", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        width = height = 0
    if (
        width <= 0
        or height <= 0
        or width > 65535
        or height > 65535
        or width * height > 100_000_000
    ):
        raise XPostError("invalid_image_dimensions", "图片尺寸无效", 422)
    return {
        "media_type": media_type,
        "media_category": category,
        "width": width,
        "height": height,
        "size": file_size,
        "codec": codec,
    }


def _account_has_premium_video_entitlement(account):
    subscription_type = (
        str(account.get("subscription_type", "") or "")
        .strip()
        .lower()
        .replace("-", "_")
        .replace(" ", "_")
    )
    if subscription_type == "premiumplus":
        subscription_type = "premium_plus"
    return subscription_type in PREMIUM_SUBSCRIPTION_TYPES


def probe_media(
    path,
    max_bytes=DEFAULT_MAX_MEDIA_BYTES,
    timeout=30,
    runner=None,
    max_duration_seconds=STANDARD_MAX_DURATION_SECONDS,
):
    """Fail closed unless ffprobe confirms the X canary video contract."""
    try:
        duration_limit = float(max_duration_seconds)
    except (TypeError, ValueError, OverflowError):
        raise XPostError(
            "invalid_configuration", "X video duration policy is invalid", 500
        ) from None
    if duration_limit not in {
        140.0,
        STANDARD_MAX_DURATION_SECONDS,
        PREMIUM_MAX_DURATION_SECONDS,
    }:
        raise XPostError(
            "invalid_configuration", "X video duration policy is invalid", 500
        )
    path = Path(path)
    try:
        file_size = path.stat().st_size
    except OSError:
        raise XPostError("invalid_media", "素材文件不存在", 400) from None
    if file_size <= 0 or file_size > _positive_int(max_bytes, "素材大小上限"):
        raise XPostError("media_too_large", "素材为空或超过当前X上传体积上限", 413)
    run = runner or subprocess.run
    ffprobe_bin = str(
        os.environ.get("X_POST_FFPROBE_BIN", "/usr/bin/ffprobe")
        or "/usr/bin/ffprobe"
    ).strip()
    if (
        not ffprobe_bin
        or "\x00" in ffprobe_bin
        or not (Path(ffprobe_bin).is_absolute() or ffprobe_bin.startswith("/"))
    ):
        raise XPostError("media_probe_failed", "ffprobe路径配置无效", 500)
    command = [
        ffprobe_bin, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path),
    ]
    try:
        completed = run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=max(1, min(int(timeout), 120)),
            check=False,
            close_fds=True,
            env={
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
            },
        )
    except (OSError, subprocess.SubprocessError, TimeoutError) as exc:
        raise XPostError("media_probe_failed", "ffprobe执行失败: %s" % exc, 422) from None
    if int(getattr(completed, "returncode", 1)) != 0:
        raise XPostError("media_probe_failed", "ffprobe未能解析素材", 422)
    try:
        payload = json.loads(str(getattr(completed, "stdout", "") or ""))
    except (ValueError, json.JSONDecodeError):
        raise XPostError("media_probe_failed", "ffprobe响应无效", 422) from None
    streams = payload.get("streams") if isinstance(payload, dict) else None
    streams = streams if isinstance(streams, list) else []
    videos = [item for item in streams if isinstance(item, dict) and item.get("codec_type") == "video"]
    audios = [item for item in streams if isinstance(item, dict) and item.get("codec_type") == "audio"]
    format_data = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    duration_value = format_data.get("duration")
    if not duration_value and len(videos) == 1:
        duration_value = videos[0].get("duration")
    try:
        duration = float(duration_value)
    except (TypeError, ValueError, OverflowError):
        duration = 0.0
    if not math.isfinite(duration) or duration < 0.5:
        raise XPostError(
            "invalid_media_duration",
            "Video duration must be at least 0.5 seconds",
            422,
        )
    if duration > duration_limit:
        if duration_limit in (140.0, STANDARD_MAX_DURATION_SECONDS):
            raise XPostError(
                "x_long_video_requires_premium",
                "Videos longer than %g seconds require a token-confirmed X Premium subscription" % duration_limit,
                422,
            )
        raise XPostError(
            "invalid_media_duration",
            "Premium X video duration must not exceed 4 hours",
            422,
        )
    if len(videos) != 1 or not audios:
        raise XPostError("invalid_media_codec", "素材必须包含一个H264视频流和AAC音频流", 422)
    video = videos[0]
    if str(video.get("codec_name", "")).lower() != "h264" or str(video.get("pix_fmt", "")).lower() != "yuv420p":
        raise XPostError("invalid_media_codec", "素材视频必须为H264/yuv420p", 422)
    field_order = str(video.get("field_order", "") or "").strip().lower()
    if field_order and field_order != "progressive":
        raise XPostError("invalid_media_scan", "素材视频必须为逐行扫描", 422)
    if any(
        str(audio.get("codec_name", "")).lower() != "aac"
        or str(audio.get("profile", "") or "").strip().lower() not in {"", "lc"}
        for audio in audios
    ):
        raise XPostError("invalid_media_codec", "素材音频必须为AAC-LC", 422)
    try:
        width = int(video.get("width", 0) or 0)
        height = int(video.get("height", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        width = height = 0
    ratio = float(width) / float(height) if width > 0 and height > 0 else 0.0
    if width < 32 or height < 32 or width > 1280 or height > 1280 or ratio < (1.0 / 3.0) or ratio > 3.0:
        raise XPostError("invalid_media_dimensions", "素材分辨率或宽高比不符合X要求", 422)
    fps = _frame_rate(video.get("avg_frame_rate") or video.get("r_frame_rate"))
    if fps <= 0 or fps > 60.0:
        raise XPostError("invalid_media_frame_rate", "素材帧率必须大于0且不超过60fps", 422)
    return {
        "codec": "h264",
        "pixel_format": "yuv420p",
        "audio_codec": "aac",
        "width": width,
        "height": height,
        "frame_rate": fps,
        "duration": duration,
        "size": file_size,
    }


def _is_x_rate_limit_payload(payload):
    if not isinstance(payload, dict):
        return False
    candidates = [payload]
    errors = payload.get("errors")
    if isinstance(errors, list):
        candidates.extend(item for item in errors if isinstance(item, dict))
    allowed_types = {
        "https://api.x.com/2/problems/usage-capped",
        "https://api.x.com/2/problems/rate-limit-exceeded",
    }
    for item in candidates:
        if str(item.get("type", "") or "").rstrip("/") in allowed_types:
            return True
        if str(item.get("code", "") or "") == "88":
            return True
    return False


def _json_response(response, expected_status, operation, unknown_on_success_shape=False):
    raw = response.body or b""
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        if response.status == 429:
            raise XPostError(
                "x_post_rate_limited",
                "%s触发X限流" % operation,
                429,
                False,
            ) from None
        if (
            unknown_on_success_shape
            and (response.status == expected_status or response.status >= 500)
        ):
            raise XPostError("x_post_outcome_unknown", "%s响应无法确认" % operation, 502, True) from None
        raise XPostError("x_upstream_error", "%s返回非JSON响应" % operation, 502) from None
    if response.status == 429 or _is_x_rate_limit_payload(payload):
        raise XPostError(
            "x_post_rate_limited",
            "%s触发X限流或用量上限" % operation,
            429,
            False,
        )
    if response.status == 401:
        raise XPostError(
            "x_token_invalid",
            "%s返回HTTP 401：Token校验未通过" % operation,
            409,
            False,
        )
    if response.status != expected_status:
        detail = ""
        if isinstance(payload, dict):
            detail = payload.get("detail") or payload.get("title") or payload.get("message") or payload.get("code") or ""
        raise XPostError(
            "x_upstream_error", "%s失败(HTTP %s): %s" % (operation, response.status, redact_text(detail, 160)),
            502, unknown_on_success_shape and response.status >= 500,
        )
    if not isinstance(payload, dict):
        raise XPostError("x_upstream_error", "%s响应结构无效" % operation, 502, unknown_on_success_shape)
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        detail = errors[0] if errors else ""
        if isinstance(detail, dict):
            detail = detail.get("detail") or detail.get("message") or detail.get("title") or "upstream errors"
        raise XPostError(
            "x_post_outcome_unknown" if unknown_on_success_shape else "x_upstream_error",
            "%s响应包含错误: %s" % (operation, redact_text(detail, 160)), 502,
            unknown_on_success_shape,
        )
    return payload


def _multipart_segment(segment_index, chunk):
    boundary = "xpost-%s" % secrets.token_hex(16)
    prefix = (
        "--%s\r\nContent-Disposition: form-data; name=\"segment_index\"\r\n\r\n%s\r\n"
        "--%s\r\nContent-Disposition: form-data; name=\"media\"; filename=\"segment-%04d.bin\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\n"
        % (boundary, segment_index, boundary, segment_index)
    ).encode("ascii")
    suffix = ("\r\n--%s--\r\n" % boundary).encode("ascii")
    return boundary, prefix + bytes(chunk) + suffix


class XApiClient:
    """X v2 chunked media upload plus ``POST /2/tweets`` client."""

    def __init__(
        self, http_client=None, sleeper=None, timeout=30, chunk_bytes=DEFAULT_CHUNK_BYTES,
        max_status_polls=60,
        access_token_provider=None,
    ):
        self.http = http_client or UrllibHttpClient()
        self.sleeper = sleeper or time.sleep
        self.timeout = max(1, min(int(timeout), 120))
        self.chunk_bytes = max(1, min(int(chunk_bytes), 16 * 1024 * 1024))
        self.max_status_polls = max(1, min(int(max_status_polls), 120))
        self.access_token_provider = access_token_provider

    def _request(self, method, path, access_token, body=None, content_type=None, expected=200, operation="X API", unknown=False):
        if self.access_token_provider is not None:
            access_token = self.access_token_provider()
        if not access_token:
            raise XPostError("x_token_invalid", "Token失效，请重新登陆", 409)
        headers = {"Authorization": "Bearer " + str(access_token), "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        try:
            response = self.http.request(
                method, X_API_BASE_URL + path, headers=headers, body=body, timeout=self.timeout,
                stream=False, max_response_bytes=MAX_HTTP_RESPONSE_BYTES,
            )
            if (
                response.status == 401 and self.access_token_provider is not None
                and path.startswith("/2/media/") and not unknown
            ):
                # A media-only 401 cannot have created a Post. Verify identity
                # with X before one exact request retry; never apply this to
                # tweets or Reposts, and never restart the whole upload.
                verified_token = self.access_token_provider(verify_now=True)
                if not verified_token:
                    raise XPostError("x_token_invalid", "X Token校验未通过", 409)
                headers["Authorization"] = "Bearer " + str(verified_token)
                self.sleeper(1)
                response = self.http.request(
                    method, X_API_BASE_URL + path, headers=headers, body=body,
                    timeout=self.timeout, stream=False,
                    max_response_bytes=MAX_HTTP_RESPONSE_BYTES,
                )
        except XPostError as exc:
            if unknown:
                raise XPostError("x_post_outcome_unknown", str(exc), exc.status, True) from None
            raise
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
            raise XPostError(
                "x_post_outcome_unknown" if unknown else "x_upstream_error",
                "%s网络失败: %s" % (operation, exc), 502, unknown,
            ) from None
        return _json_response(response, expected, operation, unknown_on_success_shape=unknown)

    def upload_media(self, access_token, path, media_type="video/mp4", media_category="tweet_video"):
        path = Path(path)
        media_category = str(media_category or "").strip()
        if media_category not in MEDIA_CATEGORIES:
            raise XPostError(
                "invalid_request", "X media category is invalid", 400
            )
        size = path.stat().st_size
        if size <= 0:
            raise XPostError("invalid_media", "待上传素材为空", 400)
        if size > MAX_POST_VIDEO_BYTES:
            raise XPostError("media_too_large", "素材超过X媒体上传接口16GiB上限", 413)
        total_segments = (size + self.chunk_bytes - 1) // self.chunk_bytes
        if total_segments > MAX_UPLOAD_SEGMENTS:
            raise XPostError("media_too_large", "素材分片数超过X上限", 413)
        init_body = json.dumps(
            {"media_type": str(media_type), "total_bytes": size, "media_category": str(media_category)},
            separators=(",", ":"),
        ).encode("utf-8")
        initialized = self._request(
            "POST", "/2/media/upload/initialize", access_token, init_body, "application/json",
            operation="X媒体初始化",
        )
        data = initialized.get("data") if isinstance(initialized.get("data"), dict) else {}
        media_id = str(data.get("id", "") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", media_id):
            raise XPostError("x_upstream_error", "X媒体初始化未返回有效media id", 502)
        with path.open("rb") as handle:
            for segment_index in range(total_segments):
                chunk = handle.read(self.chunk_bytes)
                boundary, multipart = _multipart_segment(segment_index, chunk)
                for append_attempt in range(3):
                    try:
                        self._request(
                            "POST", "/2/media/upload/%s/append" % urllib.parse.quote(media_id, safe=""),
                            access_token, multipart, "multipart/form-data; boundary=%s" % boundary,
                            operation="X媒体分片上传",
                        )
                        break
                    except XPostError as exc:
                        if exc.code != "x_upstream_error" or append_attempt >= 2:
                            raise
                        self.sleeper(2 ** append_attempt)
        finalized = self._request(
            "POST", "/2/media/upload/%s/finalize" % urllib.parse.quote(media_id, safe=""),
            access_token, body=b"", operation="X媒体完成上传",
        )
        final_data = finalized.get("data") if isinstance(finalized.get("data"), dict) else {}
        processing = final_data.get("processing_info") if isinstance(final_data.get("processing_info"), dict) else None
        if processing is not None:
            processing = self._wait_for_media(access_token, media_id, processing)
        return {"media_id": media_id, "processing_info": processing or {}, "initialize": data}

    def _wait_for_media(self, access_token, media_id, processing):
        for _attempt in range(self.max_status_polls):
            state = str(processing.get("state", "") or "").lower()
            if state == "succeeded":
                return processing
            if state == "failed":
                raise XPostError("x_media_processing_failed", "X媒体处理失败", 502)
            if state not in {"pending", "in_progress"}:
                raise XPostError("x_upstream_error", "X媒体处理状态无效", 502)
            try:
                wait_seconds = int(processing.get("check_after_secs", 1) or 1)
            except (TypeError, ValueError, OverflowError):
                wait_seconds = 1
            self.sleeper(max(0, min(wait_seconds, 30)))
            query = urllib.parse.urlencode({"media_id": media_id, "command": "STATUS"})
            status_payload = self._request(
                "GET", "/2/media/upload?" + query, access_token, operation="X媒体状态查询",
            )
            status_data = status_payload.get("data") if isinstance(status_payload.get("data"), dict) else {}
            processing = status_data.get("processing_info") if isinstance(status_data.get("processing_info"), dict) else {}
        raise XPostError("x_media_processing_timeout", "X媒体处理超时", 504)

    def create_post(self, access_token, text, media_id):
        body = json.dumps(
            {"text": str(text), "media": {"media_ids": [str(media_id)]}},
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        payload = self._request(
            "POST", "/2/tweets", access_token, body, "application/json", expected=201,
            operation="X Post创建", unknown=True,
        )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        post_id = str(data.get("id", "") or "")
        if not re.fullmatch(r"[0-9]{1,32}", post_id):
            raise XPostError("x_post_outcome_unknown", "X Post创建响应缺少ID", 502, True)
        return {"post_id": post_id, "data": data}

    def repost(self, access_token, user_id, post_id):
        user_id = str(user_id or "").strip()
        post_id = str(post_id or "").strip()
        if not re.fullmatch(r"[0-9]{1,19}", user_id) or not re.fullmatch(
            r"[0-9]{1,19}", post_id
        ):
            raise XPostError(
                "invalid_request", "X repost identity is invalid", 400
            )
        body = json.dumps(
            {"tweet_id": post_id},
            separators=(",", ":"),
        ).encode("utf-8")
        payload = self._request(
            "POST",
            "/2/users/%s/retweets"
            % urllib.parse.quote(user_id, safe=""),
            access_token,
            body,
            "application/json",
            expected=200,
            operation="X Repost",
            unknown=True,
        )
        data = payload.get("data") if isinstance(
            payload.get("data"), dict
        ) else {}
        if data.get("retweeted") is not True:
            raise XPostError(
                "x_repost_outcome_unknown",
                "X Repost response did not confirm retweeted=true",
                502,
                True,
            )
        repost_id = str(data.get("rest_id", "") or "")
        if repost_id and not re.fullmatch(r"[0-9]{1,32}", repost_id):
            raise XPostError(
                "x_repost_outcome_unknown",
                "X Repost response contained an invalid rest_id",
                502,
                True,
            )
        return {"repost_id": repost_id, "data": data}

    def publish(self, access_token, text, media_path, media_type="video/mp4"):
        media = self.upload_media(access_token, media_path, media_type=media_type)
        post = self.create_post(access_token, text, media["media_id"])
        return {"media_id": media["media_id"], "post_id": post["post_id"], "data": post["data"]}


def _result_from_log(row):
    return {
        "log_id": int(row["id"]),
        "status": row["status"],
        "short_url": row["short_url"],
        "post_id": row["x_post_id"],
        "post_url": row["x_post_url"],
        "preview_url": row["x_post_url"],
        "unknown_outcome": bool(row["unknown_outcome"]),
    }


def publish_canary(
    *, db_path, queue_id, account, access_token, public_root, short_base_url,
    allowed_media_hosts, http_client=None, sleeper=None, timeout=30,
    max_media_bytes=DEFAULT_MAX_MEDIA_BYTES,
    storage_guard=None, durable_storage=None, prepared_media=None,
    access_token_provider=None,
):
    """Publish one queued canary. Must run inside the sidecar account lock."""
    if not isinstance(account, dict):
        raise XPostError("invalid_request", "X账号资料无效", 400)
    account_id = _positive_int(account.get("id"), "account_id")
    username = str(account.get("username", "") or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,50}", username):
        raise XPostError("invalid_request", "X账号用户名无效", 400)
    if not access_token:
        raise XPostError("x_token_invalid", "Token失效，请重新登陆", 409)
    store = XPostStore(db_path)
    queue = store.get_queue(queue_id)
    store.assert_scheduled_publishable(queue_id)
    relay_delivery = bool(
        queue.get("delivery_mode") == PREMIUM_RELAY_REPOST_MODE
    )
    expected_account_id = int(
        queue["relay_account_id"]
        if relay_delivery
        else queue["account_id"]
    )
    expected_username = str(
        queue["relay_account_username"]
        if relay_delivery
        else queue["account_username"]
    )
    if expected_account_id != account_id:
        raise XPostError("x_post_account_mismatch", "发布队列与X账号不匹配", 409)
    if not secrets.compare_digest(expected_username, username):
        raise XPostError("x_post_account_mismatch", "发布队列用户名与X账号不匹配", 409)
    log = store.reserve_log(queue["id"])
    if log["status"] == "published":
        return _result_from_log(log)
    if log["status"] != "reserved":
        unknown = bool(log["unknown_outcome"]) or log["status"] == "post_creating"
        code = "x_post_unknown_outcome" if unknown else "x_post_retry_requires_review"
        raise XPostError(code, "发布日志已执行，禁止自动重复发帖", 409, unknown)

    work_dir = None
    confirmed_post = None
    confirmed_post_url = ""
    confirmed_media_id = ""
    try:
        attribution_context = None
        if os.environ.get("X_POST_ATTRIBUTION_V2_ENABLED", "0") == "1":
            from features.x_posts.attribution import AttributionError, load_frozen, freeze, resolve_via_loopback, build_url
            try:
                attribution_context = load_frozen(db_path, log["id"])
                if attribution_context is None:
                    attribution_context = freeze(db_path, log, resolve_via_loopback(queue["id"], log["id"]))
                if log["long_url"] and log["long_url"] != build_url(attribution_context, log):
                    raise XPostError("x_attribution_migration_required", "历史链接尚未完成归因迁移", 409)
            except AttributionError as exc:
                raise XPostError(exc.code, "发布人员归属待核实，未执行 X 发布", exc.status_code) from None
        expected_duration = float(queue.get("preflight_duration", 0) or 0)
        deferred_media_validation = bool(
            queue.get("media_validation_mode") == MEDIA_VALIDATION_DEFERRED
        )
        prepare_link_after_probe = not bool(log["long_url"]) and (
            deferred_media_validation or expected_duration <= 0
        )
        if log["long_url"]:
            from .moboreels import assert_queue_publishable
            try:
                assert_queue_publishable(queue)
            except Exception as exc:
                raise XPostError("moboreels_drama_not_publishable", str(exc), 409) from None
            long_url = log["long_url"]
            short_url = log["short_url"]
            post_text = log["post_text"]
        else:
            from .moboreels import contains_macro, resolve_x_url
            m_url = None
            if contains_macro(queue.get("body_template")):
                try:
                    m_url = resolve_x_url(store.db_path, queue, log)
                except Exception as exc:
                    raise XPostError("moboreels_link_unavailable", str(exc), 409) from None
            short_url = m_url or _build_short_url(short_base_url, log["id"])
            if queue.get("source_type") == "drama":
                post_text = build_drama_episode_post_text(
                    short_url,
                    queue.get("episode_number"),
                    queue.get("drama_name"),
                    queue["description"],
                    queue.get("body_template"),
                    m_url=m_url,
                )
            else:
                post_text = build_post_text(
                    short_url,
                    queue.get("drama_name"),
                    queue["description"],
                    queue.get("body_template"),
                    m_url=m_url,
                    copy_contract_version=int(queue.get("copy_contract_version", 1)),
                )
            if not prepare_link_after_probe:
                long_url = build_url(attribution_context, log) if attribution_context else build_w2a_url(
                    {
                        "username": queue["account_username"],
                        "timestamp": int(time.time()),
                        "material_language": queue["material_language"],
                        "drama_name": queue["drama_name"],
                        "tag": queue["tag"],
                        "log_id": log["id"],
                        "page_name": queue["page_name"],
                        "page_id": queue["page_id"],
                        "material_name": queue["material_name"],
                        "material_id": queue["material_id"],
                        "queue_id": queue["id"],
                        "content_id": queue["content_id"],
                        "video_duration_seconds": expected_duration,
                    }, duration_policy_version=duration_policy.version(queue)
                )
                log = store.prepare_log(log["id"], long_url, short_url, post_text, story_product_url=m_url)
                post_text = log["post_text"]
        if not prepare_link_after_probe:
            if callable(storage_guard):
                storage_guard()
            if not short_url.startswith("https://ai.yingliangads.com/m/"):
                write_short_redirect(public_root, log["id"], long_url, durable_storage=durable_storage)
        from features.x_posts.random_template import PreparedRandomTemplateMedia
        random_capability = bool(queue.get("random_template_enabled")) and isinstance(prepared_media, PreparedRandomTemplateMedia)
        if prepared_media is not None:
            from features.x_posts.publish_media_repair import (
                PreparedDeferredDramaMedia,
                PreparedDurationPendingDramaMedia,
            )

            deferred_capability = bool(
                deferred_media_validation
                and isinstance(prepared_media, PreparedDeferredDramaMedia)
            )
            duration_routed_capability = bool(
                not deferred_media_validation
                and str(queue.get("route_state") or "")
                == DRAMA_ROUTE_RESOLVED
                and isinstance(
                    prepared_media, PreparedDurationPendingDramaMedia
                )
            )
            if not random_capability and (queue.get("source_type") != "drama" or not (
                deferred_capability or duration_routed_capability
            )):
                raise XPostError(
                    "media_preflight_changed", "已准备媒体只能用于原冻结短剧队列", 409,
                )
            # Preparation ran without holding credentials. Recheck the bytes,
            # then probe below against this newly verified token's entitlement.
            # The context manager in the caller owns and cleans up the file.
            media = prepared_media.for_queue(queue, max_media_bytes)
        else:
            if durable_storage is not None:
                layout = _validate_post_storage_layout(
                    public_root,
                    mount_root=durable_storage.get("mount_root", DEFAULT_STORAGE_MOUNT_ROOT),
                    storage_root=durable_storage.get("storage_root", DEFAULT_STORAGE_ROOT),
                )
                work_root = layout["media_work"]
                if (
                    work_root.resolve(strict=True).parent != layout["storage"]
                    or work_root.stat().st_dev != layout["storage"].stat().st_dev
                ):
                    raise XPostError("x_post_storage_unavailable", "X Post媒体工作目录无效", 503)
            else:
                work_root = Path(public_root).resolve().parent / "media-work"
                work_root.mkdir(parents=True, exist_ok=True)
            work_dir = Path(tempfile.mkdtemp(prefix="log-%s-" % log["id"], dir=str(work_root)))

            media = download_media(
                queue["material_url"], work_dir / "material.bin", allowed_media_hosts,
                max_bytes=max_media_bytes, timeout=timeout, http_client=http_client,
            )
        expected_sha256 = str(queue.get("preflight_sha256", "") or "").lower()
        expected_size = int(queue.get("preflight_size", 0) or 0)
        if not random_capability and not deferred_media_validation and (
            queue.get("run_id")
            or queue.get("catchup_run_id")
            or queue.get("schedule_run_id")
            or queue.get("manual_run_id")
        ) and (
            not expected_sha256
            or expected_size <= 0
            or not secrets.compare_digest(expected_sha256, str(media["sha256"]).lower())
            or expected_size != int(media["size"])
        ):
            raise XPostError(
                "media_preflight_changed",
                "素材内容与建计划前的预检指纹不一致",
                409,
            )
        if media.get("media_kind") == "image":
            if expected_duration > 0 or relay_delivery:
                raise XPostError(
                    "media_preflight_changed",
                    "素材媒体类型与建计划前的预检记录不一致",
                    409,
                )
            media_probe = probe_image(
                media["path"],
                media["media_type"],
                max_bytes=max_media_bytes,
                timeout=timeout,
            )
            published_duration = 0.0
            media_category = media_probe["media_category"]
        else:
            if queue.get("random_template_enabled") and not random_capability:
                raise XPostError("x_random_preparation_required", "随机模板成片尚未通过验证，禁止上传原片", 409)
            premium_video_eligible = _account_has_premium_video_entitlement(
                account
            )
            duration_limit = (
                PREMIUM_MAX_DURATION_SECONDS
                if premium_video_eligible
                else duration_policy.standard_limit(queue)
            )
            media_probe = probe_media(
                media["path"],
                max_bytes=min(max_media_bytes, video_byte_limit(premium_video_eligible)),
                timeout=timeout,
                max_duration_seconds=duration_limit,
            )
            published_duration = float(media_probe["duration"])
            if not deferred_media_validation and expected_duration > 0 and abs(
                expected_duration - published_duration
            ) > 0.05:
                raise XPostError(
                    "media_preflight_changed",
                    "素材时长与建计划前的预检记录不一致",
                    409,
                )
            if not deferred_media_validation and expected_duration > 0 and (
                expected_duration > duration_policy.standard_limit(queue)
            ) != (
                published_duration > duration_policy.standard_limit(queue)
            ):
                raise XPostError(
                    "media_preflight_changed",
                    "素材时长跨越冻结策略的归因边界",
                    409,
                )
            media_category = (
                PREMIUM_MEDIA_CATEGORY
                if published_duration > duration_policy.standard_limit(queue)
                else STANDARD_MEDIA_CATEGORY
            )
        if prepare_link_after_probe:
            long_url = build_url(attribution_context, log) if attribution_context else build_w2a_url(
                {
                    "username": queue["account_username"],
                    "timestamp": int(time.time()),
                    "material_language": queue["material_language"],
                    "drama_name": queue["drama_name"],
                    "tag": queue["tag"],
                    "log_id": log["id"],
                    "page_name": queue["page_name"],
                    "page_id": queue["page_id"],
                    "material_name": queue["material_name"],
                    "material_id": queue["material_id"],
                    "queue_id": queue["id"],
                    "content_id": queue["content_id"],
                    "video_duration_seconds": published_duration,
                }, duration_policy_version=duration_policy.version(queue)
            )
            log = store.prepare_log(log["id"], long_url, short_url, post_text, story_product_url=m_url)
            post_text = log["post_text"]
            if callable(storage_guard):
                storage_guard()
            if not short_url.startswith("https://ai.yingliangads.com/m/"):
                write_short_redirect(public_root, log["id"], long_url, durable_storage=durable_storage)
        if callable(storage_guard):
            storage_guard()
        claimed_log = store.mark_publishing(log["id"])
        if claimed_log["status"] == "published":
            return _result_from_log(claimed_log)
        x_client = XApiClient(
            http_client=http_client, sleeper=sleeper, timeout=timeout,
            access_token_provider=access_token_provider,
        )
        uploaded = x_client.upload_media(
            access_token,
            media["path"],
            media_type=media["media_type"],
            media_category=media_category,
        )
        if callable(storage_guard):
            storage_guard()
        store.mark_media_uploaded(log["id"], uploaded["media_id"])
        from .moboreels import assert_queue_publishable
        try:
            assert_queue_publishable(queue)
        except Exception as exc:
            raise XPostError("moboreels_drama_not_publishable", str(exc), 409) from None
        created = x_client.create_post(access_token, post_text, uploaded["media_id"])
        post_url = "https://x.com/%s/status/%s" % (username, created["post_id"])
        confirmed_post = created["post_id"]
        confirmed_post_url = post_url
        confirmed_media_id = uploaded["media_id"]
        if relay_delivery:
            published = store.mark_relay_source_published(
                log["id"],
                uploaded["media_id"],
                created["post_id"],
                post_url,
            )
        else:
            published = store.mark_published(
                log["id"],
                uploaded["media_id"],
                created["post_id"],
                post_url,
            )
        return _result_from_log(published)
    except XPostError as exc:
        if confirmed_post is not None:
            try:
                recovered = store.mark_post_commit_unknown(
                    log["id"],
                    confirmed_media_id,
                    confirmed_post,
                    confirmed_post_url,
                    "Post已创建，但最终发布日志写入失败: %s" % exc,
                )
                if recovered["status"] == "published":
                    return _result_from_log(recovered)
            except Exception:
                # The existing post_creating state is itself a durable
                # no-retry marker if the reconciliation write is unavailable.
                pass
            raise XPostError(
                "x_post_outcome_unknown",
                "X已返回Post ID，但最终发布日志写入失败，请人工核对",
                503,
                True,
            ) from None
        failed = store.mark_failed(log["id"], exc.code, str(exc), exc.unknown_outcome)
        raise XPostError(exc.code, str(exc), exc.status, bool(failed["unknown_outcome"])) from None
    except Exception as exc:
        if confirmed_post is not None:
            try:
                recovered = store.mark_post_commit_unknown(
                    log["id"],
                    confirmed_media_id,
                    confirmed_post,
                    confirmed_post_url,
                    "Post已创建，但最终发布日志写入异常: %s" % exc,
                )
                if recovered["status"] == "published":
                    return _result_from_log(recovered)
            except Exception:
                pass
            raise XPostError(
                "x_post_outcome_unknown",
                "X已返回Post ID，但最终发布日志写入异常，请人工核对",
                503,
                True,
            ) from None
        current = store.get_log(log["id"])
        unknown = bool(current["unknown_outcome"]) or current["status"] == "post_creating"
        code = "x_post_outcome_unknown" if unknown else "x_post_internal_error"
        failed = store.mark_failed(log["id"], code, str(exc), unknown)
        raise XPostError(
            code,
            "发布结果未知，请人工核对" if unknown else "发布处理失败: %s" % exc,
            503 if unknown else 500,
            bool(failed["unknown_outcome"]),
        ) from None
    finally:
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)


def _env_int(name, default, minimum=1, maximum=2 ** 63 - 1):
    try:
        value = int(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError, OverflowError):
        value = default
    return max(minimum, min(value, maximum))


def publish_canary_post(candidate, account, access_token, **overrides):
    """Convenience wrapper that enqueues a candidate then publishes it once."""
    if not isinstance(candidate, dict):
        raise XPostError("invalid_request", "发布候选必须是对象", 400)
    candidate = dict(candidate)
    db_path = overrides.pop(
        "db_path",
        os.environ.get("X_POST_DB_PATH") or os.environ.get("X_ACCOUNTS_DB") or "/var/lib/x-post-automation/accounts.sqlite3",
    )
    public_root = overrides.pop("public_root", os.environ.get("X_POST_PUBLIC_ROOT", DEFAULT_PUBLIC_ROOT))
    short_base_url = overrides.pop(
        "short_base_url", os.environ.get("X_POST_SHORT_BASE_URL", DEFAULT_SHORT_BASE_URL)
    )
    allowed = overrides.pop("allowed_media_hosts", None)
    if allowed is None:
        allowed = [item.strip() for item in os.environ.get("X_POST_MEDIA_ALLOWED_HOSTS", "").split(",") if item.strip()]
    if not allowed:
        raise XPostError("media_allowlist_not_configured", "素材域名允许列表未配置", 503)
    timeout = overrides.pop("timeout", _env_int("X_POST_HTTP_TIMEOUT_SECONDS", 30, 1, 120))
    max_bytes = overrides.pop(
        "max_media_bytes", _env_int("X_POST_MAX_MEDIA_BYTES", DEFAULT_MAX_MEDIA_BYTES, 1)
    )
    http_client = overrides.pop("http_client", None)
    sleeper = overrides.pop("sleeper", None)
    if overrides:
        raise XPostError("invalid_request", "未知发布配置: %s" % ",".join(sorted(overrides)), 400)
    queue = XPostStore(db_path).enqueue(candidate)
    return publish_canary(
        db_path=db_path,
        queue_id=queue["id"],
        account=account,
        access_token=access_token,
        public_root=public_root,
        short_base_url=short_base_url,
        allowed_media_hosts=allowed,
        http_client=http_client,
        sleeper=sleeper,
        timeout=timeout,
        max_media_bytes=max_bytes,
    )
