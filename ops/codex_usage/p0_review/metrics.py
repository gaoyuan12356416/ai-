"""Summarize a local CPU measurement. Bucket only matching plan, duration and reset."""

import collections as co
import datetime as dt
import math
import bisect


def stamp(x):
    return dt.datetime.fromtimestamp(x, tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def pct(n, q):
    return round(100 * n / q, 3) if q else None


def summarize(d):
    sess = d["session"]
    start = d["start"]
    end = d["end"]
    out = {"start": stamp(start), "end": stamp(end), "totals": d["report"], "quota": []}
    pts = co.defaultdict(list)
    for t, uid, a, plan, w, rt, u, p in sess["rates"]:
        if w and rt and isinstance(u, (float, int)) and start <= t / 1000 < end:
            pts[plan, w].append((rt, t / 1000, u, "turn"))
    for t, event, w, rt, left, plan, credits in sess["watch"]:
        if w and rt and isinstance(left, (float, int)) and start <= t < end:
            pts[plan, w].append((rt, t, 100 - left, "watch"))
    for (plan, w), rows in pts.items():
        groups = []
        for r in sorted(rows):
            if not groups or r[0] - groups[-1][0][0] > 10:
                groups.append([])
            groups[-1].append(r)
        for g in groups:
            g.sort(key=lambda x: x[1])
            vals = [v[2] for v in g]
            out["quota"].append(
                dict(
                    plan=plan,
                    mins=w,
                    reset=stamp(min(v[0] for v in g)),
                    start=stamp(g[0][1]),
                    end=stamp(g[-1][1]),
                    samples=len(g),
                    sources=dict(co.Counter(v[3] for v in g)),
                    first=vals[0],
                    last=vals[-1],
                    low=min(vals),
                    high=max(vals),
                    end_minus_start=round(vals[-1] - vals[0], 3) if len(g) > 1 else None,
                    down_over_1pp=sum(y + 1 < x for x, y in zip(vals, vals[1:])),
                    max_gap_min=round(max((b[1] - a[1] for a, b in zip(g, g[1:])), default=0) / 60, 1),
                )
            )
    out["time_coverage_note"] = (
        "读数取分段首末差。间隔和倒退另列。跨套餐不相加，不能把账号余额变化归因到某个项目。"
    )
    out["diagnostics"] = {k: sess[k] for k in ["dups", "negative", "diff", "issues"]}
    known = {"chat", "ads", "dm", "feishu"}
    routes = set(d["routes"])
    costs = co.defaultdict(lambda: co.Counter())
    turns = co.defaultdict(list)
    for r in sess["events"]:
        ms, uid, p, turn, m, eff, i, c, o, reason, t, *rest = r
        if uid in routes or p not in known:
            continue
        costs[uid, turn].update(
            dict(calls=1, raw=t, inputs=i, cached=c, uncached=i - c, output=o, reasoning=reason)
        )
    for r in sess["turns"]:
        ms, uid, p, turn, started, state, last, tk, comp, err, dur, *_ = r
        if uid not in routes and p in known:
            turns[uid].append((ms, turn, p, started, state, err, dur))
    tools = co.defaultdict(list)
    ps = {(uid, t): (cid, limit, running, err) for uid, t, cid, limit, running, err in d["polls"]}
    for uid, ms, k, args, fin, chars in d["tools"]:
        if uid not in turns:
            continue
        ix = bisect.bisect_right([t[0] for t in turns[uid]], ms) - 1
        if ix >= 0:
            tools[uid, turns[uid][ix][1]].append((ms, k, args, fin, chars))
    signals = d.get("read_signals", {})
    out["grouping"] = signals.get("signals", {})
    tags = {(k, t) for k, t, c in signals.get("kinds", [])}
    result = {}
    for name in ["all", "chat", "ads", "dm"]:
        cpu = co.Counter()
        ds = []
        finished = co.Counter()
        for uid, ts in turns.items():
            for ms, turn, p, started, state, err, dur in ts:
                if name != "all" and p != name:
                    continue
                cpu.update(costs[uid, turn])
                cpu["observed"] += 1
                if started:
                    cpu["started"] += 1
                    if state == "task_complete":
                        cpu["complete"] += 1
                        finished.update(costs[uid, turn])
                        if dur:
                            ds.append(dur / 1000)
                    if state == "turn_aborted":
                        cpu["aborted"] += 1
                    if state is None:
                        cpu["unknown_end"] += 1
                    if err:
                        cpu["with_errors"] += 1
                # A context record or an already active turn at the left boundary is
                # not a new task. Keep its billed tokens, exclude it from tool rates.
                if not started:
                    continue
                logs = sorted(tools[uid, turn])
                if logs and not any(v[1] == "wait" for v in logs):
                    i = 0
                    while i + 1 < len(logs):
                        t1, n1, _, f1, c1 = logs[i]
                        t2, n2, _, f2, c2 = logs[i + 1]
                        if (
                            n1 == n2 == "exec"
                            and (uid, t1) in tags
                            and (uid, t2) in tags
                            and f1
                            and c1
                            and c2
                            and max(c1, c2) <= 2500
                            and 0 <= t2 - f1 <= 10000
                        ):
                            cpu["consecutive_read_candidates"] += 1
                            i += 1
                        i += 1
                for index, (at, k, args, fin, chars) in enumerate(logs):
                    if k == "exec":
                        cpu["exec"] += 1
                    if k != "wait":
                        continue
                    cpu["wait"] += 1
                    cid, limit, running, _ = ps.get((uid, at), (None, None, None, None))
                    if limit == 10000:
                        cpu["wait_10s"] += 1
                    if limit is None or limit > 1000 or not running:
                        continue
                    cpu["short_running"] += 1
                    if cid and chars is not None and chars <= 70 and index + 1 < len(logs):
                        t2, k2, *_ = logs[index + 1]
                        if t2 - at <= 15000 and k2 == "wait" and ps.get((uid, t2), (None,))[0] == cid:
                            cpu["short_repeat"] += 1
        q = cpu["complete"]
        result[name] = dict(
            cpu,
            cache_pct=pct(cpu["cached"], cpu["inputs"]),
            completed_per_100_seen_starts=pct(q, cpu["started"]),
            completed_tokens_per_100=pct(finished["raw"], q),
            completed_uncached_per_100=pct(finished["uncached"], q),
            consecutive_reads_per_100=pct(cpu["consecutive_read_candidates"], cpu["started"]),
            exec_per_100_turns=pct(cpu["exec"], cpu["started"]),
            short_repeat_per_100_turns=pct(cpu["short_repeat"], cpu["started"]),
            duration_p95_s=sorted(ds)[math.ceil(0.95 * len(ds)) - 1] if ds else None,
        )
    out["feishu"] = result
    m = co.defaultdict(co.Counter)
    social = co.defaultdict(co.Counter)

    def add(g, r):
        p, at, stage, model, outcome, i, c, o, reason, t, h = r
        g.update(
            dict(
                attempts=1,
                raw=t or 0,
                unknown=int(t is None),
                success=int(outcome == "ok"),
                input=i or 0,
                cache=c or 0,
                output=o or 0,
                reasoning=reason or 0,
            )
        )
        if c is not None and i is not None:
            g.update(dict(covered=1, denom=i, zero=int(c == 0), uncached=i - c))

    def finish(gs):
        for g in gs.values():
            g["hit_pct"] = pct(g["cache"], g["denom"])
            g["zero_pct"] = pct(g["zero"], g["covered"])
            g["uncached_mean"] = round(g["uncached"] / g["covered"], 1) if g["covered"] else None
            g["tokens_mean"] = (
                round(g["raw"] / (g["attempts"] - g["unknown"]), 1)
                if g["attempts"] > g["unknown"]
                else None
            )
        return gs

    for r in d["ledger"]:
        p, at, stage, model, outcome, i, c, o, reason, t, h = r
        if p == "mobo" and stage in ("cut", "refine"):
            profile = d["profiles"].get(h, [stage, "unmatched", None, None])
            typ = profile[1]
            for name in ["all", stage, typ, typ + "-" + stage]:
                add(m[name], r)
            if typ == "previous" and profile[3] is not None:
                add(m["prior-hash-sample" if profile[3] else "prior-control"], r)
            if typ in ("editor-default-v1", "editor-no-apps-v1"):
                add(m[f"{typ}-{stage}-images{profile[2]}"], r)
        if p in ("story", "ad", "tt"):
            channel = p
            if p == "story":
                meta = d["batch_channels"].get(h)
                channel = meta[0] if meta and meta[0] and "," not in meta[0] else "mixed_or_unmatched"
            add(social[f"{channel}:{stage}:{model}"], r)
    out["mobo"] = finish(m)
    out["copy_by_receipt_time"] = finish(social)
    out["missing_projects"] = [r["project"] for r in d["report"]["projects"] if r["tokens"] is None]
    amounts = [
        r["tokens"]
        for r in d["report"]["projects"]
        if r["project"] != "广告文案库" and r["tokens"] is not None
    ]
    out["excluding_ad"] = sum(amounts) if amounts else None
    out["copy_note"] = "分渠道按实际回执时间，跨界以主报表完成批次口径为准。缺缓存不算作零命中。"
    out["mobo_note"] = (
        "每个成功回执按线程摘要关联，请求相同的重试分组不变。无独立业务回执的尝试单列，不以成功关联的样本推断失败率。"
    )
    return out
