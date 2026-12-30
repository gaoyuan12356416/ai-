"""Read-only X plan/target-delivery reconciliation, with no publisher imports."""
from __future__ import annotations

import sqlite3
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from .common import in_window, json_value, parse_time, read_db
from .accounting import load_dispatch, daily_override, REASONS
from .target_plans import load_target_plans, POLICY


BJ = timezone(timedelta(hours=8))
ACCOUNT_PRECHECK_CODES = {'x_account_not_publishable', 'x_video_account_unavailable',
                         'x_post_account_locked', 'x_account_suspended', 'x_token_invalid'}
LABELS = {
    "material_pool": "素材池自动排期", "drama_pool": "短剧池自动排期",
    "auto_template": "X Auto 模板", "manual_immediate": "手动立即发布",
    "manual_scheduled": "手动一次定时", "legacy_daily": "历史每日排期",
    "catchup": "人工补充批次", "unclassified": "来源待核对",
}
ERRORS = {
    "x_post_pool_fifo_conflict": ("素材池最新可用记录与冻结计划冲突", "核查候选快照、素材占用与顺序校验；确认原因后再决定补发"),
    "x_auto_no_eligible_material": ("模板未找到符合条件的可用素材", "检查同语言素材、上线时间、历史占用及模板筛选阈值"),
    "x_post_schedule_partial_capacity": ("配置账号未形成发布队列，具体预检限制需核实", "核对当时的账号授权、历史任务占用、语言匹配和内容容量；未入队不代表平台发布失败"),
    "x_historical_outcome_hold": ("历史发布结果待确认，阻止该账号建立新队列", "先核对已有发布账本，不重新发布历史任务"),
    "x_post_schedule_material_preflight_shortage": ("可通过预检的素材不足", "检查候选素材、下载和媒体校验记录"),
    "x_post_schedule_drama_shortage": ("可用于配置账号的短剧不足", "补充同语言可用短剧并检查未完成短剧绑定"),
    "x_post_premium_relay_unavailable": ("缺少同语言可用 Premium 中继账号", "检查同语言 Premium 账号资格和授权"),
    "x_long_video_requires_premium": ("长视频缺少可用 Premium 发布能力", "核查目标账号及同语言中继账号的会员资格"),
    "x_post_account_locked": ("X 账号临时锁定", "登录对应 X 账号解锁后核对历史结果"),
    "x_account_not_publishable": ("账号未通过发布资格检查", "检查授权状态、发布开关与账号身份"),
    "x_token_invalid": ("账号授权不可用", "重新授权对应账号后再评估补发"),
    "media_download_failed": ("素材下载失败", "检查源文件可访问性及媒体下载服务"),
    "invalid_media_dimensions": ("视频尺寸未通过校验", "检查媒体修复结果及视频尺寸"),
    "invalid_media_codec": ("视频编码未通过校验", "检查媒体修复结果及视频编码"),
    "unknown_outcome": ("上游发布结果尚未确认", "先只读核对 X 平台与发布台账，避免重复发布"),
    "relay_pending": ("中继原帖已发布，目标账号转发尚未确认", "核对目标 Repost 状态及中继台账"),
    "schedule_not_created": ("计划时点没有对应运行记录", "检查定时器、执行门禁与该时点日志"),
    "random_plan_not_created": ("随机日计划未生成；应发数量来自已保存的排期配置审计", "检查排期服务与执行门禁；保留原有停用状态，不自动补发"),
    "task_not_created": ("冻结计划中的账号未生成执行任务", "检查任务创建阶段及账号预检日志"),
    "execution_pending": ("任务仍未完成", "检查当前队列、媒体准备与执行服务状态"),
    "publish_failed": ("发布未完成，需核对具体错误", "检查对应批次和发布日志"),
}


def _rows(db, table, fields=None):
    columns = [r[1] for r in db.execute('PRAGMA table_info("%s")' % table)]
    if not columns:
        return []
    names = [n for n in (fields or columns) if n in columns]
    return [dict(r) for r in db.execute('SELECT %s FROM "%s"' % (','.join('"%s"' % n for n in names), table))]


def _accounts(value):
    return list(dict.fromkeys(str(x) for x in json_value(value, []) if str(x)))


def _day(value):
    parsed = parse_time(value)
    return parsed.astimezone(BJ).date().isoformat() if parsed else ""


def _slot(day, time):
    try:
        return datetime.fromisoformat(day + "T" + time).replace(tzinfo=BJ).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _row(source):
    return {"source": source, "label": LABELS[source], "form": "直接发布／目标转发" if source.endswith("_pool") else "直接发布",
            "expected": 0, "published": 0, "late": 0, "pending": 0, "unknown": 0, "failed": 0, "blocked": 0, "policy_skipped": 0,
            "reasons": [], "warnings": [], "form_counts": {}, "unqueued": 0}


def _reason(row, code, count=1, confidence="confirmed", outcome=None):
    if count <= 0:
        return
    text, suggestion = ERRORS.get(code, ("发布未完成，需核对批次错误记录", "检查对应批次的账号、媒体和平台返回记录"))
    text = REASONS.get(code, text)
    for item in row["reasons"]:
        if item["code"] == code and item["confidence"] == confidence and item.get('outcome') == outcome:
            item["count"] += count
            return
    item = {"code": code, "reason": text, "suggestion": suggestion, "count": count, "confidence": confidence}
    if outcome is not None:
        item['outcome'] = outcome
    row["reasons"].append(item)


def _delivery(queue, log, relay):
    form = "目标转发" if queue.get("delivery_mode") == "premium_relay_repost" or relay else "直接发布"
    if log.get("unknown_outcome") or relay.get("unknown_outcome"):
        return "unknown", None, form, "unknown_outcome"
    if log.get("status") == "published":
        if form == "目标转发":
            if relay.get("status") == "reposted" and relay.get("source_post_id"):
                stamp = parse_time(relay.get("reposted_at"))
                if stamp:
                    return "published", stamp, form, ""
        elif log.get("x_post_id") and parse_time(log.get("published_at")):
            return "published", parse_time(log["published_at"]), form, ""
        return "unknown", None, form, "unknown_outcome"
    if log.get("status") in {"post_creating", "repost_creating", "needs_review", "unknown_outcome"} or queue.get("status") == "needs_review":
        return "unknown", None, form, "unknown_outcome"
    if queue.get("status") in {"cancelled", "canceled"} or log.get("error_code") == "x_ordinary_lane_retired":
        return "policy_skipped", None, form, "plan_cancelled"
    if log.get("status") == "failed" or queue.get("status") in {"failed", "stopped", "cancelled"} or relay.get("status") == "failed":
        return "failed", None, form, relay.get("error_code") or log.get("error_code") or "publish_failed"
    code = "relay_pending" if relay.get("source_post_id") or log.get("status") == "source_published" else "execution_pending"
    return "pending", None, form, code


def _record(row, outcome, window, seen=None, counted_expected=True):
    state, stamp, form, code = outcome[:4]
    if seen is not None and len(outcome) > 4:
        identity = outcome[4]
        if identity in seen:
            if counted_expected and row['expected'] is not None:
                row['expected'] = max(0, row['expected'] - 1)
            if counted_expected and 'known_expected' in row:
                row['known_expected'] = max(0, row['known_expected'] - 1)
            row['warnings'].append('重复发布证据按 Post／队列身份只计一次。')
            return
        seen.add(identity)
    if state == "published":
        if stamp and stamp < window.end:
            row["published"] += 1
            row["form_counts"][form] = row["form_counts"].get(form, 0) + 1
        elif in_window(stamp, window.end, window.cutoff):
            row["late"] += 1
        else:
            row["pending"] += 1
            _reason(row, "execution_pending", outcome='pending')
        return
    row[state] += 1
    _reason(row, code or "publish_failed", outcome=state)


def _best(outcomes):
    published = [x for x in outcomes if x[0] == "published"]
    if published:
        return min(published, key=lambda x: x[1])
    for state in ("unknown", "pending", "blocked", "failed", "policy_skipped"):
        for value in outcomes:
            if value[0] == state:
                return value
    return "pending", None, "直接发布", "execution_pending"


def _missing(row, run, count, account=None, logs_by_id=None):
    if count <= 0:
        return
    code = run.get("error_code") or ""
    row["unqueued"] += count
    message = str(run.get("error_message") or "")
    if run.get('status') in {'cancelled', 'canceled'}:
        row['policy_skipped'] += count
        row['unqueued'] -= count
        _reason(row, 'plan_cancelled', count, outcome='policy_skipped')
        return
    if account is not None and f"账号{account}授权或发布开关不可用" in message:
        row["policy_skipped"] += count
        row['unqueued'] -= count
        _reason(row, "x_account_not_publishable", count, outcome='policy_skipped')
        return
    if run.get('status') == 'failed_preflight' and code in ACCOUNT_PRECHECK_CODES:
        row['policy_skipped'] += count
        row['unqueued'] -= count
        _reason(row, code, count, outcome='policy_skipped')
        return
    if account is not None:
        for log_id in re.findall(r"日志(\d+)", message):
            log = (logs_by_id or {}).get(int(log_id), {})
            if str(log.get("account_id")) == str(account) and log.get("unknown_outcome"):
                row["blocked"] += count
                _reason(row, "x_historical_outcome_hold", count, outcome='blocked')
                return
    if run.get("status") in {"failed_preflight", "failed", "stopped", "completed_with_errors"}:
        row["blocked"] += count
        _reason(row, code or "publish_failed", count, outcome='blocked')
    elif run.get("status") == "completed":
        row["blocked"] += count
        _reason(row, "x_post_schedule_partial_capacity", count, confidence="unknown", outcome='blocked')
    else:
        row["pending"] += count
        _reason(row, "task_not_created" if run else "schedule_not_created", count, outcome='pending')


def _root_ids(db):
    parents = {}
    for table in ("x_post_schedule_codefix_compensation_audit", "x_post_schedule_drama_scope_compensation_audit"):
        for item in _rows(db, table, ["original_schedule_run_id", "compensation_schedule_run_id"]):
            parents[item["compensation_schedule_run_id"]] = item["original_schedule_run_id"]
    for item in _rows(db, "x_post_operator_gap_recovery_audit", ["identity", "evidence_json"]):
        evidence = json_value(item.get("evidence_json"), {})
        if evidence.get("child_run_id") and item.get("identity"):
            parents[evidence["child_run_id"]] = item["identity"]
    def root(value):
        seen = set()
        while value in parents and value not in seen:
            seen.add(value)
            value = parents[value]
        return value
    return root


def _pool_plans(db, window, runs, row_by_source):
    plans = {}
    missing_quotas = {}
    available_sources = set()
    _, target_plans = load_target_plans(db, 'x:pool', window.date, numeric_id=False)
    target_sources = {source for source, _ in target_plans}
    for (source, _), plan in target_plans.items():
        if source not in {'material', 'drama'}:
            continue
        available_sources.add(source)
        if plan['error']:
            row_by_source[source + '_pool']['expected'] = None
            row_by_source[source + '_pool']['warnings'].append(plan['error'])
        for slot in plan['slots']:
            key = (source, slot['due'].astimezone(BJ).strftime('%H:%M'))
            accounts = plans.setdefault(key, [])
            if slot['account_id'] not in accounts:
                accounts.append(slot['account_id'])
    for plan in _rows(db, "x_post_schedule_random_plan", ["source_type", "run_date", "account_ids_json", "publish_times_json"]):
        if plan.get("run_date") != window.date:
            continue
        source = plan.get("source_type")
        if source not in {"material", "drama"}:
            continue
        if source in target_sources:
            continue
        available_sources.add(source)
        for time in json_value(plan.get("publish_times_json"), []):
            plans[(source, time)] = _accounts(plan.get("account_ids_json"))

    # New deployments retain config snapshots. Historical fixed settings are only
    # usable when an audit interval covers the slot; current config is not history.
    audits = _rows(db, "x_post_schedule_config_audit", ["source_type", "config_version", "snapshot_json", "created_at"])
    for source in ("material", "drama"):
        if source in target_sources:
            continue
        ordered = sorted([a for a in audits if a.get("source_type") == source and parse_time(a.get("created_at"))], key=lambda a: parse_time(a["created_at"]))
        audit_covers_day = bool(ordered and parse_time(ordered[0]["created_at"]) <= window.start)
        missing_random = False
        for index, audit in enumerate(ordered):
            config = json_value(audit.get("snapshot_json"), {})
            began = parse_time(audit["created_at"])
            until = parse_time(ordered[index + 1]["created_at"]) if index + 1 < len(ordered) else window.cutoff
            if config.get("enabled") and config.get("schedule_mode") == "random" and began < window.end and until > window.start and source not in available_sources:
                missing_random = True
            if not config.get("enabled") or config.get("schedule_mode", "fixed") != "fixed":
                continue
            for time in json_value(config.get("publish_times_json"), []):
                scheduled = _slot(window.date, time)
                if scheduled and began <= scheduled < until:
                    plans[(source, time)] = _accounts(config.get("account_ids_json"))
        if audit_covers_day and missing_random:
            # Random slot timestamps can be absent while the complete-day quota
            # remains provable. Never use today's mutable config as history.
            prior = [a for a in ordered if parse_time(a["created_at"]) <= window.start]
            config = json_value(prior[-1].get("snapshot_json"), {}) if prior else {}
            effective = config.get("random_effective_date", window.date)
            accounts = _accounts(config.get("account_ids_json"))
            count = config.get("random_daily_count")
            stable = all(
                parse_time(a["created_at"]) >= window.end
                or (json_value(a.get("snapshot_json"), {}).get("enabled")
                    and json_value(a.get("snapshot_json"), {}).get("schedule_mode") == "random"
                    and json_value(a.get("snapshot_json"), {}).get("random_effective_date", "") > window.date)
                for a in ordered if parse_time(a["created_at"]) > window.start)
            observed = [r for r in runs.values() if r.get("run_date") == window.date and r.get("source_type") == source]
            matches = all(r.get("schedule_mode") == "random" and _accounts(r.get("account_ids_json")) == accounts for r in observed)
            if (config.get("enabled") and config.get("schedule_mode") == "random"
                    and isinstance(effective, str) and effective <= window.date
                    and type(count) is int and 1 <= count <= 24 and accounts
                    and stable and matches and len(observed) <= count):
                missing_quotas[source] = (count - len(observed)) * len(accounts)
                available_sources.add(source)
                row_by_source[source + "_pool"]["warnings"].append(
                    "随机时点尚未生成；应发按覆盖整日的配置审计计算（%s 个账号 × %s 批），不推测发布时间。" % (len(accounts), count))
        if audit_covers_day and not missing_random:
            available_sources.add(source)

    for run in runs.values():
        if run.get("run_date") == window.date and run.get("source_type") in {"material", "drama"}:
            key = (run["source_type"], run.get("publish_time", ""))
            accounts = plans.setdefault(key, [])
            accounts.extend(a for a in _accounts(run.get('account_ids_json')) if a not in accounts)
    for source in ("material", "drama"):
        if source not in available_sources:
            row = row_by_source[source + "_pool"]
            row["expected"] = None
            row["warnings"].append("缺少覆盖昨日的冻结排期或配置审计；仅统计已记录任务，原计划总数待核对")
    return plans, missing_quotas


def _shared_outcome(outcome, context, source_key, window):
    if outcome[0] in {'published', 'unknown', 'policy_skipped'}:
        return outcome
    override = daily_override(context, source_key, window.cutoff)
    if override and override[1] in {'failure_reason_unrecorded', 'canonical_execution_failed'} and outcome[0] == 'failed' and outcome[3]:
        return outcome
    return (override[0], None, outcome[2], override[1]) + outcome[4:] if override else outcome


def _collect_primary(db, window, output, row_by_source, context=None, seen=None, lane='ordinary'):
    context = context or {}
    if not list(db.execute('PRAGMA table_info(x_post_queue)')):
        raise sqlite3.OperationalError("missing X target ledger")
    root = _root_ids(db)
    all_runs = {r["id"]: r for r in _rows(db, "x_post_schedule_run", ["id", "source_type", "run_date", "publish_time", "account_ids_json", "status", "error_code", "error_message", "schedule_mode"])}
    runs = {key: r for key, r in all_runs.items() if root(key) == key}
    manuals = {r["id"]: r for r in _rows(db, "x_post_manual_run", ["id", "trigger_source", "run_date", "created_at", "publish_mode", "scheduled_at", "account_ids_json", "expected_count", "status", "error_code"])}
    logs = {r["queue_id"]: r for r in _rows(db, "x_post_publish_log", ["id", "queue_id", "account_id", "status", "x_post_id", "published_at", "unknown_outcome", "error_code"])}
    logs_by_id = {r["id"]: r for r in logs.values()}
    relays = {r["queue_id"]: r for r in _rows(db, "x_post_repost_ledger", ["queue_id", "status", "source_post_id", "reposted_at", "unknown_outcome", "error_code"])}
    queues = _rows(db, "x_post_queue", ["id", "account_id", "run_date", "source_type", "status", "delivery_mode", "schedule_run_id", "manual_run_id", "run_id", "catchup_run_id"])
    by_schedule, by_manual, by_daily, by_catchup = (defaultdict(list) for _ in range(4))
    queue_outcomes, counted_prior = {}, set()
    for queue in queues:
        outcome = _shared_outcome(_delivery(queue, logs.get(queue["id"], {}), relays.get(queue["id"], {})), context, 'x:queue:' + str(queue['id']), window)
        log, relay = logs.get(queue['id'], {}), relays.get(queue['id'], {})
        identity = ('queue', lane, queue['id'])
        if outcome[0] == 'published':
            identity = (('repost', str(relay.get('source_post_id')), str(queue['account_id']))
                        if outcome[2] == '目标转发' else ('post', str(log.get('x_post_id'))))
        outcome += (identity,)
        queue_outcomes[queue["id"]] = outcome
        manual = manuals.get(queue.get("manual_run_id"), {})
        plan_date = queue.get("run_date", "")
        if manual:
            plan_date = _manual_date(manual)
        if queue.get("schedule_run_id"):
            parent = root(queue["schedule_run_id"])
            plan_date = all_runs.get(parent, {}).get("run_date", plan_date)
            by_schedule[parent].append(queue)
        elif queue.get("manual_run_id"):
            by_manual[queue["manual_run_id"]].append(queue)
        elif queue.get("catchup_run_id"):
            by_catchup[queue["catchup_run_id"]].append(queue)
        elif queue.get("run_id"):
            by_daily[queue["run_id"]].append(queue)
        elif plan_date == window.date:
            row = row_by_source.setdefault("unclassified", _row("unclassified"))
            row["expected"] = None
            _record(row, outcome, window, seen)
        if plan_date and plan_date < window.date and outcome[0] == "published" and in_window(outcome[1], window.start, window.end):
            if seen is None or identity not in seen:
                output["prior_completed"] += 1
                if seen is not None:
                    seen.add(identity)
            counted_prior.add(queue["id"])

    plans, missing_quotas = _pool_plans(db, window, runs, row_by_source)
    cancellations = {(r['run_id'], str(r['account_id'])) for r in _rows(db, 'x_post_unqueued_cancellation')
                     if parse_time(r.get('created_at')) and parse_time(r['created_at']) < window.cutoff}
    for source, count in missing_quotas.items():
        row = row_by_source[source + "_pool"]
        row["expected"] += count
        row["pending"] += count
        row['unqueued'] += count
        _reason(row, "random_plan_not_created", count, outcome='pending')
        output["evidence"].setdefault("unmaterialized_random_targets", {})[source] = count
    by_slot = defaultdict(list)
    for run in runs.values():
        if run.get('run_date') == window.date:
            by_slot[(run['source_type'], run.get('publish_time', ''))].append(run)
    for (source, time), accounts in plans.items():
        row = row_by_source[source + "_pool"]
        if row["expected"] is not None:
            row["expected"] += len(accounts)
        slot_runs = by_slot.get((source, time), [])
        by_account = defaultdict(list)
        for run in slot_runs:
            for queue in by_schedule.get(run.get("id"), []):
                by_account[str(queue["account_id"])].append(queue_outcomes[queue["id"]])
        for account in accounts:
            if by_account.get(account):
                _record(row, _best(by_account[account]), window, seen)
            else:
                run = next((r for r in slot_runs if account in _accounts(r.get('account_ids_json'))), {})
                missing_run = dict(run, status='cancelled') if (run.get('id'), str(account)) in cancellations else run
                _missing(row, missing_run, 1, account=account, logs_by_id=logs_by_id)
        extra = set(by_account) - set(accounts)
        if extra:
            row["warnings"].append("存在冻结计划以外的目标账号，请核对补偿批次")
            for account in extra:
                _record(row, _best(by_account[account]), window, seen, counted_expected=False)

    for run in manuals.values():
        if run.get("trigger_source", "manual") != "manual" or _manual_date(run) != window.date:
            continue
        source = "manual_scheduled" if run.get("publish_mode") == "scheduled" else "manual_immediate"
        row = row_by_source[source]
        accounts = _accounts(run.get("account_ids_json"))
        row["expected"] += len(accounts) or int(run.get("expected_count") or 0)
        rows = by_manual.get(run["id"], [])
        for queue in rows:
            _record(row, queue_outcomes[queue["id"]], window, seen)
        _missing(row, run, max(0, (len(accounts) or int(run.get("expected_count") or 0)) - len(rows)))

    for table, source, grouped in (("x_post_daily_run", "legacy_daily", by_daily), ("x_post_catchup_run", "catchup", by_catchup)):
        for run in _rows(db, table, ["id", "run_date", "expected_count", "account_ids_json", "status", "error_code"]):
            if run.get("run_date") != window.date:
                continue
            row = row_by_source.setdefault(source, _row(source))
            expected = len(_accounts(run.get("account_ids_json"))) or int(run.get("expected_count") or 0)
            row["expected"] += expected
            rows = grouped.get(run["id"], [])
            for queue in rows:
                _record(row, queue_outcomes[queue["id"]], window, seen)
            _missing(row, run, max(0, expected - len(rows)))
    output["evidence"]["x_schedule_run_ids"] = sorted(r["id"] for r in runs.values() if r.get("run_date") == window.date)
    output["evidence"]["x_manual_run_ids"] = sorted(r["id"] for r in manuals.values() if _manual_date(r) == window.date)
    return queue_outcomes, counted_prior


def _manual_date(run):
    if run.get("publish_mode") == "scheduled":
        return _day(run.get("scheduled_at"))
    return _day(run.get("created_at")) or run.get("run_date", "")


def _target_account(run, tasks=()):
    """The new run key freezes one account even before its task exists."""
    if run.get('trigger_type') == 'manual':
        return None
    match = re.search(r':target_midnight_v1:[^:]+:\d{4}-\d{2}-\d{2}:([^:]+):\d+$', str(run.get('run_key') or ''))
    if run.get('target_account_id'):
        return str(run['target_account_id'])
    if match:
        return match.group(1)
    if run.get('schedule_policy') == POLICY:
        accounts = {str(t['account_id']) for t in tasks}
        return next(iter(accounts)) if len(accounts) == 1 else ''
    return None


def _frozen_run_accounts(run, config):
    if run.get('trigger_type') == 'manual':
        snapshot = json_value(run.get('blacklist_snapshot_json'), {})
        # The publisher freezes the selected subset before creating tasks.
        # A selected account with no task still belongs to this batch.
        if isinstance(snapshot, dict):
            for key in ('candidate_pool', 'hit_material_publish', 'hit_drama_publish'):
                batch = snapshot.get(key)
                if isinstance(batch, dict) and 'account_ids' in batch:
                    return _accounts(batch['account_ids'])
    return _accounts(config.get('account_ids'))


def _auto_plans(db, window, runs, versions, row, tasks_by_run=None):
    plans = {}
    tasks_by_run = tasks_by_run or {}
    activation, frozen = load_target_plans(db, 'x:auto', window.date)
    target_templates = {template for template, _ in frozen}
    for (template, _), plan in frozen.items():
        if plan['error']:
            row['expected'] = None
            row['warnings'].append(plan['error'])
        for slot in plan['slots']:
            plans[('target', template, slot['due'], slot['account_id'])] = ({}, [slot['account_id']])
    for run in runs.values():
        if run.get("shanghai_date") == window.date:
            # Grouped midnight runs share one run ID across the accounts in
            # an ordinal. Each account keeps its own time in both snapshots.
            snapshot = json_value(run.get('blacklist_snapshot_json'), {}) or {}
            batch = snapshot.get('target_random') if isinstance(snapshot, dict) else None
            if (run.get('trigger_type') == 'auto' and run.get('schedule_policy') == POLICY
                    and isinstance(batch, dict) and 'account_times' in batch):
                template = run['template_id']
                target_templates.add(template)
                day_plan = frozen.get((template, window.date), {})
                times = batch['account_times']
                slots = {s['account_id']: s['due'] for s in day_plan.get('slots', [])
                         if s['ordinal'] == batch.get('ordinal')}
                keys = [('target', template, due, account) for account, due in slots.items()]
                if (slots and isinstance(times, dict) and day_plan['version'] == run['template_version']
                        and slots == {k: parse_time(v) for k, v in times.items()}
                        and all(key in plans and not plans[key][0] for key in keys)):
                    for key in keys:
                        del plans[key]
                    plans[('batch', run['id'])] = (run, list(slots))
                else:
                    row['expected'] = None
                    row['warnings'].append('账号随机批次与冻结日计划不一致，原计划总数待核对。')
                    plans[('unknown-target', run['id'])] = (run, [])
                continue
            target = _target_account(run, tasks_by_run.get(run['id'], []))
            if target is not None:
                target_templates.add(run['template_id'])
                if not target:
                    row['expected'] = None
                    row['warnings'].append('账号随机运行缺少目标账号，未按整个模板放大数量。')
                    plans[('unknown-target', run['id'])] = (run, [])
                else:
                    due = parse_time(run.get('scheduled_at_utc')) or _slot(window.date, run.get('publish_time'))
                    plans[('target', run['template_id'], due, target)] = (run, [target])
                continue
            config = versions.get((run["template_id"], run["template_version"]))
            if config is None:
                row["expected"] = None
                row["warnings"].append("X Auto 批次缺少冻结模板版本，原计划总数待核对")
                config = {}
            plans[(run["template_id"], run.get("publish_time"), run.get("trigger_type", "auto"), run.get("id") if run.get("trigger_type") == "manual" else None)] = (run, _frozen_run_accounts(run, config))
    events = _rows(db, "x_auto_event", ["event_type", "details_json", "created_at"])
    history = defaultdict(list)
    for event in events:
        if event.get("event_type", "").startswith("template_") and parse_time(event.get("created_at")):
            detail = json_value(event.get("details_json"), {})
            if detail.get("template_id"):
                history[detail["template_id"]].append((parse_time(event["created_at"]), event["event_type"], detail))
    templates = _rows(db, "x_auto_template", ["id", "enabled", "created_at"])
    for template in templates:
        if (template['id'], window.date) in frozen:
            continue
        if not history.get(template["id"]) and (not parse_time(template.get("created_at")) or parse_time(template["created_at"]) < window.end):
            row["expected"] = None
            row["warnings"].append("X Auto 缺少模板启停历史，不能排除未建运行的计划时点")
    random_plans = {(r["template_id"], r["template_version"]): json_value(r.get("publish_times_json"), []) for r in _rows(db, "x_auto_random_plan", ["template_id", "template_version", "shanghai_date", "publish_times_json"]) if r.get("shanghai_date") == window.date}
    for template_id, events in history.items():
        events.sort(key=lambda item: item[0])
        for index, (began, kind, detail) in enumerate(events):
            if kind != "template_enabled":
                continue
            until = events[index + 1][0] if index + 1 < len(events) else window.cutoff
            version = detail.get("version")
            config = versions.get((template_id, version), {})
            schedule = config.get("schedule", {})
            if (template_id, window.date) in frozen:
                continue
            if schedule.get('mode') != 'fixed' and (window.date >= activation or template_id in target_templates):
                if began <= window.start < until:
                    row['expected'] = None
                    row['warnings'].append('账号随机日计划缺失，原计划总数待核对。')
                continue
            times = schedule.get("times", []) if schedule.get("mode") == "fixed" else random_plans.get((template_id, version))
            if times is None and began < window.end and until > window.start:
                row["expected"] = None
                row["warnings"].append("X Auto 随机计划缺失，原计划总数待核对")
                row.setdefault('unresolved_plans', []).append({
                    'template_id': template_id, 'version': version,
                    'enabled_at': began.isoformat(), 'until': until.isoformat(),
                    'reason': 'random_plan_missing'})
            for time in times or []:
                stamp = _slot(window.date, time)
                if stamp and began <= stamp < until:
                    key = (template_id, time, "auto", None)
                    plans.setdefault(key, ({}, _accounts(config.get("account_ids"))))
    return plans


def _collect_auto(db, window, output, row, queue_outcomes, counted_prior, context=None, seen=None, lane='ordinary'):
    context = context or {}
    if not list(db.execute('PRAGMA table_info(x_auto_run)')):
        raise sqlite3.OperationalError("missing X Auto run ledger")
    runs = {r["id"]: r for r in _rows(db, "x_auto_run", ["id", "template_id", "template_version", "trigger_type", "shanghai_date", "publish_time", "status", "error_code", "run_key", "schedule_policy", "scheduled_at_utc", "target_account_id", "blacklist_snapshot_json"])}
    versions = {(r["template_id"], r["version"]): json_value(r.get("config_json"), {}) for r in _rows(db, "x_auto_template_version", ["template_id", "version", "config_json"])}
    tasks_by_run = defaultdict(list)
    for task in _rows(db, "x_auto_task", ["id", "run_id", "account_id", "status", "execution_run_id", "execution_queue_id", "execution_log_id", "publish_id", "published_at_utc", "unknown_outcome", "error_code", "publish_attempt_count", "finished_at_utc"]):
        tasks_by_run[task["run_id"]].append(task)
    def native_outcome(task):
        queue_id = task.get("execution_queue_id")
        if queue_id in queue_outcomes:
            return queue_outcomes[queue_id]
        if task.get("unknown_outcome") or task.get("status") in {"needs_review", "unknown_outcome", "publishing"}:
            return "unknown", None, "直接发布", "unknown_outcome"
        if task.get("status") == "published" and task.get("publish_id") and parse_time(task.get("published_at_utc")):
            return "published", parse_time(task["published_at_utc"]), "直接发布", ""
        if task.get('status') in {'no_candidate', 'cancelled', 'canceled', 'skipped'}:
            finished = parse_time(task.get('finished_at_utc'))
            if finished is not None and finished >= window.cutoff:
                return 'pending', None, '直接发布', 'execution_pending'
            return 'policy_skipped', None, '直接发布', task.get('error_code') or 'source_closed'
        if (task.get('status') == 'failed' and task.get('error_code') in ACCOUNT_PRECHECK_CODES
                and 'publish_attempt_count' in task and not task.get('publish_attempt_count')
                and not any(task.get(k) for k in ('execution_run_id', 'execution_queue_id', 'execution_log_id', 'publish_id', 'unknown_outcome'))):
            finished = parse_time(task.get('finished_at_utc'))
            if finished is not None and finished >= window.cutoff:
                return 'pending', None, '直接发布', 'execution_pending'
            return 'policy_skipped', None, '直接发布', task['error_code']
        if task.get("status") == "failed":
            return "failed", None, "直接发布", task.get("error_code") or "publish_failed"
        return "pending", None, "直接发布", "execution_pending"
    def outcome(task):
        result = _shared_outcome(native_outcome(task), context, 'x:auto:' + str(task['id']), window)
        if len(result) > 4:
            return result
        identity = ('post', str(task['publish_id'])) if result[0] == 'published' else ('task', lane, task['id'])
        return result + (identity,)
    for run_id, tasks in tasks_by_run.items():
        if runs.get(run_id, {}).get("shanghai_date", "") < window.date:
            for task in tasks:
                result = outcome(task)
                if result[0] == "published" and in_window(result[1], window.start, window.end) and task.get("execution_queue_id") not in counted_prior:
                    if seen is None or result[4] not in seen:
                        output["prior_completed"] += 1
                        if seen is not None:
                            seen.add(result[4])
    plans = _auto_plans(db, window, runs, versions, row, tasks_by_run)
    row['known_expected'] = 0
    for run, accounts in plans.values():
        tasks = {str(t["account_id"]): t for t in tasks_by_run.get(run.get("id"), [])}
        row['known_expected'] += len(accounts)
        if row["expected"] is not None:
            row["expected"] += len(accounts)
        for account in accounts:
            if account in tasks:
                _record(row, outcome(tasks[account]), window, seen)
            else:
                _missing(row, run, 1)
        for account in set(tasks) - set(accounts):
            _record(row, outcome(tasks[account]), window, seen, counted_expected=False)
            row["warnings"].append("执行账号不在可读取的冻结模板中，请核对计划记录")
    output["evidence"]["x_auto_run_ids"] = sorted(r["id"] for r in runs.values() if r.get("shanghai_date") == window.date)


def _collect_lane(paths, window, seen, lane):
    output = {"channel": "X", "rows": [], "prior_completed": 0, "warnings": [], "evidence": {}}
    context = paths.get('_accounting') or load_dispatch(paths, window.cutoff)
    row_by_source = {source: _row(source) for source in ("material_pool", "drama_pool", "auto_template", "manual_immediate", "manual_scheduled")}
    queue_outcomes, counted_prior = {}, set()
    try:
        with read_db(paths["x"]) as db:
            queue_outcomes, counted_prior = _collect_primary(db, window, output, row_by_source, context, seen, lane)
    except (OSError, sqlite3.Error, KeyError) as exc:
        output["warnings"].append("X 主发布台账读取失败：" + type(exc).__name__)
        for source in ("material_pool", "drama_pool", "manual_immediate", "manual_scheduled"):
            row_by_source[source]["expected"] = None
            row_by_source[source]["data_available"] = False
    try:
        with read_db(paths["x_auto"]) as db:
            _collect_auto(db, window, output, row_by_source["auto_template"], queue_outcomes, counted_prior, context, seen, lane)
    except (OSError, sqlite3.Error, KeyError) as exc:
        row_by_source["auto_template"]["expected"] = None
        row_by_source["auto_template"]["data_available"] = False
        row_by_source["auto_template"]["warnings"].append("X Auto 台账读取失败：" + type(exc).__name__)
    for row in row_by_source.values():
        row["warnings"] = list(dict.fromkeys(row["warnings"]))
        row["reasons"].sort(key=lambda item: (-item["count"], item["code"]))
    output["rows"] = list(row_by_source.values())
    return output


def collect(paths: dict, window) -> dict:
    """Count both publishing lanes, keeping native bridge and Post identities."""
    seen = set()
    output = _collect_lane(paths, window, seen, 'ordinary')
    if paths.get('x_tag') or paths.get('x_tag_auto'):
        profile_paths = dict(paths, x=paths.get('x_tag'), x_auto=paths.get('x_tag_auto'))
        profile = _collect_lane(profile_paths, window, seen, 'profile')
        for row in profile['rows']:
            row['source'] = 'profile_' + row['source']
            row['label'] = '画像·' + row['label']
        output['rows'].extend(profile['rows'])
        output['prior_completed'] += profile['prior_completed']
        output['warnings'].extend('画像：' + w for w in profile['warnings'])
        output['evidence']['profile'] = profile['evidence']
    from .x_cost import collect_cost
    output["cost"] = collect_cost(paths, window.start, window.end)
    from .effective import apply
    return apply(output)
