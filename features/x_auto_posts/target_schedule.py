"""Meta-compatible per-account random times, frozen once per Beijing day.

One ordinal remains one native batch so material reuse limits keep their scope.
Only the task time varies by account. Existing runs are never retimed.
"""
from bisect import bisect_left
from datetime import date, timedelta
import random
import re

from features import social_random_schedule as daily

ROLLOUT = "x_meta_random_v1"


def initialize(conn, *, now=None, effective_date=None):
    daily.ensure_schema(conn, now=now, effective_date=effective_date)
    tomorrow = (date.fromisoformat(daily.local_day(now)) + timedelta(days=1)).isoformat()
    conn.execute("INSERT OR IGNORE INTO social_random_policy(policy,effective_date) VALUES(?,?)",
                 (ROLLOUT, effective_date or tomorrow))


def effective_date(conn):
    row = conn.execute("SELECT effective_date FROM social_random_policy WHERE policy=?", (ROLLOUT,)).fetchone()
    return str(row[0]) if row else "9999-12-31"


def source_key(template_id):
    return f"x:auto:{template_id}"


def window(schedule):
    # Historical X configurations omitted both fields and used the whole day.
    start, end = str(schedule.get("start") or "00:00"), str(schedule.get("end") or "23:59")
    if any(not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t) for t in (start, end)) or start >= end:
        raise ValueError("随机发布时间范围无效")
    return start, end


def validate_window(schedule, count):
    start, end = window(schedule)
    lower, upper = (int(t[:2]) * 60 + int(t[3:]) for t in (start, end))
    first = lower + (lower % 60 == 0)
    if first + (int(count) - 1) * 60 > upper:
        raise ValueError("时间范围不足：同一频道两次发布至少间隔60分钟，并避开整点")
    return start, end


def account_times(config, account_id, day, version, template_id, count=None):
    """Same valid-combination sampler and target seed as Meta page_times."""
    schedule = config["schedule"]
    count = int(schedule["daily_count"] if count is None else count)
    start, end = validate_window(schedule, count)
    lower, upper = (int(t[:2]) * 60 + int(t[3:]) for t in (start, end))
    choices = [minute for minute in range(lower, upper + 1) if minute % 60]
    size = len(choices)
    next_index = [bisect_left(choices, minute + 60) for minute in choices]
    ways = [[0] * (count + 1) for _ in range(size + 1)]
    ways[size][0] = 1
    for index in range(size - 1, -1, -1):
        ways[index][0] = 1
        for remaining in range(1, count + 1):
            ways[index][remaining] = ways[index + 1][remaining] + ways[next_index[index]][remaining - 1]
    rng = random.Random(f"{daily.POLICY}:{template_id}:{version}:{day}:{account_id}")
    result, index, remaining = [], 0, count
    while remaining:
        take = ways[next_index[index]][remaining - 1]
        skip = ways[index + 1][remaining]
        if rng.randrange(take + skip) < take:
            minute = choices[index]
            result.append(f"{minute // 60:02d}:{minute % 60:02d}")
            index, remaining = next_index[index], remaining - 1
        else:
            index += 1
    return result


def ordinal_times(plan, ordinal):
    return {t["target_id"]: t["slots"][ordinal]["scheduled_at"]
            for t in plan["targets"] if ordinal < len(t["slots"])}


def frozen_slot(conn, template_id, version, day, ordinal):
    plan = daily.get_day_plan(conn, source_key(template_id), day)
    if (not plan or int(plan["config_version"]) != int(version) or isinstance(ordinal, bool)
            or not isinstance(ordinal, int) or not 0 <= ordinal < int(plan["config"]["schedule"]["daily_count"])):
        raise ValueError("target_random_plan_identity_mismatch")
    return {"ordinal": ordinal, "account_times": ordinal_times(plan, ordinal)}
