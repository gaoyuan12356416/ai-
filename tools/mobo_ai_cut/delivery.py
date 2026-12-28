"""Read back native task + platform receipts. No submit, retry or template mutation."""

import argparse
import json
import os
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from common import ROOT, load, now, require, save
from cut_report import board_status, slots
from scoring import GROUPS_BY_VERSION, meets_standard
from publish import FB, FDB, POSTS, XDB, X, rows


def validate_x(tasks, ledger):
    proof = {(str(l["q"]), str(l["l"]), str(l["p"]), str(l["m"])) for l in ledger}
    return {
        (str(t["m"]), str(t["p"]))
        for t in tasks
        if t["p"]
        and t["q"]
        and t["l"]
        and not t["u"]
        and t["s"] == "published"
        and (str(t["q"]), str(t["l"]), str(t["p"]), str(t["m"])) in proof
    }


def x_posts(ids):
    marks = ",".join("?" for _ in ids)
    tasks = rows(
        XDB,
        f"""select execution_queue_id q, execution_log_id l, material_id m,
          publish_id p, unknown_outcome u, status s from x_auto_task
          where template_id=? and material_id in ({marks})""",
        (X, *ids),
    )
    log_ids = list({t["l"] for t in tasks if t["l"] and t["s"] == "published"})
    ledger = []
    for i in range(0, len(log_ids), 400):
        chunk = log_ids[i : i + 400]
        ledger.extend(
            rows(
                POSTS,
                """select l.id l, l.queue_id q, l.x_post_id p, q.material_id m
             from x_post_publish_log l join x_post_queue q on q.id=l.queue_id
             where l.status='published' and l.unknown_outcome=0 and l.id in ("""
                + ",".join("?" for _ in chunk)
                + ")",
                chunk,
            )
        )
    return validate_x(tasks, ledger), sum(bool(t["u"]) for t in tasks)


def fb_posts(ids):
    marks = ",".join("?" for _ in ids)
    tasks = rows(
        FDB,
        f"""select t.id, t.material_id m, t.graph_post_id p, t.status s,
              t.unknown_outcome u, l.status proof, l.unknown_outcome unresolved, l.graph_post_id post
           from fb_auto_task t left join fb_auto_publish_ledger l on t.id=l.task_id
             and t.material_id=l.material_id and t.page_id=l.page_id
           where t.template_id=? and t.material_id in ({marks})""",
        (FB, *ids),
    )
    return (
        {
            (str(t["m"]), str(t["p"]))
            for t in tasks
            if t["s"] == t["proof"] == "published"
            and t["p"]
            and str(t["p"]) == str(t["post"])
            and not t["u"]
            and not t["unresolved"]
        },
        len({t["id"] for t in tasks if t["u"] or t["unresolved"]}),
    )


def coverage(ids):
    summary = {}
    confirmed = {}
    for key, fn in (("x", x_posts), ("fb", fb_posts)):
        try:
            posts, unknown = fn(tuple(sorted(ids))) if ids else (set(), 0)
            found = {m for m, p in posts}
            require(found <= ids, "unexpected receipt")
            confirmed[key] = found
            summary[key] = dict(materials=len(found), posts=len({p for _, p in posts}), unknown=unknown)
        except Exception as exc:
            summary[key] = dict(unavailable=type(exc).__name__)
    if len(confirmed) == 2:
        x, fb = confirmed["x"], confirmed["fb"]
        summary.update(
            any_platform=len(x | fb),
            both_platforms=len(x & fb),
            unconfirmed=sorted(ids - (x | fb)),
            confirmed_both=sorted(x & fb),
        )
    return summary


def review_counts(d, seq, record_index=False):
    # Deduplicate retries and approved files. A scan of rejects alone is biased.
    marks = load(d / "review-index.json", {})

    def record(sid, mark, duration=None):
        if not isinstance(mark, dict) or not mark.get("sha") or not mark.get("rubric"):
            return
        compact = {k: mark[k] for k in ("scheme", "safe", "pass", "opening_coherent", "rubric") if k in mark}
        if duration and mark.get("scheme") in GROUPS_BY_VERSION:
            compact["quality_ok"] = meets_standard(mark, duration)
        elif mark.get("quality_ok") is not None:
            compact["quality_ok"] = mark["quality_ok"]
        else:
            previous = marks.get(mark["sha"], [None, {}])[1]
            if "quality_ok" in previous and previous.get("scheme") == mark.get("scheme"):
                compact["quality_ok"] = previous["quality_ok"]
        marks[mark["sha"]] = (sid, compact)

    for subdir in ("rejects", "repairs"):
        for path in (d / subdir).glob("*.json"):
            for mark in load(path, {}).get("reviews", []):
                record(path.stem, mark)
    for path in (d / "scratch").glob("*/v*/score.json"):
        record(path.parent.parent.name.split("-")[-1], load(path),
               load(path.parent / "qa01/record.json", {}).get("duration"))
    for s in seq:
        record(s["row"]["sid"], s["mark"], s["qa"].get("duration"))
        for mark in s.get("previous_reviews", []):
            record(s["row"]["sid"], mark)
    if record_index:
        save(d / "review-index.json", marks)
    result = {}
    for scheme in sorted({m.get("scheme", "legacy") for _, m in marks.values()}):
        rows = [(sid, m) for sid, m in marks.values() if m.get("scheme", "legacy") == scheme]
        scores = [sum(m["rubric"]) for _, m in rows]
        result[scheme] = dict(
            unique_files=len(rows),
            story_ids=len({sid for sid, _ in rows}),
            high_score_veto=sum(
                sum(m["rubric"]) >= 90
                and not (
                    m.get("safe") is True and m.get("pass") is True and m.get("opening_coherent") is True
                    and m.get("quality_ok", True) is True
                )
                for _, m in rows
            ),
            max_score=max(scores),
            below_90=sum(score < 90 for score in scores),
            approved=len({s["qa"]["sha"] for s in seq if s["mark"].get("scheme", "legacy") == scheme}),
        )
    return result


def snapshot(d,record_index=False):
    meta = load(d / "meta.json")
    seq = slots(d)
    verified = [s for s in seq if s["state"] == "verified"]
    ids = {str(s["material"]) for s in verified if s.get("receipt")}
    require(len(verified) == len(ids) and all(m.isdigit() for m in ids), "receipt binding")
    if meta.get("prior_today"):
        prior = load(ROOT / "prior.json")
        require(prior["date"] == d.name, "wrong day")
        ids.update(str(s["id"]) for s in prior["items"])
    target = meta["target"] + meta.get("prior_today", 0)
    require(len(ids) == len(verified) + meta.get("prior_today", 0) <= target, "day mismatch")
    report = coverage(ids)
    counts = Counter()
    consumed = {Path(s["folder"]).parent for s in seq if s.get("folder")}
    for p in (d / "scratch").glob("*/lease.json"):
        folder = p.parent
        if not p.exists():
            continue
        lease = load(p, {})
        if not lease or folder in consumed:
            continue
        if not lease.get("number") or lease.get("after", 0) > now().timestamp():
            step = "backoff"
        elif not (folder / "source.json").exists():
            step = "source"
        else:
            versions = sorted(folder.glob("v[123]"))
            latest = versions[-1] if versions else folder
            step = (
                "revise"
                if (latest / "score.json").exists()
                else "review"
                if (latest / "qa01/record.json").exists()
                else "render"
                if (latest / "plan.json").exists()
                else "edit"
            )
        counts[step] += 1
    summary = dict(
        day=d.name,
        as_of=now().isoformat(timespec="seconds"),
        target=target,
        verified=len(ids),
        remaining=target - len(ids),
        intake=dict(Counter(s["state"] for s in seq)),
        duration_at_acceptance=dict(Counter(s.get("duration_source", "catalog") for s in verified)),
        scores=dict(Counter(sum(s["mark"]["rubric"]) for s in verified)),
        pending_work=dict(counts),
        reviews=review_counts(d, seq,record_index),
        rejected=len(list((d / "rejects").glob("*.json"))),
        no_video=len(list((d / "unavailable").glob("*.json"))),
        delivery=report,
        complete=target > 0 and report.get("any_platform") == target and not meta.get("unmapped")
                 and not meta.get("board_error"),
        **board_status(meta, seq),
    )
    return summary


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--date")
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    days = [(now().date() - timedelta(days=i)).strftime("%Y%m%d") for i in (1, 0)]
    if args.date:
        days = [datetime.strptime(args.date, "%Y%m%d").strftime("%Y%m%d")]
    failed = False
    for day in days:
        d = ROOT / "days" / day
        if not (d / "meta.json").is_file():
            continue
        try:
            report = snapshot(d, args.record)
            if args.record:
                save(d / "delivery.json", report)
            print(json.dumps(report, ensure_ascii=False))
            if "any_platform" not in report["delivery"]:
                failed = True
        except Exception as exc:
            print(day, "delivery unavailable", type(exc).__name__)
            failed = True
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
