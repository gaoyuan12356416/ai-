"""Read-only projection of the existing MoboReels scheduler's production ledger.

The API limits this adapter to administrators. Only mobo-ai-cut.service owns
reservations, file acceptance and intake. Never import its mutating CLI here.
"""

import datetime as dt
import json
import re
import subprocess
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path

ROOT = Path("/mnt/data-disk/mobo-ai-cut")
TZ = dt.timezone(dt.timedelta(hours=8))
NAME = "MoboReels 每日推荐剧剪辑"
OWNER = "MoboReels 自动任务"
LEGACY_TARGET = 50
COS = "https://ads-ai-1306474899.cos.ap-hongkong.myqcloud.com/"
PUBLIC = "https://ads-ai.yingliang.tech/"
READ_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError)


def _now():
    return dt.datetime.now(TZ)


@lru_cache(maxsize=1)
def _units(bucket):
    """One short local query per polling interval. Unknown is not disabled."""
    try:
        data = subprocess.check_output(
            [
                "systemctl",
                "show",
                "mobo-ai-cut.timer",
                "mobo-ai-cut.service",
                "--property=Id,LoadState,ActiveState,SubState",
            ],
            timeout=2,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    states = {}
    for block in data.strip().split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if props.get("LoadState") == "loaded":
            states[props["Id"]] = props.get("ActiveState")
    timer = states.get("mobo-ai-cut.timer")
    return (timer == "active" if timer else None), states.get("mobo-ai-cut.service")


def _state():
    return _units(int(time.monotonic() // 5))


def _date_key(now):
    return now.strftime("%Y%m%d")


def _when(stamp):
    return stamp.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S")


def _load(path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def template():
    enabled, _ = _state()
    try:
        modified = dt.datetime.fromtimestamp(Path("/opt/mobo-ai-cut/current/owner.py").stat().st_mtime, TZ)
        updated = _when(modified)
    except OSError:
        updated = ""
    return dict(
        id="daily-mobo",
        version=1,
        name=NAME,
        product_id=3642,
        product_name="社媒moboreel",
        catalog="moboreels",
        free_only=True,
        languages=[],
        distribution="total",
        mode="independent",
        variants=1,
        style="long",
        min_seconds=600,
        max_seconds=None,
        intake="auto",
        enabled=enabled,
        owner=OWNER,
        updated_at=updated,
        daily=True,
        schedule="每天 08:25（北京时间）",
        latest_id="daily-" + _date_key(_now()),
    )


def _target(day, number, row, stage, progress, output=None):
    return dict(
        id=f"daily-{day}-{number:02d}",
        content_id=str(row["sid"]),
        title=str(row.get("name") or "原剧 " + str(row["sid"])),
        language=str(row.get("lang") or ""),
        count=1,
        finished=int(output is not None),
        stage=stage,
        progress=progress,
        error="",
        outputs=[output] if output else [],
    )


def _segments(cut):
    def moment(t):
        return "%02d:%02d" % divmod(int(float(t)), 60)

    clips = []
    for kind, label in (("cold", "开场"), ("body", "正文")):
        for ep, begin, end in cut.get(kind, []):
            stop = moment(end) if end else "集末"
            clips.append(f"{label}第{int(ep)}集 {moment(begin)}–{stop}")
    return "，".join(clips)


def _url(slot, day, n):
    if slot["state"] == "reviewed":
        return ""  # A local render has not been verified for playback yet.
    row = slot["row"]
    url = slot["req"].get("url", "")
    path = f"drama-materials/social/moboreels/{day}/"
    name = f"CODEX_MOBO_{day}_D_{n:02d}_{row['sid']}_{row['lang']}.mp4"
    if re.fullmatch(re.escape(COS + path) + "[a-f0-9]{24}/" + re.escape(name), url):
        return PUBLIC + url[len(COS) :]
    return ""


def _output(day, n, cut, intake, material="", url=""):
    return dict(
        id=f"daily-{day}-{n:02d}-result",
        url=url,
        download_url=url,
        status="ready",
        script=n,
        segments=_segments(cut),
        error="",
        intake=intake,
        material_id=material,
        intake_error="入库回执待核对" if intake == "unknown" else "",
    )


def _revision(path):
    # Atomic replacements can share a filesystem clock tick and byte length.
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


@lru_cache(maxsize=400)
def _slot(path, revision):
    # Slot files are atomically replaced. Cache just the public projection,
    # never the raw request, poster, private paths, editor prompts or revenues.
    slot = _load(path)
    day, n = path.parent.name, slot["number"]
    row, req = slot["row"], slot["req"]
    if (
        path.name != f"slot-{n:02d}.json"
        or str(req["app_id"]) != "3642"
        or str(req["content_id"]) != str(row["sid"])
        or req["language"] != row["lang"]
        or not re.fullmatch("[0-9]+", str(row["sid"]))
        or not re.fullmatch("[a-z]+", row["lang"])
    ):
        raise ValueError("slot identity")
    state = slot["state"]
    material = str(slot.get("material") or "")
    if state == "verified" and material.isdigit() and str(slot.get("receipt") or "").isdigit():
        intake, stage = "stored", "已入库"
    else:
        material = ""
        stage = {
            "reviewed": "已剪辑，上传中",
            "online": "已上传，待入库",
            "accepted": "入库已受理，待核验",
            "waiting_duration": "待核验时长",
        }.get(state, "入库回执待核对")
        intake = "pending" if state in {"reviewed", "online", "accepted", "waiting_duration"} else "unknown"
    out = _output(day, n, slot["cut"], intake, material, _url(slot, day, n))
    return _target(day, n, row, stage, 100, out)


@lru_cache(maxsize=8)
def _queue(path, revision):
    return {str(r["sid"]): dict(sid=r["sid"], name=r["name"], lang=r["lang"]) for r in _load(path)}


def _prior(day, count, queue):
    # On the migration day the scheduler verified the earlier A batch before
    # reducing its D-batch goal. These IDs are not in slot files.
    prior = _load(ROOT / "prior.json")
    if prior["date"] != day or len(prior["items"]) != count:
        raise ValueError("legacy batch identity")
    result = []
    for n, item in enumerate(prior["items"], LEGACY_TARGET - count + 1):
        mid = str(item["id"])
        if not mid.isdigit():
            raise ValueError("legacy material id")
        row = queue.get(str(item["sid"]), {"sid": item["sid"]})
        out = _output(day, n, item["cut"], "stored", mid)
        result.append(_target(day, n, row, "已入库（历史批次）", 100, out))
    return result


def _step(folder, lease, now):
    if lease.get("after", 0) > now.timestamp():
        return "等待原任务重试", 0
    if not (folder / "source.json").is_file():
        return "取集与分析", 10
    versions = sorted(folder.glob("v[123]"))
    if versions:
        latest = versions[-1]
        if (latest / "score.json").is_file():
            return "评审与修剪", 90
        if (latest / "qa01/record.json").is_file():
            return "成片复审", 85
        if (latest / "plan.json").is_file():
            return "渲染与检查", 65
    return "AI 选段", 35


def _active(d, occupied, queue, now, goal):
    for path in sorted((d / "scratch").glob("*/lease.json")):
        try:
            lease = _load(path)
            n, sid = lease.get("number"), str(lease["sid"])
            if not n or not 1 <= n <= goal or n in occupied or sid not in queue:
                continue
            if (d / f"slot-{n:02d}.json").exists():
                continue  # Owner committed the finished item between the two reads.
            stage, progress = _step(path.parent, lease, now)
            occupied[n] = _target(d.name, n, queue[sid], stage, progress)
        except READ_ERRORS:
            continue  # A transient scratch entry must not hide verified outputs.


def _plan(day, meta):
    """Use the producer's stored quotas. The ranking can grow during the day."""
    prior, goal = meta.get("prior_today", 0), meta["target"]
    if meta["tag"] != f"CODEX_MOBO_{day}_D" or type(goal) is not int or type(prior) is not int:
        raise ValueError("batch identity")
    if "board_day" in meta:
        quotas = meta["resources"]
        if (
            meta["board_day"] != dt.datetime.strptime(day, "%Y%m%d").date().isoformat()
            or prior != 0
            or not isinstance(quotas, dict)
            or any(type(n) is not int or n < 1 for n in quotas.values())
            or goal != sum(quotas.values())
        ):
            raise ValueError("ranking identity")
    elif not 0 <= prior <= LEGACY_TARGET or goal + prior != LEGACY_TARGET:
        raise ValueError("legacy batch identity")
    return goal, prior


def _read(d, now, full):
    day = d.name
    base = dict(
        id="daily-" + day,
        template_id="daily-mobo",
        name=NAME,
        owner=OWNER,
        daily=True,
        created_at=f"{day[:4]}-{day[4:6]}-{day[6:]} 08:25:00",
        total=None,
        finished=0,
        scripts=0,
        stored=0,
        review=0,
        pending_intake=0,
        unknown=0,
        intake_failed=0,
        failed=0,
        shortage=0,
        targets=[],
        status="pending",
    )
    today = _date_key(now)
    try:
        if not (ROOT / "days").is_dir():
            raise OSError("daily ledger unavailable")
        if not (d / "meta.json").is_file():
            if day != today:
                return None
            timer, worker = _state()
            if timer is False or worker == "failed" and (now.hour, now.minute) >= (8, 25):
                return dict(
                    base, status="failed", stage="原定时器已停止" if timer is False else "原任务启动失败"
                )
            if timer is None:
                return dict(base, unavailable=True, stage="原定时器状态待核对")
            return dict(
                base, stage="等待 08:25 自动制作" if (now.hour, now.minute) < (8, 25) else "等待原任务建单"
            )
        meta = _load(d / "meta.json")
        goal, prior = _plan(day, meta)
        total = goal + prior
        base["created_at"] = _when(dt.datetime.fromisoformat(meta["created"]))
        base["started_at"] = base["created_at"]
        board = "board_day" in meta
        if not total:
            if meta.get("board_error"):
                return dict(
                    base,
                    stage="推荐榜读取失败，等待更新" if day == today else "当日推荐榜读取失败",
                    status="pending" if day == today else "failed",
                )
            return dict(
                base,
                stage="等待推荐榜更新" if day == today else "当日未生成推荐剧目标",
                status="pending" if day == today else "partial",
            )
        base["total"] = total
        base["name"] = f"{NAME} · {len(meta['resources'])} 部" if board else f"MoboReels 每日 {total} 条"
        items, damaged, seen = {}, 0, set()
        for path in sorted(d.glob("slot-[0-9]*.json")):
            try:
                n = int(path.stem[5:])
                if not 1 <= n <= goal:
                    raise ValueError("slot number")
                target = _slot(path, _revision(path))
                mid = target["outputs"][0]["material_id"]
                if mid and mid in seen:
                    raise ValueError("duplicate material")
                seen.add(mid)
                items[n] = target
            except READ_ERRORS:
                damaged += 1
        before_trigger = (now.hour, now.minute) < (8, 25)
        resumed = (
            before_trigger
            and day == _date_key(now - dt.timedelta(days=1))
            and not (ROOT / "days" / today / "meta.json").exists()
        )
        worker = _state()[1] if day == today or resumed else "inactive"
        active = worker in {"active", "activating", "reloading"}
        if prior or (active and len(items) < goal and (full or board)):
            q = d / "queue.json"
            try:
                queue = _queue(q, _revision(q)) if q.is_file() else {}
            except READ_ERRORS:
                queue = {}
            if prior:
                for n, target in enumerate(_prior(day, prior, queue), goal + 1):
                    mid = target["outputs"][0]["material_id"]
                    if mid in seen:
                        raise ValueError("duplicate prior material")
                    seen.add(mid)
                    items[n] = target
            if active:
                _active(d, items, queue, now, goal)
        intake = Counter(t["outputs"][0]["intake"] for t in items.values() if t["finished"])
        done = sum(intake.values())
        base.update(
            finished=done,
            scripts=done,
            stored=intake["stored"],
            pending_intake=intake["pending"],
            unknown=intake["unknown"],
        )
        if full:
            base.update(
                targets=[items[n] for n in sorted(items)],
                rejected=sum(1 for _ in (d / "rejects").glob("*.json")),
                no_video=sum(1 for _ in (d / "unavailable").glob("*.json")),
            )
        if damaged:
            return dict(base, status="partial", stage=f"{damaged} 条记录待读取，当前仅统计已核实条目")
        if board and (meta.get("board_error") or meta.get("unmapped")):
            note = "推荐榜更新失败" if meta.get("board_error") else "部分推荐剧待匹配"
            return dict(
                base,
                status="running" if active else "partial",
                stage=note + "，按已确认目标统计",
                shortage=0 if active else total - done,
            )
        if intake["stored"] == total:
            return dict(base, status="ready", stage="全部入库")
        if done == total:
            return dict(base, status="pending" if active else "partial", stage="已剪完，等待入库核验")
        if active:
            if board:
                stages = Counter(t["stage"] for t in items.values() if not t["finished"])
                label = " · ".join(f"{stage} {n} 项" for stage, n in stages.items())
                if label:
                    return dict(base, status="running", stage=label)
                # The board owner stays up between polls even when board_jobs
                # is empty. Only an actual reservation indicates production.
                if done != intake["stored"]:
                    return dict(base, status="pending", stage="等待入库核验，暂无在制任务")
                if done:
                    return dict(base, status="partial", shortage=total - done,
                                stage=f"已入库 {done} 条，暂无在制任务，等待补选或推荐榜更新")
                return dict(base, status="pending", stage="等待补选或推荐榜更新")
            return dict(base, status="running", stage="自动选剧与剪辑" if not done else "自动剪辑与入库")
        if worker is None:
            return dict(base, stage="已读取进度，原任务运行状态待核对")
        return dict(
            base,
            status="partial" if done else "failed",
            shortage=total - done,
            stage="原任务异常退出" if worker == "failed" else "本批结束，未达目标",
        )
    except READ_ERRORS:
        return dict(base, unavailable=True, status="partial", stage="原任务记录暂不可读")


def latest_batch():
    """Skip the synthetic waiting row before the timer makes today's ledger."""
    now = _now()
    for offset in range(7):
        day = _date_key(now - dt.timedelta(days=offset))
        item = _read(ROOT / "days" / day, now, False)
        if item and (item.get("started_at") or item.get("unavailable") or item["status"] == "failed"):
            return item
    return None


def batches():
    """Last seven Beijing calendar days; skip dates before scheduler adoption."""
    now = _now()
    days = ROOT / "days"
    result = []
    for offset in range(7):
        day = _date_key(now - dt.timedelta(days=offset))
        if offset and not (days / day).is_dir():
            continue
        item = _read(days / day, now, False)
        if item:
            result.append(item)
    return result


def detail(batch_id):
    match = re.fullmatch(r"daily-([0-9]{8})", str(batch_id))
    if not match:
        return None
    day = match.group(1)
    now = _now()
    try:
        if dt.datetime.strptime(day, "%Y%m%d").date() > now.date():
            return None
    except ValueError:
        return None
    return _read(ROOT / "days" / day, now, True)
