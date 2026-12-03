"""Re-admit frozen automatic slots whose only rejection was the former legacy account check."""

import argparse
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


LEGACY_REASON = re.compile(
    r"旧(?:自动任务|素材池任务|立即测试) #\d+ \([a-z_]+\)|旧(?:自动模板|素材池)(?:固定|随机)时段"
)


def reopen(path, template, apply=False):
    uri = Path(path).resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=6)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        current = datetime.now(timezone.utc).replace(microsecond=0)
        cutoff = (current - timedelta(minutes=20)).isoformat()
        slots = db.execute(
            """SELECT s.slot_key,s.job_id,s.account_id,s.scheduled_at,s.reason
               FROM ttp_slot s JOIN ttp_job j ON j.id=s.job_id JOIN tt_auto_template t ON t.id=j.template_id
               WHERE t.id=? AND t.enabled=1 AND j.trigger_type='auto' AND s.state='skipped'
               AND s.scheduled_at>=? AND s.native_run_id IS NULL AND s.material_id IS NULL
               AND NOT EXISTS (SELECT 1 FROM ttp_copy c WHERE c.slot_key=s.slot_key)
               AND NOT EXISTS (SELECT 1 FROM tt_auto_run r WHERE r.run_key='promotion:'||s.slot_key)
               ORDER BY s.scheduled_at""", (template, cutoff),
        ).fetchall()
        selected = [s for s in slots if all(LEGACY_REASON.fullmatch(p) for p in s["reason"].split("；"))]
        if apply:
            db.executemany(
                """UPDATE ttp_slot SET state='planned',
                   opts=json_set(opts,'$._legacy_skip_recovery',json_object('reason',reason,'at',?)),
                   reason='',next_at='',changed_at=? WHERE slot_key=? AND state='skipped'""",
                [(current.isoformat(), current.isoformat(), s["slot_key"]) for s in selected],
            )
        return [dict(s) for s in selected]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="/mnt/data-disk/tt-promotion/promotion.sqlite3")
    parser.add_argument("--template", required=True, type=int)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(reopen(args.database, args.template, args.apply), ensure_ascii=False))
