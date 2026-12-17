"""Current product-scoped resource IDs and official English titles for the local report."""
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from . import data

APP_IDS = {'dramawave': 1479, 'moboreels': 2373}
FILENAME = 'drama-resources.json'
TITLE_FILE = 'drama-english-{}.json'


def literals(values):
    return ','.join("CONVERT(0x" + value.encode().hex() + " USING utf8mb4) COLLATE utf8mb4_unicode_ci" for value in values)


def resolve(catalog, ids, reader):
    result = defaultdict(set)
    for offset in range(0, len(ids), 250):
        batch = ids[offset:offset+250]
        sql = ("SELECT DISTINCT HEX(JSON_OBJECT('id',content_id,'code',series_code)) "
               "FROM kunlunads_dev.ads_drama_info FORCE INDEX(ac) "
               f"WHERE app_id={APP_IDS[catalog]} AND content_id IN ({literals(batch)})")
        for row in reader.query([sql], timeout=45):
            code = str(row.get('code') or '').strip()
            if row['id'] in batch and code and code != '0':
                result[row['id']].add(code)
    return {cid: next(iter(codes)) for cid, codes in result.items() if len(codes) == 1}


def english_titles(catalog, mapping, reader):
    """Index by content ID. A null title denotes a conflict, an absent key has no English title."""
    if not mapping:
        return {}
    codes = sorted(set(mapping.values()))
    statements = [
        "SELECT DISTINCT HEX(JSON_OBJECT('id',content_id,'code',series_code,'name',TRIM(name))) "
        "FROM kunlunads_dev.ads_drama_info "
        f"WHERE app_id={APP_IDS[catalog]} AND language='en' AND series_code IN ({literals(codes[i:i+250])})"
        for i in range(0, len(codes), 250)]
    by_id, by_code = defaultdict(set), defaultdict(set)
    for row in reader.query(statements, timeout=45):
        code = str(row.get('code') or '').strip()
        name = re.sub(r'\s*\(Dubbed\)\s*$', '', row.get('name') or '', flags=re.I).strip()
        if name:
            by_code[code].add(name)
            if mapping.get(row['id']) == code:
                by_id[row['id']].add(name)
    result = {}
    for cid, code in mapping.items():
        # A resource can have several different English releases. Only an exact ID disambiguates them.
        names = by_id.get(cid) or by_code.get(code)
        if names:
            result[cid] = next(iter(names)) if len(names) == 1 else None
    return result


def refresh_english(root, mapping, reader):
    for catalog in APP_IDS:
        try:
            titles = english_titles(catalog, mapping[catalog], reader)
            save(root / TITLE_FILE.format(catalog), titles)
        except Exception as exc:
            # Keep this product's last complete title file, independent of resource IDs and other products.
            print(json.dumps(dict(event='english_titles_refresh_failed', catalog=catalog, error=type(exc).__name__)), flush=True)


def add_english_titles(items, root):
    catalogs = {}
    for catalog in {row['catalog'] for row in items} & APP_IDS.keys():
        path = data.root_path(root) / TITLE_FILE.format(catalog)
        try:
            titles = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(titles, dict):
                catalogs[catalog] = titles
        except (OSError, ValueError):
            continue
    for row in items:
        titles = catalogs.get(row['catalog'])
        name = titles.get(row['content_id'], '') if titles is not None else ''
        if titles is None:
            status = 'unavailable'
        elif name is None:
            status = 'ambiguous'
        else:
            status = 'matched' if name else 'missing'
        row.update(drama_english_name=name or '', drama_english_status=status)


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
    save(root / FILENAME, mapping)
    refresh_english(root, mapping, reader)


def save(path, mapping):
    with NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as temp:
        json.dump(mapping, temp, ensure_ascii=False)
    try:
        os.chmod(temp.name, 0o644)
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def load(root):
    try:
        return json.loads((data.root_path(root) / FILENAME).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


if __name__ == '__main__':
    refresh(data.root_path())
