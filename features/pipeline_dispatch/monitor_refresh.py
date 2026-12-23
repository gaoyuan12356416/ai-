"""Bounded, permission-scoped snapshots in the coordinator process."""
import copy
import datetime as dt
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from .core import DispatchError
from .monitor_contract import CHANNELS

INTERVAL = 10
WARN_SECONDS = 4
QUERY_SECONDS = 6.5  # Gateway deadline is eight seconds.
MAX_AGE = 60
ACTIVE_SECONDS = 90
BEIJING = dt.timezone(dt.timedelta(hours=8))
HOME = {"is_admin": True, "allowed_channels": list(CHANNELS)}
DEFAULTS = {"window": "today", "limit": 50}
NAMES = {"summary": "渠道汇总", "tasks": "任务明细"}


@dataclass
class Entry:
    view: str
    actor: dict
    filters: dict
    pinned: bool = False
    last_read: float = 0
    due: float = 0
    running: bool = False
    data: dict = None
    warning: str = ""
    failed: bool = False
    elapsed: float = 0


class ScheduledSnapshots:
    def __init__(self, store, compute):
        self.store, self.compute = store, compute
        self.changed = threading.Condition()
        self.threads = []
        self.collection_late = False
        self.invalidate()

    def invalidate(self):
        with self.changed:
            # In-flight reads keep their own entries and cannot repopulate this map.
            self.entries = OrderedDict()
            for view in NAMES:
                self._entry(view, HOME, DEFAULTS).pinned = True
            self.changed.notify_all()

    def _entry(self, view, actor, filters):
        # Only full administrator queries ignore user/tenant/module fields in
        # both _scope and _health. Keep every other identity and grant isolated.
        if actor.get("is_admin") is True and actor.get("allowed_channels") == list(CHANNELS):
            actor = HOME
        filters = {**DEFAULTS, **filters}
        key = (view, json.dumps(actor, sort_keys=True), json.dumps(filters, sort_keys=True))
        if key not in self.entries:
            if len(self.entries) >= 64:
                victim = next((k for k, v in self.entries.items() if not v.running and not v.pinned), None)
                if victim is None:
                    raise DispatchError("monitor_refresh_in_progress", status=503)
                del self.entries[victim]
            self.entries[key] = Entry(view, copy.deepcopy(actor), filters)
        self.entries.move_to_end(key)
        return self.entries[key]

    def _age(self, entry):
        if not entry.data:
            return float("inf")
        now = self.store.clock()
        stamp = dt.datetime.fromisoformat(entry.data["generated_at"].replace("Z", "+00:00"))
        zone = dt.timezone.utc if entry.filters.get("timezone") == "UTC" else BEIJING
        if entry.filters["window"] == "today" and now.astimezone(zone).date() != stamp.astimezone(zone).date():
            return float("inf")
        age = (now - stamp).total_seconds()
        return age if age >= 0 else float("inf")

    def _response(self, entry):
        age = self._age(entry)
        if age > MAX_AGE:
            raise DispatchError("monitor_snapshot_expired", status=503)
        result = copy.deepcopy(entry.data)
        warnings = result.setdefault("warnings", [])
        if entry.warning:
            warnings.append(entry.warning)
        if entry.failed:
            result["stale"] = True
        if age > INTERVAL * 2:
            warnings.append(NAMES[entry.view] + "后台快照刷新延迟，当前显示上次成功结果")
        if entry.view == "summary":
            # The existing page renders warnings in the summary panel only.
            for other in self.entries.values():
                if (other.view == "tasks" and other.warning and other.actor == entry.actor
                        and all(other.filters.get(f) == entry.filters.get(f) for f in ("window", "timezone", "product", "channel"))
                        and (other.pinned or time.monotonic() - other.last_read < ACTIVE_SECONDS)):
                    warnings.append(other.warning)
                    break
        result.setdefault("meta", {}).update(snapshot_age_seconds=round(age, 2),
                                              refresh_ms=round(entry.elapsed * 1000),
                                              refresh_failed=entry.failed)
        return result

    def read(self, view, actor, filters):
        with self.changed:
            entry = self._entry(view, actor, filters)
            entry.last_read = time.monotonic()
            # Deep pages stay on demand and never occupy the timer queue.
            ttl = 5 if filters.get("cursor") else 2 * INTERVAL
            if self._age(entry) < ttl:
                return self._response(entry)
            if entry.running:
                if self._age(entry) <= MAX_AGE:
                    return self._response(entry)
                if not self.changed.wait_for(lambda: not entry.running, timeout=QUERY_SECONDS):
                    raise DispatchError("monitor_refresh_in_progress", status=503)
                return self._response(entry)
            entry.running = True
        self._refresh(entry)
        with self.changed:
            return self._response(entry)

    def _refresh(self, entry):
        start = time.monotonic()
        data, warning = None, ""
        try:
            value = self.compute(self.store, entry.view, entry.actor, entry.filters)
            if time.monotonic() - start >= QUERY_SECONDS:
                raise TimeoutError()
            data = value
            if time.monotonic() - start >= WARN_SECONDS:
                warning = NAMES[entry.view] + "快照生成已超过 4 秒，接近查询时限"
        except DispatchError:
            with self.changed:
                entry.last_read = float("-inf")
                entry.data = None
            raise
        except Exception as exc:
            timeout = isinstance(exc, TimeoutError) or (isinstance(exc, sqlite3.OperationalError)
                                                        and "interrupted" in str(exc))
            warning = NAMES[entry.view] + ("快照刷新超时" if timeout else "快照刷新失败") + "，请留意上次成功时间"
            print("pipeline_snapshot_timeout" if timeout else "pipeline_snapshot_failed",
                  entry.view, type(exc).__name__, flush=True)
        finally:
            with self.changed:
                entry.elapsed = time.monotonic() - start
                entry.running = False
                entry.due = time.monotonic() + INTERVAL
                entry.failed = data is None
                if data is not None:
                    entry.data = data
                    if warning:
                        print("pipeline_snapshot_slow", entry.view, round(entry.elapsed, 2), flush=True)
                    elif entry.warning:
                        print("pipeline_snapshot_recovered", entry.view, flush=True)
                    if entry.pinned and entry.view == "summary":
                        late = bool(data.get("collection_delayed"))
                        if late != self.collection_late:
                            print("pipeline_collection_lag" if late else "pipeline_collection_recovered", flush=True)
                            self.collection_late = late
                entry.warning = warning
                self.changed.notify_all()

    def _run(self, view, stop):
        while not stop.is_set():
            with self.changed:
                now = time.monotonic()
                eligible = (e for e in self.entries.values() if e.view == view and not e.running
                            and e.due <= now and not e.filters.get("cursor")
                            and (e.pinned or now - e.last_read < ACTIVE_SECONDS))
                entry = min(eligible, key=lambda e: (not e.pinned, e.due), default=None)
                if entry is None:
                    self.changed.wait(0.5)
                    continue
                entry.running = True
            try:
                self._refresh(entry)
            except DispatchError:
                print("pipeline_snapshot_rejected", view, flush=True)

    def start(self, stop):
        for view in NAMES:
            thread = threading.Thread(target=self._run, args=(view, stop),
                                      daemon=True, name="monitor-" + view)
            self.threads.append(thread)
            thread.start()

    def join(self):
        for thread in self.threads:
            thread.join()
