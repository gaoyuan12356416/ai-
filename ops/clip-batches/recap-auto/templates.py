"""One-time update of the two original v2 presets. Never rewrite a batch, draft or receipt."""
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PRESETS = {
    "tpl_07d3f1bb84424423803ff5f82189faa5": "MoboReels · 社媒推荐剧 · 英语剧情解说 1.15×",
    "tpl_72bd8573c14f4d5099959f300331b114": "DramaWave · 付费 TOP100 · 英语剧情解说 1.15×",
}


def revise(db, log):
    changes = {}
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    for key, name in PRESETS.items():
        row = db.execute("SELECT config FROM templates WHERE id=?", (key,)).fetchone()
        if not row:
            continue
        old = json.loads(row[0])
        if (old.get("deleted_at") or old["version"] != 2 or old["style"] != "story_recap"
                or old["name"] != name or old["languages"] != ["en"] or old["min_seconds"] != 300
                or old["max_seconds"] != 320 or old["recut"].get("scheduled")
                or old.get("destination") or old.get("destinations")):
            continue
        new = dict(old, name=name.replace("英语剧情解说","剧情解说"), languages=[],
                   min_seconds=None, max_seconds=None, version=3, updated_at=stamp)
        changes[key] = dict(before=old, after=new)
    with log.open("x", encoding="utf-8") as handle:
        json.dump(changes, handle, ensure_ascii=False)
    return {key: change["after"] for key, change in changes.items()}


def revert(db, log):
    changes = json.loads(log.read_text(encoding="utf-8"))
    restore = {}
    for key, value in db.execute("""SELECT id,config FROM templates WHERE json_extract(config,'$.style')='story_recap'
                                  AND json_extract(config,'$.deleted_at') IS NULL"""):
        cfg = json.loads(value)
        if key in changes and cfg == changes[key]["after"]:
            restore[key] = changes[key]["before"]
        elif cfg["languages"] != ["en"] or not (180 <= (cfg["min_seconds"] or 0) <= (cfg["max_seconds"] or 0) <= 420):
            raise RuntimeError("Preserve newer multilingual template " + key + " and use a compatibility fix")
    if db.execute("""SELECT 1 FROM targets t JOIN batches b ON b.id=t.batch WHERE t.done=0
                     AND json_extract(b.config,'$.style')='story_recap' AND json_extract(b.config,'$.languages')='[]'
                     LIMIT 1""").fetchone():
        raise RuntimeError("Multilingual narration is still running")
    return restore


if __name__ == "__main__":
    mode, path, record = sys.argv[1:]
    if mode not in ("upgrade","check","revert"):
        raise SystemExit("Expected upgrade, check or revert")
    with sqlite3.connect("file:"+path+"?mode=rw", uri=True, timeout=20) as conn:
        conn.execute("BEGIN IMMEDIATE")
        configs = (revise if mode == "upgrade" else revert)(conn, Path(record))
        if mode != "check":
            for tid, cfg in configs.items():
                conn.execute("UPDATE templates SET config=? WHERE id=?",
                             (json.dumps(cfg,ensure_ascii=False,separators=(",",":"),sort_keys=True),tid))
        print(mode, len(configs), sorted(configs))
