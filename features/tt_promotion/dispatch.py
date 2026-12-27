"""Independent promotion workers. All claims remain in the native SQLite transaction."""
import os
import sys
import time

# Product owner's hold, Beijing Dec 25 and 26 only. Never suppress receipt checks.
START = "2026-12-24T16:00:00+00:00"
END = "2026-12-26T16:00:00+00:00"


def admission(conn, now, lane):
    # Called once under BEGIN IMMEDIATE. Outstanding submissions block only their account.
    busy = {}
    for row in conn.execute("""SELECT account_id,id,status,claim_phase,lease_expires_at_utc,
            published_at_utc,unknown_outcome FROM tt_auto_task WHERE
            (claim_token<>'' AND lease_expires_at_utc>?) OR status IN ('publishing','reconciling','unknown')
            OR (status='retry_wait' AND claim_phase='reconcile') OR unknown_outcome=1
            OR (status='published' AND julianday(published_at_utc)>julianday(?)-60.0/86400)""", (now, now)):
        busy.setdefault(row["account_id"], set()).add(row["id"])

    def allow(row, phase):
        if phase == "reconcile":
            return lane == "receipts"
        if lane == "receipts" or START <= row["scheduled_at_utc"] < END:
            return False
        if row["unknown_outcome"] or row["publish_id"]:
            return False
        return not (busy.get(row["account_id"], set()) - {row["id"]})
    return allow


def main(lane):
    from .publishing import DEFAULT_DB, Runtime
    if lane not in ("receipts", "1", "2", "3", "4"):
        raise ValueError("invalid worker")
    runtime = Runtime(os.environ.get("TT_PROMOTION_DB", DEFAULT_DB))
    executor = runtime.executor
    executor.store.promotion_lane = lane
    check = lane == "receipts"
    phases = ["reconcile"] if check else ["selection", "prepare", "publish"]
    last = 0
    while True:
        started = time.monotonic()
        result = executor.execute_next("ttp-" + lane, allowed_phases=phases)
        if result.get("claimed"):
            task = result.get("task") or {}
            print("lane=%s task=%s state=%s elapsed=%.1f" % (
                lane, task.get("id"), task.get("status"), time.monotonic()-started), flush=True)
        if check and time.monotonic() - last >= 30:
            last = time.monotonic()
            try:
                executor.collect_public_link()
            except Exception as exc:
                print("receipt lookup deferred", type(exc).__name__, flush=True)
        time.sleep(1 if result.get("claimed") else 5)


if __name__ == "__main__":
    main(sys.argv[1])
