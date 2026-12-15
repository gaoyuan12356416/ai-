"""Actor-independent indexes for one immutable web snapshot."""
from collections import OrderedDict, defaultdict
from datetime import date, timedelta
import json
import threading

from .adapters import source_key, source_site
from .backend_scope import restrict
from .report import ReportError, campaign_ownership, effect_values


def read_catalog(db):
    # Each JSON document would otherwise own its field names and another copy
    # of every label. Keep the pool local to this snapshot, never process-wide.
    fields, labels = {}, {}
    repeated = frozenset(('platform', 'site_id', 'owner', 'tenant', 'date', 'kind', 'link_type',
                          'drama', 'language', 'channel', 'publish_template', 'sub_user_id'))

    def compact(row):
        return {fields.setdefault(k, k): labels.setdefault(v, v)
                if isinstance(v, str) and (k in repeated or k.endswith('_label')) else v
                for k, v in row.items()}

    decode = json.JSONDecoder(object_hook=compact).decode
    return [decode(payload) for payload, in db.execute('SELECT payload FROM catalog ORDER BY row_key')]


class DailyEffects:
    """Bounded cache of validated facts, without any user's visibility decisions."""

    def __init__(self, limit=420000):
        self.limit = limit
        self.size = 0
        self.days = OrderedDict()
        self.lock = threading.Lock()

    def clear(self):
        with self.lock:
            self.days.clear()
            self.size = 0

    def read(self, db, snapshot, params):
        start, end = map(date.fromisoformat, (params['start'], params['end']))
        days = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
        # Same order as the warehouse primary key. Labels use the first match.
        for platform in sorted(params['platforms']):
            for day in days:
                key = (snapshot[1], snapshot[0]['version'], platform, day)
                with self.lock:
                    if key not in self.days:
                        rows = list(self._load(db, platform, day))
                        while self.days and (self.size + len(rows) > self.limit or len(self.days) >= 512):
                            self.size -= len(self.days.popitem(last=False)[1])
                        if len(rows) <= self.limit:
                            self.days[key] = rows
                            self.size += len(rows)
                    else:
                        rows = self.days[key]
                        self.days.move_to_end(key)
                yield from rows

    @staticmethod
    def _load(db, platform, day):
        sources = {}
        for payload, in db.execute('SELECT payload FROM effects WHERE platform=? AND dt=? ORDER BY row_key',
                                   (platform, day)):
            row = json.loads(payload)
            if row['date'] != day or row['platform'] != platform:
                raise ReportError('数仓效果与索引不一致，待核实', 503)
            raw_site = row.get('site_id')
            if raw_site not in sources:
                site = source_site(platform, raw_site)
                sources[raw_site] = (site, source_key(platform, site))
            site, source = sources[raw_site]
            yield (platform, day, site, source, *effect_values(row), row if platform == 'tiktok' else None)


class PeriodIndex:
    """Resolve the full catalog first. Only narrow the subsequent event scan."""

    def __init__(self, catalog, end):
        self.rows, _, _, _ = restrict(catalog, [], end)
        self.ownership = campaign_ownership(self.rows)
        self.by_day = defaultdict(list)
        self.always = set()
        first = {}
        for index, row in enumerate(self.rows):
            # Site-wide TT attribution and publication conflicts use evidence
            # outside the displayed dates. Preserve those rows in every period.
            key = (row['platform'], row['site_id'], row['key'][0])
            if row['platform'] == 'tiktok' or not self.ownership[1].get(key):
                self.always.add(index)
            self.by_day[row['date']].append(index)
            for fact in row.get('publications', ()):
                self.by_day[fact['date']].append(index)
                previous = first.setdefault(fact['id'], index)
                if previous != index:
                    self.always.update((previous, index))
                elif len(row['publications']) > 1:
                    # Even a single link can carry conflicting receipts.
                    self.always.add(index)

    def events(self, params):
        if 'date' not in params['groups']:
            # Without a date dimension even inactive links seed empty groups.
            return self.rows
        positions = self.always.copy()
        for day, indices in self.by_day.items():
            if params['start'] <= day <= params['end']:
                positions.update(indices)
        # Preserve label selection and publication/link deduplication order.
        return [self.rows[i] for i in sorted(positions)]
