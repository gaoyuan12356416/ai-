"""Private material index. All IDs remain decimal strings outside SQLite."""
import gzip
import json
import re
import sqlite3
from pathlib import Path

ROOT = Path('/mnt/data-disk/dw-fb-material-board')
CACHE = ROOT / 'cache'
FILENAME = re.compile(r'short_[0-9]{8}_(.+)_contentid\[([A-Za-z0-9]+)\]', re.I)
IMAGE = re.compile(r'\.(png|jpe?g|gif|webp|bmp|heic)(?:-\d+)?$', re.I)


def key_for(name):
    m = FILENAME.fullmatch(name or '')
    if not m or IMAGE.search(m[1].strip()):
        return None
    return m[2] + '\t' + m[1].strip()


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()


def archive(path, data):
    tmp = path.with_suffix(path.suffix + '.part')
    tmp.write_bytes(gzip.compress(data, compresslevel=2, mtime=0))
    tmp.replace(path)


def unpack(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def catalog(path):
    db = sqlite3.connect(path, timeout=15)
    db.executescript("""
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    PRAGMA cache_size=-200000;
    PRAGMA temp_store=MEMORY;
    CREATE TABLE IF NOT EXISTS material(mid INTEGER PRIMARY KEY, label TEXT UNIQUE NOT NULL);
    CREATE TABLE IF NOT EXISTS ads(ad INTEGER,acct INTEGER,cp INTEGER,mid INTEGER,cr INTEGER,
           PRIMARY KEY(ad,acct)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS imports(part TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS missing(ad INTEGER,acct INTEGER,at INTEGER,PRIMARY KEY(ad,acct)) WITHOUT ROWID;
    """)
    return db


class Registry:
    def __init__(self, db):
        self.db = db
        self.labels = dict(db.execute("SELECT label,mid FROM material"))

    def ident(self, label):
        if not label:
            return 0
        if label not in self.labels:
            self.labels[label] = self.db.execute("INSERT INTO material(label) VALUES(?)", (label,)).lastrowid
        return self.labels[label]

    def insert(self, data):
        # SQL batch uses U+001F between campaign, creative and ad name.
        entries = {}
        for line in data.split(b'\n'):
            if not line:
                continue
            k, a, v = line.split(b'\t', 2)
            if not k.isdigit() or not a.startswith(b'act_') or not a[4:].isdigit():
                continue
            pair = int(k), int(a[4:])
            if v == b'-':
                entries.setdefault(pair, (0, 0, 0))
                continue
            cp, cr, an = v.decode().split('\x1f', 2)
            key = key_for(an.replace(r'\\', '\\'))
            if not cp.isdigit():
                continue
            entries[pair] = (int(cp), self.ident(key), int(cr) if cr.isdigit() else 0)
        self.db.executemany('INSERT OR REPLACE INTO ads VALUES(?,?,?,?,?)',
                            (p + row for p, row in entries.items()))
        return entries

    def extra(self, records):
        for k, (act, cp, cr, name) in records.items():
            label = key_for(name)
            if not str(cp).isdigit():
                continue
            self.db.execute('INSERT OR REPLACE INTO ads VALUES (?,?,?,?,?)',
                            (int(k), int(str(act).removeprefix('act_')), int(cp),
                             self.ident(label), int(cr or 0)))


def import_parts(db, root):
    reg = Registry(db)
    seen = {k for k, in db.execute("SELECT part FROM imports")}
    if 'seed' not in seen and (root / 'seed.gz').is_file():
        with db:
            reg.extra(unpack(root / 'seed.gz')['extra'])
            db.execute("INSERT INTO imports VALUES('seed')")
    for f in sorted((root / 'stage').glob('*.meta.gz')):
        if f.name in seen:
            continue
        with db:
            reg.insert(gzip.decompress(f.read_bytes()))
            db.execute('INSERT INTO imports VALUES(?)', (f.name,))
        yield f.name, len(reg.labels)


if __name__ == '__main__':
    con = catalog(ROOT / 'catalog.db')
    for i, (part, count) in enumerate(import_parts(con, ROOT)):
        if i % 12 == 0:
            print('import', part, count, flush=True)
    print('imported', con.execute('SELECT count(*) FROM imports').fetchone()[0], flush=True)
    con.close()
