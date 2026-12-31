"""Drive the editor's existing per-source and GPU queues without a second publisher.

The caller supplies a frozen target and a private, batch-scoped editor actor.
Keep the original initiator separately for product intake. Every step returns
JSON state, and each render wave is recoverable from the editor DB itself.
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import json
import logging
import sqlite3
import time
from itertools import groupby

from ai_video_editing import (
    catalog_imports,
    runtime,
    smart_api,
    smart_model,
    source_jobs,
    story_long,
    story_planner as story,
    story_scenes,
)
from ai_video_editing.smart_common import SmartError
from . import dw_highlight, dw_romance, recap

KIND = "clip-batch-render"
FULL_SERIES = {dw_romance.STYLE: dw_romance, dw_highlight.STYLE: dw_highlight, "dw_recut": dw_highlight, recap.STYLE: recap}
LOG = logging.getLogger(__name__)


def _strategy(config):
    if config.get("highlight_opening") and config.get("catalog") == "netshort":
        return dw_highlight
    return FULL_SERIES.get(config["style"])


def fill_import_slots(rt, actor, target, episodes):
    """Use free places for a started full-series target, in episode order.

    Regular page submission is atomic. A full 12-episode page otherwise needs
    12 places to open simultaneously, and can lose them to a fresh title.
    Never reset a previous import, including a failed one.
    """
    who = runtime.owner(actor)
    with rt.db(True) as db:
        active = db.execute(
            "SELECT count(*) FROM catalog_imports WHERE owner=? AND status IN ('queued','downloading','ns_queued','ns_downloading')",
            (who,),
        ).fetchone()[0]
        limit = catalog_imports.queue_limit(who)
        if active >= limit:
            return
        existing = {r[0] for r in db.execute(
            "SELECT episode FROM catalog_imports WHERE owner=? AND product=? AND source_key=?",
            (who, target["catalog"], target["key"]),
        )}
        missing = [n for n in episodes if n not in existing][:min(20, limit - active)]
        if missing:
            catalog_imports.submit_rows(
                db, actor, dict(product=target["catalog"], key=target["key"], episodes=missing)
            )


def _digest(value):
    return hashlib.sha256(runtime.packed(value).encode()).hexdigest()


def _fingerprint(segments, hashes):
    """Hash the frames actually shown. Clip IDs, zoom and artificial splits don't count."""
    spans = []
    for item in segments:
        key = hashes[item["source_id"]]
        start = story_long.frame(item["start_ms"])
        end = story_long.frame(item["end_ms"])
        if spans and spans[-1][0] == key and spans[-1][2] == start:
            spans[-1][2] = end
        else:
            spans.append([key, start, end])
    return _digest(spans)


def _describe(segments):
    def stamp(ms):
        seconds = ms // 1000
        return f"{seconds // 60:02}:{seconds % 60:02}.{ms % 1000:03}"

    labels = []
    for ep, span in groupby(segments, key=lambda x: x["episode"]):
        intervals = [f"{stamp(s['start_ms'])}–{stamp(s['end_ms'])}" for s in span]
        labels.append(f"第{ep}集 " + "、".join(intervals))
    return " / ".join(labels)


def _hook_options(rt, actor, group, config):
    # Measure and review each shortlist once, then vary both endpoints and the
    # actual sequence of episodes. Rotating the opening alone repeats quickly.
    evidence = story.candidate_evidence(rt, actor, group)
    windows = []
    for i in range(len(group)):
        raw = 0
        for j in range(i, len(group)):
            raw += group[j]["duration_ms"]
            if raw >= config["min_seconds"] * 1000:
                windows.append(group[i : j + 1])
    # Try different opening episodes before asking the same window for alternatives.
    windows.sort(key=lambda w: (-len(w), w[0]["episode"]))
    for opening, ending in ((0, 0), (1, 1), (0, 1), (1, 0), (2, 0), (0, 2), (2, 2)):
        for window in windows:
            if opening >= len(window[0]["shortlist"]) or ending >= len(window[-1]["shortlist"]):
                continue
            clip = dict(seconds=config["max_seconds"], opening_take=opening, ending_take=ending)
            spans, _, conflicts, _ = story.select(rt, actor, window, clip, 0, *evidence)
            if spans and not conflicts:
                yield spans


def _long_options(rt, actor, group, config):
    # Do not bridge holes in a continuous chronology. Keep the editor's
    # measured title-card trims and frame-accurate scene boundaries.
    low, high = config["min_seconds"] * 1000, config["max_seconds"] * 1000
    for _, run in groupby(enumerate(group), key=lambda pair: pair[1]["episode"] - pair[0]):
        sources = [src for i, src in run]
        if sum(s["duration_ms"] for s in sources) < low:
            continue
        original, notes = story_long.continuous(rt, actor, sources)
        choices = []
        for i in range(len(original)):
            for j in range(i + 1, len(original) + 1):
                spans = original[i:j]
                duration = story_long.output_ms(spans)
                if duration >= low:
                    choices.append((i, j, duration))
                if duration > high:
                    break
        if not choices:
            continue

        # Prefer a closing beat supported by the source analysis.
        def rank(choice):
            i, j, duration = choice
            tail = sources[j - 1]
            suspense = any(
                c["tag"] in ("cliffhanger", "turn", "conflict")
                and c["anchor_ms"] > tail["duration_ms"] * 0.7
                for c in tail["candidates"]
            )
            return (suspense, duration)

        for i, j, duration in sorted(choices, key=rank, reverse=True):
            if duration <= high:
                yield original[i:j]
        # Additional AI scene routes can preserve continuity when whole episodes
        # don't fit or the requested number of unique timelines is larger.
        i, j, _ = max(choices, key=rank)
        profile = dict(strategy_version=3, seconds=config["max_seconds"])
        # Warm the shared route cache once. A failed proposal isn't cached by
        # the studio, so don't repeat it for every opening/ending combination.
        if not any(smart_model.model_config()[:2]) or not story_scenes.routes(
            rt, actor, sources[i:j], profile
        ):
            continue
        for opening, ending in ((0, 0), (1, 0), (0, 1), (1, 1)):
            clip = dict(profile, opening_take=opening, ending_take=ending)
            spans, _, conflicts, _ = story_long.edit(
                rt, actor, sources[i:j], clip, 0, (original[i:j], notes)
            )
            if not conflicts:
                yield spans


def _plan(rt, actor, group, target, config, state):
    remaining = target["count"] - len(state["items"])
    variants = 1 if config["mode"] == "independent" else config["variants"]
    needed = (remaining + variants - 1) // variants
    strategy = _strategy(config)
    if not group or (not strategy and sum(s["duration_ms"] for s in group) < config["min_seconds"] * 1000):
        return []
    hashes = {s["source_id"]: s["asset"]["sha256"] for s in group}
    if strategy is recap:
        unit, ref = recap.plan(rt, actor, group, target, config, state["screens"])
        ref.update(script=_fingerprint(unit["clips"], hashes), segments=_describe(unit["clips"]))
        return [(unit, ref)]
    used = {item["script"] for item in state["items"]}
    candidates = _long_options if config["style"] == "long" else _hook_options
    options = (
        strategy.options(rt, actor, group, config, state, target["count"])
        if strategy else candidates(rt, actor, group, config)
    )
    selected = []
    for spans in options:
        duration = story_long.output_ms(spans)
        if duration < (config["min_seconds"] or 0) * 1000 or (
                config["max_seconds"] is not None and duration > config["max_seconds"] * 1000):
            continue
        signature = _fingerprint(spans, hashes)
        if signature in used:
            continue
        used.add(signature)
        selected.append((signature, spans))
        if len(selected) >= needed:
            break

    units = []
    for n, (signature, spans) in enumerate(selected):
        copies = min(variants, remaining)
        if config["mode"] == "mixed":
            copies = min(copies, (remaining + len(selected) - n - 1) // (len(selected) - n))
        for zoom in story.VARIANT_ZOOM[:copies]:
            index = 1 + len(units) + len(state["items"])
            unit = {
                "id": f"cb_{index}",
                "title": f"{target['title'][:145]} · {target['language']} · 投放素材 {index}",
                "series_code": group[0]["series_code"],
                "clips": [
                    dict(
                        source_id=s["source_id"],
                        start_ms=s["start_ms"],
                        end_ms=s["end_ms"],
                        zoom_percent=zoom,
                    )
                    for s in spans
                ],
            }
            ref = dict(script=signature, segments=_describe(spans), duration_ms=story_long.output_ms(spans))
            if strategy:
                unit["composition"] = strategy.composition(spans, target["language"])
                stamp = hashes[spans[0]["source_id"]]
                stamp = strategy.opening_key(stamp, spans[0])
                ref["opening_ms"] = story_long.output_ms(spans[:1])
                if config.get("recut",{}).get("source") == "romance_catalog":
                    ref["action"] = dw_romance.movement(spans[0])
                ref.update(
                    opening_hash=stamp,
                    body_frames=dw_romance.body_frames(spans[1:]),
                    segments=f"前置 · {_describe(spans[:1])} {spans[0]['reason']} / 正文 · {_describe(spans[1:])}",
                )
            units.append((unit, ref))
            remaining -= 1
    return units


def _render(rt, actor, ticket, planned, page, state):
    """Record projects, their tasks and the idempotency receipt in one transaction.

    Runtime.render enrolls a default social product unconditionally. The batch
    service is the only owner of delivery here, including the manual review path.
    """
    groups = []
    for i in range(0, len(planned), 100):
        chunk = planned[i : i + 100]
        units = rt.normalize([u for u, _ in chunk], actor)
        groups.append((units, [ref for _, ref in chunk]))

    def write(db, who):
        items = []
        for units, refs in groups:
            pid = runtime.ident("ap")
            db.execute(
                "INSERT INTO projects(id,owner,name,units,version,updated) VALUES(?,?,?,?,1,?)",
                (pid, who, units[0]["title"], runtime.packed(units), time.time()),
            )
            for unit, ref in zip(units, refs):
                tid = runtime.ident("at")
                db.execute(
                    "INSERT INTO tasks(id,owner,project,version,unit_id,unit_data,status,created) "
                    "VALUES(?,?,?,1,?,?,'queued',?)",
                    (tid, who, pid, unit["id"], runtime.packed(unit), time.time()),
                )
                items.append(dict(ref, task_id=tid))
        keys = {str(ep) for ep in page}
        return dict(
            items=items,
            jobs={k: v for k, v in state["jobs"].items() if k in keys},
            skipped={k: v for k, v in state["skipped"].items() if k in keys},
        )

    return rt.receipt(actor, KIND, ticket, write)


def _outputs(rt, actor, items, retry):
    rows = {}
    with rt.db() as db:
        for i in range(0, len(items), 400):
            ids = [v["task_id"] for v in items[i : i + 400]]
            placeholders = ",".join("?" for _ in ids)
            for row in db.execute(
                f"SELECT id,status,error FROM tasks WHERE owner=? AND id IN ({placeholders})",
                (runtime.owner(actor), *ids),
            ):
                rows[row["id"]] = row
    results = []
    for item in items:
        tid = item["task_id"]
        row = rows.get(tid)
        runtime.check(row, "task_missing", "未找到本批成片回执，请核对任务归属", 409)
        if retry and row["status"] == "failed":
            status = rt.retry(actor, tid)["item"]["status"]
        else:
            status = row["status"]
        status = {"completed": "ready", "failed": "failed"}.get(status, "running")
        url = "/api/clip-batches/media/" + tid if status == "ready" else ""
        results.append(
            dict(
                item,
                status=status,
                url=url,
                download_url=url + "?download=1" if url else "",
                error=row["error"] if status == "failed" else "",
            )
        )
    return results


class Engine:
    def __init__(self, rt):
        self.rt = rt

    def step(self, actor, config, target, state, retry=False):
        """Poll or advance one frozen drama/language; never call from an HTTP handler."""
        rt = self.rt
        runtime.check(actor.get("user_id"), "login_required", "缺少剪辑任务发起人", 401)
        actor = dict(actor, tenant_key=str(actor.get("tenant_key") or ""), user_id=str(actor["user_id"]))
        parent = config.get("edit_mode") == "parent_v1"
        # For an original-length cut the sole source is the selected ad asset.
        episodes = [target["parent"]["id"]] if parent else sorted(set(target["episodes"]))
        if config["style"] == "dw_recut" and target.get("channel_max_seconds"):
            config = dict(config, max_seconds=min(config["max_seconds"], target["channel_max_seconds"]))
        count = target["count"]
        identity = _digest(
            [runtime.owner(actor), target["id"], target["catalog"], target["key"], episodes, count, config]
        )
        state = (
            json.loads(runtime.packed(state))
            if state
            else dict(identity=identity, items=[], jobs={}, skipped={}, offset=0, attempt=0, carry=[])
        )
        if config["style"] == "dw_recut":
            state.setdefault("recut_history", target.get("history", []))
        runtime.check(state["identity"] == identity, "target_changed", "剪辑目标与已保存的批次不一致", 409)
        runtime.check(
            count > 0 and 1 <= config["variants"] <= len(story.VARIANT_ZOOM),
            "config_invalid",
            "请检查素材数量和每套版本数",
        )
        if retry and state["skipped"] and len(state["items"]) < count:
            # Preserve every accepted task. Only failed source jobs are re-opened.
            state.update(
                offset=0,
                carry=[],
                attempt=state["attempt"] + 1,
                retry_episodes=list(state["skipped"]),
                skipped={},
            )
        stage = ""
        if state["offset"] < len(episodes) and len(state["items"]) < count:
            stage = self._advance(actor, config, target, episodes, state)
        outputs = _outputs(rt, actor, state["items"], retry)
        ready = sum(o["status"] == "ready" for o in outputs)
        failed = sum(o["status"] == "failed" for o in outputs)
        short = count - len(outputs)
        planned = not short or state["offset"] == len(episodes)
        done = planned and ready + failed == len(outputs)
        problems = []
        if planned and short:
            if config["style"] == dw_romance.STYLE:
                screens = state.get("screens", {})
                hooks = sum(len(dw_romance.hooks_for(s)) for s in screens.values())
                failed_reviews = sum(s.get("review_failed", 0) for s in screens.values())
                problems.append(f"通过筛选的亲密戏开场 {hooks} 个，满足时长且正文不同的剪法还缺 {short} 条")
                if failed_reviews:
                    problems.append(f"{failed_reviews} 段开场复核失败，未采用")
            elif _strategy(config) is dw_highlight:
                hooks = sum(len(s["hooks"]) for s in state.get("screens", {}).values())
                problems.append(f"找到 {hooks} 个高光开场，满足时长、剧情连续且正文不同的剪法还缺 {short} 条")
            else:
                problems.append(f"可用独立剪法不足，缺 {short} 条")
            if state["skipped"]:
                problems.append(
                    f"{len(state['skipped'])} 集不可用，" + next(iter(state["skipped"].values()))
                )
        if failed:
            problems.append(f"{failed} 条渲染失败，可单独重试")
        if done:
            stage = "剪辑完成" if ready == count else "部分完成" if ready else "未能出片"
        elif planned:
            stage = f"渲染中 {ready}/{len(outputs)}"
        elif not stage:
            stage = "准备后续剧集"
        fraction = max(len(outputs) / count, state["offset"] / max(1, len(episodes)))
        progress = max(state.get("source_progress", 0), round(40 * fraction + 60 * ready / count))
        return dict(
            state=state,
            stage=stage,
            progress=min(99, progress) if not done else round(ready * 100 / count),
            done=done,
            error="，".join(problems),
            outputs=outputs,
        )

    def _advance(self, actor, config, target, episodes, state):
        rt = self.rt
        start = state["offset"]
        strategy = _strategy(config)
        width = 12 if config["style"] == "long" or strategy else 6
        end = min(start + width, len(episodes))
        page = episodes[start:end]
        ticket = {
            "operation_id": _digest([target["id"], state["attempt"], start]),
            "identity": state["identity"],
        }
        with rt.db() as db:
            prior = db.execute(
                "SELECT receipt,digest FROM operations WHERE owner=? AND kind=? AND op=?",
                (runtime.owner(actor), KIND, ticket["operation_id"]),
            ).fetchone()
        if prior:
            # The process may have exited after editor commit but before the
            # parent checkpoint. Never re-plan a wave that already has tasks.
            runtime.check(
                prior["digest"] == _digest(ticket),
                "operation_conflict",
                "该批次已有不同配置的剪辑回执，请先核对",
                409,
            )
            saved = json.loads(prior["receipt"])
            state["items"].extend(saved["items"])
            state["jobs"].update(saved["jobs"])
            state["skipped"].update(saved["skipped"])
            state["offset"] = end
            self._carry(config, state, page, width)
            return ""

        if config.get("edit_mode") == "parent_v1":
            from . import parent_edit
            if state.get("planning") != ticket["operation_id"]:
                state["planning"] = ticket["operation_id"]
                return "AI 选段 · 原片顺剪"
            asset = rt.local_asset(target["parent"]["id"], actor)
            runtime.check(asset["sha256"] == target["parent"]["sha256"], "parent", "母片已变更", 409)
            unit, ref = parent_edit.plan(rt, target, asset, config["max_seconds"])
            ref["script"] = _fingerprint(unit["clips"], {asset["id"]: asset["sha256"]})
            receipt = _render(rt, actor, ticket, [(unit, ref)], [], state)
            state.update(items=receipt["items"], offset=end)
            return ""

        lookahead = max(1, min(6, int(os.getenv("CLIP_LOOKAHEAD_PAGES", "1"))))
        if strategy and (start or state["jobs"]) and (lookahead > 1 or state.get("planning") != ticket["operation_id"]):
            try:
                fill_import_slots(rt, actor, target, episodes[start:end + lookahead * width])
            except (runtime.Fault, sqlite3.Error) as exc:
                LOG.warning("Lookahead skipped for %s (%s)", target["id"], type(exc).__name__)
        if not strategy or state.get("planning") != ticket["operation_id"]:
            try:
                waiting = self._sources(actor, target, state, page)
            except runtime.Fault as exc:
                if exc.code == "catalog_queue_full":
                    return "等待剧集导入队列"
                raise
            if waiting:
                return waiting
        if state.get("planning") != ticket["operation_id"]:
            state["planning"] = ticket["operation_id"]
            return f"AI 选段 · 第{page[0]}–{page[-1]}集"

        def source(ep):
            key = str(ep)
            job = source_jobs.read(rt, actor, state["jobs"][key]["id"])
            asset = rt.asset(state["jobs"][key]["asset_id"], actor)
            snap = smart_api.snapshot(asset)
            runtime.check(
                job["status"] == "succeeded" and json.loads(job["snapshot"])["_stamp"] == snap["_stamp"],
                "source_changed",
                "剧集与 AI 分析回执不一致，请核对原片",
                409,
            )
            snap.update(json.loads(job["result"]))
            snap.update(episode=ep, identity=(target["catalog"], target["key"]), asset=asset)
            return snap

        selected = state["carry"] + page
        if strategy:
            # Only the coordinator mutates the checkpoint. Keep episode order
            # regardless of which inference finishes first.
            screens = state.setdefault("screens", {})
            width_screen = max(1, min(12, int(os.getenv("CLIP_SCREEN_WORKERS", "1"))))
            pending = [ep for ep in page if str(ep) not in state["skipped"] and str(ep) not in screens]
            if pending:
                retry = None
                with ThreadPoolExecutor(max_workers=width_screen) as pool:
                    work = [(ep, pool.submit(lambda n: strategy.screen(rt, actor, source(n)), ep))
                            for ep in pending[:width_screen]]
                    for ep, future in work:
                        key = str(ep)
                        try:
                            screens[key] = future.result()
                        except (SmartError, runtime.Fault, ValueError, OSError) as exc:
                            if getattr(exc, "status", None) in (429, 502, 503, 504):
                                attempts = state.setdefault("screen_attempts", {})
                                attempts[key] = attempts.get(key, 0) + 1
                                if attempts[key] < 3:
                                    retry = retry or ep
                                    continue
                            state["skipped"][key] = f"第{ep}集：" + getattr(exc, "message", "画面筛选失败")[:100]
                if retry:
                    return f"AI 选段 · 第{retry}集筛选重试"
                label = "剧情解说" if strategy is recap else "剧情高光" if strategy is dw_highlight else "亲密戏"
                return f"AI 选段 · {label}筛选 {len(screens) + len(state['skipped'])}/{len(episodes)}"
            if end < len(episodes):
                state["offset"] = end
                return "准备后续剧集"
            selected = episodes
        group = [source(ep) for ep in selected if str(ep) not in state["skipped"]]
        if strategy:
            runtime.check(
                all(screens[str(s["episode"])]["stamp"] == s["asset"]["sha256"] for s in group),
                "source_changed", "开场筛选后原片发生变更，请核对片源", 409,
            )
        if strategy is recap and group and state.get("writing") != ticket["operation_id"]:
            state["writing"] = ticket["operation_id"]
            return "AI 选段 · 串联剧情、复核解说与同步配音"
        planned = _plan(rt, actor, group, target, config, state)
        receipt = _render(rt, actor, ticket, planned, page, state)
        state["items"].extend(receipt["items"])
        state["jobs"].update(receipt["jobs"])
        state["skipped"].update(receipt["skipped"])
        state["offset"] = end
        self._carry(config, state, page, width)
        return ""

    @staticmethod
    def _carry(config, state, page, width):
        # A long timeline may span more than two import pages, e.g. thirty
        # 20-second episodes. Keep enough earlier sources across these seams.
        candidates = [ep for ep in state["carry"] + page if str(ep) not in state["skipped"]]
        if config["style"] == "long" and not config.get("highlight_opening") and candidates:
            duration = 0
            for n, ep in enumerate(reversed(candidates), 1):
                duration += state["jobs"].get(str(ep), {}).get("duration", 0)
                if n >= width and duration >= config["max_seconds"] * 1000:
                    break
            width = n
        state["carry"] = candidates[-width:]

    def _sources(self, actor, target, state, page):
        rt = self.rt
        rows = catalog_imports.submit(
            rt, actor, dict(product=target["catalog"], key=target["key"], episodes=page)
        )["items"]
        ready = analyzed = 0
        for row in rows:
            ep = str(row["episode"])
            if ep in state["skipped"]:
                continue
            again = ep in state.get("retry_episodes", ())
            if row["status"] == "failed":
                if again:
                    catalog_imports.retry(rt, actor, row["id"])
                    state["retry_episodes"].remove(ep)
                else:
                    state["skipped"][ep] = f"第{ep}集：" + row["error"][:100]
                continue
            if row["status"] != "ready":
                continue
            ready += 1
            aid = row["asset_id"]
            if ep not in state["jobs"] or again:
                job = source_jobs.enqueue(rt, actor, aid, retry=again)
                state["jobs"][ep] = dict(
                    id=job["id"], asset_id=aid, duration=json.loads(job["snapshot"])["duration_ms"]
                )
                if again:
                    state["retry_episodes"].remove(ep)
            else:
                job = source_jobs.read(rt, actor, state["jobs"][ep]["id"])
            if job["status"] == "failed":
                state["skipped"][ep] = f"第{ep}集：" + job["error"][:100]
            elif job["status"] == "succeeded":
                result = json.loads(job["result"])
                if result.get("engine") != "multimodal":
                    state["skipped"][ep] = f"第{ep}集暂无 AI 剧情判断，请稍后重试"
                else:
                    analyzed += 1
        blocked = sum(str(ep) in state["skipped"] for ep in page)
        state["source_progress"] = max(
            state.get("source_progress", 0), round((ready * 10 + analyzed * 20) / len(page))
        )
        if analyzed + blocked < len(page):
            if ready < len(page) - blocked:
                return f"导入剧集 {ready}/{len(page)}"
            return f"AI 剧情分析 {analyzed}/{len(page)}"
        return ""
