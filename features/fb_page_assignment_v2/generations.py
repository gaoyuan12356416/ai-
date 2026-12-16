"""Each spawned process serves a single verified catalog for its entire lifetime."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import gc
import multiprocessing
import os
from pathlib import Path
import sys
import time

from features.fb_page_assignment.runtime import log
from .snapshot import Catalog, manifest, read_bundle

_selector = None
_barrier = None


def published():
    return manifest(Catalog().home / "current.json")


def _memory_kib(field):
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1])
    raise ValueError("missing_memory_counter")


def lock_snapshot():
    """Pin existing mappings only. Never require allocation of future SQL/request memory."""
    if sys.platform != "linux":
        return 0
    try:
        import ctypes
        # Root may have CAP_IPC_LOCK, so also enforce the bound in the child.
        if _memory_kib("VmSize") > 320 * 1024:
            log("v2_worker_memory_unlocked", reason="over_budget", pid=os.getpid())
            return 0
        libc = ctypes.CDLL(None, use_errno=True)
        # Linux MCL_CURRENT | MCL_ONFAULT. No prefault of untouched address space.
        if libc.mlockall(1 | 4):
            raise OSError(ctypes.get_errno(), "mlockall")
        return _memory_kib("VmLck")
    except Exception as exc:
        log("v2_worker_memory_unlocked", reason=type(exc).__name__,
            errno=getattr(exc, "errno", None), pid=os.getpid())
        return 0


def _init(head, barrier, loaders):
    global _selector, _barrier
    from .selection import Selector, SelectionCatalog
    _barrier = barrier
    if head is None:
        return
    started = time.monotonic()
    try:
        with loaders:
            # All workers use the same immutable archive, even if current.json changes.
            state = SelectionCatalog.prepare(read_bundle(Catalog().home, head)[0])
            _selector = Selector(snapshot=(head, state))
            # Exactly once, before accepting any requests. Temporary objects created
            # afterwards remain collectable. Old generations exit instead of re-freezing.
            gc.collect()
            gc.freeze()
            locked = lock_snapshot()
        log("v2_catalog_warmed", sha256=head["sha256"], worker_pid=os.getpid(),
            elapsed_ms=round((time.monotonic()-started)*1000, 1), page_count=len(state.profiles),
            frozen_objects=gc.get_freeze_count(), locked_kib=locked)
    except Exception as exc:
        log("v2_worker_preload_failed", category=type(exc).__name__, worker_pid=os.getpid())
        barrier.abort()
        raise RuntimeError("catalog_preload_failed") from None


def _ready():
    # No child can answer two probes before all children have finished loading.
    _barrier.wait(timeout=60)
    return os.getpid()


def build_pool(head, parallel):
    context = multiprocessing.get_context("spawn")
    pool = ProcessPoolExecutor(parallel, mp_context=context, initializer=_init,
                               initargs=(head, context.Barrier(parallel), context.Semaphore(2)))
    try:
        probes = [pool.submit(_ready) for _ in range(parallel)]
        pids = {probe.result() for probe in probes}
        if len(pids) != parallel:
            raise RuntimeError("incomplete_worker_pool")
        return pool
    except BaseException:
        pool.shutdown(wait=True, cancel_futures=True)
        raise


def select_process(requests, deadline):
    from .selection import SelectionError
    if _selector is None:
        return [(503, "catalog_not_ready")] * len(requests)
    normalized = []
    for result in _selector.select_batch(requests, deadline):
        if isinstance(result, SelectionError):
            normalized.append((result.status, str(result.code)))
        elif isinstance(result, Exception):
            normalized.append((503, "selection_unavailable"))
        else:
            normalized.append((200, result))
    return normalized
