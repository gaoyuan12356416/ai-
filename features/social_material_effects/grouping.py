"""Aggregate eligible post-days across the report dimensions before sorting or paging."""
import json
from . import data, window

COLUMNS = {
    'date': ('data_date',),
    'drama': ('catalog', 'content_id'),
    'resource': ('catalog', 'resource_id'),
    'channel': ('channel',),
    'material': ('namespace', 'material_id'),
}
DEFAULT = ('date', 'channel', 'material')
POST_FIELDS = ('channel', 'namespace', 'material_id', 'material_name', 'catalog', 'content_id',
               'drama_name', 'product', 'language', 'resource_id', 'account_ids')


def parse(value):
    groups = tuple(value.split(','))
    if len(set(groups)) != len(groups) or any(key not in COLUMNS for key in groups):
        raise ValueError('invalid_group_by')
    return groups


class AccountCount:
    def __init__(self):
        self.lists = set()

    def step(self, channel, ids):
        self.lists.add((channel, ids))

    def finalize(self):
        return len({(channel, account) for channel, ids in self.lists for account in json.loads(ids)})


def setup(db):
    db.create_aggregate('group_account_count', 2, AccountCount)
    db.execute('CREATE TEMP TABLE group_posts(pid INTEGER PRIMARY KEY,' + ','.join(POST_FIELDS) + ',material_key)')
    db.execute('CREATE TEMP TABLE daily_result(pid INTEGER,data_date TEXT,metrics_at TEXT,' + ','.join(data.METRICS) + ')')


def post_keys(db, channel):
    # Opposite signs give the two channels disjoint integer keys within this request.
    pid = '-p.rowid' if channel == 'x' else 'p.rowid'
    db.execute('INSERT INTO group_posts SELECT '+pid+',?,namespace,material_id,material_name,catalog,content_id,'
               'drama_name,product,language,resource_code(catalog,content_id),account_ids,json_array(?,namespace,material_id) '
               'FROM selected_posts p', (channel, channel))
    return pid


def results(db, groups, page, size, sort, direction):
    keys = list(dict.fromkeys(col for group in groups for col in COLUMNS[group]))
    columns = list(keys)
    if 'drama' in groups:
        columns += ['MAX(drama_name) AS drama_name']
    if 'material' in groups:
        columns += ['MAX(material_name) AS material_name']
    columns += ['COUNT(*) AS post_days', 'COUNT(DISTINCT f.pid) AS post_count',
                'group_account_count(channel,account_ids) AS account_count', 'MIN(metrics_at) AS metrics_at',
                'SUM('+' OR '.join(m+' IS NULL' for m in (*window.COUNTERS, 'revenue_cents'))+') AS missing_posts']
    for m in data.METRICS:
        columns += [f'SUM({m}) AS known_{m}', f'COUNT({m}) AS n_{m}']
    facts = ' FROM daily_result f JOIN group_posts p ON p.pid=f.pid'
    db.execute('CREATE TEMP TABLE grouped AS SELECT '+','.join(columns)+facts+' GROUP BY '+','.join(keys))
    sums = ','.join(f'SUM(known_{m}) AS {m},COALESCE(SUM(n_{m}),0) AS n_{m}' for m in data.METRICS)
    summary = dict(db.execute('SELECT COUNT(*) total,COALESCE(SUM(post_days),0) post_count,'+sums+' FROM grouped').fetchone())
    summary['data_days'], summary['material_count'] = db.execute(
        'SELECT COUNT(DISTINCT data_date), COUNT(DISTINCT material_key)'+facts).fetchone()
    if sort == 'data_date' and 'date' not in groups:
        sort = 'views'
    order = 'known_'+sort if sort in data.METRICS else sort
    tie = ',known_views DESC' if sort == 'data_date' else ''
    order_by = order+' IS NULL,'+order+' '+direction+tie+','+','.join(keys)
    items = []
    for record in db.execute('SELECT * FROM grouped ORDER BY '+order_by+' LIMIT ? OFFSET ?', (size,(page-1)*size)):
        row = dict(record)
        row['known'] = {m:row.pop('known_'+m) for m in data.METRICS}
        row['coverage'] = {m:row.pop('n_'+m) for m in data.METRICS}
        row.update({m:row['known'][m] if row['coverage'][m] == row['post_days'] else None for m in data.METRICS})
        items.append(row)
    return items, summary
