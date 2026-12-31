"""Feed extra reviewed openings to a completed NetShort order that is short of cuts.

Operate in the same actor and runtime as the order. Use the native render queue
and let the coordinator submit materials. Never replace a previous task or receipt.
"""
import json

from ai_video_editing import smart_api, source_jobs, story_long
from ai_video_editing.runtime import check, owner, packed
from clip_batches import engine, netshort
from clip_batches.processing import editor_actor


def supplement(store, rt, actor, bid, target_id, reviews, *, apply=False, timing=None):
    actor = netshort.authorize(store.sources, actor)
    private = editor_actor(actor)
    with store.db() as db:
        row = db.execute("""SELECT b.config, t.* FROM targets t JOIN batches b ON b.id=t.batch
                          WHERE b.owner=? AND t.batch=? AND t.id=?""",
                         (owner(actor),bid,target_id)).fetchone()
        check(row, "target", "原任务不可用")
        t, s, cfg = [json.loads(row[k]) for k in ("target", "state", "config")]
        existing = db.execute("""SELECT o.id, m.state, m.material_id, m.receipt_id FROM outputs o
                               LEFT JOIN ai_youtube_final_material m ON m.task_id=o.id WHERE o.target=?""",
                              (target_id,)).fetchall()
    check(cfg.get("highlight_opening") and cfg["catalog"] == "netshort" and cfg["product_id"] == 3731
          and cfg["free_only"] and cfg["mode"] == "independent" and cfg["style"] == "long"
          and t["verified"] and t["catalog"] == "netshort" and cfg["intake"] == "auto",
          "scope", "仅适用麦芽高光独立剪辑")
    if len(s["items"]) >= t["count"]:
        return {"added": 0}
    check(row["done"] and row["error"] and not row["failures"] and not row["retry"] and not s["skipped"]
          and s["offset"] == len(t["episodes"]) and t["count"] == 2,
          "pending", "请先等原片分析、渲染及异常处理结束")
    check({r["id"] for r in existing} == {v["task_id"] for v in s["items"]}
          and all(r["state"] == "ready" and r["material_id"] and r["receipt_id"] for r in existing),
          "unconfirmed", "请先核对已有成片回执")
    check(t["episodes"] == store.sources.verify_range(cfg,t) and
          s["identity"] == engine._digest([owner(private),t["id"],t["catalog"],t["key"],t["episodes"],t["count"],cfg]),
          "changed", "剧集范围或任务参数已变更")
    group = []
    for ep in t["episodes"]:
        key = str(ep)
        screen = s["screens"][key]
        if screen["body_ok"] is not True:
            continue
        asset = rt.asset(s["jobs"][key]["asset_id"],private)
        job = source_jobs.read(rt,private,s["jobs"][key]["id"])
        snap = smart_api.snapshot(asset)
        check(job["status"] == "succeeded" and json.loads(job["snapshot"])["_stamp"] == snap["_stamp"]
              and screen["stamp"] == asset["sha256"], "changed", "请核对已审核的源片版本")
        snap.update(json.loads(job["result"]))
        check(snap.get("engine") == "multimodal", "model", "缺少剧情分析")
        snap.update(episode=ep, identity=(t["catalog"],t["key"]), asset=asset)
        group.append(snap)
        for review in reviews:
            if review["episode"] != ep:
                continue
            check(review["bid"] == bid and review["series"] == t["input_id"]
                  and review["sha256"] == screen["stamp"], "source", "复审与原剧不匹配")
            for h in review["hooks"]:
                a, b = h["start_ms"], h["end_ms"]
                check(0 <= a < b <= asset["duration_ms"] and 3000 <= b-a <= 5000
                      and 90 <= story_long.frame(b)-story_long.frame(a) <= 150
                      and any(c["start_ms"] == h["anchor"] and c["end_ms"] > a and c["start_ms"] < b
                              for c in snap["candidates"])
                      and any(p.get("score") == h["score"] and p.get("reason","")[:160] == h["reason"]
                              for p in review["review"]["openings"])
                      and h["origin"] == "second_review" and 80 <= h["score"] <= 100 and h["reason"],
                      "review", "请核对高光时间、复审和对白依据")
                if all(a >= v["end_ms"] or b <= v["start_ms"] for v in screen["hooks"]):
                    screen["hooks"].append(h)

    params = cfg
    if timing:
        seconds = timing["seconds"]
        check(len(s["items"]) == 1 and type(seconds) is int
              and cfg["min_seconds"] <= seconds <= cfg["max_seconds"],
              "duration", "补剪时长不在本批范围内")
        params = dict(cfg, min_seconds=seconds, max_seconds=seconds)
    plan = engine._plan(rt,private,group,t,params,s)
    if not plan:
        return {"added": 0}
    if timing:
        first = plan[0][1]["body_frames"][0]
        check(first[:2] == [timing["episode"],story_long.frame(timing["start_ms"])],
              "scene", "与复看的场景入点不一致")
    check(len(s["items"])+len(plan) <= t["count"], "count", "超过目标数")
    details = [ref["segments"] for unit,ref in plan]
    if not apply:
        return {"preview": details}
    # Repeat only the last planning page with fresh evidence. Prior receipts,
    # checkpoints, episode verdicts and completed items all stay in place.
    with store.db(True) as db:
        if timing:
            # Preserve the reviewed cut point. Record the native rendering
            # receipt with an idempotency key scoped to this missing slot.
            check(db.execute("SELECT 1 FROM targets WHERE id=? AND done=1 AND state=? AND target=?",
                             (target_id,row["state"],row["target"])).fetchone(),
                  "conflict","原剪辑进度已变化")
            ticket = dict(operation_id=engine._digest([target_id,"timed",len(s["items"])]),
                          identity=engine._digest([s["identity"],plan[0][1]["script"]]))
            receipt = engine._render(rt,private,ticket,plan,t["episodes"],s)
            s["items"].extend(receipt["items"])
            stage = "渲染中 1/2"
        else:
            s["offset"] = ((len(t["episodes"])-1)//12)*12
            s["attempt"] += 1
            stage = "AI 选段 · 补充高光"
        changed = db.execute("""UPDATE targets SET state=?, stage=?,done=0,next_at=0
                            WHERE id=? AND batch=? AND done=1 AND retry=0 AND state=? AND target=?
                            AND EXISTS(SELECT 1 FROM batches WHERE id=? AND owner=? AND config=?)""",
                             (packed(s), stage, target_id, bid, row["state"], row["target"],
                              bid,owner(actor),row["config"])).rowcount
        check(changed == 1,"conflict","批次进度变化，请核对最新结果")
    return {"added": len(plan), "planned": details}
