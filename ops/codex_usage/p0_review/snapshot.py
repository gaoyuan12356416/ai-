"""Read the CPU's ledgers and anonymous turn counters. No model calls or business writes."""

import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from collections import Counter
from readtag import classify

# The parent tree includes the exact meter used to produce the saved baseline.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import codex_project_usage as u
from features.codex_meter import LEDGERS, digest, DATA

KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens")
BJT = dt.timezone(dt.timedelta(hours=8))


def numbers(row):
    return [int(row.get(k) or 0) for k in KEYS]


def reverse_lines(path):
    with path.open("rb") as f:
        pos = f.seek(0, os.SEEK_END)
        tail = b""
        while pos:
            step = min(pos, 262144)
            pos -= step
            f.seek(pos)
            lines = (f.read(step) + tail).split(b"\n")
            tail = lines.pop(0)
            yield from reversed(lines)
        if tail:
            yield tail


def events(path, start, end, private, issues):
    # Read backwards until a cumulative total before the boundary is found.
    wanted = (
        b'"token_count"',
        b'"turn_context"',
        b'"task_started"',
        b'"task_complete"',
        b'"turn_aborted"',
        b'"context_compacted"',
        b'"compacted"',
        b'"error"',
        b'"function_call"',
        b'"custom_tool_call"',
        b'"mcp_tool_call_end"',
    )
    if private:
        wanted += (b'"function_call_output"', b'"custom_tool_call_output"', b'"developer"')
    for line in reverse_lines(path):
        if not any(x in line[:155] for x in wanted):
            continue
        try:
            row = json.loads(line)
            ms = int(u.instant(row["timestamp"]) * 1000)
            if ms >= end * 1000:
                continue
            p = row.get("payload") or {}
            tp = p.get("type") if isinstance(p, dict) else None
            # Codex stores turn_context at the top level, unlike task lifecycle events.
            if row.get("type") == "turn_context":
                tp = "turn_context"
            if ms < start * 1000:
                if tp == "token_count" and (p.get("info") or {}).get("total_token_usage"):
                    yield ms, "baseline", numbers(p["info"]["total_token_usage"])
                    return
                continue
            if tp == "token_count":
                info = p.get("info") or {}
                yield (
                    ms,
                    tp,
                    (
                        info.get("total_token_usage"),
                        info.get("last_token_usage"),
                        p.get("rate_limits") or {},
                    ),
                )
            elif tp in ("function_call", "custom_tool_call"):
                name = p.get("name")
                arg = p.get("arguments") or p.get("input") or ""
                if name == "wait" and tp == "function_call":
                    try:
                        params = json.loads(arg)
                        key = params.get("cell_id") or params.get("id") or params.get("session_id")
                        value = params.get("yield_time_ms") or params.get("timeout_ms")
                        wait = (
                            (digest(key) or "")[:10],
                            value if isinstance(value, (int, float)) else None,
                        )
                    except (ValueError, AttributeError, TypeError):
                        wait = None
                else:
                    wait = None
                text = str(arg).lower() if private and name == "exec" else ""
                yield (
                    ms,
                    "tool",
                    (
                        p.get("call_id"),
                        name if name in ("exec", "wait") else "other",
                        len(str(arg)),
                        wait,
                        classify(text) if text else None,
                        "promise.all" in text,
                        "promise.allsettled" in text,
                    ),
                )
            elif tp in ("function_call_output", "custom_tool_call_output"):
                val = str(p.get("output") or "")
                low = val.lower()
                yield (
                    ms,
                    "out",
                    (
                        p.get("call_id"),
                        len(val),
                        any(
                            w in low
                            for w in (
                                "still running",
                                "script running",
                                "running with",
                                "still in progress",
                            )
                        ),
                        any(w in low for w in ("timed out", "timeout", "error")),
                    ),
                )
            elif tp in ("task_started", "task_complete", "turn_aborted", "turn_context", "error"):
                yield ms, tp, {k: p.get(k) for k in ("model", "effort", "duration_ms")}
            elif tp == "context_compacted" or row.get("type") == "compacted":
                yield ms, "comp", None
            elif tp == "mcp_tool_call_end":
                yield ms, "mcp", None
            elif (
                p.get("role") == "developer"
                and b"yield_time_ms=10000" in line
                and b"Promise.allSettled" in line
                and "只读后台任务".encode() in line
            ):
                yield ms, "policy", None
        except (ValueError, KeyError, AttributeError, TypeError):
            issues["malformed"] += 1


def sessions(start, end, d):
    s = dict(events=[], turns=[], rates=[], watch=[], issues=Counter(), dups=0, negative=0, diff=0)
    sig = Counter()
    d.update(session=s, routes=[], tools=[], polls=[], read_signals={"kinds": [], "signals": sig})
    groups = u.session_map(start)
    with u.readonly(u.CODEX / "state_5.sqlite") as db:
        for key, filename, origin, cwd, model, eff in db.execute(
            "SELECT id,rollout_path,originator,cwd,model,reasoning_effort FROM threads WHERE updated_at>=? AND created_at<? ORDER BY id",
            (start, end),
        ):
            ref = digest(key)[:10]
            private = origin == "feishu_gaoyuan_pilot"
            restricted = "feishu-internal-records/empty" in (cwd or "")
            src = "other"
            if private:
                src = (
                    "chat"
                    if restricted
                    else {u.CHAT: "chat", u.ADS: "ads", u.DM: "dm"}.get(groups.get(key), "feishu")
                )
            try:
                path = Path(filename)
                if restricted:
                    with path.open("rb") as f:
                        if "只读任务难度分类器" in str(
                            json.loads(f.readline()).get("payload", {}).get("base_instructions")
                        ):
                            d["routes"].append(ref)
                stack = list(events(path, start, end, private, s["issues"]))
            except (OSError, ValueError, TypeError):
                s["issues"]["unreadable"] += 1
                continue
            turn = 0
            state = None
            total = [0] * 5
            pending = {}
            for ms, tp, p in reversed(stack):
                if tp == "baseline":
                    total = p
                    continue
                if tp == "out":
                    row, wait = pending.pop(p[0], (None, None))
                    if row is not None:
                        row[4:] = [ms, p[1]]
                    if wait is not None:
                        wait[4:] = p[2:]
                    continue
                if tp == "policy":
                    sig["policy_seen"] += 1
                    continue
                if tp == "task_started" or state is None:
                    turn += 1
                    state = [
                        ms,
                        ref,
                        src,
                        turn,
                        tp == "task_started",
                        None,
                        None,
                        0,
                        0,
                        0,
                        None,
                        model,
                        eff,
                        0,
                        None,
                    ]
                    s["turns"].append(state)
                if tp == "turn_context":
                    model = p.get("model") or model
                    eff = p.get("effort") or eff
                    state[11:13] = [model, eff]
                elif tp == "token_count":
                    cur, last, limits = p
                    if limits.get("limit_id") in (None, "codex"):
                        for wn in ("primary", "secondary"):
                            w = limits.get(wn) or {}
                            if "used_percent" in w:
                                s["rates"].append(
                                    [
                                        ms,
                                        ref,
                                        None,
                                        limits.get("plan_type"),
                                        w.get("window_minutes"),
                                        w.get("resets_at"),
                                        w.get("used_percent"),
                                        src,
                                    ]
                                )
                    if not cur:
                        continue
                    cur = numbers(cur)
                    last = numbers(last or {})
                    if cur[-1] == total[-1]:
                        s["dups"] += 1
                        continue
                    if cur[-1] < total[-1]:
                        s["negative"] += 1
                        diff = last
                    else:
                        diff = [max(0, a - b) for a, b in zip(cur, total)]
                    if diff != last:
                        s["diff"] += 1
                    if diff[-1]:
                        s["events"].append([ms, ref, src, turn, model, eff, *diff, last[-1], None])
                    total = cur
                elif tp in ("tool", "mcp"):
                    state[7] += 1
                    if not private or tp != "tool":
                        continue
                    cid, name, size, wait, tag, multi, settled = p
                    row = [ref, ms, name, size, None, None]
                    d["tools"].append(row)
                    if name == "exec":
                        sig["exec"] += 1
                        sig["promise_all"] += int(multi)
                        sig["allSettled"] += int(settled)
                    if tag:
                        d["read_signals"]["kinds"].append([ref, ms, tag])
                    if wait:
                        wait = [ref, ms, *wait, None, None]
                        d["polls"].append(wait)
                    pending[cid] = (row, wait)
                elif tp in ("task_complete", "turn_aborted"):
                    state[5:7] = [tp, ms]
                    state[10] = p.get("duration_ms")
                elif tp == "comp":
                    state[8] += 1
                elif tp == "error":
                    state[9] += 1
    try:
        watch = subprocess.check_output(
            [
                "journalctl",
                "-u",
                "codex-account-watch.service",
                "--since",
                "@" + str(start),
                "--until",
                "@" + str(end),
                "-o",
                "cat",
                "--no-pager",
            ],
            timeout=60,
        )
        for raw in watch.splitlines():
            if not raw.startswith(b"{"):
                continue
            try:
                r = json.loads(raw)
                usage = r.get("usage") or {}
                for w in usage.get("windows", []):
                    s["watch"].append(
                        [
                            r["at"],
                            None,
                            w["windowDurationMins"],
                            w["resetsAt"],
                            w["remainingPercent"],
                            usage.get("planType"),
                            None,
                        ]
                    )
            except (ValueError, KeyError, TypeError):
                s["issues"]["monitor_record"] += 1
    except (OSError, subprocess.SubprocessError):
        s["issues"]["monitor_missing"] += 1


def quality(start, end):
    counts = Counter(accepted=0, reworked=0, verified=0)
    points = []
    for path in (DATA / "mobo-ai-cut/days").glob("20*/slot-*.json"):
        try:
            row = json.loads(path.read_bytes())
            # Review and verification are separate event cohorts.
            if row.get("reviewed_at") and start <= u.instant(row["reviewed_at"]) < end:
                counts["accepted"] += 1
                counts["reworked"] += int(bool(row.get("previous_reviews")))
                if row.get("mark", {}).get("rubric"):
                    points.append(sum(row["mark"]["rubric"]))
            if row.get("verified_at") and start <= u.instant(row["verified_at"]) < end:
                counts["verified"] += 1
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            counts["missing"] += 1
    if not counts["accepted"] and not counts["verified"]:
        return {"missing": counts["missing"]}
    return dict(counts, score=sum(points) / len(points) if points else None, n_scores=len(points))


def collect(start, end):
    d = dict(
        start=start,
        end=end,
        report=u.Report(start, end).collect(),
        profiles={},
        ledger=[],
        batch_channels={},
        gaps=[],
    )
    try:
        sessions(start, end, d)
    except (sqlite3.Error, ValueError, OSError, TypeError, KeyError):
        d["gaps"].append("会话统计")
        if "session" not in d:
            raise
    for key in ("mobo", "tt", "ad", "story", "youtube"):
        try:
            with u.readonly(LEDGERS[key]) as c:
                for r in c.execute(
                    "SELECT recorded,stage,model,outcome,input_tokens,cached_input_tokens,output_tokens,reasoning_tokens,total_tokens,ref_hash FROM usage_event WHERE recorded>=? AND recorded<? ORDER BY recorded",
                    (start, end),
                ):
                    d["ledger"].append([key, *r[:-1], str(r[-1])[:10]])
        except (KeyError, OSError, sqlite3.Error):
            d["gaps"].append(key)
    for path in (DATA / "mobo-ai-cut/mobo-editor/receipts").glob("20*/*.json"):
        try:
            if not start - 3600 <= path.stat().st_mtime < end + 3600:
                continue
            rec = json.loads(path.read_bytes())
            if rec.get("thread"):
                d["profiles"][digest(rec["thread"])[:10]] = [
                    rec["stage"],
                    rec.get("input_profile", "previous"),
                    rec.get("evidence"),
                    int(rec["request"][:8], 16) % 20 == 0,
                ]
        except (OSError, KeyError, TypeError, ValueError):
            d["gaps"].append("剪辑回执")
    try:
        with u.readonly(DATA / "story-copy/captions.sqlite3") as c:
            for r in c.execute(
                """SELECT b.id,group_concat(distinct j.endpoint),b.calls,b.accepted,b.requested,b.input_tokens,b.output_tokens,count(j.batch)
              FROM batches b LEFT JOIN jobs j ON b.id=j.batch WHERE b.finished>=? AND b.finished<? AND b.calls>0 GROUP BY b.id""",
                (start, end),
            ):
                meta = list(r[1:7])
                if r[7] != r[4]:
                    meta[0] = None
                d["batch_channels"][digest(r[0])[:10]] = meta
    except (OSError, sqlite3.Error):
        d["gaps"].append("社媒批次")
    return d
