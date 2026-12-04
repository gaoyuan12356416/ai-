"""One CPU caption-provider budget, shared by FB/X and the native TT consumer.

Permits are OS file locks, not expiring leases. A live request keeps its permit
even when it is slow; the Codex child inherits the descriptor on Linux. The
small durable state contains only pacing counters, never captions or secrets.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import random
import time
import uuid


LIMIT = 2
RECOVERY_SUCCESSES = 3
START_INTERVAL = 2.0


class Deferred(RuntimeError):
    def __init__(self, until, reason):
        super().__init__("caption_provider_" + reason)
        self.until, self.reason = until, reason


def _lock(fd, blocking):
    if os.name == "posix":
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    else:
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)


def _unlock(fd):
    if os.name == "posix":
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
    else:
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def _open_lock(path, blocking=False):
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        _lock(fd, blocking)
    except OSError:
        os.close(fd)
        if blocking:
            raise
        return None
    return fd


def _close(fd):
    if fd is not None:
        try:
            _unlock(fd)
        finally:
            os.close(fd)


def _initial():
    return dict(version=1, epoch=0, until=0, delay=0, recovering=False,
                successes=0, next_start=0, started=0, completed=0,
                rate_limited=0, last_429=0, updated=0)


@contextmanager
def _state(root):
    root = Path(root) / "provider-gate"
    root.mkdir(parents=True, exist_ok=True)
    fd = _open_lock(root / "state.lock", blocking=True)
    try:
        path = root / "state.json"
        state = json.loads(path.read_text()) if path.exists() else _initial()
        yield root, state
    finally:
        _close(fd)


def _save(root, state):
    state["updated"] = time.time()
    path = root / (".state-" + uuid.uuid4().hex)
    try:
        with path.open("w", encoding="utf-8") as out:
            json.dump(state, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(path, root / "state.json")
    finally:
        path.unlink(missing_ok=True)


def _slots(root):
    return [_open_lock(root / ("slot-%s.lock" % i)) for i in range(LIMIT)]


def snapshot(root):
    """Check admission without reserving work or spending a provider attempt."""
    with _state(root) as (path, state):
        slots = _slots(path)
        try:
            active = sum(fd is None for fd in slots)
            busy = active >= (1 if state["recovering"] else LIMIT)
            return dict(state, active=active, limit=1 if state["recovering"] else LIMIT,
                        blocked_until=max(state["until"], state["next_start"],
                                          time.time() + 1 if busy else 0))
        finally:
            for fd in slots:
                _close(fd)


class Permit:
    def __init__(self, root, fd, epoch):
        self.root, self.fd, self.epoch = root, fd, epoch

    @property
    def subprocess_options(self):
        return {"pass_fds": (self.fd,)} if os.name == "posix" else {}

    def close(self):
        _close(self.fd)
        self.fd = None

    def success(self):
        with _state(self.root) as (path, state):
            state["completed"] += 1
            # A late success from before a 429 cannot cancel that newer cooldown.
            if self.epoch == state["epoch"] and state["recovering"]:
                state["successes"] += 1
                if state["successes"] >= RECOVERY_SUCCESSES:
                    state.update(recovering=False, delay=0, until=0)
            _save(path, state)

    def failure(self):
        with _state(self.root) as (path, state):
            if self.epoch == state["epoch"] and state["recovering"]:
                state["successes"] = 0
                _save(path, state)

    def rate_limit(self, retry_after):
        return record_limit(self.root, retry_after, epoch=self.epoch)


def acquire(root):
    with _state(root) as (path, state):
        now = time.time()
        if state["until"] > now:
            raise Deferred(state["until"], "cooldown")
        if state["next_start"] > now:
            raise Deferred(state["next_start"], "spacing")
        slots = _slots(path)
        chosen = None
        try:
            active = sum(fd is None for fd in slots)
            if active >= (1 if state["recovering"] else LIMIT):
                raise Deferred(now + 1, "busy")
            chosen = next(fd for fd in slots if fd is not None)
            state["started"] += 1
            state["next_start"] = now + START_INTERVAL
            _save(path, state)
            return Permit(root, chosen, state["epoch"])
        except BaseException:
            _close(chosen)
            raise
        finally:
            for fd in slots:
                if fd != chosen:
                    _close(fd)


def record_limit(root, retry_after=0, *, epoch=None):
    with _state(root) as (path, state):
        now = time.time()
        # Concurrent failures of the same wave advance backoff only once.
        if state["until"] > now or (epoch is not None and epoch < state["epoch"]):
            floor = max(0, retry_after) if state["until"] > now else max(state["delay"] or 30, retry_after)
            state["until"] = max(state["until"], now + floor)
        else:
            delay = min(state["delay"] * 2, 300) if state["delay"] else 30
            jitter = random.uniform(0, min(5, delay * .1))
            state.update(delay=delay, until=now + max(delay, retry_after) + jitter,
                         epoch=state["epoch"] + 1)
        state.update(recovering=True, successes=0, last_429=now)
        state["rate_limited"] += 1
        _save(path, state)
        return state["until"]


def seed_cooldown(root, until, delay):
    """Carry an existing old-version cooldown across a drained code switch."""
    if until <= time.time():
        return
    with _state(root) as (path, state):
        state.update(until=max(state["until"], until), delay=max(state["delay"], delay),
                     recovering=True, successes=0, epoch=state["epoch"] + 1)
        _save(path, state)
