"""Choose distinct work for isolated processes. Only the owner may write a slot."""

import time
from collections import defaultdict

from common import load, now, require, save


def reach():
    # Advisory only. The native publishers re-check live eligibility and cooldowns.
    from publish import FB, FDB, XDB, X, rows

    result = {}
    for lane, db, sql, tid in (
        (
            "x",
            XDB,
            """select language,count(distinct account_id) n from x_auto_task
          where run_id=(select max(id) from x_auto_run where template_id=?)
          and language<>'' group by language""",
            X,
        ),
        (
            "fb",
            FDB,
            """select language,count(distinct page_id) n from fb_auto_run_page
          where run_id=(select max(id) from fb_auto_run where template_id=?)
          and eligible_token_count>0 and language<>'' group by language""",
            FB,
        ),
    ):
        try:
            result[lane] = {r["language"]: int(r["n"]) for r in rows(db, sql, (tid,))}
        except Exception as exc:
            print("capacity snapshot unavailable", lane, type(exc).__name__, flush=True)
            result[lane] = {}
    return result


def jobs(d, plan, accepted, history, capacity):
    """Resume persisted reservations before deciding on new jobs. A failed job releases its number."""
    used = {x["number"] for x in accepted}
    ready = {x["row"]["sid"] for x in accepted}
    failed = {p.stem for p in (d / "rejects").glob("*.json")}
    failed.update(p.stem for p in (d / "unavailable").glob("*.json"))
    tasks = []
    for i, row in enumerate(plan, 1):
        sid = row["sid"]
        if sid in failed or sid in ready:
            continue
        root = d / "scratch" / ("%04d-%s" % (i, sid))
        state = load(root / "lease.json", {})
        require(not state or state.get("sid") == sid, "lease identity")
        number = state.get("number")
        # A pre-upgrade job may have an existing numbered cut.
        if not number and (root / "v1/plan.json").exists():
            number = len(accepted) + 1
        if number:
            require(number not in used, "conflicting number on resume")
            used.add(number)
        tasks.append(
            dict(
                row=row,
                root=root,
                number=number,
                index=i,
                started=root.exists(),
                prior=bool(history.get(sid)),
                retry=state.get("retry", 0),
                after=state.get("after", 0),
            )
        )
    return tasks


def board_jobs(d, plan, accepted, history, capacity, meta, running=()):
    """One live take per resource. Approval (including pending intake) consumes a place."""
    from preflight import summary

    by_code = defaultdict(list)
    for item in accepted:
        by_code[item["row"]["resource"]].append(item)
    busy = {job["row"]["resource"] for job in running}
    used = {x["number"] for x in accepted} | {job["number"] for job in running}
    rejected = {p.stem:p for p in (d / "rejects").glob("*.json")}
    excluded = {p.stem for name in ("unavailable", "repairs") for p in (d / name).glob("*.json")}
    excluded.update(s["row"]["sid"] for s in accepted if s["row"].get("repair_only"))
    options = defaultdict(list)
    for i, row in enumerate(plan):
        code, sid = row["resource"], row["sid"]
        take = len(by_code[code]) + 1
        if code in busy or sid in excluded or take > meta["resources"].get(code, 0):
            continue
        repair_score = summary(rejected[sid])[0] if sid in rejected else 0
        if sid in rejected and not repair_score:
            continue
        require(row["rec_day"] == meta["board_day"] and row["rec_resource"] == code, "wrong board")
        index = 3 * i + take
        # A crash after saving a refusal can leave the old render in place.
        # Give the targeted repair a distinct workspace and its own lease.
        root = d / "scratch" / (("%07d-%s" if repair_score else "%04d-%s") % (index, sid))
        state = load(root / "lease.json", {})
        require(not state or state["sid"] == sid, "lease identity")
        number = state.get("number")
        if number:
            require(number not in used, "conflicting reserved number")
            used.add(number)
        previous = [s["row"] for s in by_code[code]]
        # Prefer the listed versions, then other usable languages of the same
        # resource, then a distinct recut of the same story version.
        # Finish the existing lease first. Only revisit a rated, safe version
        # after ordinary options for this resource have been exhausted.
        priority = (not state, bool(repair_score), -repair_score, any(r["sid"] == sid for r in previous),
                    sid not in meta["listed"], any(r["lang"] == row["lang"] for r in previous),
                    not any(lane.get(row["lang"]) for lane in capacity.values()),
                    bool(history.get(sid)), i)
        options[code].append((priority,dict(row=dict(row,take=take,repair_only=bool(repair_score)),root=root,number=number,
                                            index=index,started=bool(state),prior=bool(history.get(sid)),
                                            retry=state.get("retry",0),after=state.get("after",0))))
    return [min(items,key=lambda item:item[0])[1] for items in options.values()]


def choose(tasks, occupied, target, counts, capacity, clock, prefer_older=False):
    available = sorted(set(range(1, target + 1)) - set(occupied))
    if not available:
        return
    reserved = {j["number"] for j in tasks if j["number"]}
    require(reserved <= set(available), "bad reservation")
    free = sorted(set(available) - reserved)
    x, fb = capacity["x"], capacity["fb"]

    def priority(job):
        row = job["row"]
        lang = row["lang"]
        both = counts[lang] < min(x.get(lang, 0), fb.get(lang, 0))
        one = counts[lang] < max(x.get(lang, 0), fb.get(lang, 0))
        # The editorial order already mixes ad signals, revenue, age and recommendation.
        # Use the latest account mix to avoid producing inaccessible languages first.
        return (
            not job["number"],
            not job["started"],
            row.get("take", 1),
            not one,
            not both,
            # After two empty provider responses, interleave a more mature
            # candidate. Do not remove new releases or displace active slots.
            prefer_older and (row.get("age") or 0) < 3,
            job["prior"],
            job["index"] + (12 if row["pay"] < 7 else 0),
        )

    next_job = min(
        (j for j in tasks if j["after"] <= clock and (j["number"] or free)), key=priority, default=None
    )
    if next_job:
        tasks.remove(next_job)
        next_job["number"] = next_job["number"] or free[0]
        persist(next_job)
    return next_job


def persist(job):
    save(
        job["root"] / "lease.json",
        dict(
            number=job["number"],
            sid=job["row"]["sid"],
            retry=job["retry"],
            after=job["after"],
            at=now().isoformat(),
        ),
    )


def backoff(job, tasks, error, busy=False):
    job["retry"] += 1
    job["after"] = time.time() + (300 if busy else min(900, 45 * 2 ** min(job["retry"] - 1, 5)))
    # Keep a rendered asset bound to its original number. A provider outage
    # without a render must leave that number available for a different story.
    if not (job["root"] / "v1/plan.json").exists():
        job["number"] = None
    persist(job)
    save(job["root"] / "last-error.json", dict(error=error, time=now().isoformat()))
    tasks.append(job)
