#!/usr/bin/env python3
"""Read-only CPU Codex project usage. All time intervals are half-open."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.codex_meter import DATA, LEDGERS, cli_receipt, digest, normalize

CST = timezone(timedelta(hours=8))
CODEX = Path("/root/.codex")
BACKEND = Path("/root/drama_material_service/data/drama_material_jobs.sqlite3")
PILOT = DATA / "feishu-private-pilot"
CHAT = "飞书 · Codex 对话沟通群"
ADS = "飞书 · Codex 投放业务群"
DM = "飞书 · 私聊"
NAMES = {"mobo": "Mobo AI 剪辑", "tt": "TT 文案", "youtube": "YouTube 封面"}
COPY = "FB / X AI 文案"
IMAGES = "AI 生图 API"
SHOTS = "AI 截图素材"


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2))


def stamp(t):
    return datetime.fromtimestamp(t, CST).isoformat(timespec="seconds")


def instant(value):
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=CST)).timestamp()


def reverse_counts(path):
    # Search from the end. Long-lived threads often have hundreds of MB of
    # earlier history. Skip non-usage lines without decoding their contents.
    with path.open("rb") as f:
        pos = f.seek(0, os.SEEK_END)
        suffix = b""
        while pos:
            n = min(pos, 256 * 1024)
            pos -= n
            f.seek(pos)
            parts = (f.read(n) + suffix).split(b"\n")
            suffix = parts.pop(0)
            for raw in reversed(parts):
                if b'"token_count"' not in raw[:180]:
                    continue
                try:
                    item = json.loads(raw)
                except ValueError:
                    if not raw.endswith(b"}"):
                        continue
                    raise
                payload = item.get("payload") or {}
                if item.get("type") == "event_msg" and payload.get("type") == "token_count":
                    info = payload.get("info") or {}
                    if info.get("total_token_usage"):
                        yield instant(item["timestamp"]), info


def thread_delta(path, start, end):
    result = Counter()
    newer = None
    for at, info in reverse_counts(path):
        if at >= end:
            continue
        current = info["total_token_usage"]
        if newer is not None:
            prev = newer["total_token_usage"]
            if prev["total_tokens"] < current["total_tokens"]:
                # Counter restarted. Charge only the reported request.
                last = newer.get("last_token_usage")
                if last:
                    result.update(last)
                else:
                    result["unknown"] += 1
            elif prev["total_tokens"] > current["total_tokens"]:
                result.update(Counter(prev) - Counter(current))
        if at < start:
            return result
        newer = info
    if newer:
        result.update(newer["total_token_usage"])
    return result


def session_map(start):
    profiles = json.loads((CODEX / "plugins/feishu/config.json").read_text())["socket"]["chatProfiles"]
    result = {}
    for pat in ("state/session.json", "users/*/state/session.json", "conversations/*/session.json"):
        for path in PILOT.glob(pat):
            try:
                if path.stat().st_mtime < start - 86400:
                    continue
                data = json.loads(path.read_text())
                key = data.get("conversationKey", "p2p:").split(":")
                if key[0] == "p2p":
                    result[data["threadId"]] = DM
                elif len(key) > 1:
                    name = profiles.get(key[1], {}).get("name")
                    if name in ("codex对话沟通群", "codex投放业务"):
                        result[data["threadId"]] = CHAT if name == "codex对话沟通群" else ADS
            except (OSError, ValueError, KeyError):
                continue
    return result


class Report:
    def __init__(self, start, end):
        self.start, self.end = start, end
        self.rows = defaultdict(Counter)
        self.detail = defaultdict(Counter)
        self.since = {}
        self.issues = Counter()

    def add(self, name, total, cached=None, stage=None):
        row = self.rows[name]
        if total is None:
            row["unknown"] += 1
            return
        row["records"] += 1
        row["tokens"] += total
        if cached is not None:
            row["cached_input"] += cached
            row["with_cache_info"] += 1
        if stage:
            self.detail[name][stage] += total

    def sessions(self):
        try:
            group = session_map(self.start)
        except Exception:
            self.issues["飞书分组映射不可用"] += 1
            group = {}
        with readonly(CODEX / "state_5.sqlite") as db:
            files = db.execute("SELECT id,rollout_path,cwd,originator FROM threads "
                               "WHERE updated_at>=? AND created_at<?", (int(self.start), self.end)).fetchall()
        for key, filename, cwd, origin in files:
            if origin == "feishu_gaoyuan_pilot":
                restricted = "feishu-internal-records/empty" in cwd
                name = CHAT if restricted else group.get(key, "飞书 · 未归组")
                stage = "records" if restricted else "standard"
            else:
                name, stage = "其他本机 Codex 会话", None
            try:
                counts = thread_delta(Path(filename), self.start, self.end)
                if counts["total_tokens"]:
                    self.add(name, counts["total_tokens"], counts.get("cached_input_tokens"), stage)
                if counts["unknown"]:
                    self.rows[name]["unknown"] += counts["unknown"]
            except (OSError, ValueError, KeyError, TypeError):
                self.issues["会话文件不可读"] += 1

    def story(self):
        with readonly(DATA / "story-copy/captions.sqlite3") as db:
            for total, in db.execute("SELECT input_tokens+output_tokens FROM batches "
                                     "WHERE finished>=? AND finished<? AND calls>0", (self.start, self.end)):
                self.add(COPY, total)

    def screenshots(self):
        # Stored timestamps in this table are UTC, including runs.recorded_at.
        fmt = "%Y-%m-%d %H:%M:%S"
        lo, hi = [time.strftime(fmt, time.gmtime(t)) for t in (self.start, self.end)]
        with readonly(BACKEND) as db:
            for blob, finished, total in db.execute(
                    "SELECT token_usage_json,finished_at,token_total FROM drama_screenshot_job "
                    "WHERE updated_at>=? OR finished_at>=?", (lo, lo)):
                try:
                    runs = json.loads(blob or "{}").get("runs", [])
                    if not runs and lo <= (finished or "") < hi:
                        self.add(SHOTS, total or None)
                    for run in runs:
                        if lo <= run["recorded_at"] < hi:
                            self.add(SHOTS, run.get("total_tokens"))
                except (KeyError, ValueError, TypeError):
                    self.issues["截图回执无效"] += 1

    def images(self):
        seen = set()
        root = DATA / "codex-image-api/jobs"
        if not root.is_dir():
            raise FileNotFoundError
        for job in root.iterdir():
            if not job.is_dir():
                continue
            for path in job.glob("*/**/events.jsonl"):
                try:
                    if not self.start <= path.stat().st_mtime < self.end:
                        continue
                    thread, raw = cli_receipt(path.read_bytes())
                    if thread and thread in seen:
                        continue
                    seen.add(thread)
                    _, cached, _, _, total = normalize(raw)
                    self.add(IMAGES, total, cached)
                except OSError:
                    self.issues["生图回执不可读"] += 1

    def business_refs(self, key):
        # Independent business evidence flags gaps, never supplies token counts.
        if key == "tt":
            with readonly(DATA / "tt-promotion/promotion.sqlite3") as db:
                lo, hi = [datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")
                          for t in (self.start, self.end)]
                for table in ("ttp_copy", "ttp_draft"):
                    for slot, in db.execute(f"SELECT slot_key FROM {table} "
                                            "WHERE source='ai' AND state='final' AND attempts>0 "
                                            "AND lease_at>=? AND lease_at<?", (lo, hi)):
                        yield digest(slot)
            return
        if key == "mobo":
            root, pattern = DATA / "mobo-ai-cut/mobo-editor/receipts", "*/*.json"
        else:
            root = LEDGERS[key].parent / "media"
            pattern = "youtube-*/generation/*/*/generation-output.json"
        if not root.is_dir():
            raise FileNotFoundError
        for path in root.glob(pattern):
            try:
                if not self.start <= path.stat().st_mtime < self.end:
                    continue
                obj = json.loads(path.read_text())
                ref = obj.get("thread") if key == "mobo" else obj.get("origin", {}).get("thread_id")
                if ref:
                    yield digest(ref)
            except (OSError, ValueError, AttributeError):
                self.issues[NAMES[key] + "业务回执不可读"] += 1

    def ledger(self, key):
        name = NAMES[key]
        row = self.rows[name]
        refs = set()
        try:
            with readonly(LEDGERS[key]) as db:
                self.since[name] = stamp(db.execute("SELECT installed FROM meter_start WHERE id=1").fetchone()[0])
                for at, stage, total, cached, ref in db.execute(
                        "SELECT recorded,stage,total_tokens,cached_input_tokens,ref_hash FROM usage_event "
                        "WHERE recorded>=? AND recorded<?", (self.start-1800, self.end+1800)):
                    if ref:
                        refs.add(ref)
                    if self.start <= at < self.end:
                        self.add(name, total, cached, stage)
        except (sqlite3.Error, OSError, TypeError):
            self.issues[name + "用量账本不可读"] += 1
        row["unmatched"] = len(set(self.business_refs(key)) - refs)

    def collect(self):
        for name, fn in [("会话", self.sessions), (COPY, self.story), (IMAGES, self.images),
                         (SHOTS, self.screenshots)] + [(NAMES[k], lambda k=k: self.ledger(k)) for k in LEDGERS]:
            try:
                fn()
            except Exception as error:
                self.issues[name + "读取失败 " + type(error).__name__] += 1
        return self.result()

    def result(self):
        total = sum(x["tokens"] for x in self.rows.values())
        rows = []
        for name, row in sorted(self.rows.items(), key=lambda item: -item[1]["tokens"]):
            tokens = row["tokens"] if row["records"] else None
            rows.append(dict(project=name, tokens=tokens, records=row["records"],
                             percent=round(tokens * 100 / total, 4) if tokens is not None and total else None,
                             cached_input=row.get("cached_input") if row["records"] == row["with_cache_info"] else None,
                             unknown=row["unknown"], unmatched_receipts=row["unmatched"],
                             stage_tokens=dict(self.detail[name])))
        return dict(start=stamp(self.start), end=stamp(self.end), total_tokens=total,
                    projects=rows, installed=self.since, warnings=dict(self.issues))


def render(data):
    print(f"{data['start']} 到 {data['end']}    有回执的 Token 合计 {data['total_tokens']:,}")
    print("占比\tToken\t项目\t缺用量记录 / 未匹配业务回执")
    for item in data["projects"]:
        pct = f"{item['percent']:.2f}%" if item["percent"] is not None else "—"
        if item["tokens"] and item["percent"] < 0.01:
            pct = f"{item['percent']:.4f}%" if item["percent"] else "<0.0001%"
        tokens = f"{item['tokens']:,}" if item["tokens"] is not None else "—"
        print(f"{pct}\t{tokens}\t{item['project']}\t{item['unknown']} / {item['unmatched_receipts']}")
    print("按已记录的输入加输出统计。缓存与推理不重复相加。— 表示无可计量记录。")
    for name, since in data["installed"].items():
        if since > data["start"]:
            print(name, "开始采集于", since)
    for msg, count in data["warnings"].items():
        print("注意", msg, count)


def main():
    parser = argparse.ArgumentParser(description="CPU Codex 消耗占比，北京时间，左闭右开")
    span = parser.add_mutually_exclusive_group()
    span.add_argument("--hours", type=float, default=24)
    span.add_argument("--start", help="ISO 8601，无时区按北京时间")
    parser.add_argument("--end", help="默认当前时间")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    end = int(instant(args.end) if args.end else time.time())
    start = int(instant(args.start) if args.start else end - 3600 * args.hours)
    if end <= start:
        parser.error("结束时间必须晚于开始时间")
    data = Report(start, end).collect()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        render(data)
    if data["warnings"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
