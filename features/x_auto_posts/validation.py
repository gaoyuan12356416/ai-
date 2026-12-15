"""Strict public-input validation for X automatic publishing templates.

This module intentionally does not import the production X publishing service.
It mirrors the existing material-post body macro contract so the independent
control plane can validate and freeze a template without initializing any X
credentials, queues, or publishing state.
"""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, Mapping, Optional

RESOURCE_TYPE_V2_LABELS = {
    "0": "其他",
    "1": "翻译剧非首发",
    "2": "本土首发",
    "3": "本土对投",
    "4": "本土二轮采买",
    "5": "本土自制",
    "6": "翻译剧首发",
    "7": "首发本土动态漫",
    "8": "二轮本土动态漫",
    "9": "首发翻译动态漫",
    "10": "二轮翻译动态漫",
    "11": "翻译剧自制",
    "12": "漫剧自制",
    "13": "AI本土真人剧自制",
    "14": "AI本土真人剧首发",
    "15": "二轮本土AI真人剧",
    "16": "翻译AI真人剧首发",
    "17": "二轮翻译AI真人剧",
    "18": "AI本土解说剧自制",
    "19": "AI本土解说剧首发",
    "20": "AI本土解说剧二轮",
    "21": "AI翻译解说剧首发",
    "22": "AI翻译解说剧首发",
    "100": "小说",
}

POST_TEMPLATE_MACRO_RE = re.compile(r"\{\{([a-z_]+)\}\}")
POST_TEMPLATE_ALLOWED_MACROS = frozenset({"drama_name", "desc", "url"})
LANGUAGE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ValidationError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code = str(code or "invalid_request")
        self.status = int(status)
        super().__init__(str(message or "请求参数无效"))


def _launch_window(value):
    from features.drama_launch_window import normalize
    try:
        return normalize(value)
    except ValueError as exc:
        raise ValidationError("invalid_request", str(exc)) from None


def is_placeholder_secret(value: Any) -> bool:
    """Reject documented/example credentials before they can authenticate."""

    canonical = re.sub(
        r"[^a-z0-9]+", "-", str(value or "").strip().lower()
    ).strip("-")
    return (
        canonical in {"change-me", "changeme", "example", "example-token"}
        or canonical.startswith("replace-with-")
        or canonical.startswith("must-match-")
        or "unique-random-token" in canonical
    )


def valid_internal_bearer(value: Any) -> bool:
    token = str(value or "")
    return (
        32 <= len(token) <= 512
        and not any(ord(char) < 33 for char in token)
        and not is_placeholder_secret(token)
    )


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValidationError("invalid_request", f"{label}必须是对象")
    return value


def _keys(
    value: Mapping[str, Any],
    *,
    required: Iterable[str],
    optional: Iterable[str] = (),
    label: str,
) -> None:
    required_set = set(required)
    allowed = required_set | set(optional)
    missing = sorted(required_set - set(value))
    unknown = sorted(set(value) - allowed)
    if missing or unknown:
        raise ValidationError(
            "invalid_request",
            f"{label}字段不完整或包含未知字段",
        )


def _text(value: Any, label: str, *, minimum: int, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValidationError("invalid_request", f"{label}必须是文本")
    normalized = value.strip()
    if len(normalized) < minimum or len(normalized) > maximum:
        raise ValidationError("invalid_request", f"{label}长度无效")
    if any(ord(char) < 32 and char not in "\n\r\t" for char in normalized):
        raise ValidationError("invalid_request", f"{label}包含无效字符")
    return normalized


def _integer(value: Any, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValidationError("invalid_request", f"{label}必须是整数")
    try:
        normalized = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValidationError("invalid_request", f"{label}必须是整数") from None
    if str(value).strip() not in {str(normalized), f"+{normalized}"}:
        raise ValidationError("invalid_request", f"{label}必须是整数")
    if normalized < minimum or normalized > maximum:
        raise ValidationError("invalid_request", f"{label}超出允许范围")
    return normalized


def expected_version(value: Any) -> int:
    return _integer(value, "模板版本", 1, 2**31 - 1)


def _decimal_text(
    value: Any,
    label: str,
    *,
    allow_none: bool = True,
) -> Optional[str]:
    if value in (None, "") and allow_none:
        return None
    if isinstance(value, bool):
        raise ValidationError("invalid_request", f"{label}必须是非负数")
    raw = str(value).strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,8})?", raw):
        raise ValidationError("invalid_request", f"{label}必须是非负数")
    try:
        normalized = Decimal(raw)
    except InvalidOperation:
        raise ValidationError("invalid_request", f"{label}必须是非负数") from None
    if not normalized.is_finite() or normalized < 0:
        raise ValidationError("invalid_request", f"{label}必须是非负数")
    return format(normalized, "f")


def _range_rule(
    raw: Any,
    *,
    label: str,
    extra_required: Iterable[str] = (),
    extra_optional: Iterable[str] = (),
) -> Dict[str, Any]:
    value = _mapping(raw, label)
    base = {
        "spend_min",
        "spend_max",
        "roas_min",
        "roas_max",
        "sort_by",
        "sort_direction",
    }
    _keys(
        value,
        required=base | set(extra_required),
        optional=set(extra_optional) | {"effect_channel", "social_top_percent"} | {"x_"+metric+"_"+bound for metric in ("views","likes","comments","shares","revenue") for bound in ("min","max")},
        label=label,
    )
    result: Dict[str, Any] = {
        key: _decimal_text(value.get(key), f"{label}{key}")
        for key in ("spend_min", "spend_max", "roas_min", "roas_max")
    }
    if "social_top_percent" in value:
        from features.social_material_effects.percentile import normalize
        try:
            result["social_top_percent"] = normalize(value["social_top_percent"])
        except ValueError as exc:
            raise ValidationError("invalid_request", str(exc)) from None
    if "effect_channel" in value:
        if value["effect_channel"] not in ("x", "facebook", "all"):
            raise ValidationError("invalid_request", "社媒效果来源渠道无效")
        result["effect_channel"] = value["effect_channel"]
    for metric in ("views", "likes", "comments", "shares", "revenue"):
        for bound in ("min", "max"):
            key = "x_" + metric + "_" + bound
            result[key] = _decimal_text(value.get(key), label + key)
            if metric != "revenue" and result[key] is not None and Decimal(result[key]) != Decimal(result[key]).to_integral_value():
                raise ValidationError("invalid_request", "社媒互动指标必须为整数")
    for prefix in ("spend", "roas", "x_views", "x_likes", "x_comments", "x_shares", "x_revenue"):
        minimum = result[f"{prefix}_min"]
        maximum = result[f"{prefix}_max"]
        if (
            minimum is not None
            and maximum is not None
            and Decimal(minimum) > Decimal(maximum)
        ):
            raise ValidationError(
                "invalid_request", f"{label}{prefix}下限不能大于上限"
            )
    sort_by = str(value.get("sort_by") or "").strip().lower()
    direction = str(value.get("sort_direction") or "").strip().lower()
    if sort_by not in {"spend", "roas", "x_views", "x_likes", "x_comments", "x_shares", "x_revenue"} or direction not in {"asc", "desc"}:
        raise ValidationError("invalid_request", f"{label}排序设置无效")
    result["sort_by"] = sort_by
    result["sort_direction"] = direction
    return result


def _drama_rule(raw: Any) -> Dict[str, Any]:
    value = _mapping(raw, "剧筛选")
    result = _range_rule(
        value,
        label="剧筛选",
        extra_optional={"resource_type_v2"},
    )
    types = value.get("resource_type_v2", [])
    if not isinstance(types, list) or len(types) > len(RESOURCE_TYPE_V2_LABELS):
        raise ValidationError("invalid_request", "剧类型必须是数组")
    normalized = []
    for item in types:
        text = str(item).strip()
        if isinstance(item, bool) or text not in RESOURCE_TYPE_V2_LABELS:
            raise ValidationError("invalid_request", "剧类型不在允许枚举中")
        if text not in normalized:
            normalized.append(text)
    result["resource_type_v2"] = normalized
    return result


def _material_rule(raw: Any) -> Dict[str, Any]:
    from features.material_upload_time import normalize
    value = _mapping(raw, "素材筛选")
    result = _range_rule(
        value,
        label="素材筛选",
        extra_required={"duration_min_seconds", "duration_max_seconds"},
        extra_optional={"upload_time"},
    )
    try:
        upload_time = normalize(value.get("upload_time"))
    except ValueError as exc:
        raise ValidationError("invalid_request", str(exc)) from None
    if upload_time:
        result["upload_time"] = upload_time

    def duration_bound(key: str, label: str, floor: int) -> Optional[int]:
        raw = value.get(key)
        if raw is None or raw == "":
            return None
        return _integer(raw, label, floor, 2**53 - 1)

    minimum = duration_bound("duration_min_seconds", "素材最小时长", 0)
    maximum = duration_bound("duration_max_seconds", "素材最大时长", 1)
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValidationError("invalid_request", "素材时长下限不能大于上限")
    result["duration_min_seconds"] = minimum
    result["duration_max_seconds"] = maximum
    return result


def _schedule(raw: Any) -> Dict[str, Any]:
    value = _mapping(raw, "发布时间")
    mode = str(value.get("mode") or "").strip().lower()
    if mode == "fixed":
        _keys(value, required={"mode", "times"}, label="发布时间")
        times = value.get("times")
        if not isinstance(times, list) or not 1 <= len(times) <= 24:
            raise ValidationError("invalid_request", "固定发布时间必须为1到24个")
        normalized = []
        for item in times:
            text = str(item or "").strip()
            if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", text):
                raise ValidationError("invalid_request", "固定发布时间格式无效")
            if text not in normalized:
                normalized.append(text)
        if len(normalized) != len(times):
            raise ValidationError("invalid_request", "固定发布时间不能重复")
        return {"mode": "fixed", "times": sorted(normalized)}
    if mode == "random":
        _keys(value, required={"mode", "daily_count"}, optional={"start", "end"}, label="发布时间")
        count = _integer(value.get("daily_count"), "每日随机次数", 1, 24)
        from .target_schedule import validate_window
        try:
            start, end = validate_window(value, count)
        except ValueError as exc:
            raise ValidationError("invalid_request", str(exc)) from None
        result = {"mode": "random", "daily_count": count}
        if "start" in value or "end" in value:
            result.update(start=start, end=end)
        return result
    raise ValidationError("invalid_request", "发布时间模式无效")


def _language(value: Any) -> str:
    language = _text(value, "语言", minimum=2, maximum=32).lower()
    if not LANGUAGE_RE.fullmatch(language):
        raise ValidationError("x_auto_language_invalid", "语言格式无效")
    return language


def _body_template(value: Any) -> str:
    template = _text(value, "X Post正文模板", minimum=1, maximum=2000)
    template = template.replace("\r\n", "\n").replace("\r", "\n").strip()
    macros = POST_TEMPLATE_MACRO_RE.findall(template)
    unmatched = POST_TEMPLATE_MACRO_RE.sub("", template)
    if "{{" in unmatched or "}}" in unmatched:
        raise ValidationError(
            "x_auto_body_template_invalid",
            "X Post正文模板包含不完整或格式无效的宏",
        )
    unknown = sorted(set(macros) - POST_TEMPLATE_ALLOWED_MACROS)
    if unknown:
        raise ValidationError(
            "x_auto_body_template_invalid",
            "X Post正文模板包含不支持的宏: %s" % "、".join(unknown),
        )
    missing = sorted({"drama_name", "desc"} - set(macros))
    if missing:
        raise ValidationError(
            "x_auto_body_template_invalid",
            "X Post正文模板缺少必需宏: %s" % "、".join(missing),
        )
    repeated = sorted(macro for macro in set(macros) if macros.count(macro) > 1)
    if repeated:
        raise ValidationError(
            "x_auto_body_template_invalid",
            "X Post正文模板宏不能重复: %s" % "、".join(repeated),
        )
    return template


def profile_model(config, override=None):
    """Resolve an operator's publish model against this immutable template version."""
    source = override if override is not None and "profile_model" in override else config
    value = source.get("profile_model", "revenue")
    if value not in ("revenue", "growth"):
        raise ValidationError("invalid_request", "画像模型必须为收入画像或成长画像")
    return "revenue"


def normalize_template_payload(raw: Any) -> Dict[str, Any]:
    value = _mapping(raw, "模板")
    from features.material_products import selected
    try:
        products = list(selected(value))
    except ValueError as exc:
        raise ValidationError("invalid_request", str(exc)) from None
    required = {
        "name",
        "account_ids",
        "body_template",
        "drama_rule",
        "material_rule",
        "schedule",
    }
    optional = {
        "language",  # Accepted for older editors; account settings are authoritative.
        "language_source",
        "material_products",
        "profile_model",
        "random_template_enabled",
        "metric_window_days",
        "drama_launch_window_days",
        "cooldown_days",
        "material_window_days",
        "batch_material_account_limit",
        "platform",
    }
    _keys(value, required=required, optional=optional, label="模板")
    if value.get("language_source", "account") != "account":
        raise ValidationError("invalid_request", "剧语言必须读取X账户设置")
    if type(value.get("random_template_enabled", False)) is not bool:
        raise ValidationError("invalid_request", "random_template_enabled必须是布尔值")
    accounts = value.get("account_ids")
    if not isinstance(accounts, list) or not accounts:
        raise ValidationError("invalid_request", "至少选择一个账号")
    account_ids = []
    seen_account_ids = set()
    for item in accounts:
        normalized = str(item or "").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,30}", normalized):
            raise ValidationError("invalid_request", "账号ID无效")
        if normalized in seen_account_ids:
            raise ValidationError("invalid_request", "账号ID不能重复")
        seen_account_ids.add(normalized)
        account_ids.append(normalized)
    platform = _integer(value.get("platform", 0), "平台", 0, 9)
    if platform != 0:
        raise ValidationError(
            "invalid_request", "当前版本仅支持platform=0", 400
        )
    return {
        "name": _text(value.get("name"), "模板名称", minimum=1, maximum=120),
        "account_ids": account_ids,
        "language_source": "account",
        "material_products": products,
        "profile_model": profile_model(value),
        "random_template_enabled": value.get("random_template_enabled", False),
        "body_template": _body_template(value.get("body_template")),
        "metric_window_days": _integer(
            value.get("metric_window_days", 7), "指标统计窗口", 1, 30
        ),
        "drama_launch_window_days": _launch_window(value.get("drama_launch_window_days", 0)),
        "cooldown_days": _integer(
            value.get("cooldown_days", 0), "剧冷却窗口", 0, 3650
        ),
        "material_window_days": _integer(
            value.get("material_window_days", 30), "素材窗口期", 1, 3650
        ),
        "batch_material_account_limit": _integer(
            value.get("batch_material_account_limit", 1), "同批同素材账号上限", 1, 2**53 - 1
        ),
        "platform": platform,
        "drama_rule": _drama_rule(value.get("drama_rule")),
        "material_rule": _material_rule(value.get("material_rule")),
        "schedule": _schedule(value.get("schedule")),
    }


def canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def config_hash(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


__all__ = [
    "ValidationError",
    "canonical_json",
    "config_hash",
    "expected_version",
    "is_placeholder_secret",
    "normalize_template_payload",
    "valid_internal_bearer",
]
