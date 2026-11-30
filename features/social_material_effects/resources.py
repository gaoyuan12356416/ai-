"""Current product-scoped short-drama resource IDs for the local report."""
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from . import data

APP_IDS = {'dramawave': 1479, 'moboreels': 2373}
FILENAME = 'drama-resources.json'


def resolve(catalog, ids, reader):
    result = defaultdict(set)
    for offset in range(0, len(ids), 250):
        batch = ids[offset:offset+250]
        literals = ','.join("CONVERT(0x" + cid.encode().hex() + " USING utf8mb4) COLLATE utf8mb4_unicode_ci" for cid in batch)
        sql = ("SELECT DISTINCT HEX(JSON_OBJECT('id',content_id,'code',series_code)) "
               "FROM kunlunads_dev.ads_drama_info FORCE INDEX(ac) "
               f"WHERE app_id={APP_IDS[catalog]} AND content_id IN ({literals})")
        for row in reader.query([sql], timeout=45):
            code = str(row.get('code') or '').strip()
            if row['id'] in batch and code and code != '0':
                result[row['id']].add(code)
    return {cid: next(iter(codes)) for cid, codes in result.items() if len(codes) == 1}


def refresh(root):
    from features.social_analytics.warehouse_refresh import Reader, environment
    reader = Reader(environment('/root/drama_material_service/.env'))
    ids = defaultdict(set)
    for channel in data.CHANNELS:
        path = root / (channel + '.sqlite3')
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
                for catalog, cid in db.execute("SELECT DISTINCT catalog,content_id FROM posts WHERE content_id<>''"):
                    ids[catalog].add(cid)
    mapping = {catalog: resolve(catalog, sorted(ids[catalog]), reader) for catalog in APP_IDS}
    with NamedTemporaryFile('w', encoding='utf-8', dir=root, delete=False) as temp:
        json.dump(mapping, temp, ensure_ascii=False)
    try:
        os.chmod(temp.name, 0o644)
        os.replace(temp.name, root / FILENAME)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def load(root):
    try:
        return json.loads((data.root_path(root) / FILENAME).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


if __name__ == '__main__':
    refresh(data.root_path())
