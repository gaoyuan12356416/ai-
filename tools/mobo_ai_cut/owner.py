"""Single scheduler owner. Keep each day's immutable slots and signed review evidence."""

import argparse
import collections
import datetime as dt
import fcntl
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from common import ROOT, TARGET, save, load, require, now, setup, current
from director import refine, Unsuitable, write_cut, final_review, verdict, too_close
from library import Artifacts, request, valid_owner, advance
from report import slots, export, view, thumb
from render import render
from sample import study
from selection import select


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
                target=TARGET - prior,
                prior_today=prior,
                created=now().isoformat(),
                prefix=f"drama-materials/social/moboreels/{d.name}/{secrets.token_hex(12)}/",
            ),
        )
    meta = load(p)
    require(
        meta["target"] + meta["prior_today"] == TARGET and meta["tag"] == f"CODEX_MOBO_{d.name}_D",
        "target mismatch",
    )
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
        and re.fullmatch(r"\d{3,5}-\d+", root.name),
        "scratch path",
    )
    shutil.rmtree(root)


def reconcile_day(rt, cos, d, final=False):
    for p in sorted(d.glob("slot-??.json")):
        x = load(p)
        if x["state"] == "verified":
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
            or state["verified"] == state["target"]
            or (state["verified"] and state["verified"] % 10 == 0)
            else None,
        )
    except Exception as e:
        note("report error", issue(e))
        export(d)
    return view(d)


def candidate_queue(d, rows, history):
    counts = collections.Counter(x["row"]["sid"] for x in slots(d))
    skip = {x["sid"] for x in (load(f) for f in (d / "rejects").glob("*.json"))}
    # Alternate cuts compete on historical performance and available unused footage.
    q = []
    for i, row in enumerate(rows):
        sid = row["sid"]
        q.append((i, i + 1, 1, row))
        if row["priority"] >= 36 and row["pay"] >= 8:
            q.append((i + 14.5, len(rows) + i + 1, 2, row))
    for _, idx, which, row in sorted(q):
        sid = row["sid"]
        if sid in skip or counts[sid] >= which or (d / "rejects" / (sid + ".json")).exists():
            continue
        if which == 2 and (not history[sid] or len(history[sid]) >= 3):
            continue
        # Only promote fresh variants when a materially different timeline is feasible.
        if len(history[sid]) >= 4 and idx > 100:
            continue
        yield idx, row


def prep(row, root):
    # Separate catalog client for prefetch. All paths are absolute.
    rt = setup()
    src = study(rt, row, root)
    return src


def make_one(row, src, root, history, meta, n):
    feedback = []
    if history and src["dur"] < 705:
        raise Unsuitable("insufficient distinct footage for another long edit")
    for version in (1, 2, 3):
        directory = root / f"v{version}"
        try:
            plan = load(directory / "plan.json")
            if not plan:
                plan = write_cut(row, src, root, history, feedback)
                plan = refine(row, src, root, plan, feedback)
            require(not any(too_close(plan, x) for x in history), "insufficient story variation")
            require(
                not any(
                    last[0]
                    and last[0].get("cold") == plan["cold"]
                    and last[0].get("body") == plan["body"]
                    and last[0].get("hook") == plan["hook"]
                    and last[0].get("close") == plan["close"]
                    for last in feedback
                ),
                "unchanged rejected plan",
            )
            note("edit", n, row["sid"], version, plan["seconds"])
            qa = load(directory / "qa01/record.json")
            if not qa:
                qa = render(row, plan, root, directory, meta["tag"], n)
            mark = load(directory / "score.json")
            if not mark:
                mark = final_review(row, src, plan, qa, directory)
                save(directory / "score.json", mark)
            ok = verdict(qa, mark)
            note("review", row["sid"], sum(mark["rubric"]), ok)
            if ok:
                req = request(meta, n, row, qa, mark)
                return dict(
                    row=row,
                    cut=plan,
                    qa=qa,
                    mark=mark,
                    req=req,
                    number=n,
                    folder=str(directory),
                    state="reviewed",
                    poster=thumb(directory / "qa01/check.jpg"),
                    reviewed_at=now().isoformat(),
                )
            feedback.append([plan, mark])
            if not mark.get("safe") or sum(mark["rubric"]) < 65:
                break
        except Unsuitable:
            raise
        except (ValueError, KeyError, IndexError, TypeError, AssertionError) as exc:
            feedback.append([load(directory / "plan.json"), issue(exc)])
        save(root / "feedback.json", feedback)
    raise Unsuitable(str(feedback[-1][1] if feedback else "No approval")[:160])


def work(rt, cos, d, meta, deadline):
    history = past()
    from mobo_editor import selection, EditorBusy

    raw = load(d / "pool.json") or select(rt, d)
    # Keep the original input order fixed across restarts once chosen.
    queue = d / "queue.json"
    if not queue.exists():
        plan = selection(d, raw)
        save(queue, plan)
    else:
        plan = load(queue)
    candidates = iter(candidate_queue(d, plan, history))
    errors = 0

    def start_next(executor):
        pair = next(candidates, None)
        if not pair:
            return None
        idx, row = pair
        root = d / "scratch" / ("%04d-%s" % (idx, row["sid"]))
        return row, root, executor.submit(prep, row, root)

    with ThreadPoolExecutor(max_workers=1) as executor:
        nxt = start_next(executor)
        while nxt and len(slots(d)) < meta["target"] and time.time() < deadline:
            row, root, future = nxt
            n = len(slots(d)) + 1
            sid = row["sid"]
            nxt = None
            try:
                src = future.result()
                if n < meta["target"]:
                    nxt = start_next(executor)
                current(rt, row)
                note("study ready", n, sid, src["dur"])
                while True:
                    try:
                        slot = make_one(row, src, root, history[sid], meta, n)
                        break
                    except EditorBusy:
                        note("max capacity wait", sid)
                        if time.time() + 300 > deadline:
                            return reconcile_day(rt, cos, d, True)
                        time.sleep(300)
                p = d / ("slot-%02d.json" % n)
                require(not p.exists(), "number reserved")
                require(all(x["qa"]["sha"] != slot["qa"]["sha"] for x in slots(d)), "duplicate file")
                save(p, slot)
                history[sid].append(slot["cut"])
                errors = 0
            except Exception as exc:
                note("replace", sid, issue(exc))
                if not isinstance(exc, (Unsuitable, ValueError)):
                    errors += 1
                    traceback.print_tb(exc.__traceback__, limit=3)
                else:
                    errors = 0
                # Infrastructure faults must not exhaust the catalog.
                if errors >= 3:
                    raise RuntimeError("consecutive infrastructure errors") from None
                save(
                    d / "rejects" / (sid + ".json"),
                    {
                        "sid": sid,
                        "reason": issue(exc),
                        "time": now().isoformat(),
                        "reviews": [load(f) for f in sorted(root.glob("v*/score.json"))],
                        "feedback": load(root / "feedback.json", []),
                    },
                )
                drop_temp(root)
            reconcile_day(rt, cos, d)
            if not nxt and len(slots(d)) < meta["target"] and time.time() < deadline:
                nxt = start_next(executor)
    return reconcile_day(rt, cos, d, True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["run", "check", "status", "preview", "report"])
    ap.add_argument("--date", default=now().strftime("%Y%m%d"))
    opt = ap.parse_args()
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
    require(opt.date == now().strftime("%Y%m%d"), "active date only")
    valid_owner(rt)
    # Other days have no new assignments. Reconcile the original receipts only.
    for pastday in sorted((ROOT / "days").glob("20??????"))[-3:]:
        if (
            pastday != d
            and (pastday / "meta.json").is_file()
            and any(x["state"] != "verified" for x in slots(pastday))
        ):
            for p in sorted(pastday.glob("slot-??.json")):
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
        now().date() + dt.timedelta(days=1), dt.time(7, 45), tzinfo=now().tzinfo
    ).timestamp()
    state = reconcile_day(rt, cos, d)
    if state["reviewed"] < meta["target"]:
        state = work(rt, cos, d, meta, deadline)
    until = min(deadline, time.time() + 60 * 90)
    while state["reviewed"] > state["verified"] and time.time() < until:
        time.sleep(110)
        state = reconcile_day(rt, cos, d)
    state = reconcile_day(rt, cos, d, True)
    note("final", state["verified_today"], state["progress"], state["watch"])
    if state["verified_today"] < TARGET or not state["watch"]:
        sys.exit(3)


if __name__ == "__main__":
    main()
