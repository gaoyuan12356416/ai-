"""Single scheduler owner. Keep each day's immutable slots and signed review evidence."""

import argparse
import collections
import datetime as dt
import multiprocessing
import os
import re
import secrets
import shutil
import sys
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

from common import ROOT, LEGACY_TARGET, load, now, require, save, setup
from cut_report import export, slot_files, slots, thumb, view
from director import (
    Unsuitable,
    best_previous,
    final_review,
    refine,
    too_close,
    verdict,
    write_cut,
)
from library import Artifacts, advance, request, valid_owner
from render import render
from sample import NoSourceToday, study
from selection import refresh, select
from preflight import repair_base, shared_hints, windows


def note(*args):
    print(now().isoformat(timespec="seconds"), *args, flush=True)


def issue(exc):
    label = type(exc).__name__
    if label in ["ValueError", "Unsuitable", "AssertionError"]:
        return label + " " + re.sub(r"https?://\S+", "[url]", str(exc))[:190]
    return label + " " + str(getattr(exc, "code", ""))[:80]


def frozen_day(rt, d):
    d.mkdir(exist_ok=True, parents=True)
    p = d / "meta.json"
    if not p.exists():
        previous = load(ROOT / "prior.json", {})
        prior = 0
        if previous.get("date") == d.name:
            ids = [str(x["id"]) for x in previous["items"]]
            require(all(k.isdigit() for k in ids) and len(set(ids)) == len(ids), "previous ids")
            rows = rt.q(
                "SELECT JSON_ARRAY(id,remark,video_duration) FROM DB.ads_custom_source WHERE id IN ("
                + ",".join(ids)
                + ") AND is_delete=0 AND product='社媒moboreel' AND type=2"
            )
            prior = sum(
                str(i) in ids
                and str(mark).startswith("creator=Codex | batch=CODEX_MOBO_" + d.name + "_A | item=")
                and int(sec or 0) > 600
                for i, mark, sec in rows
            )
            require(prior == len(ids), "previous batch requires reconciliation")
        require(not slots(d), "lost batch metadata")
        tag = f"CODEX_MOBO_{d.name}_D"
        found = rt.q(
            "SELECT JSON_ARRAY(id) FROM DB.ads_custom_source WHERE product='社媒moboreel' AND name LIKE '"
            + tag.replace("_", "!_")
            + "!_%' ESCAPE '!' LIMIT 1"
        )
        require(not found, "existing batch without ledger")
        save(
            p,
            dict(
                tag=tag,
                target=LEGACY_TARGET - prior if prior else 0,
                **({} if prior else dict(board_day=dt.datetime.strptime(d.name, "%Y%m%d").date().isoformat(),
                                         resources={}, listed={}, unmapped=[], board_error="")),
                prior_today=prior,
                created=now().isoformat(),
                prefix=f"drama-materials/social/moboreels/{d.name}/{secrets.token_hex(12)}/",
            ),
        )
    meta = load(p)
    require(meta["tag"] == f"CODEX_MOBO_{d.name}_D", "batch mismatch")
    if "board_day" in meta:
        require(meta["board_day"].replace("-", "") == d.name and meta["target"] == sum(meta["resources"].values())
                and all(n in (2,3) for n in meta["resources"].values()), "ranking mismatch")
    else:
        require(meta["target"] + meta["prior_today"] == LEGACY_TARGET, "legacy target mismatch")
    return meta


def past():
    ledger = collections.defaultdict(list)
    for r in load(ROOT / "prior.json", {}).get("items", []):
        ledger[r["sid"]].append(r["cut"])
    for day in sorted((ROOT / "days").glob("20??????")):
        for slot in slots(day):
            ledger[slot["row"]["sid"]].append(slot["cut"])
    return ledger


def drop_temp(root):
    # Never delete the ledger, receipts, reviews, accepted object or previous versions.
    root = Path(root)
    if not root.exists():
        return
    require(
        not root.is_symlink()
        and root.resolve().parent.name == "scratch"
        and root.resolve().parents[2] == ROOT / "days"
        and re.fullmatch(r"\d{3,7}-\d+", root.name),
        "scratch path",
    )
    shutil.rmtree(root)


def pending_duration(rt, pending):
    # This read only suppresses redundant polls for already accepted rows with
    # duration still at zero. Every positive result goes through full reconcile.
    ids = [str(x.get("material")) for x in pending if x["state"] == "waiting_duration"]
    if not ids:
        return set()
    require(
        len(ids) == len(set(ids)) and all(i.isascii() and i.isdigit() for i in ids),
        "invalid pending material IDs",
    )
    rows = rt.q(
        "SELECT JSON_ARRAY(id,video_duration) FROM DB.ads_custom_source WHERE id IN ("
        + ",".join(ids)
        + ") AND is_delete=0 AND product='社媒moboreel' AND type=2"
    )
    waiting = {str(i) for i, seconds in rows if str(i) in ids and not float(seconds or 0)}
    # Unpark only after recording and reading back the matching file proof.
    # advance still rechecks every original receipt field before acceptance.
    from edit_duration import record, resolve
    for item in pending:
        mid = str(item.get('material'))
        if mid in waiting and item.get("mark") and item.get("receipt"):
            try:
                duration, _ = resolve(item, None)
                if duration or record(item):
                    waiting.discard(mid)
            except (TypeError, ValueError, KeyError):
                note("duration evidence rejected", mid)
    return waiting


def reconcile_day(rt, cos, d, final=False):
    pending = [(p, load(p)) for p in slot_files(d)]
    try:
        waiting = pending_duration(rt, [x for _, x in pending])
    except Exception as exc:
        note("individual receipt checks", issue(exc))
        waiting = set()
    for p, x in pending:
        if x["state"] == "verified" or (
            x["state"] == "waiting_duration" and str(x.get("material")) in waiting
        ):
            continue
        try:
            advance(rt, cos, p, x)
            if x["state"] == "verified":
                note("verified", d.name, x["number"], x["material"], x.get("receipt"))
                drop_temp(Path(x["folder"]).parent)
        except Exception as e:
            note("hold", d.name, p.stem, issue(e))
    state = view(d)
    try:
        export(
            d,
            cos
            if final
            or (state["verified"] and state["verified"] == state["target"])
            or (state["verified"] and (state["verified"] == 1 or state["verified"] % 10 == 0))
            else None,
        )
    except Exception as e:
        note("report error", issue(e))
        export(d)
    return view(d)


def prep(row, root):
    # Each isolated worker owns its catalog client.
    rt = setup()
    src = study(rt, row, root)
    return src


def make_one(row, src, root, history, meta, n):
    feedback = []
    repair = row.get("repair_only")
    if repair:
        record = load(root.parent.parent / "rejects" / (row["sid"] + ".json"))
        require(record and record.get("sid")==row["sid"], "missing repair source")
        base = repair_base(record)
        require(base, "no repairable cut")
        feedback.append(base)
    # Even the two shortest legal bodies must overlap by at least this much.
    # Only use this bound for old cuts on the same source timeline.
    if history and src["dur"] < 696 and any(
        sum(b-a for _,a,b in h["body"]) > 600 and
        all(0 < ep <= len(src["episodes"]) and 0 <= a < b <= src["episodes"][ep-1]["dur"]
            for ep,a,b in h["body"]) for h in history
    ):
        raise Unsuitable("insufficient distinct footage for another long edit")
    for version in ((1,) if repair else (1, 2, 3)):
        if version > 1 and time.time() >= meta.get("deadline", float("inf")):
            break
        directory = root / f"v{version}"
        try:
            plan = load(directory / "plan.json")
            if not plan:
                rough = directory / "rough.json"
                plan = load(rough)
                if not plan:
                    if repair:
                        plan = feedback[0][0]
                    else:
                        plan = write_cut(row, src, root, history, feedback)
                    save(rough, plan)
                plan = refine(row, src, root, plan, feedback)
            require(not any(too_close(plan, x) for x in history), "insufficient story variation")
            require(
                not any(
                    last[0]
                    and last[0].get("cold") == plan["cold"]
                    and last[0].get("body") == plan["body"]
                    and (repair or (last[0].get("hook") == plan["hook"]
                                    and last[0].get("close") == plan["close"]))
                    for last in feedback
                ),
                "unchanged rejected plan",
            )
            note("edit", n, row["sid"], version, plan["seconds"])
            qa = load(directory / "qa01/record.json")
            if not qa:
                with ENCODE:
                    qa = render(row, plan, root, directory, meta["tag"], n)
            mark = load(directory / "score.json")
            from scoring import VERSION
            if not mark or mark.get("scheme") != VERSION:
                if mark:
                    save(directory / "previous-score.json", mark)
                mark = final_review(row, src, plan, qa, directory)
                save(directory / "score.json", mark)
            ok = verdict(qa, mark)
            if mark.get("scheme") and "quality_ok" not in mark:
                from scoring import meets_standard
                mark["quality_ok"] = meets_standard(mark, qa["duration"])
                save(directory / "score.json", mark)
            note("review", row["sid"], sum(mark["rubric"]), ok)
            if ok:
                if repair:
                    require(all(qa["sha"] != m.get("sha") for m in record.get("reviews", [])),
                            "unchanged repaired film")
                req = request(meta, n, row, qa, mark)
                return dict(
                    row=row,
                    cut=plan,
                    qa=qa,
                    mark=mark,
                    previous_reviews=[m for _, m in feedback if isinstance(m, dict) and m.get("sha")],
                    req=req,
                    number=n,
                    folder=str(directory),
                    state="reviewed",
                    poster=thumb(directory / "qa01/check.jpg"),
                    reviewed_at=now().isoformat(),
                )
            feedback.append([plan, mark])
            save(root / "feedback.json", feedback)
            if not mark.get("safe") or sum(mark["rubric"]) < 65:
                break
            # A third full recut is justified only for a remaining, actionable near miss.
            if version == 2 and (
                not best_previous(feedback)
                or max((sum(m["rubric"]) for _, m in feedback if isinstance(m, dict)), default=0) < 85
            ):
                break
        except Unsuitable:
            raise
        except (ValueError, KeyError, IndexError, TypeError, AssertionError) as exc:
            feedback.append([load(directory / "plan.json"), issue(exc)])
        save(root / "feedback.json", feedback)
    raise Unsuitable(str(feedback[-1][1] if feedback else "No approval")[:160])


PREP = ENCODE = None


def init_worker(prep_gate, render_gate):
    global PREP, ENCODE
    PREP, ENCODE = prep_gate, render_gate


def make_job(job, prior, meta):
    from mobo_editor import EditorBusy

    row, root, n = job["row"], job["root"], job["number"]
    try:
        if (root / "source.json").is_file():
            src = prep(row, root)
        else:
            with PREP:
                src = prep(row, root)
        spans = windows(src)
        note("study ready", n, row["sid"], src["dur"], "longest clear",
             spans[0]["seconds"] if spans else 0, "repair", bool(row.get("repair_only")))
        slot = make_one(row, src, root, prior, meta, n)
        return "ok", slot
    except NoSourceToday:
        return "unavailable", "provider_no_video"
    except EditorBusy:
        return "busy", "editor at capacity"
    except (Unsuitable, ValueError) as exc:
        return "reject", issue(exc)
    except Exception as exc:
        traceback.print_tb(exc.__traceback__, limit=3)
        return "retry", issue(exc)


def work(rt, cos, d, meta, deadline):
    from production import backoff, board_jobs, choose, jobs, reach

    history = past()
    board = "board_day" in meta
    plan = load(d / "queue.json", [])
    if not board and not plan:
        # A legacy day may resume its own frozen choices, never seed a new broad pool.
        plan = load(d / "pool.json", [])
        require(plan, "missing legacy queue")
        save(d / "queue.json", plan)
    require(len(plan) == len({x["sid"] for x in plan}), "duplicate candidate")
    capacity = reach()
    save(d / "reach.json", dict(capacity, at=now().isoformat()))
    accepted = slots(d)
    tasks = [] if board else jobs(d, plan, accepted, history, capacity)
    target = meta["target"]
    next_board = 0
    rebuild = board
    occupied = {s["number"] for s in accepted}
    require(len(occupied) == len(accepted) and all(1 <= n <= target for n in occupied), "invalid slot")
    counts = collections.Counter(x["row"]["lang"] for x in accepted)
    workers = max(1, min(8, int(os.environ.get("MOBO_WORKERS", "6"))))
    ctx = multiprocessing.get_context("spawn")
    running = {}
    next_check = pause = outages = gaps = 0
    note("pipeline", workers, "workers", len(tasks), "available", capacity)
    # render and splice use relative paths and chdir. They must never share a process.
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=ctx,
        initializer=init_worker,
        initargs=(ctx.BoundedSemaphore(3), ctx.BoundedSemaphore(2)),
    ) as executor:
        while True:
            clock = time.time()
            watching = board and now().date().isoformat() == meta["board_day"] and clock < deadline
            if watching and clock >= next_board:
                try:
                    plan = refresh(rt, d, meta, history, now())
                    note("ranking", len(meta["resources"]), "resources", meta["target"], "planned",
                         len(plan), "versions", len(meta["unmapped"]), "mapping pending")
                except Exception as exc:
                    meta["board_error"] = issue(exc)
                    save(d / "meta.json", meta)
                    note("ranking refresh deferred", meta["board_error"])
                target = meta["target"]
                next_board = time.time() + 600
                rebuild = True
                export(d)
            if rebuild:
                tasks = board_jobs(d, plan, accepted, history, capacity, meta, running.values())
                rebuild = False
            if not running and not watching and (not tasks or len(accepted) >= target):
                break
            if clock >= next_check:
                if any(s["state"] != "verified" for s in slots(d)):
                    reconcile_day(rt, cos, d)
                next_check = time.time() + 60
            if clock < deadline and clock >= pause and len(running) < workers:
                if shutil.disk_usage(d).free < 55 * 1024**3:
                    note("storage reserve, waiting")
                    pause = clock + 120
                else:
                    while len(running) < workers and len(occupied) < target:
                        job = choose(tasks, occupied, target, counts, capacity, clock, prefer_older=gaps >= 2)
                        if not job:
                            break
                        if gaps >= 2:
                            gaps -= 2
                        row, n = job["row"], job["number"]
                        occupied.add(n)
                        counts[row["lang"]] += 1
                        note("dispatch", n, row["sid"], row["lang"], job["retry"])
                        if board:
                            row["join_hints"] = shared_hints(d, plan, row)
                            row["other_edits"] = [
                                dict(lang=item["row"]["lang"], angle=item["cut"]["angle"],
                                     payoff=item["cut"]["payoff"])
                                for item in accepted if item["row"]["resource"] == row["resource"]
                            ]
                        running[
                            executor.submit(make_job, job, history[row["sid"]], dict(meta, deadline=deadline))
                        ] = job
            if not running:
                if clock >= deadline:
                    break
                wake = min((x["after"] for x in tasks), default=next_board)
                time.sleep(min(30, max(1, max(pause, wake) - clock)))
                continue
            done, _ = wait(running, timeout=45, return_when=FIRST_COMPLETED)
            for future in done:
                job = running.pop(future)
                row, root, n = job["row"], job["root"], job["number"]
                sid = row["sid"]
                state, result = future.result()
                if state == "ok":
                    p = d / ("slot-%02d.json" % n)
                    require(
                        not p.exists() and result["number"] == n and result["row"]["sid"] == sid,
                        "number reserved",
                    )
                    require(all(x["qa"]["sha"] != result["qa"]["sha"] for x in accepted), "duplicate file")
                    require(verdict(result["qa"], result["mark"]), "failed review")
                    save(p, result)
                    accepted.append(result)
                    history[sid].append(result["cut"])
                    outages = next_check = 0
                    note("approved", n, sid, sum(result["mark"]["rubric"]))
                    continue
                occupied.remove(n)
                counts[row["lang"]] -= 1
                if state == "unavailable":
                    gaps += 1
                    note("no video", sid)
                    save(d / "unavailable" / (sid + ".json"),
                         dict(sid=sid, reason=result, time=now().isoformat()))
                    drop_temp(root)
                    continue
                if state in ("busy", "retry"):
                    outages += 1
                    note("defer", sid, result, job["retry"] + 1)
                    if state == "busy" or outages >= workers:
                        pause = time.time() + (300 if state == "busy" else 90)
                        outages = 0
                    if state == "busy" or job["retry"] < 3:
                        backoff(job, tasks, result, state == "busy")
                        continue
                    result = "infrastructure exhausted: " + result
                else:
                    outages = 0
                note("replace", sid, result)
                save(
                    d / ("repairs" if row.get("repair_only") else "rejects") / (sid + ".json"),
                    dict(
                        sid=sid,
                        reason=result,
                        time=now().isoformat(),
                        reviews=[load(f) for f in sorted(root.glob("v*/score.json"))],
                        feedback=load(root / "feedback.json", []),
                    ),
                )
                drop_temp(root)
            if done:
                rebuild = board
                export(d)
    return reconcile_day(rt, cos, d, True)


def operational_day(clock):
    # A systemd retry after midnight must finish the same production ledger.
    today = clock.strftime("%Y%m%d")
    prior = (clock.date() - dt.timedelta(days=1)).strftime("%Y%m%d")
    if (clock.hour, clock.minute) < (8, 25) and not (ROOT / "days" / today / "meta.json").exists():
        if (ROOT / "days" / prior / "meta.json").is_file():
            return prior
    return today


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["run", "check", "status", "preview", "report"])
    ap.add_argument("--date")
    opt = ap.parse_args()
    clock = now()
    active = operational_day(clock)
    opt.date = opt.date or (active if opt.action == "run" else clock.strftime("%Y%m%d"))
    stamp = dt.datetime.strptime(opt.date, "%Y%m%d")
    require(stamp.strftime("%Y%m%d") == opt.date, "invalid date")
    d = ROOT / "days" / opt.date
    if opt.action in ("status", "report"):
        if opt.action == "status":
            import json

            print(
                json.dumps(
                    view(d) if (d / "meta.json").exists() else {"date": opt.date, "state": "not started"},
                    ensure_ascii=False,
                )
            )
        elif (d / "report.csv").exists():
            print((d / "report.csv").read_text("utf-8-sig"), end="")
        return
    require(__debug__, "optimized mode disables checks")
    os.umask(0o077)
    import fcntl

    lock = (ROOT / "owner.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    rt = setup()
    if opt.action == "preview":
        q = ROOT / "preview"
        select(rt, q)
        print(load(q / "signals.json"))
        return
    cos = Artifacts()
    if opt.action == "check":
        require((d / "meta.json").is_file(), "missing batch")
        note(reconcile_day(rt, cos, d, True))
        return
    require(opt.date == active, "active date only")
    valid_owner(rt)
    # Other days have no new assignments. Reconcile the original receipts only.
    for pastday in sorted((ROOT / "days").glob("20??????"))[-3:]:
        if (
            pastday != d
            and (pastday / "meta.json").is_file()
            and any(x["state"] != "verified" for x in slots(pastday))
        ):
            for p in slot_files(pastday):
                x = load(p)
                if x["state"] in ("uncertain", "accepted", "waiting_duration"):
                    try:
                        advance(rt, cos, p, x)
                        if x["state"] == "verified":
                            drop_temp(Path(x["folder"]).parent)
                    except Exception as exc:
                        note("previous receipt", issue(exc))
            export(pastday, cos)
    meta = frozen_day(rt, d)
    deadline = dt.datetime.combine(
        stamp.date() + dt.timedelta(days=1), dt.time(7, 10), tzinfo=now().tzinfo
    ).timestamp()
    state = reconcile_day(rt, cos, d)
    if "board_day" in meta or state["reviewed"] < meta["target"]:
        state = work(rt, cos, d, meta, deadline)
    until = min(deadline, time.time() + 60 * 90)
    while state["reviewed"] > state["verified"] and time.time() < deadline:
        # Late duration jobs can finish after the usual 90 minutes. Once every
        # remaining request is accepted, this is strictly receipt readback.
        if time.time() >= until and not set(state["progress"]) <= {"verified", "waiting_duration"}:
            break
        time.sleep(110 if time.time() < until else 300)
        state = reconcile_day(rt, cos, d)
    state = reconcile_day(rt, cos, d, True)
    note("final", state["verified_today"], state["progress"], state["watch"])
    if (state["verified"] < meta["target"] or not state["watch"]
            or meta.get("unmapped") or meta.get("board_error")):
        sys.exit(3)


if __name__ == "__main__":
    main()
