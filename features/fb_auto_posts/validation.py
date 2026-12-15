"""Strict, public-input validation for FB Page automatic templates."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Mapping

from .video_template import SUPPORTED as VIDEO_TEMPLATES


RESOURCE_TYPES = {str(i) for i in range(23)} | {"100"}
TIME_RE = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
LANGUAGE_RE = re.compile(r"[a-z0-9]{2,8}(?:-[a-z0-9]{1,8}){0,3}")
LANGUAGE_ALIASES = {"english":"en","spanish":"es","portuguese":"pt","indonesian":"id","french":"fr","german":"de","japanese":"ja","korean":"ko","thai":"th","vietnamese":"vi","arabic":"ar","russian":"ru","filipino":"tl"}
MACRO_RE = re.compile(r"\{\{([a-z_][a-z0-9_]*)\}\}")
ALLOWED_MACROS = {"m_url", "desc", "drama_name", "material_name", "content_id", "url"}


class ValidationError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code = code
        self.status = status
        super().__init__(message)


def valid_internal_bearer(value: Any) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9._~-]{32,512}", str(value or "")))


def _launch_window(value):
    from features.drama_launch_window import normalize
    try:
        return normalize(value)
    except ValueError as exc:
        raise ValidationError("invalid_request", str(exc)) from None


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValidationError("invalid_request", f"{label}必须是对象")
    return value


def _keys(value: Mapping[str, Any], required: set[str], optional: set[str], label: str) -> None:
    missing = required - set(value)
    extra = set(value) - required - optional
    if missing or extra:
        raise ValidationError("invalid_request", f"{label}字段不完整或包含未知字段")


def _int(value: Any, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValidationError("invalid_request", f"{label}无效")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValidationError("invalid_request", f"{label}无效") from None
    if not minimum <= result <= maximum:
        raise ValidationError("invalid_request", f"{label}超出范围")
    return result


def _decimal(value: Any, label: str, *, optional: bool = True) -> str | None:
    if value in (None, "") and optional:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("invalid_request", f"{label}无效") from None
    if not result.is_finite() or result < 0 or result > Decimal("1000000000"):
        raise ValidationError("invalid_request", f"{label}超出范围")
    return format(result, "f")


def _rule(raw: Any, *, material: bool) -> Dict[str, Any]:
    value = _mapping(raw, "素材筛选" if material else "短剧筛选")
    required = {"spend_min", "spend_max", "roas_min", "roas_max", "sort_by", "sort_direction"}
    optional = {"resource_type_v2"} if not material else {"duration_min_seconds", "duration_max_seconds"}
    from features.social_material_effects.data import FILTERS
    effect_fields = {"x_"+metric+"_"+bound for metric in FILTERS for bound in ("min","max")}
    _keys(value, required, optional | effect_fields | {"effect_channel", "social_top_percent"}, "筛选规则")
    result: Dict[str, Any] = {}
    for key, label in (("spend_min", "消耗下限"), ("spend_max", "消耗上限"), ("roas_min", "ROAS下限"), ("roas_max", "ROAS上限")):
        result[key] = _decimal(value.get(key), label)
    if "social_top_percent" in value:
        from features.social_material_effects.percentile import normalize
        try:
            result["social_top_percent"] = normalize(value["social_top_percent"])
        except ValueError as exc:
            raise ValidationError("invalid_request", str(exc)) from None
    if "effect_channel" in value:
        if value["effect_channel"] not in ("facebook","x","all"):
            raise ValidationError("invalid_request","社媒效果来源渠道无效")
        result["effect_channel"] = value["effect_channel"]
    for key in effect_fields.intersection(value):
        result[key] = _decimal(value[key], "社媒效果范围")
        if result[key] is not None and "revenue" not in key and Decimal(result[key]) % 1:
            raise ValidationError("invalid_request","社媒互动指标必须为整数")
    for prefix in ("spend", "roas", *("x_"+m for m in FILTERS)):
        low, high = result.get(f"{prefix}_min"), result.get(f"{prefix}_max")
        if low is not None and high is not None and Decimal(low) > Decimal(high):
            raise ValidationError("invalid_request", "筛选下限不能大于上限")
    result["sort_by"] = str(value.get("sort_by") or "").lower()
    result["sort_direction"] = str(value.get("sort_direction") or "").lower()
    if result["sort_by"] not in {"spend", "roas", *("x_"+m for m in FILTERS)} or result["sort_direction"] not in {"asc", "desc"}:
        raise ValidationError("invalid_request", "排序规则无效")
    if material:
        result["duration_min_seconds"] = _int(value.get("duration_min_seconds", 1), "素材最小时长", 1, 14400)
        result["duration_max_seconds"] = _int(value.get("duration_max_seconds", 600), "素材最大时长", 1, 14400)
        if result["duration_min_seconds"] > result["duration_max_seconds"]:
            raise ValidationError("invalid_request", "素材时长下限不能大于上限")
    else:
        types = value.get("resource_type_v2", [])
        if not isinstance(types, list) or any(str(item) not in RESOURCE_TYPES for item in types):
            raise ValidationError("invalid_request", "短剧类型无效")
        result["resource_type_v2"] = list(dict.fromkeys(str(item) for item in types))
    return result


def _schedule(raw: Any) -> Dict[str, Any]:
    value = _mapping(raw, "发布时间")
    mode = str(value.get("mode") or "").lower()
    if mode == "fixed":
        _keys(value, {"mode", "times"}, set(), "发布时间")
        times = value.get("times")
        if not isinstance(times, list) or not 1 <= len(times) <= 24:
            raise ValidationError("invalid_request", "固定发布时间必须为1到24个")
        normalized = [str(item or "").strip() for item in times]
        if any(not TIME_RE.fullmatch(item) for item in normalized) or len(set(normalized)) != len(normalized):
            raise ValidationError("invalid_request", "固定发布时间格式无效或重复")
        return {"mode": "fixed", "times": sorted(normalized)}
    if mode == "random":
        _keys(value, {"mode", "daily_count"}, {"start", "end"}, "发布时间")
        start, end = str(value.get("start") or "08:00"), str(value.get("end") or "23:00")
        if not TIME_RE.fullmatch(start) or not TIME_RE.fullmatch(end) or start >= end:
            raise ValidationError("invalid_request", "随机发布时间窗口无效")
        count = _int(value.get("daily_count"), "每日随机次数", 1, 24)
        start_minutes = int(start[:2]) * 60 + int(start[3:])
        end_minutes = int(end[:2]) * 60 + int(end[3:])
        allowed = [minute for minute in range(start_minutes, end_minutes + 1) if minute % 60 != 0]
        maximum, next_allowed = 0, -1
        for minute in allowed:
            if minute >= next_allowed:
                maximum += 1
                next_allowed = minute + 60
        if count > maximum:
            raise ValidationError("invalid_request", "随机发布时间窗口不足以保持60分钟间隔")
        return {"mode": "random", "daily_count": count, "start": start, "end": end}
    raise ValidationError("invalid_request", "发布时间模式无效")


def normalize_template_payload(raw: Any) -> Dict[str, Any]:
    value = _mapping(raw, "模板")
    from features.material_products import SOCIAL_MOBO, selected
    try:
        products = list(selected(value))
    except ValueError as exc:
        raise ValidationError("invalid_request", str(exc)) from None
    required = {"name", "group_ids", "message_template", "drama_rule", "material_rule", "schedule", "video_template"}
    optional = {"language", "metric_window_days", "drama_launch_window_days", "cooldown_days", "material_data_source", "material_product", "material_products", "app_id", "product", "metric_product", "metric_platform", "drama_cooldown_hours", "page_daily_limits", "default_daily_count", "stagger_minutes", "feedback_selection"}
    if value.get("video_template") not in VIDEO_TEMPLATES:
        raise ValidationError(
            "fb_auto_video_template_required",
            "请选择随机排重模板或不制作（使用原视频）",
            409,
        )
    _keys(value, required, optional | {"max_pages_per_material"}, "模板")
    name = str(value.get("name") or "").strip()
    message = str(value.get("message_template") or "").replace("\r\n", "\n").strip()
    groups = value.get("group_ids")
    if not 1 <= len(name) <= 120 or not 1 <= len(message) <= 5000:
        raise ValidationError("invalid_request", "模板名称或发布文案无效")
    if re.search(r"(?i)(access[_ -]?token|refresh[_ -]?token|authorization\s*:|bearer\s+[A-Za-z0-9])", message):
        raise ValidationError("fb_auto_message_template_invalid", "发布文案疑似包含凭证信息")
    if "{{m_url}}" in message and "{{url}}" in message:
        raise ValidationError("fb_auto_message_template_invalid", "Moboreels文案不可混用{{url}}，请仅使用{{m_url}}")
    if SOCIAL_MOBO in products and "{{m_url}}" not in message:
        raise ValidationError("fb_auto_message_template_invalid", "社媒 MoboReels 需使用 {{m_url}} 生成本剧追剧链接", 409)
    macros = MACRO_RE.findall(message)
    remainder = MACRO_RE.sub("", message)
    if "{{" in remainder or "}}" in remainder or set(macros) - ALLOWED_MACROS:
        raise ValidationError("fb_auto_message_template_invalid", "发布文案包含未知或不完整宏")
    if macros.count("url") > 1:
        raise ValidationError("fb_auto_message_template_invalid", "发布文案中的短链宏最多只能使用一次")
    if not isinstance(groups, list) or not 1 <= len(groups) <= 100:
        raise ValidationError("invalid_request", "至少选择一个且最多100个Page池")
    group_ids = []
    for item in groups:
        text = str(item or "").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,30}", text) or text in group_ids:
            raise ValidationError("invalid_request", "Page池ID无效或重复")
        group_ids.append(text)
    result = {
        "name": name,
        "material_products": products,
        "group_ids": group_ids,
        "message_template": message,
        "metric_window_days": _int(value.get("metric_window_days", 7), "指标窗口", 1, 30),
        "drama_launch_window_days": _launch_window(value.get("drama_launch_window_days", 0)),
        "cooldown_days": _int(value.get("cooldown_days", 30), "Page素材冷却窗口", 0, 3650),
        "material_data_source": _int(value.get("material_data_source", 6), "素材来源", 1, 1000),
        "app_id": str(value.get("app_id") or ""),
        "product": str(value.get("product") or "")[:128],
        "metric_product": str(value.get("metric_product") or "")[:128],
        "metric_platform": _int(value.get("metric_platform", 0), "指标平台", 0, 255),
        "video_template": value["video_template"],
        "drama_rule": _rule(value.get("drama_rule"), material=False),
        "material_rule": _rule(value.get("material_rule"), material=True),
        "schedule": _schedule(value.get("schedule")),
        "material_type": "video",
    }
    if "material_product" in value:
        product = value["material_product"]
        if not isinstance(product, str) or not 1 <= len(product.strip()) <= 128 or any(ord(c) < 32 for c in product):
            raise ValidationError("invalid_request", "素材产品名称无效")
        result["material_product"] = product.strip()
    if value.get("max_pages_per_material") is not None:
        result["max_pages_per_material"] = _strict_int(
            value["max_pages_per_material"], "每批每个原始素材的账号上限", 0, 2**53 - 1)
    if "drama_cooldown_hours" in value:
        result["drama_cooldown_hours"] = _strict_int(value["drama_cooldown_hours"], "同剧冷却小时", 0, 168)
    if "stagger_minutes" in value:
        result["stagger_minutes"] = _strict_int(value["stagger_minutes"], "Page错峰分钟", 0, 59)
        if result["stagger_minutes"]:
            schedule = result["schedule"]
            if schedule["mode"] != "fixed":
                raise ValidationError("invalid_request", "Page错峰只支持固定时段")
            minutes = [int(t[:2]) * 60 + int(t[3:]) for t in schedule["times"]]
            gaps = [b-a for a,b in zip(minutes, minutes[1:])] + [1440-minutes[-1]+minutes[0]]
            if min(gaps) <= result["stagger_minutes"] or minutes[-1]+result["stagger_minutes"] >= 1440:
                raise ValidationError("invalid_request", "错峰窗口不能跨越下一时段或北京时间零点")
    maximum = len(result["schedule"]["times"]) if result["schedule"]["mode"] == "fixed" else result["schedule"]["daily_count"]
    if "default_daily_count" in value:
        result["default_daily_count"] = _strict_int(value["default_daily_count"], "未分档Page每日次数", 0, maximum)
    if "page_daily_limits" in value:
        rows = value["page_daily_limits"]
        if not isinstance(rows, list) or len(rows) > 1000:
            raise ValidationError("invalid_request", "Page频次列表最多1000行")
        seen, normalized = set(), []
        for row in rows:
            row = _mapping(row, "Page频次")
            _keys(row, {"page_id", "daily_count"}, {"name", "tier"}, "Page频次")
            pid = str(row["page_id"])
            if not re.fullmatch(r"[1-9][0-9]{0,30}", pid) or pid in seen:
                raise ValidationError("invalid_request", "Page ID无效或重复")
            seen.add(pid)
            name = str(row.get("name") or "")
            tier = str(row.get("tier") or "")
            if len(name) > 200 or tier not in {"", "A", "B", "C", "hold"}:
                raise ValidationError("invalid_request", "Page名称或分档无效")
            normalized.append({"page_id": pid, "daily_count": _strict_int(row["daily_count"], "Page每日次数", 0, maximum), "name": name, "tier": tier})
        result["page_daily_limits"] = sorted(normalized, key=lambda row: int(row["page_id"]))
    if "feedback_selection" in value:
        rule = _mapping(value["feedback_selection"], "Post效果选材")
        _keys(rule, {"enabled", "rollout_percent", "exploration_percent"}, set(), "Post效果选材")
        if not isinstance(rule["enabled"], bool):
            raise ValidationError("invalid_request", "Post效果选材开关无效")
        result["feedback_selection"] = {"enabled": rule["enabled"], "rollout_percent": _strict_int(rule["rollout_percent"], "效果选材试验比例", 0, 100), "exploration_percent": _strict_int(rule["exploration_percent"], "探索比例", 0, 100)}
    return result


def _strict_int(value, label, minimum, maximum):
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
        raise ValidationError("invalid_request", f"{label}必须为整数")
    return _int(value, label, minimum, maximum)


def config_hash(value: Mapping[str, Any]) -> str:
    raw = json.dumps(dict(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def expected_version(value: Any) -> int:
    return _int(value, "预期版本", 1, 1_000_000_000)


__all__ = ["ValidationError", "config_hash", "expected_version", "normalize_template_payload", "valid_internal_bearer"]
