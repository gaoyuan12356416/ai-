"""Catch missed or late morning settlements using local timestamps and coverage only."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from features.report_refresh import REPORTS, current_snapshot, start
from .adapters import PLATFORMS, source_key


DAILY = Path('/mnt/data-disk/youtube-publisher-daily-report/reports')
SOURCES = [source_key(platform, site['site_id'])
           for platform, spec in PLATFORMS.items() for site in spec['sources']]


def reason_to_refresh(manifest, now, reports=DAILY):
    now = now.astimezone(timezone.utc)
    yesterday = (now.date() - timedelta(days=1)).isoformat()
    started = datetime.fromisoformat(manifest['started_at']) if manifest.get('started_at') else None
    if not started or started < now.replace(hour=2, minute=25, second=0, microsecond=0):
        # The scheduled 10:25 Beijing run failed or was coalesced with a long job.
        return 'missed_settlement'
    for key in SOURCES:
        if any(yesterday not in manifest.get(field, {}).get(key, ())
               for field in ('coverage', 'iaa_coverage')):
            return 'missing_coverage'
        if yesterday in manifest.get('provisional_purchase_days', {}).get(key, ()):
            return 'provisional_purchases'

    # Counts can finish later than both bill feeds. The independent daily
    # report records source update times. Never import its figures or send it.
    path = reports / yesterday / 'report.json'
    if path.is_file():
        daily = json.loads(path.read_text(encoding='utf-8'))
        if daily.get('report_date') == yesterday and daily.get('quality', {}).get('complete'):
            for source in daily.get('count_source', {}).values():
                stamp = source.get('last_update_utc')
                if stamp and datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc) > started:
                    return 'late_counts'
    return None


def main():
    unit, root = REPORTS['social']
    reason = reason_to_refresh(current_snapshot(root), datetime.now(timezone.utc))
    # Same unit, lock and verification as manual and scheduled refreshes.
    state = start(unit, root)['state'] if reason else 'up_to_date'
    print(json.dumps(dict(event='settlement_check', reason=reason, state=state)))


if __name__ == '__main__':
    main()
