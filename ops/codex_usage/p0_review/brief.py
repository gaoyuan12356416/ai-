"""Create one mobile-readable private card, using aggregates only."""

import json
from collections import Counter, defaultdict
import datetime as dt
import re
from statistics import median
from metrics import summarize

TZ = dt.timezone(dt.timedelta(hours=8))


def num(v, digits=0):
    return "—" if v is None else f"{v:,.{digits}f}"


def millions(v):
    return "—" if v is None else f"{v / 1000000:,.2f}M"


def ratio(a, b):
    return a / b if b and a is not None else None


def pct(x):
    return "—" if x is None else f"{x:.1f}%"


def change(a, b):
    if a is None or b is None or a <= 0:
        return "基线不足"
    return f"{100 * (b - a) / a:+.1f}%"


def pair(a, b, fmt=num):
    return f"{fmt(a)} → {fmt(b)}"


def models(d):
    by = Counter()
    for _, _, p, _, model, _, _, _, _, _, t, *rest in d["session"]["events"]:
        if p in ("chat", "ads", "dm", "feishu"):
            by[model or "unknown"] += t
    return by


def peak(d):
    count = [0] * 4
    for ms, uid, p, turn, model, eff, i, c, o, reason, t, *rest in d["session"]["events"]:
        if p in ("chat", "ads", "dm", "feishu"):
            count[dt.datetime.fromtimestamp(ms / 1000, TZ).hour // 6] += t
    for k, ts, stage, model, status, i, c, o, r, t, h in d["ledger"]:
        if t and k == "mobo" and stage in ("cut", "refine"):
            count[dt.datetime.fromtimestamp(ts, TZ).hour // 6] += t
    return count


def project_rows(summary):
    return {r["project"]: r for r in summary["totals"]["projects"]}


def segment_rows(summary):
    rows = []
    for x in sorted(summary["quota"], key=lambda r: (r["start"], r["plan"] or "")):
        plan = {"pro": "Pro", "prolite": "Pro Lite"}.get(x["plan"], "其他")
        duration = "周" if x["mins"] == 10080 else f"{x['mins']}分"
        gap = " · 有回落" if x["down_over_1pp"] else ""
        if x["samples"] < 5:
            gap += " · 样本少"
        val = x["end_minus_start"]
        delta = f"{val:+g}点" if val is not None else "单点"
        rows.append(
            f"{plan} {duration} · {x['reset'][5:16]} 重置　{x['first']:g}→{x['last']:g}%  {delta}{gap}"
            f"\n采样 {x['start'][5:16]} 至 {x['end'][5:16]}"
        )
    return rows


def quota_deltas(s):
    group = defaultdict(list)
    for item in s["quota"]:
        if item["samples"] > 1 and item["end_minus_start"] is not None:
            group[(item["plan"] or "未知", item["mins"])].append(item["end_minus_start"])
    return {k: sum(v) for k, v in group.items()}


def matched(m):
    # Hold stage and image count fixed. Weight the control means with the trial mix.
    a = b = n = 0
    for k, x in m.items():
        if not k.startswith("editor-no-apps-v1-") or "-images" not in k:
            continue
        y = m.get(k.replace("editor-no-apps-v1", "editor-default-v1"))
        if not y or y["uncached_mean"] is None or x["uncached_mean"] is None:
            continue
        n += x["covered"]
        a += y["uncached_mean"] * x["covered"]
        b += x["uncached"]
    return n, ratio(a, n), ratio(b, n)


def copy_details(d):
    # The historical social ledger does not support exact FB/X attribution in mixed batches.
    stats = defaultdict(Counter)
    stages = {
        "plan": "规划",
        "draft": "生成",
        "primary": "主请求",
        "fallback": "回退",
        "single": "单剧",
        "multi": "多剧",
    }
    labels = {"ad": "广告", "tt": "TT"}
    distribution = defaultdict(list)
    for proj, t, stage, model, state, i, c, o, r, total, ref in d["ledger"]:
        if proj not in ("ad", "tt", "story"):
            continue
        if proj == "story":
            meta = d["batch_channels"].get(ref)
            key = (meta[0] or "") if meta else ""
            name = (
                "FB"
                if key == "fb"
                else ("X" if key.startswith("x_") and "," not in key else "共享或缺关联")
            )
        else:
            name = labels[proj]
        label = f"{name} · {stages.get(stage, '其他')}"
        row = stats[label]
        row["n"] += 1
        if i is None or c is None or c > i:
            continue
        row.update(dict(known=1, inputs=i, cache=c, uncached=i - c, zero=int(c == 0)))
        distribution[(label, model)].append((i, c))
    # Compare true zeroes with same-stage, same-model nonzero median; no pricing assumption.
    for (label, model), vals in distribution.items():
        nonzero = [c for i, c in vals if c]
        if nonzero:
            mid = median(nonzero)
            stats[label]["gap"] += sum(min(i, mid) for i, c in vals if not c)
    return stats


def assess(before, after, quality_b, quality_a, preview=False):
    b, a = summarize(before), summarize(after)
    fb, fa = [x["feishu"]["all"] for x in (b, a)]
    mb, ma = b["mobo"], a["mobo"]
    rows = []

    def add(head, *lines):
        vals = [line for line in lines if line]
        block = "**" + head + "**"
        for line in vals:
            if len(block) + len(line) > 2200:
                rows.append(block)
                block = "**" + head + "（续）**"
            block += "\n" + line
        rows.append(block)

    bd, ad = quota_deltas(b), quota_deltas(a)
    deltas = []
    for k in sorted(set(bd) | set(ad)):
        tag = {"pro": "Pro", "prolite": "Pro Lite"}.get(k[0], "其他") + (
            " 周额度" if k[1] == 10080 else f" {k[1]} 分钟额度"
        )
        diff = f"，差 {ad[k] - bd[k]:+.1f} 点" if k in bd and k in ad else "，覆盖期不同"
        deltas.append(tag + "　" + pair(bd.get(k), ad.get(k)) + " 点" + diff)

    def interval(s):
        return s["start"][5:16] + " 至 " + s["end"][5:16]

    def metric(title, x, y, fmt=num):
        return f"{title}　{pair(x, y, fmt)}（{change(x, y)}）"

    def fe(label, k, fmt=num):
        return metric(label, fb.get(k), fa.get(k), fmt)

    bp, ap = project_rows(b), project_rows(a)
    common = sorted(
        k
        for k in bp.keys() & ap.keys()
        if k != "广告文案库" and all(p[k]["tokens"] is not None for p in (bp, ap))
    )
    amounts = [sum(p[k]["tokens"] for k in common) if common else None for p in (bp, ap)]
    gap = sorted(set(before.get("gaps", []) + after.get("gaps", [])))
    incomplete = bool(gap or a["totals"]["warnings"] or a["diagnostics"]["issues"] or a["missing_projects"])
    add(
        "北京时间 · 优化前 → 优化后",
        "前　" + interval(b),
        "后　" + interval(a),
        "— 表示没有可比数据。M 为百万 Token。",
    )
    add(
        "01　实际额度读数",
        *(deltas or ["无可用首末读数，保留为未知。"]),
        "按套餐和重置窗口分别取首末差，同套餐跨段合计。共用账号的外部用量、账号切换与取样缺口会影响读数，无法把差值全部归给 P0。",
    )
    for title, s in [("优化前", b), ("优化后", a)]:
        lines = segment_rows(s)
        if lines:
            add(
                title + " · 按重置时刻拆分",
                *lines,
                "读数最长间隔 " + num(max(z["max_gap_min"] for z in s["quota"])) + " 分钟。",
            )
    add(
        "02　后台用量",
        metric("可比项目合计", *amounts, millions),
        "所有已计量项目　" + pair(b["totals"]["total_tokens"], a["totals"]["total_tokens"], millions),
        "广告历史只有约 46 分钟，已从可比合计中排除。可比合计只包括两期都有数的项目。",
        *[
            metric(k, bp[k]["tokens"], ap[k]["tokens"], millions)
            for k in sorted(common, key=lambda k: -ap[k]["tokens"])[:8]
        ],
        "未知用量记录　" + pair(*[sum(x.get("unknown") or 0 for x in p.values()) for p in (bp, ap)]),
        "存在读取或覆盖缺口，以下为已知部分。" if incomplete else "",
    )
    combos = []
    x, y = models(before), models(after)
    for model in sorted(set(x) | set(y), key=lambda k: -x[k] - y[k])[:6]:
        if re.fullmatch(r"[.a-zA-Z0-9_-]{1,55}", model):
            combos.append(f"{model}　{pair(x.get(model), y.get(model), millions)}")
    pold, pnew = peak(before), peak(after)
    add(
        "飞书模型与高峰时段",
        *combos,
        "飞书含任务分类，以下各时段加上 Mobo 粗剪与精剪。",
        *[f"{i * 6:02d}–{i * 6 + 6:02d} 时　{pair(pold[i], pnew[i], millions)}" for i in range(4)],
    )
    f1, f2 = fb.get("completed_uncached_per_100"), fa.get("completed_uncached_per_100")
    more_risk = (fa.get("duration_p95_s") or 0) > (fb.get("duration_p95_s") or float("inf")) or (
        fa.get("completed_per_100_seen_starts") is not None
        and fb.get("completed_per_100_seen_starts") is not None
        and fa["completed_per_100_seen_starts"] < fb["completed_per_100_seen_starts"]
    )
    add(
        "03　飞书 P0 · 不含分类调用",
        fe("启动轮次", "started"),
        fe("完成轮次", "complete"),
        "中断轮次　" + pair(*[x.get("aborted", 0) if x.get("started") else None for x in (fb, fa)]),
        "完成事件占比　"
        + pair(fb.get("completed_per_100_seen_starts"), fa.get("completed_per_100_seen_starts"), pct),
        fe("完成耗时 P95 秒", "duration_p95_s"),
        fe("每百完成轮总用量", "completed_tokens_per_100", millions),
        fe("每百完成轮未缓存输入", "completed_uncached_per_100"),
        fe("每百轮工具执行次数", "exec_per_100_turns"),
        "同任务短间隔重复等待　"
        + pair(
            fb.get("short_repeat", 0) if fb.get("started") else None,
            fa.get("short_repeat", 0) if fa.get("started") else None,
        )
        + " 次",
        fe("每百轮可合并读取候选对", "consecutive_reads_per_100", lambda z: num(z, 2)),
        fe("每百轮无新结果的重复等待", "short_repeat_per_100_turns", lambda z: num(z, 2)),
        "输入　"
        + pair(fb.get("inputs"), fa.get("inputs"), millions)
        + "　缓存　"
        + pair(fb.get("cached"), fa.get("cached"), millions),
        "未缓存　"
        + pair(fb.get("uncached"), fa.get("uncached"), millions)
        + "　输出　"
        + pair(fb.get("output"), fa.get("output"), millions),
        "工具指标按可见启动轮次计算。完成指模型轮次结束。部分查询有真实依赖。",
    )
    breakdown = []
    for group, label in [("chat", "沟通群"), ("dm", "私聊"), ("ads", "投放群")]:
        group_rows = [x["feishu"][group] for x in (b, a)]

        def group_pair(k, fmt=num):
            return pair(*[x.get(k) for x in group_rows], fmt)

        breakdown.append(
            label
            + "　启动 "
            + group_pair("started")
            + "　完成率 "
            + group_pair("completed_per_100_seen_starts", pct)
            + "　P95 秒 "
            + group_pair("duration_p95_s")
            + "\n每百轮连续读取 "
            + group_pair("consecutive_reads_per_100", lambda z: num(z, 2))
            + "　重复等待 "
            + group_pair("short_repeat_per_100_turns", lambda z: num(z, 2))
        )
    add("飞书 · 按会话来源拆分", *breakdown)

    trial = ma.get("editor-no-apps-v1", {})
    control = ma.get("editor-default-v1", {})
    n, mean_c, mean_t = matched(ma)

    def cohort(label, row):
        if not row:
            return label + "　暂无匹配回执"
        return f"{label}　{num(row['attempts'])} 次 · 零命中 {pct(row.get('zero_pct'))} · 每次未缓存 {num(row.get('uncached_mean'))}"

    def mob(field, fmt=millions):
        return pair(mb.get("all", {}).get(field), ma.get("all", {}).get(field), fmt)

    add(
        "04　Mobo P0 · 粗剪与精剪",
        cohort("优化前", mb.get("all")),
        cohort("历史同一试验分桶", mb.get("prior-hash-sample")),
        cohort("优化后全部", ma.get("all")),
        cohort("其中旧进程", ma.get("previous")),
        cohort("未关联剪辑回执", ma.get("unmatched")) if ma.get("unmatched") else "",
        "粗剪零命中率　" + pair(mb.get("cut", {}).get("zero_pct"), ma.get("cut", {}).get("zero_pct"), pct),
        "精剪零命中率　"
        + pair(mb.get("refine", {}).get("zero_pct"), ma.get("refine", {}).get("zero_pct"), pct),
        cohort("同期对照", control),
        cohort("试验组", trial),
        f"同阶段、同图片数匹配 {n} 次。未缓存均值　{pair(mean_c, mean_t)}（{change(mean_c, mean_t)}，对照 → 试验）。",
        "输入　" + mob("input") + "　缓存　" + mob("cache") + "　输出　" + mob("output"),
        "非成功调用　"
        + pair(*[x["all"]["attempts"] - x["all"]["success"] if x.get("all") else None for x in [mb, ma]])
        + "。失败记录单列，未留独立重试标识，无法核定重试次数。",
    )

    def quality_line(label, key, fmt=num):
        return label + "　" + pair(*[q.get(key) for q in [quality_b, quality_a]], fmt)

    add(
        "业务核验 · 全部剪辑",
        quality_line("审核通过的成片数", "accepted"),
        quality_line("其中有前轮审核记录", "reworked"),
        quality_line("入库核验完成数", "verified"),
        quality_line("审核平均分", "score", lambda z: num(z, 2)),
        "以审核、核验各自的时间计数。分数只覆盖有评分的过审成片，不代表转化效果。",
    )
    stat = copy_details(after)
    gaps = []
    coverage = []
    channels = {"广告文案库": ("ad",), "FB / X AI 文案": ("story", "社媒批次"), "TT 文案": ("tt",)}
    for key, sources in channels.items():
        x = ap.get(key) or {}
        known = x.get("cache_records")
        total = x.get("records")
        coverage.append(f"{key}　{num(known)}/{num(total)}　{millions(x.get('tokens'))}")
        since = a["totals"].get("installed", {}).get(key)
        covered = bool(since and dt.datetime.fromisoformat(since).timestamp() <= after["start"])
        if (
            not covered
            or not total
            or known != total
            or x.get("unknown")
            or x.get("unmatched_receipts")
            or any(src in gap for src in sources)
        ):
            gaps.append(key)
    add(
        "05　P1 文案缓存 · 仅评估",
        "优化后缓存覆盖数 / 总记录数及原始用量",
        *coverage,
        ("有缺口或覆盖不足　" + "、".join(gaps)) if gaps else "",
        "FB/X 按完成批次核对，广告与 TT 按调用核对。旧缓存未知，不按零计算。",
    )
    lines = []
    for key, z in sorted(stat.items()):
        rate = pct(ratio(100 * z["cache"], z["inputs"]))
        lines.append(
            f"{key}　{z['n']} 次 · 命中 {rate} · 零命中 {z['zero']}/{z['known']} · 未缓存 {millions(z['uncached']) if z['known'] else '—'}"
        )
    if lines:
        add("按回执时间拆分", *lines, "未出现的阶段没有可用样本。共享批次不分摊。")
    eligible = after["end"] - after["start"] >= 72 * 3600 and after["start"] >= int(
        dt.datetime(2026, 12, 28, 11, 47, 1, tzinfo=TZ).timestamp()
    )
    estimates = []
    labels = {"广告": "广告文案库", "TT": "TT 文案", "FB": "FB / X AI 文案", "X": "FB / X AI 文案"}
    if eligible:
        for key, vals in stat.items():
            source = labels.get(key.split(" · ")[0])
            if source and source not in gaps and vals["known"] == vals["n"]:
                estimates.append(key)
    candidate = max(estimates, key=lambda k: stat[k]["gap"], default=None)
    if not estimates:
        action = "采集时长或回执覆盖不足，先核对缺口，暂不推算节省。"
    elif candidate and stat[candidate]["gap"] > 0:
        action = f"优先查{candidate}。把该阶段零命中请求恢复到同模型非零缓存中位数的情景约为 {num(stat[candidate]['gap'])} 个输入 Token 转缓存，已按输入量封顶。先核对内容是否相同，实际节省可能为零。"
    else:
        action = "没有发现可按同模型非零中位数估算的零命中空间。先核对重复前缀与任务差异，维持当前策略。"
    if estimates:
        add(
            "P1 · 各阶段可转缓存的输入量估算",
            *[
                key + "　" + (num(stat[key]["gap"]) + " Token" if stat[key]["gap"] else "未发现可估算空间")
                for key in sorted(estimates)
            ],
            "仅估计覆盖完整的渠道。共享批次、缺失回执不分摊。该情景不等于实际额度节省。",
        )
    fe_result = (
        ("单位未缓存输入下降。" if f2 < f1 else "单位未缓存输入未下降。")
        if f1 and f2 is not None
        else "完成轮次数据不足。"
    )
    mo_result = (
        "缺少匹配样本。" if n == 0 else "试验组未缓存输入" + ("较低。" if mean_t < mean_c else "未降低。")
    )
    add(
        "建议",
        "飞书　"
        + fe_result
        + (
            "复核时延或完成率变化及任务难度。若证实有影响，只回退对应模块。"
            if more_risk
            else "继续核对漏项及失败回执。"
        ),
        "Mobo　" + mo_result + "样本与题材会影响结论，保持小流量。如审核质量受损，单独恢复原剪辑入口。",
        "文案　" + action,
        "本次只读复盘，未改变 P1 或扩大试验。",
    )
    elements = [{"tag": "markdown", "content": text} for text in rows]
    title = "CPU Codex ｜72 小时额度与业务对比"
    if preview:
        title = "演练 · 不发送 ｜" + title
    card = {
        "config": {"wide_screen_mode": True, "enable_forward": False},
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": title}},
        "elements": elements,
    }
    if any(len(v) > 2450 for v in rows) or len(json.dumps(card, ensure_ascii=False).encode()) > 25500:
        raise ValueError("unexpectedly large report")
    return card, dict(
        before=b,
        after=a,
        quality_before=quality_b,
        quality_after=quality_a,
        matched=[n, mean_c, mean_t],
        common=common,
        copy=stat,
        missing=gap,
    )
