"""Reuse only the published, verified generation. Every new version is self-contained."""
from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path

from .publish_templates import LABELS
from .warehouse_reader import connect, current
from .warehouse_schema import CATALOG_TABLE, FACT_TABLES, PUBLICATION_TABLE, RUN_TABLE, TABLES, digest


def verified_base(root, reader):
    if not (Path(root) / 'current.json').is_file():
        return None
    manifest, path = current(root)
    rows = reader.query(["SELECT HEX(manifest_json) FROM ads_ai." + RUN_TABLE +
                         " WHERE status='verified' ORDER BY version DESC LIMIT 1"])
    if rows != [manifest]:
        raise RuntimeError('warehouse_base_not_verified')
    with closing(connect(path)) as db:
        item = db.execute("SELECT payload FROM metadata WHERE key='manifest'").fetchone()
        if not item or json.loads(item[0]) != manifest:
            raise RuntimeError('warehouse_base_snapshot_mismatch')
    return Baseline(manifest, path)


def first_eligible(row):
    if row.get('excluded'):
        return None
    if row['platform'] == 'youtube' and row.get('link_type') == 'manual':
        return row.get('date') or None
    return min((fact['date'] for fact in row.get('publications', ())), default=None)


def match_pool_relabel(old, pending):
    # A new presentation group changes catalog and receipt keys, but never
    # campaign eligibility. Match the entire payload except these two fields.
    if (old.get('platform') != 'youtube' or old.get('link_type') != 'auto'
            or old.get('youtube_shorts') or old.get('publish_template') != 'youtube_auto'):
        return False
    group = 'youtube_global_pool'
    key = digest(dict(old, publish_template=group, publish_template_label=LABELS[group]))
    return pending.pop(key, None) is not None


class Baseline:
    def __init__(self, manifest, path):
        self.manifest = manifest
        self.path = path
        self.version = manifest['version']
        self.keys = {table: [] for table in TABLES[:-1]}
        self.revised_tiktok = set()
        self.titles = {}
        self.cut = None

    def plan(self, catalog, end):
        # Cover both UTC days, catch up after an outage, and reopen any older
        # days affected by new, withdrawn or corrected attribution evidence.
        cut = min(self.manifest['end'], (date.fromisoformat(end) - timedelta(days=1)).isoformat())
        new = {digest(row): row for row in catalog}
        publications = set()
        with closing(connect(self.path)) as db:
            for key, payload in db.execute('SELECT row_key,payload FROM catalog'):
                self.keys[CATALOG_TABLE].append(key)
                row = new.pop(key, None)
                if row is None:
                    row = json.loads(payload)
                    if not match_pool_relabel(row, new):
                        cut = min(cut, first_eligible(row) or cut)
                for fact in row.get('publications', ()):
                    publications.add(digest([key, fact]))
            self.titles = {k: json.loads(v) for k, v in db.execute('SELECT content_id,payload FROM titles')}
        self.keys[PUBLICATION_TABLE] = list(publications)
        for row in new.values():
            cut = min(cut, first_eligible(row) or cut)
        self.cut = cut
        return cut

    def extend(self, data):
        if not self.cut or data['start'] != self.cut or data['end'] < self.manifest['end']:
            raise RuntimeError('invalid_warehouse_delta')
        for name in ('coverage', 'iaa_coverage'):
            for source, days in self.manifest.get(name, {}).items():
                fresh = data[name][source]
                if any(d >= self.cut and d not in fresh for d in days):
                    raise RuntimeError('warehouse_source_coverage_regressed_' + source)
                data[name][source] = sorted(set(fresh).union(d for d in days if d < self.cut))
        # No UNION of served versions. Rebuild the full expected row set and
        # verify it against the new MySQL generation before publishing anything.
        with closing(connect(self.path)) as db:
            for platform, day, key, payload in db.execute('SELECT platform,dt,row_key,payload FROM effects'):
                self.keys[FACT_TABLES[platform]].append(key)
                if day < self.cut:
                    row = json.loads(payload)
                    if row['date'] != day or row['platform'] != platform:
                        raise RuntimeError('warehouse_base_day_mismatch')
                    data['metrics'].append(row)
        if {t: len(keys) for t, keys in self.keys.items()} != self.manifest['tables']:
            raise RuntimeError('warehouse_base_count_mismatch')
        data['start'] = min(data['start'], self.manifest['start'])

    def partition(self, table, rows):
        # Catalog/publication keys hash the entire payload. Effect keys only
        # hash the identity, so always write the entire refreshed interval anew.
        old = set(self.keys[table])
        effects = table in FACT_TABLES.values()
        copy, changed = set(), []
        for row in rows:
            revised = table == FACT_TABLES['tiktok'] and row[1] in self.revised_tiktok
            if row[1] in old and (not effects or row[2] < self.cut) and not revised:
                copy.add(row[1])
            else:
                changed.append(row)
        return clone_batches(old, copy), changed


def clone_batches(old, copy):
    # Bound every INSERT by an exact interval of at most 1,000 source PKs.
    # Omit withdrawn or refreshed keys, even in the middle of a batch.
    ordered = sorted(old)
    for offset in range(0, len(ordered), 1000):
        block = ordered[offset:offset + 1000]
        skip = [key for key in block if key not in copy]
        if len(skip) != len(block):
            yield block[0], block[-1], skip
