"""One fixed DramaWave launch interval and durable retry of unused Page slots."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from features import social_random_schedule as daily
from features.material_products import selected
from . import upcoming
from .languages import page_language
from .planning_catalog import WindowMetadata
from .strategy import cooldown_content_ids

POLICY = 'dw_prelaunch_v1'
DAY = 86400
RECHECK = 900


def applies(config, trigger, hit):
    return (trigger == 'auto' and not hit and not config.get('hit_material_publish')
            and not config.get('hit_drama_publish') and str(config.get('app_id')) == '1479'
            and config.get('drama_launch_window_days') == '-1~0'
            and {p.casefold() for p in selected(config)} == {'dramawave'})


def discover(repo, config, now, target_slot, frozen):
    """Use (midnight, next midnight] for midnight plans, independent of planner lag.

    Adjacent plans never lose a release to variable query duration. An exact
    midnight belongs to the preceding prelaunch day. Fixed slots retain both
    inclusive range endpoints. Re-read live eligibility, not a stale video list.
    """
    if frozen:
        epoch = frozen['scanned_at']
    elif target_slot:
        epoch = int(datetime.fromisoformat(daily.utc_at(target_slot[0]).replace('Z', '+00:00')).timestamp())
    else:
        epoch = int(now.timestamp())
    lower = epoch + int(bool(target_slot))
    lookup = WindowMetadata(epoch)
    types = [str(t) for t in config['drama_rule'].get('resource_type_v2') or []]
    rows = lookup.load(repo.mysql, str(config['app_id']), epoch-1, epoch+DAY, types)
    blocked = {(int(r['type']), str(r['content_id'])) for r in repo.mysql.select(
        f'SELECT type, content_id FROM `{repo.mysql.blacklist_schema}`.ads_facebook_post_blacklist '
        'WHERE is_delete=0 AND type IN (0,1)', ())}
    stories = {}
    for cid, row in rows.items():
        at = int(row['deploy_time'])
        lang = page_language(row['language'])
        if (cid and lang and lower <= at <= epoch+DAY and (1, cid) not in blocked
                and (0, str(row['series_code'])) not in blocked):
            stories[cid] = dict(at=at, language=lang)
    return dict(policy=POLICY, scanned_at=epoch, stories=stories), lookup


@dataclass(frozen=True)
class Wait:
    retry_at: int
    ids: tuple


class Coverage:
    """Select under the existing BEGIN IMMEDIATE lock, with one writer per plan."""
    def __init__(self, conn, run_id, plan, pages, contexts, now, template_id, config):
        self.conn, self.plan, self.config = conn, plan, config
        self.now, self.template_id = now, template_id
        self.epoch = int(datetime.fromisoformat(now).timestamp())
        self.done = {r[0] for r in conn.execute(
            "SELECT DISTINCT content_id FROM fb_auto_task WHERE run_id=? AND content_id<>'' "
            "AND status NOT IN ('skipped','failed','canceled','failed_without_retry')", (run_id,))}
        self.held = Counter()
        self.free = Counter(contexts[p.page_id][0] for p in pages if
                            p.eligible_token_count > 0 and not contexts[p.page_id][3])

    def choose(self, pid, lang, due, pool, excluded, full_titles=()):
        # A release may move a post into another day. Test limits and drama
        # cooldown at the actual dispatch time, not yesterday's original slot.
        remaining = self.free[lang]
        self.free[lang] -= 1
        wanted = {cid: row['at'] for cid, row in self.plan['stories'].items()
                  if row['language'] == lang and self.epoch <= row['at'] + DAY and cid not in full_titles}
        if not wanted and any(cid in full_titles and row['language'] == lang
                              and self.epoch <= row['at'] + DAY for cid, row in self.plan['stories'].items()):
            from .drama_limit import EXHAUSTED
            return [], None, EXHAUSTED
        checks, allowed = {}, set()
        for cid, at in wanted.items():
            publish = (datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='seconds')
                       if at > self.epoch else due)
            if publish not in checks:
                full = upcoming.day_full(self.conn, self.template_id, pid, self.config, publish)
                blocked = cooldown_content_ids(self.conn, pid, publish,
                                              int(self.config.get('drama_cooldown_hours', 0)), self.now)
                conflict = self.conn.execute(
                    "SELECT 1 FROM fb_auto_task WHERE page_id=? AND planned_publish_at_utc=? "
                    "AND status IN ('planned','preparing','ready','running','submitted') LIMIT 1",
                    (pid, publish)).fetchone()
                checks[publish] = (full or bool(conflict), blocked)
            busy, blocked = checks[publish]
            if not busy and cid not in blocked:
                allowed.add(cid)
        eligible = [item for item in pool if item.content_id in allowed
                    and item.material_id not in excluded and item.deploy_time == wanted[item.content_id]]
        pending = {cid for cid in wanted.keys() - self.done if self.epoch < wanted[cid]+DAY}
        fresh = [item for item in eligible if item.content_id not in self.done]
        if fresh:
            return fresh, None, ''
        # Keep usable Pages before consuming their slots on repeats. In
        # particular the last Page can be cooling or over its daily limit.
        if (pending and self.held[lang] < len(pending) and
                (pending.intersection(allowed) or remaining <= len(pending) - self.held[lang])):
            self.held[lang] += 1
            until = max(wanted[cid]+DAY for cid in pending)
            return [], Wait(min(self.epoch+RECHECK, until), tuple(sorted(pending))), ''
        reason = ''
        if not eligible and wanted and not allowed:
            reason = ('fb_auto_page_frequency_limit' if all(busy for busy, _ in checks.values())
                      else 'fb_auto_no_video_after_drama_cooldown')
        return eligible, None, reason


def summary(plan, tasks, pages):
    done = {t['content_id'] for t in tasks if t['content_id'] and
            t['status'] not in ('skipped','failed','canceled','failed_without_retry')}
    languages = {p['language'] for p in pages if p['eligible_token_count'] > 0}
    unseen = sorted(plan['stories'].keys() - done)
    return dict(policy=POLICY, scanned_at=plan['scanned_at'], total=len(plan['stories']),
                unassigned=unseen, no_language_page=[
                    cid for cid in unseen if plan['stories'][cid]['language'] not in languages])
