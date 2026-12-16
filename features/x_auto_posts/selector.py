"""Deterministic two-stage X automatic material selection.

The public operation is :meth:`TwoStageSelector.select_and_reserve`.  It never
returns an unreserved winner: permanent exclusion, a final blacklist refresh,
published-history recheck, template/account cooldown and global material uniqueness
constraint are all evaluated before the selected identity leaves this layer.
"""

from __future__ import annotations

from features.social_material_effects.percentile import normalize as normalize_top_percent, rules_enabled as top_percent_enabled
from features import material_upload_time

from features.hit_publish import future_allowed, future_scope, FUTURE_TIMES, target_language
from features.drama_launch_window import normalize as launch_window, bounds as launch_bounds, is_range, release_timing

import heapq
from itertools import count
import re
import urllib.parse
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
)

from .repositories import (
    BEIJING_TZ,
    DEFAULT_APP_ID,
    DEFAULT_MATERIAL_DATA_SOURCE,
    DEFAULT_PLATFORM,
    DEFAULT_PRODUCT,
    BlacklistSnapshot,
    DramaSourceRow,
    MaterialSourceRow,
    MetricTotals,
    MetricWindowRepository,
    MetricWindowSnapshot,
    SourceDataError,
    canonical_language,
    canonical_material_id,
    complete_beijing_dates,
    utc_iso,
)


UTC = timezone.utc
MAX_DRAMA_WINDOW_DAYS = 3650
MAX_COOLDOWN_DAYS = 3650
MAX_SOURCE_DURATION_SECONDS = Decimal(4 * 60 * 60)
_ACCOUNT_ID = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
_SORT_FIELDS = frozenset({"spend", "d0_roas", "x_views", "x_likes", "x_comments", "x_shares", "x_revenue"})
_SORT_DIRECTIONS = frozenset({"asc", "desc"})
_VALIDATED_PUBLIC_TEXT_LIMITS = {
    "description": 4096,
    "drama_name": 500,
    "material_tag": 255,
    "source_provider": 32,
}


class SelectionError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 409):
        self.code = str(code)
        self.status = int(status)
        super().__init__(str(message))


class CandidateRejected(SelectionError):
    """One candidate is unusable; deterministic scanning may continue."""


class MaterialAvailabilityWait(SelectionError):
    def __init__(self, counts):
        active = counts.get("material_active", 0)
        receipts = counts.get("material_receipt", 0)
        reasons = []
        if active:
            reasons.append(f"{active} 个候选素材正由其他任务使用")
        if receipts:
            reasons.append(f"{receipts} 个候选素材等待原发布回执核对")
        code = "x_auto_material_busy" if active else "x_auto_material_receipt_pending"
        super().__init__(code, "，".join(reasons) + "，稍后重新选材")


class MoboUpcomingWait(SelectionError):
    def __init__(self, upcoming):
        self.upcoming = upcoming
        self.retry_at = datetime.fromtimestamp(upcoming["retry_at"], UTC)
        local = self.retry_at.astimezone(BEIJING_TZ).strftime("%m-%d %H:%M")
        message = (f"Moboreels 预扫候选：{upcoming['pending']} 部待上架，"
                   f"{upcoming['ready']} 部已到期；北京时间 {local} 复查上架与可用素材")
        super().__init__("x_mobo_upcoming_wait", message)


class NoEligibleMaterial(SelectionError):
    def __init__(self, rejection_counts: Mapping[str, int]):
        self.rejection_counts = dict(rejection_counts)
        labels = {
            "drama_limit": "该频道同一部剧已达 2 次上限",
            "drama_cooldown": "目标频道的剧目冷却中",
            "drama_cooldown_race": "目标频道的剧目已被其他任务预占",
            "drama_hard_gate": "剧上线时间或基础条件不符",
            "drama_d0_roas": "剧ROAS不达标", "drama_spend": "剧消耗不达标",
            "material_hard_gate": "素材地址、时长或基础条件不符",
            "material_d0_roas": "素材ROAS不达标", "material_spend": "素材消耗不达标",
            "material_history_seen": "素材已有发布记录", "material_auto_seen": "素材已被预占",
            "material_batch_limit": "素材已达到本批分配账号上限",
            "material_history_seen_final": "素材处于发布去重期",
            "material_active": "候选素材正由其他任务使用",
            "material_receipt": "候选素材等待原发布回执核对",
            "material_manual_pool": "素材已进入手动素材池",
            "material_blacklist": "资源已被素材黑名单排除",
            "material_blacklist_final": "资源已被素材黑名单排除",
            "material_strict_rejected": "素材预检未通过",
            "account_duration_limit": "素材超过账号时长上限",
            "dw_release_unassigned": "原预发窗口内尚未分配的剧目",
            "x_dw_daily_full": "对应发布日的账号额度已满",
            "x_dw_prelaunch_paused": "模板已停用，结束此自动时隙",
            "x_dw_prelaunch_closed": "同语种新剧已到上线时间，结束补选",
            "x_mobo_upcoming_daily_full": "该账号今日模板次数已用完",
            "x_mobo_upcoming_paused": "模板已停用，结束此自动时隙",
        }
        for level, subject in (("drama", "剧目"), ("material", "素材")):
            for metric, label in (("views", "播放量"), ("likes", "点赞量"),
                                  ("comments", "评论量"), ("shares", "分享量"), ("revenue", "收入")):
                labels[level+"_x_"+metric] = subject+label+"不满足筛选条件或数据尚不完整"
        summary = "；".join(
            "%s %s" % (labels.get(key, key), count)
            for key, count in sorted(self.rejection_counts.items())
        )
        super().__init__(
            "x_auto_no_eligible_material",
            "没有符合模板条件的素材" + ("：" + summary if summary else ""),
            409,
        )


def _decimal_optional(value: Any, label: str) -> Optional[Decimal]:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError("%s is invalid" % label)
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("%s is invalid" % label) from None
    if not result.is_finite() or result < 0:
        raise ValueError("%s is invalid" % label)
    return result


def _nonnegative_int(value: Any, label: str, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError("%s is invalid" % label)
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("%s is invalid" % label) from None
    if result < 0 or result > int(maximum):
        raise ValueError("%s is invalid" % label)
    return result


def _positive_int(value: Any, label: str) -> int:
    result = _nonnegative_int(value, label, 2**63 - 1)
    if result == 0:
        raise ValueError("%s is invalid" % label)
    return result


def _current_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("now must be a datetime")
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class DecimalRange:
    minimum: Optional[Decimal] = None
    maximum: Optional[Decimal] = None

    def __post_init__(self) -> None:
        for value, label in ((self.minimum, "minimum"), (self.maximum, "maximum")):
            if value is not None and (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or value < 0
            ):
                raise ValueError("%s is invalid" % label)
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError("minimum cannot exceed maximum")

    @classmethod
    def from_mapping(cls, raw: Any, label: str) -> "DecimalRange":
        if raw in (None, ""):
            return cls()
        if not isinstance(raw, Mapping):
            raise ValueError("%s range must be an object" % label)
        unknown = set(raw).difference({"min", "max", "minimum", "maximum"})
        if unknown:
            raise ValueError("%s range has unknown fields" % label)
        return cls(
            minimum=_decimal_optional(raw.get("min", raw.get("minimum")), "%s minimum" % label),
            maximum=_decimal_optional(raw.get("max", raw.get("maximum")), "%s maximum" % label),
        )

    @property
    def constrained(self) -> bool:
        return self.minimum is not None or self.maximum is not None

    def contains(self, value: Optional[Decimal]) -> bool:
        if value is None:
            return not self.constrained
        if self.minimum is not None and value < self.minimum:
            return False
        if self.maximum is not None and value > self.maximum:
            return False
        return True

    def as_dict(self) -> Dict[str, Optional[str]]:
        return {
            "min": None if self.minimum is None else format(self.minimum, "f"),
            "max": None if self.maximum is None else format(self.maximum, "f"),
        }


@dataclass(frozen=True)
class SortRule:
    field: str = "spend"
    direction: str = "desc"

    def __post_init__(self) -> None:
        if self.field not in _SORT_FIELDS or self.direction not in _SORT_DIRECTIONS:
            raise ValueError("sort rule is invalid")

    @classmethod
    def from_mapping(cls, raw: Any) -> "SortRule":
        if raw in (None, ""):
            return cls()
        if not isinstance(raw, Mapping) or set(raw).difference({"field", "direction"}):
            raise ValueError("sort rule is invalid")
        return cls(
            field=str(raw.get("field") or "spend").strip(),
            direction=str(raw.get("direction") or "desc").strip(),
        )


@dataclass(frozen=True)
class DramaFilterRule:
    spend: DecimalRange = field(default_factory=DecimalRange)
    d0_roas: DecimalRange = field(default_factory=DecimalRange)
    sort: SortRule = field(default_factory=SortRule)
    x_effect: Mapping[str, DecimalRange] = field(default_factory=dict)
    resource_types: Tuple[str, ...] = ()
    launch_window_days: Any = 0
    cooldown_days: int = 0
    effect_channel: str = "x"
    social_top_percent: Optional[Mapping[str, Any]] = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "resource_types",
            tuple(dict.fromkeys(str(value).strip() for value in self.resource_types if str(value).strip())),
        )
        object.__setattr__(self, "launch_window_days", launch_window(self.launch_window_days))
        _nonnegative_int(
            self.cooldown_days,
            "cooldown_days",
            MAX_COOLDOWN_DAYS,
        )

    @classmethod
    def from_mapping(cls, raw: Any) -> "DramaFilterRule":
        raw = {} if raw in (None, "") else raw
        if not isinstance(raw, Mapping):
            raise ValueError("drama rule must be an object")
        allowed = {
            "spend",
            "d0_roas",
            "sort",
            "resource_types",
            "x_effect",
            "effect_channel",
            "social_top_percent",
            "launch_window_days",
            "cooldown_days",
        }
        if set(raw).difference(allowed):
            raise ValueError("drama rule has unknown fields")
        resource_types = raw.get("resource_types") or []
        if isinstance(resource_types, (str, bytes)) or not isinstance(resource_types, Sequence):
            raise ValueError("resource_types must be an array")
        return cls(
            spend=DecimalRange.from_mapping(raw.get("spend"), "drama spend"),
            d0_roas=DecimalRange.from_mapping(raw.get("d0_roas"), "drama D0 ROAS"),
            sort=SortRule.from_mapping(raw.get("sort")),
            effect_channel=raw.get("effect_channel","x"),
            social_top_percent=normalize_top_percent(raw.get("social_top_percent")),
            x_effect={key: DecimalRange.from_mapping(value, "X " + key) for key, value in (raw.get("x_effect") or {}).items()},
            resource_types=tuple(str(value).strip() for value in resource_types),
            launch_window_days=launch_window(raw.get("launch_window_days", 0)),
            cooldown_days=_nonnegative_int(
                raw.get("cooldown_days", 0),
                "cooldown_days",
                MAX_COOLDOWN_DAYS,
            ),
        )


@dataclass(frozen=True)
class MaterialFilterRule:
    spend: DecimalRange = field(default_factory=DecimalRange)
    d0_roas: DecimalRange = field(default_factory=DecimalRange)
    duration_seconds: DecimalRange = field(default_factory=DecimalRange)
    sort: SortRule = field(default_factory=SortRule)
    x_effect: Mapping[str, DecimalRange] = field(default_factory=dict)
    effect_channel: str = "x"
    social_top_percent: Optional[Mapping[str, Any]] = None
    upload_time: Optional[Mapping[str, Any]] = None

    @classmethod
    def from_mapping(cls, raw: Any) -> "MaterialFilterRule":
        raw = {} if raw in (None, "") else raw
        if not isinstance(raw, Mapping):
            raise ValueError("material rule must be an object")
        allowed = {"spend", "d0_roas", "duration_seconds", "sort", "x_effect", "effect_channel", "social_top_percent", "upload_time"}
        if set(raw).difference(allowed):
            raise ValueError("material rule has unknown fields")
        return cls(
            spend=DecimalRange.from_mapping(raw.get("spend"), "material spend"),
            upload_time=material_upload_time.normalize(raw.get("upload_time")),
            d0_roas=DecimalRange.from_mapping(raw.get("d0_roas"), "material D0 ROAS"),
            duration_seconds=DecimalRange.from_mapping(
                raw.get("duration_seconds"),
                "material duration",
            ),
            sort=SortRule.from_mapping(raw.get("sort")),
            effect_channel=raw.get("effect_channel","x"),
            social_top_percent=normalize_top_percent(raw.get("social_top_percent")),
            x_effect={key: DecimalRange.from_mapping(value, "X " + key) for key, value in (raw.get("x_effect") or {}).items()},
        )


@dataclass(frozen=True)
class SelectionRules:
    metric_window_days: int = 7
    platform: int = DEFAULT_PLATFORM
    drama: DramaFilterRule = field(default_factory=DramaFilterRule)
    material: MaterialFilterRule = field(default_factory=MaterialFilterRule)
    material_products: Tuple[str, ...] = (DEFAULT_PRODUCT,)
    material_window_days: Optional[int] = None

    def __post_init__(self) -> None:
        from features.material_products import normalize
        object.__setattr__(self, "material_products", normalize(self.material_products))
        if self.material_window_days is not None:
            from features.x_material_effects.window import days
            days(self.material_window_days)
        if isinstance(self.metric_window_days, bool):
            raise ValueError("metric_window_days is invalid")
        if int(self.metric_window_days) < 1 or int(self.metric_window_days) > 30:
            raise ValueError("metric_window_days must be between 1 and 30")
        if isinstance(self.platform, bool) or int(self.platform) != DEFAULT_PLATFORM:
            raise ValueError("platform must be 0")

    @classmethod
    def from_mapping(cls, raw: Any) -> "SelectionRules":
        if not isinstance(raw, Mapping):
            raise ValueError("selection rules must be an object")
        allowed = {"metric_window_days", "platform", "drama", "material", "material_products", "material_window_days"}
        if set(raw).difference(allowed):
            raise ValueError("selection rules have unknown fields")
        raw_days = raw.get("metric_window_days")
        days = (
            7
            if raw_days in (None, "")
            else _nonnegative_int(raw_days, "metric_window_days", 30)
        )
        if days == 0:
            raise ValueError("metric_window_days must be between 1 and 30")
        raw_platform = raw.get("platform")
        platform = (
            DEFAULT_PLATFORM
            if raw_platform in (None, "")
            else _nonnegative_int(raw_platform, "platform", 255)
        )
        return cls(
            metric_window_days=days,
            material_window_days=raw.get("material_window_days"),
            material_products=raw.get("material_products", (DEFAULT_PRODUCT,)),
            platform=platform,
            drama=DramaFilterRule.from_mapping(raw.get("drama")),
            material=MaterialFilterRule.from_mapping(raw.get("material")),
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "metric_window_days": int(self.metric_window_days),
            **({"material_window_days": self.material_window_days} if self.material_window_days is not None else {}),
            "material_products": list(self.material_products),
            "platform": int(self.platform),
            "drama": {
                "effect_channel": self.drama.effect_channel,
                "social_top_percent": self.drama.social_top_percent,
                "x_effect": {k: v.as_dict() for k, v in self.drama.x_effect.items()},
                "spend": self.drama.spend.as_dict(),
                "d0_roas": self.drama.d0_roas.as_dict(),
                "sort": {
                    "field": self.drama.sort.field,
                    "direction": self.drama.sort.direction,
                },
                "resource_types": list(self.drama.resource_types),
                "launch_window_days": self.drama.launch_window_days,
                "cooldown_days": int(self.drama.cooldown_days),
            },
            "material": {
                **({"upload_time": dict(self.material.upload_time)} if self.material.upload_time else {}),
                "effect_channel": self.material.effect_channel,
                "social_top_percent": self.material.social_top_percent,
                "x_effect": {k: v.as_dict() for k, v in self.material.x_effect.items()},
                "spend": self.material.spend.as_dict(),
                "d0_roas": self.material.d0_roas.as_dict(),
                "duration_seconds": self.material.duration_seconds.as_dict(),
                "sort": {
                    "field": self.material.sort.field,
                    "direction": self.material.sort.direction,
                },
            },
        }


@dataclass(frozen=True)
class SelectionRequest:
    run_id: int
    task_id: int
    template_id: int
    template_version: int
    account_id: str
    language: str
    rules: SelectionRules
    now: datetime
    claim_token: str = ""
    preview_upcoming: Optional[Mapping[str, Any]] = None
    candidate_pool: Optional[Mapping[str, Any]] = None
    wait_for_availability: bool = False
    batch_full_material_ids: frozenset[str] = frozenset()
    release_anchor: Optional[int] = None
    batch_material_usage: Optional[Mapping[str, int]] = None
    upload_bounds: Optional[Tuple[Optional[int], Optional[int]]] = field(init=False)

    def __post_init__(self) -> None:
        for value, label in (
            (self.run_id, "run_id"),
            (self.task_id, "task_id"),
            (self.template_id, "template_id"),
            (self.template_version, "template_version"),
        ):
            _positive_int(value, label)
        if not _ACCOUNT_ID.fullmatch(str(self.account_id or "").strip()):
            raise ValueError("account_id is invalid")
        canonical_language(self.language)
        now = _current_utc(self.now)
        object.__setattr__(self, "upload_bounds",
                           material_upload_time.bounds(self.rules.material.upload_time, int(now.timestamp())))
        if (
            not isinstance(self.claim_token, str)
            or len(self.claim_token) > 512
            or "\x00" in self.claim_token
        ):
            raise ValueError("claim_token is invalid")


@dataclass(frozen=True)
class DramaCandidate:
    content_id: str
    series_code: str
    language: str
    resource_type_v2: str
    deploy_time: int
    name: str
    metrics: MetricTotals
    catalog: str = "dramawave"


@dataclass(frozen=True)
class MaterialCandidate:
    source: MaterialSourceRow
    metrics: MetricTotals
    validated: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReservedSelection:
    reservation: Mapping[str, Any]
    drama: Optional[DramaCandidate]
    material: Optional[MaterialCandidate]
    metric_dates: Tuple[str, ...]
    initial_blacklist_sha256: str
    final_blacklist_sha256: str
    idempotent: bool = False

    def as_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "reservation": dict(self.reservation),
            "metric_dates": list(self.metric_dates),
            "initial_blacklist_sha256": self.initial_blacklist_sha256,
            "final_blacklist_sha256": self.final_blacklist_sha256,
            "idempotent": bool(self.idempotent),
        }
        if self.drama is not None:
            result["drama"] = _drama_snapshot(self.drama)
        if self.material is not None:
            result["material"] = _material_snapshot(self.material)
        return result


class CandidateSource(Protocol):
    def blacklist_snapshot(self) -> BlacklistSnapshot:
        ...

    def list_drama_rows(
        self,
        *,
        language: str,
        now_epoch: int,
        deploy_since_epoch: Optional[int],
        resource_types: Sequence[str],
    ) -> List[DramaSourceRow]:
        ...

    def list_material_rows(
        self,
        *,
        content_id: str,
        language: str,
        products: Sequence[str] = (DEFAULT_PRODUCT,),
        upload_bounds=None,
    ) -> List[MaterialSourceRow]:
        ...


class PublishedMaterialHistory(Protocol):
    def seen_material_ids(self, material_ids: Sequence[str]) -> Iterable[str]:
        ...


class SelectionStore(Protocol):
    def get_task_reservation(self, task_id: int) -> Optional[Mapping[str, Any]]:
        ...

    def reserved_material_ids(self, material_ids: Sequence[str]) -> Iterable[str]:
        ...

    def full_dramas(self, account_id: str, run_id: int) -> set[Tuple[str, str]]:
        ...

    def cooldown_content_ids(
        self,
        *,
        template_id: int,
        account_id: str,
        content_ids: Sequence[str],
        since_utc: str,
    ) -> Iterable[str]:
        ...

    def reserve_material(
        self,
        *,
        run_id: int,
        task_id: int,
        template_id: int,
        template_version: int,
        account_id: str,
        material_id: str,
        content_id: str,
        series_code: str,
        reserved_at_utc: str,
        cooldown_since_utc: Optional[str],
        claim_token: Optional[str],
        selection_snapshot: Mapping[str, Any],
    ) -> Any:
        """Return reservation/idempotent row; return ``None`` on a race."""
        ...


class StrictMaterialValidator(Protocol):
    def validate(self, material_id: str) -> Mapping[str, Any]:
        ...


class ResolverMaterialValidator:
    """Adapt the hardened strict material resolver without importing its service class."""

    def __init__(self, resolver: Any):
        if not callable(getattr(resolver, "resolve", None)):
            raise ValueError("resolver must expose resolve(material_id)")
        self.resolver = resolver

    def validate(self, material_id: str) -> Mapping[str, Any]:
        try:
            result = self.resolver.resolve(material_id)
        except Exception as exc:
            status = int(getattr(exc, "status", 500) or 500)
            code = str(getattr(exc, "code", "x_auto_material_validation_failed"))
            if status >= 500:
                raise SelectionError(
                    "x_auto_material_validator_unavailable",
                    "strict material validation is unavailable",
                    503,
                ) from None
            raise CandidateRejected(code, "strict material validation rejected the candidate", status) from None
        if not isinstance(result, Mapping):
            raise SelectionError(
                "x_auto_material_validator_invalid",
                "strict material validator returned invalid data",
                503,
            )
        return dict(result)


def _metric_value(item: Any, field_name: str) -> Optional[Decimal]:
    metrics = item.metrics
    return metrics.spend if field_name == "spend" else metrics.d0_roas


def _stable_metric_sort(
    items: Sequence[Any],
    rule: SortRule,
    tie_key: Callable[[Any], Any],
) -> List[Any]:
    if rule.field.startswith("x_"):
        return sorted(items, key=tie_key)
    defined = [item for item in items if _metric_value(item, rule.field) is not None]
    missing = [item for item in items if _metric_value(item, rule.field) is None]
    # Stable sorts preserve the explicit ascending identity tie-breaker even
    # when the primary metric is descending.
    defined.sort(key=tie_key)
    defined.sort(
        key=lambda item: _metric_value(item, rule.field),
        reverse=rule.direction == "desc",
    )
    missing.sort(key=tie_key)
    return defined + missing


def _https_url(value: Any) -> bool:
    text = str(value or "").strip()
    if not text or len(text) > 4096 or "\\" in text or any(char.isspace() for char in text):
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port
    except ValueError:
        return False
    return bool(
        parsed.scheme.lower() == "https"
        and parsed.hostname
        and parsed.username is None
        and parsed.password is None
        and not parsed.fragment
        and port in (None, 443)
    )


def _validated_public_snapshot(
    value: Mapping[str, Any],
    *,
    required: bool,
) -> Dict[str, str]:
    """Return the strict validator's recovery-safe public field whitelist."""

    if not value:
        if required:
            raise SelectionError(
                "x_auto_material_validator_invalid",
                "strict material validator omitted recovery metadata",
                503,
            )
        return {}
    result: Dict[str, str] = {}
    for field_name, limit in _VALIDATED_PUBLIC_TEXT_LIMITS.items():
        raw = value.get(field_name)
        if raw in (None, ""):
            continue
        if not isinstance(raw, str):
            text = ""
        else:
            text = raw.strip()
        if not text or len(text) > limit or "\x00" in text:
            raise SelectionError(
                "x_auto_material_validator_invalid",
                "strict material validator returned invalid recovery metadata",
                503,
            )
        result[field_name] = text
    return result


def _object_mapping(value: Any) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return dict(value)
    as_dict = getattr(value, "as_dict", None)
    if callable(as_dict):
        converted = as_dict()
        if isinstance(converted, Mapping):
            return dict(converted)
    return None


def _drama_snapshot(item: DramaCandidate) -> Dict[str, Any]:
    return {
        "content_id": item.content_id,
        "catalog": item.catalog,
        "series_code": item.series_code,
        "language": item.language,
        "resource_type_v2": item.resource_type_v2,
        "deploy_time": item.deploy_time,
        "name": item.name,
        "metrics": {
            "spend": None if item.metrics.spend is None else format(item.metrics.spend, "f"),
            "af_revenue0": None if item.metrics.af_revenue0 is None else format(item.metrics.af_revenue0, "f"),
            "d0_roas": None
            if item.metrics.d0_roas is None
            else format(item.metrics.d0_roas, "f"),
        },
    }


def _material_snapshot(item: MaterialCandidate) -> Dict[str, Any]:
    result = {
        "material_id": item.source.material_id,
        **({"uploaded_at": item.source.uploaded_at} if item.source.uploaded_at is not None else {}),
        "product": item.source.product,
        "content_id": item.source.content_id,
        "language": item.source.language,
        "video_duration": format(item.source.video_duration, "f"),
        "material_name": item.source.material_name,
        "metrics": {
            "spend": None if item.metrics.spend is None else format(item.metrics.spend, "f"),
            "af_revenue0": None if item.metrics.af_revenue0 is None else format(item.metrics.af_revenue0, "f"),
            "d0_roas": None
            if item.metrics.d0_roas is None
            else format(item.metrics.d0_roas, "f"),
        },
    }
    result.update(_validated_public_snapshot(item.validated, required=False))
    return result


class TwoStageSelector:
    def __init__(
        self,
        source: CandidateSource,
        metrics: MetricWindowRepository,
        history: PublishedMaterialHistory,
        store: SelectionStore,
        *,
        material_validator: StrictMaterialValidator,
        product: str = DEFAULT_PRODUCT,
        app_id: int = DEFAULT_APP_ID,
        material_data_source: int = DEFAULT_MATERIAL_DATA_SOURCE,
    ):
        self.source = source
        self.metrics = metrics
        self.history = history
        self.store = store
        if material_validator is None:
            raise ValueError("strict X material validator is required")
        self.material_validator = material_validator
        self.product = str(product)
        self.app_id = int(app_id)
        self.material_data_source = int(material_data_source)
        if (
            self.product != DEFAULT_PRODUCT
            or self.app_id != DEFAULT_APP_ID
            or self.material_data_source != DEFAULT_MATERIAL_DATA_SOURCE
        ):
            raise ValueError("X automatic selection source scope is invalid")

    @staticmethod
    def _reject(counts: Dict[str, int], reason: str) -> None:
        counts[reason] = counts.get(reason, 0) + 1

    def _eligible_dramas(
        self,
        request: SelectionRequest,
        rows: Sequence[DramaSourceRow],
        metrics: MetricWindowSnapshot,
        rejection_counts: Dict[str, int],
    ) -> List[DramaCandidate]:
        language = canonical_language(request.language)
        now_utc = _current_utc(request.now)
        now_epoch = int(now_utc.timestamp())
        window = request.rules.drama.launch_window_days
        earliest, latest = launch_bounds(window, request.release_anchor or now_epoch)
        explicit_range = is_range(window)
        allowed_types = set(request.rules.drama.resource_types)
        ready_times = getattr(self.source, "mobo_ready_times", {})
        grouped: Dict[str, List[DramaSourceRow]] = {}
        for row in rows:
            mobo = row.catalog == "moboreels"
            if (
                (not mobo and row.app_id != self.app_id)
                or (mobo and (row.app_id != 0 or allowed_types
                              or (window and ready_times.get(row.content_id) != row.deploy_time)))
                or row.catalog not in {"dramawave", "moboreels"}
                or row.release_status != 1
                or row.language != language
                or (not mobo and row.deploy_time <= 0)
                or (row.deploy_time > latest and (explicit_range or not future_allowed(row.content_id, row.language, row.deploy_time)))
                or (not mobo and row.deploy_time < earliest)
                or (allowed_types and row.resource_type_v2 not in allowed_types)
            ):
                self._reject(rejection_counts, "drama_hard_gate")
                continue
            grouped.setdefault(row.content_id, []).append(row)

        candidates: List[DramaCandidate] = []
        for content_id, group in grouped.items():
            identities = {
                (
                    item.catalog,
                    item.series_code,
                    item.language,
                    item.resource_type_v2,
                    item.name,
                )
                for item in group
            }
            if len(identities) != 1:
                self._reject(rejection_counts, "drama_identity_ambiguous")
                continue
            catalog, series_code, row_language, resource_type, name = next(iter(identities))
            from features.x_tag_publish.paid_metrics import totals as catalog_totals
            totals = catalog_totals(metrics, catalog, content_id)
            if not request.rules.drama.spend.contains(totals.spend):
                self._reject(rejection_counts, "drama_spend")
                continue
            if not request.rules.drama.d0_roas.contains(totals.d0_roas):
                self._reject(rejection_counts, "drama_d0_roas")
                continue
            candidates.append(
                DramaCandidate(
                    content_id=content_id,
                    series_code=series_code,
                    language=row_language,
                    resource_type_v2=resource_type,
                    deploy_time=max(item.deploy_time for item in group),
                    name=name,
                    metrics=totals,
                    catalog=catalog,
                )
            )

        cooldown_days = int(request.rules.drama.cooldown_days)
        if cooldown_days and candidates and not top_percent_enabled(request.rules):
            since = utc_iso(now_utc - timedelta(days=cooldown_days))
            blocked = {
                str(value)
                for value in self.store.cooldown_content_ids(
                    template_id=int(request.template_id),
                    account_id=str(request.account_id),
                    content_ids=[item.content_id for item in candidates],
                    since_utc=since,
                )
            }
            kept = []
            for candidate in candidates:
                if candidate.content_id in blocked:
                    self._reject(rejection_counts, "drama_cooldown")
                else:
                    kept.append(candidate)
            candidates = kept
        from features.x_material_effects.selection import apply
        candidates = apply(candidates, request.rules.drama, "drama", rejection_counts)
        if request.rules.drama.sort.field.startswith("x_"):
            return candidates
        return _stable_metric_sort(
            candidates,
            request.rules.drama.sort,
            lambda item: item.content_id,
        )

    def _rank_for_publication(self, request, candidates, rejection_counts):
        return candidates

    def _eligible_materials(
        self,
        request: SelectionRequest,
        drama: DramaCandidate,
        rows: Sequence[MaterialSourceRow],
        blacklist: BlacklistSnapshot,
        metrics: MetricWindowSnapshot,
        rejection_counts: Dict[str, int],
    ) -> List[MaterialCandidate]:
        if drama.catalog != "moboreels" and drama.content_id in blacklist.material_data_source_ids:
            self._reject(rejection_counts, "material_blacklist")
            return []
        language = canonical_language(request.language)
        rule = request.rules.material
        prepared: List[MaterialCandidate] = []
        normalized_rows: List[Tuple[str, MaterialSourceRow]] = []
        identity_counts: Dict[str, int] = {}
        for row in rows:
            try:
                material_id = canonical_material_id(row.material_id)
            except SourceDataError:
                self._reject(rejection_counts, "material_identity_invalid")
                continue
            normalized_rows.append((material_id, row))
            identity_counts[material_id] = identity_counts.get(material_id, 0) + 1
        for material_id, row in normalized_rows:
            if not material_upload_time.matches(request.upload_bounds, row.uploaded_at):
                self._reject(rejection_counts, "material_upload_time")
                continue
            if identity_counts[material_id] != 1:
                self._reject(rejection_counts, "material_identity_ambiguous")
                continue
            # The source library also stores absolute HTTP URLs. Match pool
            # selection by upgrading only the scheme in memory; the existing
            # URL and full media preflight guards still apply.
            if str(row.media_url).lower().startswith("http://"):
                row = replace(row, media_url="https://" + row.media_url[7:])
            if (
                row.content_id != drama.content_id
                or row.language != language
                or row.product.casefold() not in {p.casefold() for p in request.rules.material_products}
                or row.material_type != 2
                or row.is_delete != 0
                or row.data_source != self.material_data_source
                or (not _https_url(row.media_url) and not top_percent_enabled(request.rules))
                or row.video_duration <= 0
                or row.video_duration > MAX_SOURCE_DURATION_SECONDS
                or not rule.duration_seconds.contains(row.video_duration)
            ):
                self._reject(rejection_counts, "material_hard_gate")
                continue
            from features.x_tag_publish.material_catalog import MOBO_PRODUCTS
            if (row.product.casefold() in MOBO_PRODUCTS) != (drama.catalog == "moboreels"):
                self._reject(rejection_counts, "material_catalog_mismatch")
                continue
            from features.x_tag_publish.paid_metrics import totals as catalog_totals
            totals = catalog_totals(metrics, drama.catalog, drama.content_id, material_id)
            if not rule.spend.contains(totals.spend):
                self._reject(rejection_counts, "material_spend")
                continue
            if not rule.d0_roas.contains(totals.d0_roas):
                self._reject(rejection_counts, "material_d0_roas")
                continue
            prepared.append(MaterialCandidate(row, totals))

        if not prepared:
            return []
        ids = [item.source.material_id for item in prepared]
        from features.x_material_effects.selection import enabled
        if top_percent_enabled(request.rules):
            history_seen, auto_seen = set(), set()
        elif enabled(request.rules) or request.candidate_pool or request.rules.material_window_days is not None:
            from features.x_material_effects.reuse import client, lane
            history_seen = set(client('check', lane=lane(), task_id=request.task_id,
                account_id=request.account_id, material_ids=ids, candidate_pool=bool(request.candidate_pool),
                material_window_days=request.rules.material_window_days)['blocked'])
            auto_seen = set()
        else:
            history_seen = {str(value) for value in self.history.seen_material_ids(ids)}
            auto_seen = {str(value) for value in self.store.reserved_material_ids(ids)}
        eligible: List[MaterialCandidate] = []
        for item in prepared:
            material_id = item.source.material_id
            if material_id in history_seen:
                self._reject(rejection_counts, "material_history_seen")
            elif material_id in auto_seen:
                self._reject(rejection_counts, "material_auto_seen")
            else:
                eligible.append(item)
        from features.x_material_effects.selection import apply
        eligible = apply(eligible, rule, "material", rejection_counts)
        if rule.sort.field.startswith("x_"):
            return eligible
        return _stable_metric_sort(
            eligible,
            rule.sort,
            lambda item: int(item.source.material_id),
        )

    def _validate_material(
        self,
        request: SelectionRequest,
        drama: DramaCandidate,
        material: MaterialCandidate,
    ) -> MaterialCandidate:
        validated = self.material_validator.validate(material.source.material_id)
        returned_material_id = canonical_material_id(
            validated.get("material_id", material.source.material_id)
        )
        returned_content_id = str(validated.get("content_id") or "").strip()
        returned_language = canonical_language(
            validated.get("material_language", request.language)
        )
        if (
            returned_material_id != material.source.material_id
            or returned_content_id != drama.content_id
            or returned_language != canonical_language(request.language)
        ):
            raise SelectionError(
                "x_auto_material_validation_identity_mismatch",
                "strict material identity does not match the selected candidate",
                409,
            )
        public_fields = _validated_public_snapshot(validated, required=True)
        return MaterialCandidate(material.source, material.metrics, public_fields)

    def _select(self, request: SelectionRequest, *, reserve: bool) -> ReservedSelection:
        from features.x_material_effects.selection import scope
        with scope(request):
            return self._select_with_effects(request, reserve=reserve)

    def _select_with_effects(self, request: SelectionRequest, *, reserve: bool) -> ReservedSelection:
        existing = (
            self.store.get_task_reservation(int(request.task_id))
            if reserve
            else None
        )
        if existing is not None:
            existing_mapping = _object_mapping(existing)
            if existing_mapping is None:
                raise SelectionError(
                    "x_auto_reservation_invalid",
                    "stored task reservation is invalid",
                    500,
                )
            return ReservedSelection(
                reservation=existing_mapping,
                drama=None,
                material=None,
                metric_dates=(),
                initial_blacklist_sha256="",
                final_blacklist_sha256="",
                idempotent=True,
            )

        language = canonical_language(request.language)
        now_utc = _current_utc(request.now)
        now_epoch = int(now_utc.timestamp())
        metric_dates = complete_beijing_dates(
            now_utc,
            int(request.rules.metric_window_days),
        )
        window = request.rules.drama.launch_window_days
        earliest, latest = launch_bounds(window, request.release_anchor or now_epoch)
        deploy_since = earliest if window else None
        if request.release_anchor:
            from features.x_tag_publish.release_coverage import NEW_ACCOUNT_TEMPLATE_ID
            if request.template_id == NEW_ACCOUNT_TEMPLATE_ID and now_epoch >= latest:
                # Expire unbound slots before doing any catalog/metric I/O.
                raise NoEligibleMaterial({'x_dw_prelaunch_closed': 1})
        initial_blacklist = self.source.blacklist_snapshot()
        drama_rows = self.source.list_drama_rows(
            language=language,
            now_epoch=latest,
            deploy_since_epoch=deploy_since,
            resource_types=request.rules.drama.resource_types,
        )
        # Filter the account's full titles before metrics, percentiles, portrait
        # ranking and release-slot holds. Never shrink another account's pool.
        full = self.store.full_dramas(request.account_id, request.run_id)
        rejection_counts: Dict[str, int] = {}
        if full:
            hits = {(row.catalog, row.content_id) for row in drama_rows} & full
            if hits:
                rejection_counts["drama_limit"] = len(hits)
                drama_rows = [row for row in drama_rows if (row.catalog, row.content_id) not in hits]
        content_ids = tuple(dict.fromkeys(row.content_id for row in drama_rows))
        # Readiness is checked even when the hard-gate source currently has no
        # candidates.  A missing metric day must never be misrepresented as an
        # ordinary empty-selection outcome.
        metric_snapshot = self.metrics.load(
            platform=int(request.rules.platform),
            metric_dates=metric_dates,
            content_ids=content_ids,
        )
        dramas = self._eligible_dramas(
            request,
            drama_rows,
            metric_snapshot,
            rejection_counts,
        )
        cooldown_days = int(request.rules.drama.cooldown_days)
        cooldown_since = (
            utc_iso(now_utc - timedelta(days=cooldown_days))
            if cooldown_days
            else None
        )

        source_filters = ({} if request.rules.material_products == (DEFAULT_PRODUCT,)
                          else {"products": request.rules.material_products})
        if request.upload_bounds:
            source_filters["upload_bounds"] = request.upload_bounds
        percentile_materials = None
        if top_percent_enabled(request.rules):
            from features.x_material_effects.selection import retain_percent
            allowed = [d for d in dramas if d.catalog == "moboreels"
                       or d.content_id not in initial_blacklist.material_data_source_ids]
            if len(allowed) != len(dramas):
                rejection_counts["material_blacklist"] = len(dramas) - len(allowed)
            dramas = allowed
            dramas = retain_percent(dramas, request.rules.drama, "drama", language)
            all_materials = {}
            for drama in dramas:
                source_rows = self.source.list_material_rows(content_id=drama.content_id,
                                                            language=language, **source_filters)
                all_materials[drama.catalog, drama.content_id] = self._eligible_materials(
                    request, drama, source_rows, initial_blacklist, metric_snapshot, rejection_counts)
            kept = retain_percent([m for rows in all_materials.values() for m in rows],
                                  request.rules.material, "material", language)
            kept_ids = {str(m.source.material_id) for m in kept}
            percentile_materials = {key:[m for m in rows if str(m.source.material_id) in kept_ids]
                                    for key,rows in all_materials.items()}
            dramas = self._rank_for_publication(request, dramas, rejection_counts)
            if cooldown_since:
                blocked = {str(cid) for cid in self.store.cooldown_content_ids(
                    template_id=int(request.template_id), account_id=str(request.account_id),
                    content_ids=[d.content_id for d in dramas], since_utc=cooldown_since)}
                allowed = [d for d in dramas if d.content_id not in blocked]
                if len(allowed) != len(dramas):
                    rejection_counts["drama_cooldown"] = len(dramas) - len(allowed)
                dramas = allowed

        if request.release_anchor:
            from features.x_tag_publish.release_coverage import ordered
            dramas = ordered(self._run_store, request, dramas, drama_rows,
                             initial_blacklist.material_data_source_ids, self._profile_context.value)
        usage = request.batch_material_usage
        deferred = []
        sequence = count()
        rejected_titles = set()

        def defer(drama, material, used):
            # The original drama/material rank breaks ties at the same load.
            heapq.heappush(deferred, (used, next(sequence), drama, material))

        def groups():
            # Keep catalog reads lazy. Try unused originals in the normal order,
            # then the least used remaining ones across *all* eligible dramas.
            for drama in dramas:
                if percentile_materials is not None:
                    materials = percentile_materials[drama.catalog, drama.content_id]
                else:
                    rows = self.source.list_material_rows(content_id=drama.content_id,
                                                          language=language, **source_filters)
                    materials = self._eligible_materials(request, drama, rows, initial_blacklist,
                                                         metric_snapshot, rejection_counts)
                yield drama, materials, 0
            while deferred:
                used, _, drama, item = heapq.heappop(deferred)
                if (drama.catalog, drama.content_id) not in rejected_titles:
                    yield drama, (item,), used

        for drama, materials, prior in groups():
            for material in materials:
                mid = material.source.material_id
                if mid in request.batch_full_material_ids:
                    self._reject(rejection_counts, "material_batch_limit")
                    continue
                if usage is not None and not prior and usage.get(mid, 0):
                    defer(drama, material, usage[mid])
                    continue
                if not _https_url(material.source.media_url):
                    self._reject(rejection_counts, "material_hard_gate")
                    continue
                try:
                    future_times = dict(FUTURE_TIMES.get())
                    if is_range(window) and drama.deploy_time > now_epoch:
                        future_times[drama.content_id + ":" + target_language(drama.language)] = drama.deploy_time
                    with future_scope(future_times):
                        validated = self._validate_material(request, drama, material)
                except CandidateRejected:
                    self._reject(rejection_counts, "material_strict_rejected")
                    continue

                # The material blacklist and published history can change
                # after initial ranking.  Re-read both immediately before the
                # atomic local reservation.  Cross-system mutual exclusion is
                # deliberately not introduced; this is a fresh exclusion
                # check only.
                final_blacklist = self.source.blacklist_snapshot()
                if drama.catalog != "moboreels" and drama.content_id in final_blacklist.material_data_source_ids:
                    self._reject(rejection_counts, "material_blacklist_final")
                    break
                from features.x_material_effects.selection import enabled
                if enabled(request.rules) or request.candidate_pool or request.rules.material_window_days is not None:
                    from features.x_material_effects.reuse import client, lane
                    check_args = dict(lane=lane(), task_id=request.task_id, account_id=request.account_id,
                        material_ids=[material.source.material_id], candidate_pool=bool(request.candidate_pool),
                        material_window_days=request.rules.material_window_days, explain=percentile_materials is not None)
                    check = client('check', **check_args)
                    seen = check['blocked']
                    reason = check.get('reasons', {}).get(str(material.source.material_id))
                else:
                    seen = self.history.seen_material_ids([material.source.material_id])
                    reason = None
                if material.source.material_id in {str(value) for value in seen}:
                    self._reject(rejection_counts, self._conflict_reason(reason))
                    continue

                from features.x_material_effects.selection import audit
                snapshot = {
                    "x_effect": audit(drama, validated),
                    "rules": request.rules.as_dict(),
                    "metric_dates": list(metric_dates),
                    "drama": _drama_snapshot(drama),
                    "material": _material_snapshot(validated),
                    "blacklist": {
                        "initial_sha256": initial_blacklist.sha256,
                        "initial_loaded_at_utc": initial_blacklist.loaded_at_utc,
                        "final_sha256": final_blacklist.sha256,
                        "final_loaded_at_utc": final_blacklist.loaded_at_utc,
                    },
                }
                if request.rules.material_window_days is not None:
                    from features.x_material_effects.window import POLICY as WINDOW_POLICY
                    snapshot['material_window'] = dict(policy=WINDOW_POLICY, days=request.rules.material_window_days)
                if request.candidate_pool:
                    from features.publish_candidate_pool import POLICY
                    snapshot["candidate_pool"] = dict(policy=POLICY, run_id=request.run_id)
                if usage is not None:
                    snapshot["material_allocation"] = dict(
                        policy="x-material-coverage-v1", prior_accounts=prior, material_id=mid)
                if is_range(window) and drama.deploy_time > now_epoch:
                    snapshot["hit_publish_timing"] = release_timing(drama.deploy_time, now_utc)
                if not reserve:
                    return ReservedSelection(
                        reservation={"selection_snapshot": snapshot} if (
                            snapshot["x_effect"] or snapshot.get('material_window') or request.upload_bounds) else {},
                        drama=drama,
                        material=validated,
                        metric_dates=metric_dates,
                        initial_blacklist_sha256=initial_blacklist.sha256,
                        final_blacklist_sha256=final_blacklist.sha256,
                    )
                try:
                    reservation = self.store.reserve_material(
                        run_id=int(request.run_id),
                        task_id=int(request.task_id),
                        template_id=int(request.template_id),
                        template_version=int(request.template_version),
                        account_id=str(request.account_id),
                        material_id=material.source.material_id,
                        content_id=drama.content_id,
                        series_code=drama.series_code,
                        reserved_at_utc=utc_iso(now_utc),
                        cooldown_since_utc=cooldown_since,
                        claim_token=request.claim_token or None,
                        selection_snapshot=snapshot,
                    )
                except Exception as exc:
                    conflict_code = str(getattr(exc, "code", ""))
                    if conflict_code == 'x_dw_daily_full':
                        self._reject(rejection_counts, conflict_code)
                        break
                    if conflict_code == "x_auto_batch_usage_changed" and usage is not None:
                        # Reconsider this original at its new load. A concurrent
                        # assignment must not consume this account's last option.
                        defer(drama, material, exc.used_by_others)
                        continue
                    if conflict_code == "x_auto_batch_material_limit":
                        self._reject(rejection_counts, "material_batch_limit")
                        continue
                    if conflict_code == "x_auto_drama_limit":
                        self._reject(rejection_counts, "drama_limit")
                        break
                    if conflict_code == "x_auto_drama_in_cooldown":
                        self._reject(rejection_counts, "drama_cooldown_race")
                        break
                    if conflict_code != "x_auto_material_already_reserved":
                        raise
                    reservation = None
                if reservation is None:
                    reason = "material_reservation_race"
                    if percentile_materials is not None:
                        # A grant can land between check and reserve. Re-read the
                        # owner; if already released, select again on the next tick.
                        check = client('check', **check_args)
                        cause = check.get('reasons', {}).get(str(material.source.material_id), 'active')
                        reason = self._conflict_reason(cause)
                    self._reject(rejection_counts, reason)
                    continue
                reservation_mapping = _object_mapping(reservation)
                if reservation_mapping is None:
                    raise SelectionError(
                        "x_auto_reservation_invalid",
                        "material reservation result is invalid",
                        500,
                    )
                return ReservedSelection(
                    reservation=reservation_mapping,
                    drama=drama,
                    material=validated,
                    metric_dates=metric_dates,
                    initial_blacklist_sha256=initial_blacklist.sha256,
                    final_blacklist_sha256=final_blacklist.sha256,
                )
            else:
                continue
            # A break rejects the entire title, including its deferred edits.
            rejected_titles.add((drama.catalog, drama.content_id))
        if request.release_anchor:
            coverage = self._profile_context.value.get('coverage', {})
            if coverage.get('missing'):
                rejection_counts['dw_release_unassigned'] = len(coverage['missing'])
            raise NoEligibleMaterial(rejection_counts)
        if request.wait_for_availability and (rejection_counts.get("material_active") or rejection_counts.get("material_receipt")):
            raise MaterialAvailabilityWait(rejection_counts)
        raise NoEligibleMaterial(rejection_counts)

    @staticmethod
    def _conflict_reason(cause):
        return {"active": "material_active", "receipt": "material_receipt",
                "manual_pool": "material_manual_pool"}.get(cause, "material_history_seen_final")

    def preview(self, request: SelectionRequest) -> ReservedSelection:
        """Return the deterministic current winner without reserving anything."""

        return self._select(request, reserve=False)

    def select_and_reserve(self, request: SelectionRequest) -> ReservedSelection:
        return self._select(request, reserve=True)


__all__ = [
    "CandidateRejected",
    "CandidateSource",
    "DecimalRange",
    "DramaCandidate",
    "DramaFilterRule",
    "MaterialCandidate",
    "MaterialFilterRule",
    "MAX_SOURCE_DURATION_SECONDS",
    "NoEligibleMaterial",
    "PublishedMaterialHistory",
    "ReservedSelection",
    "ResolverMaterialValidator",
    "SelectionError",
    "SelectionRequest",
    "SelectionRules",
    "SelectionStore",
    "SortRule",
    "StrictMaterialValidator",
    "TwoStageSelector",
]
