"""Freshness of a completed FB planning catalog, in Unix seconds."""

PREWARM_INTERVAL = 45 * 60
MANUAL_MAX_AGE = 90 * 60
IDLE_AFTER_BUILD = 10 * 60


def usable(started, finished, trigger, now, *, manual):
    if not (0 < started <= finished <= now) or now - finished > 7200:
        return False
    return started >= trigger or (manual and now - started <= MANUAL_MAX_AGE)


def prewarm_due(started, finished, now):
    return not started or (now - started >= PREWARM_INTERVAL and now - finished >= IDLE_AFTER_BUILD)
