"""Export only public legacy usernames for matching new grants to existing channels."""
import json
import os
from pathlib import Path
import tempfile

import pymysql


def main():
    prefix = "SOCIALKIT_TT_SOURCE_MYSQL_"
    db = pymysql.connect(host=os.environ[prefix + "HOST"], port=int(os.environ[prefix + "PORT"]),
                         user=os.environ[prefix + "USER"], password=os.environ[prefix + "PASSWORD"],
                         database="socialkit", connect_timeout=5, read_timeout=10, write_timeout=5)
    try:
        with db.cursor() as cursor:
            cursor.execute("""SELECT id,account_name,
                COALESCE(NULLIF(JSON_UNQUOTE(JSON_EXTRACT(IF(JSON_VALID(profile_snapshot),profile_snapshot,NULL),
                       '$.username')),''), JSON_UNQUOTE(JSON_EXTRACT(IF(JSON_VALID(platform_extra),platform_extra,NULL),
                       '$.username')),'')
                FROM social_center_accounts WHERE platform=3 AND is_deleted=0""")
            rows = {str(i): {"username": (u or "").lower().lstrip("@"), "name": name or ""}
                    for i, name, u in cursor.fetchall()}
    finally:
        db.close()
    target = Path("/mnt/data-disk/tt-channel-identities/legacy.json")
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False, encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            json.dump(rows, f, ensure_ascii=False)
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink()
    print("Updated TikTok channel identity index (%s accounts)" % len(rows))


if __name__ == "__main__":
    main()
