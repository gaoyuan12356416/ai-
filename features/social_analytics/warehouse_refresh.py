"""Incremental web report refresh with daily reconciliation: gated source -> ads_ai -> verified serving copy."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import hashlib
import zlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from .adapters import PLATFORMS, read_catalogs, source_key
from .backend_scope import eligible, restrict
from .bill_income import FIRST_DAY, daily_campaign_bills, merge_settled, allocate_tiktok_cents
from .report import effect_sites
from .report import FIELDS, ReportError, add, empty
from .routes import metric_sql
from .warehouse_reader import DEFAULT_ROOT
from .warehouse_schema import (FACT_TABLES, CATALOG_TABLE, PUBLICATION_TABLE, RUN_TABLE,
                               TABLES, METRICS, digest, encoded, fact_key, ddl)


def now():
    return datetime.now(timezone.utc).isoformat()


def environment(path):
    env = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            env[key] = value.strip().strip('"').strip("'")
    env.update(os.environ)
    env.setdefault('JOB_DB_PATH', '/root/drama_material_service/data/drama_material_jobs.sqlite3')
    return env


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix('.next')
    with temporary.open('w', encoding='utf-8') as handle:
        handle.write(encoded(value))
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


class Reader:
    """Several bounded statements share one FIFO-gated, read-only connection."""
    def __init__(self, env):
        self.env = env
        if (str(env.get('ADMIN_MAPPING_MYSQL_HOST')), str(env.get('ADMIN_MAPPING_MYSQL_PORT'))) != ('101.32.56.53', '63350'):
            raise RuntimeError('invalid_reader_endpoint')

    def query(self, statements, timeout=600):
        for attempt in range(2):
            try:
                return self._query(statements, timeout)
            except RuntimeError as exc:
                if attempt or not re.fullmatch(r'source_query_failed_(?:2002|2003|2006|2013)', str(exc)):
                    raise
                print(encoded(dict(event='source_connection_retry')), flush=True)
                time.sleep(2)

    def _query(self, statements, timeout):
        env = dict(os.environ)
        env.pop('SQL_GATE_BYPASS', None)
        env.update(MYSQL_PWD=self.env['ADMIN_MAPPING_MYSQL_PASSWORD'],
                   SQL_GATE_JOB_NAME='social-analytics-warehouse', SQL_GATE_WAIT_TIMEOUT_SECONDS='60',
                   SQL_GATE_EXEC_TIMEOUT_SECONDS=str(timeout), SQL_GATE_RETRY_DELAYS_SECONDS='')
        sql = ("SET SESSION time_zone='+00:00'; SET SESSION MAX_EXECUTION_TIME=20000; "
               "SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ; "
               "START TRANSACTION READ ONLY; SELECT @@read_only;\n" + ';\n'.join(statements) + ';\nROLLBACK;')
        result = subprocess.run(['/usr/bin/mysql', '-h', '101.32.56.53', '-P', '63350',
                                 '-u', self.env['ADMIN_MAPPING_MYSQL_USER'], '--connect-timeout=3',
                                 '--skip-reconnect', '--default-character-set=utf8mb4', '-N', '-B', '-r'],
                                input=sql, env=env, text=True, encoding='utf-8', capture_output=True,
                                timeout=timeout + 70)
        lines = result.stdout.splitlines()
        if result.returncode or not lines or lines.pop(0) != '1':
            codes = re.findall(r'ERROR (\d+)', result.stderr)
            raise RuntimeError('source_query_failed_' + '_'.join(codes))
        return [json.loads(bytes.fromhex(line).decode('utf-8')) for line in lines if line.strip()]


def periods(start, end, days=4):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    while first <= last:
        stop = min(last, first + timedelta(days=days - 1))
        yield first.isoformat(), stop.isoformat()
        first = stop + timedelta(days=1)


FB_PAGE_BATCH = 1024


def facebook_page_dates(catalog, site):
    # For Facebook, eligibility starts on the first confirmed publication,
    # not the link creation date. Keep the legacy 2049 -> 2310 rule.
    dates = {}
    for row in catalog:
        if (row['platform'] != 'facebook' or row.get('excluded') or not row.get('effect_source')
                or site not in effect_sites(row)):
            continue
        page = row['effect_source']['adset_id']
        for fact in row.get('publications', ()):
            if page not in dates or fact['date'] < dates[page]:
                dates[page] = fact['date']
    return dates


def statements(catalog, platform, site, start, end, *, page_dates=None, page_batch=FB_PAGE_BATCH):
    sql = metric_sql(start, end, platform, site).replace("'date',CAST(dt AS CHAR)",
                "'kind','metric','date',CAST(dt AS CHAR)")
    coverage = ("SELECT HEX(JSON_OBJECT('kind','coverage','date',CAST(dt AS CHAR),'site_id','%s')) "
                "FROM kunlunads_dev.ads_facebook_page_insight FORCE INDEX(sd) "
                "WHERE site_id='%s' AND dt BETWEEN '%s' AND '%s' GROUP BY dt" % (site, site, start, end))
    if platform == 'facebook':
        sql = sql.replace('FORCE INDEX(sd)', 'FORCE INDEX(adset_dt)')
        sql = sql.replace("'campaign_id',MIN(campaign_id)",
                          "'adset_id',MIN(adset_id),'ad_id',MIN(ad_id),'campaign_id',MIN(campaign_id)")
        sql = sql.replace('GROUP BY dt,BINARY campaign_id',
                          'GROUP BY dt,BINARY campaign_id,BINARY adset_id,BINARY ad_id')
        if page_dates is None:
            page_dates = facebook_page_dates(catalog, site)
        pages = sorted(page for page, first in page_dates.items() if first <= end)
        queries = []
        for offset in range(0, len(pages), page_batch):
            # The plain predicate allows indexed ranges. The binary predicate
            # keeps groups disjoint even with case-insensitive MySQL collations.
            values = ['0x' + page.encode().hex() for page in pages[offset:offset + page_batch]]
            predicate = ('adset_id IN (' + ','.join('CONVERT(%s USING utf8mb4)' % v for v in values)
                         + ') AND BINARY adset_id IN (' + ','.join(values) + ')')
            queries.append(sql.replace('GROUP BY dt,BINARY campaign_id',
                                       'AND ' + predicate + ' GROUP BY dt,BINARY campaign_id'))
        # Site-day existence must be checked even when there are no eligible Pages.
        return queries + [coverage]
    return [sql, coverage]


def query_batches(reader, catalog, platform, site, windows, first):
    batches = [windows[offset:offset + 7] for offset in range(0, len(windows), 7)]
    page_dates = facebook_page_dates(catalog, site) if platform == 'facebook' else None

    def plan(batch, page_batch):
        sql = []
        for begin, stop in batch:
            queries = statements(catalog, platform, site, begin, stop,
                                 page_dates=page_dates, page_batch=page_batch)
            sql.extend(queries if stop >= first else queries[-1:])
        return sql

    def read_batch(batch):
        try:
            return batch, reader.query(plan(batch, FB_PAGE_BATCH))
        except RuntimeError as exc:
            if platform != 'facebook' or str(exc) != 'source_query_failed_3024':
                raise
            # Discard the failed transaction. Retry the complete date batch
            # once with smaller ranges, still on one gated read-only connection.
            print(encoded(dict(event='source_batch_retry', source=source_key(platform, site),
                               start=batch[0][0], end=batch[-1][1], mysql_code=3024)), flush=True)
            return batch, reader.query(plan(batch, FB_PAGE_BATCH // 4))

    workers = 2 if platform == 'facebook' else 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for offset in range(0, len(batches), workers):
            # Queue only the active pair so a failed batch does not drain the
            # rest of the history before propagating its error.
            yield from pool.map(read_batch, batches[offset:offset + workers])


def publication_catalog(env):
    started = time.monotonic()
    catalog, errors = read_catalogs(env, list(PLATFORMS))
    if errors:
        failed = {key.partition(':')[0] for key in errors}
        print(encoded(dict(event='catalog_retry', sources=sorted(errors),
                           seconds=round(time.monotonic() - started, 2))), flush=True)
        # Both Facebook sites must come from one transaction. Discard any
        # partial result for that platform before opening its replacement.
        catalog = [row for row in catalog if row['platform'] not in failed]
        time.sleep(2)
        retry, retry_errors = read_catalogs(env, sorted(failed))
        if retry_errors:
            print(encoded(dict(event='catalog_failed', sources=sorted(retry_errors))), flush=True)
            raise RuntimeError('publication_catalog_unavailable')
        catalog.extend(retry)
        order = {platform: index for index, platform in enumerate(PLATFORMS)}
        catalog.sort(key=lambda row: order[row['platform']])
        errors.source_metadata.update(retry_errors.source_metadata)
        errors.clear()
    print(encoded(dict(event='catalog_complete', rows=len(catalog),
                       seconds=round(time.monotonic() - started, 2))), flush=True)
    return catalog, errors


def collect(env, reader, start=None, end=None, *, baseline=None):
    catalog, errors = publication_catalog(env)
    from .publish_templates import freeze_labels
    freeze_labels(catalog, env)
    end = end or datetime.now(timezone.utc).date().isoformat()
    if baseline is not None:
        start = baseline.plan(catalog, end)
        print(encoded(dict(event='refresh_window', base=baseline.version, start=start, end=end)), flush=True)
    dates = [row['date'] for row in catalog if row.get('date') and eligible(row, end)]
    if start is None and 'tiktok' in PLATFORMS:
        first_effect = reader.query(["SELECT HEX(JSON_OBJECT('date',CAST(dt AS CHAR))) "
                                     "FROM kunlunads_dev.ads_facebook_page_insight FORCE INDEX(sd) "
                                     "WHERE site_id='2250' ORDER BY dt LIMIT 1"])
        dates.extend(row['date'] for row in first_effect if row['date'] <= end)
    start = start or min(dates, default=end)
    if date.fromisoformat(start) > date.fromisoformat(end) or date.fromisoformat(start).year < 2020:
        raise ValueError('invalid_collection_range')
    restricted, _, _, _ = restrict(catalog, [], end)
    accepted, coverage, iaa_coverage = [], {}, {}
    sources = [(platform, source['site_id']) for platform, spec in PLATFORMS.items() for source in spec['sources']]

    def fetch(pair):
        platform, site = pair
        source_dates = [row['date'] for row in restricted if row['platform'] == platform
                        and site in effect_sites(row) and row.get('date')]
        first = start if platform == 'tiktok' else max(start, min(source_dates, default=start))
        # Coverage includes earlier dates: the source, not publication activity, proves a zero.
        windows = list(periods(start, end, days=1 if platform == 'facebook' else 4))
        source_rows, populated = [], set()
        for batch, rows in query_batches(reader, catalog, platform, site, windows, first):
            counts, seen = {}, set()
            for row in rows:
                kind = row.pop('kind')
                if row.get('site_id') != site or not batch[0][0] <= row['date'] <= batch[-1][1]:
                    raise RuntimeError('source_range_mismatch')
                if kind == 'coverage':
                    populated.add(row['date'])
                    continue
                if kind != 'metric':
                    raise RuntimeError('source_row_kind_invalid')
                identity = (row['date'], row.get('campaign_id'), row.get('adset_id'), row.get('ad_id'))
                if platform == 'tiktok':
                    identity += (row.get('campaign'),)
                if identity in seen or any(row.get(field) is None for field in FIELDS):
                    raise RuntimeError('source_metric_invalid')
                seen.add(identity)
                add(empty(), row)
                window = next(begin for begin, stop in batch if begin <= row['date'] <= stop)
                counts[window] = counts.get(window, 0) + 1
                if counts[window] > 50000:
                    raise RuntimeError('source_window_overflow')
                row['platform'] = platform
                source_rows.append(row)
            print(encoded(dict(event='source_batch', source=source_key(platform, site),
                               start=batch[0][0], end=batch[-1][1], rows=len(rows))), flush=True)
        if platform == 'tiktok':
            from .tiktok_scope import keyed, reconcile_insight_cents
            reconcile_insight_cents(source_rows)
        covered, provisional = [], []
        if end >= FIRST_DAY:
            daily = defaultdict(list)
            for row in source_rows:
                daily[row['date']].append(row)
            keys = ('campaign_id', 'adset_id', 'ad_id') if platform == 'facebook' else ('campaign_id',)
            if platform == 'tiktok':
                keys = ('campaign_id', 'campaign')
            for day, _ in periods(max(start, FIRST_DAY), end, days=1):
                print(encoded(dict(event='bill_read', date=day, site=site)), flush=True)
                bills = daily_campaign_bills(reader.query, day, site)
                if any(r["ad_events"] for r in bills) and not any(r["purchase_events"] for r in bills):
                    provisional.append(day)
                    bills.extend(daily_campaign_bills(reader.query, day, site, provisional_purchases=True))
                if platform == 'tiktok':
                    allocate_tiktok_cents(bills)
                    if bills:
                        populated.add(day)
                daily[day], settled = merge_settled(daily[day], bills, keys, empty())
                if settled:
                    covered.append(day)
            source_rows = [row for batch in daily.values() for row in batch]
        if platform == 'tiktok':
            source_rows = [keyed(row) for row in source_rows]
        return source_key(platform, site), source_rows, sorted(populated), covered, provisional

    # A short window has a single batch per source. Read at most two at
    # once. Longer ranges already parallelize within the Facebook reader.
    short = (date.fromisoformat(end) - date.fromisoformat(start)).days < 7
    provisional_days = {}
    if short:
        with ThreadPoolExecutor(max_workers=2) as pool:
            batches = list(pool.map(fetch, sources))
        # One full-catalog collision/eligibility pass for all five sources.
        raw = (row for _, rows, _, _, _ in batches for row in rows)
        _, accepted, _, _ = restrict(catalog, raw, end)
        for key, rows, days, covered, provisional in batches:
            provisional_days[key] = provisional
            coverage[key], iaa_coverage[key] = days, covered
            print(encoded(dict(event='window_complete', source=key, rows=len(rows))), flush=True)
    else:
        for key, rows, days, covered, provisional in map(fetch, sources):
            provisional_days[key] = provisional
            _, facts, _, audit = restrict(catalog, rows, end)
            accepted.extend(facts)
            coverage[key], iaa_coverage[key] = days, covered
            print(encoded(dict(event='source_complete', source=key, rows=len(facts),
                               included=audit['included_totals'])), flush=True)
    ids = sorted({row['drama'] for row in restricted if row.get('drama')})
    titles = {key: baseline.titles[key] for key in ids if baseline and key in baseline.titles
              and baseline.titles[key].get('drama_english_status') != 'unavailable'}
    missing = [key for key in ids if key not in titles]
    try:
        if missing:
            titles.update(collect_titles(reader, missing))
    except Exception:
        titles.update({value: dict(drama_english_name='', drama_english_status='unavailable') for value in missing})
    print(encoded(dict(event='titles_complete', rows=len(titles))), flush=True)
    return dict(catalog=catalog, metrics=accepted, coverage=coverage, iaa_coverage=iaa_coverage, titles=titles,
                start=start, end=end, catalog_errors=dict(errors), source_metadata=errors.source_metadata,
                provisional_purchase_days=provisional_days)


def collect_titles(reader, ids):
    """Same exact English-title rules, with two shared read connections."""
    from features.youtube_analytics.titles import literal
    series, names = defaultdict(set), defaultdict(set)
    sql = ["SELECT DISTINCT HEX(JSON_OBJECT('batch',%d,'content_id',content_id,'series_code',series_code)) " % offset +
           "FROM kunlunads_dev.ads_drama_info WHERE app_id=1479 AND content_id IN (" +
           ','.join(map(literal, ids[offset:offset + 100])) + ') LIMIT 1001'
           for offset in range(0, len(ids), 100)]
    counts = defaultdict(int)
    for row in reader.query(sql) if sql else []:
        counts[row['batch']] += 1
        if counts[row['batch']] > 1000:
            raise RuntimeError('title_source_limit')
        content, code = str(row['content_id']), str(row.get('series_code') or '').strip()
        if content in ids and code and code != '0':
            series[content].add(code)
    codes = sorted({next(iter(value)) for value in series.values() if len(value) == 1})
    sql = ["SELECT DISTINCT HEX(JSON_OBJECT('batch',%d,'series_code',series_code,'name',TRIM(name))) " % offset +
           "FROM kunlunads_dev.ads_drama_info WHERE app_id=1479 AND language='en' AND series_code IN (" +
           ','.join(map(literal, codes[offset:offset + 100])) + ') LIMIT 1001'
           for offset in range(0, len(codes), 100)]
    counts = defaultdict(int)
    for row in reader.query(sql) if sql else []:
        counts[row['batch']] += 1
        if counts[row['batch']] > 1000:
            raise RuntimeError('title_name_limit')
        code, name = str(row['series_code']), str(row.get('name') or '').strip()
        if code in codes and name:
            names[code].add(name)
    result = {}
    for content in ids:
        options = series[content]
        titles = names[next(iter(options))] if len(options) == 1 else set()
        state = 'matched' if len(titles) == 1 else 'ambiguous' if len(options) > 1 or len(titles) > 1 else 'missing'
        result[content] = dict(drama_english_name=next(iter(titles)) if state == 'matched' else '', drama_english_status=state)
    return result


def table_rows(data, version):
    result = {table: [] for table in TABLES[:-1]}
    for row in data['metrics']:
        result[FACT_TABLES[row['platform']]].append((version, fact_key(row), row['date'], row['site_id'],
              row['campaign_id'].encode('utf-8'), *(row[field] for field in METRICS), encoded(row)))
    for row in data['catalog']:
        key = digest(row)
        result[CATALOG_TABLE].append((version, key, row['platform'], row['site_id'], row['tenant'],
                                      row['owner'], row.get('date') or None, encoded(row)))
        for fact in row.get('publications', []):
            value = dict(fact, catalog_key=key)
            result[PUBLICATION_TABLE].append((version, digest([key, fact]), row['platform'], row['site_id'],
                    row['tenant'], row['owner'], fact['date'], encoded(value)))
    # Exact duplicate catalog evidence is one record; distinct/conflicting evidence survives.
    return {table: list({row[1]: row for row in rows}.values()) for table, rows in result.items()}


class Writer:
    def __init__(self, env):
        self.env = env
        self.db = None
        self.connect()

    def connect(self):
        import pymysql
        prefix = 'SOCIAL_ANALYTICS_WAREHOUSE_WRITE_MYSQL_'
        def value(key, default=''):
            return self.env.get(prefix + key, self.env.get('AD_CONTROL_ACTION_LOG_MYSQL_' + key, default))
        if (value('HOST'), str(value('PORT'))) != ('101.32.56.53', '63353'):
            raise RuntimeError('invalid_writer_endpoint')
        self.db = pymysql.connect(host=value('HOST'), port=63353, user=value('USER'), password=value('PASSWORD'),
                                  database='ads_ai', charset='utf8mb4', connect_timeout=3,
                                  read_timeout=30, write_timeout=30, autocommit=False)
        with self.db.cursor() as cursor:
            cursor.execute('SELECT DATABASE(),@@read_only')
            if cursor.fetchone() != ('ads_ai', 0):
                self.db.close()
                raise RuntimeError('writer_identity_invalid')

    def close(self):
        if self.db:
            with contextlib.suppress(Exception):
                self.db.rollback()
            with contextlib.suppress(Exception):
                self.db.close()

    def write_batch(self, sql, rows, *, clone=False):
        import pymysql
        for attempt in range(3):
            try:
                # A copy is a single bounded DML statement, so the server can
                # commit it atomically without another round trip. A regular
                # executemany may split and still needs its explicit commit.
                if self.db.get_autocommit() != clone:
                    self.db.autocommit(clone)
                with self.db.cursor() as cursor:
                    if clone:
                        cursor.execute(sql, rows)
                    else:
                        cursor.executemany(sql, rows)
                if not clone:
                    self.db.commit()
                return
            except pymysql.err.OperationalError as exc:
                if not exc.args or exc.args[0] not in {2002, 2003, 2006, 2013} or attempt == 2:
                    raise
                self.close()
                print(encoded(dict(event='warehouse_batch_retry', attempt=attempt + 2, mysql_code=exc.args[0])), flush=True)
                time.sleep((2, 5)[attempt])
                self.connect()

    def install_schema(self):
        # Explicit deployment operation only; hourly runtime never calls this.
        with self.db.cursor() as cursor:
            for statement in ddl():
                cursor.execute(statement)
        self.db.commit()

    def start(self, version, started):
        with self.db.cursor() as cursor:
            cursor.execute('INSERT INTO ads_ai.' + RUN_TABLE +
                           '(version,status,started_at,manifest_json) VALUES(%s,%s,%s,%s)',
                           (version, 'collecting', started, '{}'))
        self.db.commit()

    def write(self, values, baseline=None):
        for table, rows in values.items():
            if table not in TABLES[:-1]:
                raise ValueError('table_not_allowed')
            columns = ('version,row_key,dt,site_id,campaign_id,' + ','.join(METRICS) + ',payload_json'
                       if table in FACT_TABLES.values() else
                       'version,row_key,platform,site_id,tenant,owner,dt,payload_json')
            if not rows:
                continue
            total, version, width = len(rows), rows[0][0], len(rows[0])
            if baseline is not None:
                blocks, rows = baseline.partition(table, rows)
                # This fixed warehouse DML only copies rows in the same dedicated
                # table. All discovery, verification and source reads use 63350.
                for lower, upper, skip in blocks:
                    omit = (' AND row_key NOT IN (' + ','.join(['%s'] * len(skip)) + ')') if skip else ''
                    clone = ('INSERT INTO ads_ai.' + table + '(' + columns + ') SELECT %s,' +
                             columns.split(',', 1)[1] + ' FROM ads_ai.' + table + ' FORCE INDEX(PRIMARY)'
                             ' WHERE version=%s AND row_key BETWEEN %s AND %s' + omit +
                             ' ORDER BY row_key LIMIT 1000 ON DUPLICATE KEY UPDATE row_key=VALUES(row_key)')
                    self.write_batch(clone, (version, baseline.version, lower, upper, *skip), clone=True)
            sql = ('INSERT INTO ads_ai.' + table + '(' + columns + ') VALUES(' + ','.join(['%s'] * width) +
                   ') ON DUPLICATE KEY UPDATE row_key=VALUES(row_key)')
            # PyMySQL additionally splits at its ~1 MiB statement limit.
            # One bounded transaction per 1,000 rows avoids repeated commit RTTs.
            for offset in range(0, len(rows), 1000):
                self.write_batch(sql, rows[offset:offset + 1000])
            print(encoded(dict(event='warehouse_written', table=table, rows=total, changed=len(rows))), flush=True)
        if self.db.get_autocommit():
            self.db.autocommit(False)

    def finish(self, version, manifest, status='verified'):
        with self.db.cursor() as cursor:
            cursor.execute('UPDATE ads_ai.' + RUN_TABLE +
                           ' SET status=%s,finished_at=%s,manifest_json=%s WHERE version=%s',
                           (status, now(), encoded(manifest), version))
        self.db.commit()

    def cleanup(self, versions):
        deadline = time.monotonic() + 120
        for version in versions:
            for table in TABLES:
                for _ in range(1000):
                    if time.monotonic() > deadline:
                        return
                    with self.db.cursor() as cursor:
                        cursor.execute('DELETE FROM ads_ai.' + table + ' WHERE version=%s LIMIT 1000', (version,))
                        count = cursor.rowcount
                    self.db.commit()
                    if count < 1000:
                        break


VERIFY_BATCH = 25000


def verify(reader, version, values):
    literal = '0x' + version.encode('ascii').hex()
    statements, batches = [], []
    for table, rows in values.items():
        sums = (',' + ','.join("'%s',COALESCE(SUM(%s),0)" % (field, field) for field in METRICS)
                if table in FACT_TABLES.values() else '')
        sql = ("SELECT HEX(JSON_OBJECT('table','%s','rows',COUNT(*),'checksum',"
               "BIT_XOR(CRC32(CONCAT(row_key,':',SHA2(payload_json,256))))%s)) "
               "FROM ads_ai.%s FORCE INDEX(PRIMARY) WHERE version=%s" % (table, sums, table, literal))
        # Keep every range in one read-only transaction. Open outer bounds
        # catch unexpected keys even for an empty table or gaps between batches.
        ordered = sorted(rows, key=lambda row: row[1])
        for start in range(0, len(ordered) or 1, VERIFY_BATCH):
            stop = start + VERIFY_BATCH
            lower = ' AND row_key>=0x' + ordered[start][1].encode('ascii').hex() if start else ''
            upper = ' AND row_key<0x' + ordered[stop][1].encode('ascii').hex() if stop < len(ordered) else ''
            statements.append(sql + lower + upper)
            batches.append((table, ordered[start:stop]))
    deadline = time.monotonic() + 90
    while True:
        actual = reader.query(statements)
        matched = len(actual) == len(batches)
        for (table, rows), value in zip(batches, actual):
            matched &= value.get('table') == table and value.get('rows') == len(rows)
            checksum = 0
            for row in rows:
                checksum ^= zlib.crc32((row[1] + ':' + hashlib.sha256(row[-1].encode('utf-8')).hexdigest()).encode('ascii'))
            matched &= int(value.get('checksum', -1)) == checksum
            if table in FACT_TABLES.values():
                matched &= all(int(value.get(field, -1)) == sum(row[5 + index] for row in rows)
                               for index, field in enumerate(METRICS))
        if matched:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError('warehouse_replica_verification_failed')
        time.sleep(3)


def snapshot(root, version, data, manifest, *, verified=None):
    folder = Path(root) / 'snapshots'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (version + '.sqlite3')
    with contextlib.closing(sqlite3.connect(str(path))) as db:
        db.executescript('''CREATE TABLE catalog(row_key TEXT PRIMARY KEY,payload TEXT NOT NULL);
          CREATE TABLE effects(platform TEXT NOT NULL,dt TEXT NOT NULL,row_key TEXT NOT NULL,payload TEXT NOT NULL,
                               PRIMARY KEY(platform,dt,row_key));
          CREATE INDEX effects_date ON effects(dt,platform);
          CREATE TABLE titles(content_id TEXT PRIMARY KEY,payload TEXT NOT NULL);
          CREATE TABLE metadata(key TEXT PRIMARY KEY,payload TEXT NOT NULL);''')
        with db:
            # Stream the exact serialized payloads already checked on the replica.
            if verified is not None:
                catalog = ((row[1], row[-1]) for row in verified[CATALOG_TABLE])
                metrics = ((platform, row[2], row[1], row[-1]) for platform, table in FACT_TABLES.items()
                           for row in verified[table])
            else:
                catalog = ((digest(row), encoded(row)) for row in data['catalog'])
                metrics = ((row['platform'], row['date'], fact_key(row), encoded(row)) for row in data['metrics'])
            db.executemany('INSERT OR IGNORE INTO catalog VALUES(?,?)', catalog)
            db.executemany('INSERT INTO effects VALUES(?,?,?,?)', metrics)
            db.executemany('INSERT INTO titles VALUES(?,?)', ((key, encoded(value)) for key, value in data['titles'].items()))
            db.execute('INSERT INTO metadata VALUES(?,?)', ('manifest', encoded(manifest)))
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('serving_snapshot_integrity_failed')
    with path.open('r+b') as handle:
        os.fsync(handle.fileno())
    path.chmod(0o644)
    return path


def refresh(env, root, start=None, end=None, *, full=False):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    reader = Reader(env)
    version = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    started = now()
    atomic_json(root / 'status.json', dict(status='collecting', version=version, started_at=started))
    writer = None
    try:
        from .warehouse_incremental import verified_base
        # The regular 04:05 Beijing run reconciles all past corrections and
        # English titles. Explicit maintenance ranges retain the original path.
        baseline = None
        if not (full or start or end) and datetime.fromisoformat(started).hour != 20:
            baseline = verified_base(root, reader)
        data = collect(dict(env, SOCIAL_ANALYTICS_WAREHOUSE_ROOT=str(root)), reader, start, end, baseline=baseline)
        if baseline is not None:
            baseline.extend(data)
        from .tiktok_language import enrich_languages
        languages = enrich_languages(data, reader, baseline)
        values = table_rows(data, version)
        if sum(len(values[t]) for t in FACT_TABLES.values()) != len(data['metrics']):
            raise RuntimeError('warehouse_duplicate_effect')
        manifest = {key: data[key] for key in ('start', 'end', 'coverage', 'catalog_errors', 'source_metadata')}
        manifest['iaa_coverage'] = data.get('iaa_coverage', {})
        manifest['tiktok_effect_languages'] = languages
        # Only for the just-read window. This does not change billing or
        # mark a legitimate day with zero purchases as unavailable.
        manifest['provisional_purchase_days'] = data.get('provisional_purchase_days', {})
        manifest.update(version=version, started_at=started, generated_at=now(),
                        database='snapshots/' + version + '.sqlite3', tables={table: len(rows) for table, rows in values.items()})
        manifest['refresh_start'] = baseline.cut if baseline else data['start']
        print(encoded(dict(event='warehouse_writing', version=version, start=manifest['refresh_start'])), flush=True)
        writer = Writer(env)
        writer.start(version, started)
        writer.write(values, baseline=baseline)
        verify(reader, version, values)
        del data['catalog'], data['metrics'], baseline
        print(encoded(dict(event='warehouse_verified', version=version)), flush=True)
        manifest['generated_at'] = now()
        snapshot(root, version, data, manifest, verified=values)
        del values
        writer.finish(version, manifest)
        previous = json.loads((root / 'current.json').read_text()) if (root / 'current.json').exists() else None
        if previous:
            atomic_json(root / 'previous.json', previous)
        atomic_json(root / 'current.json', manifest)
        atomic_json(root / 'status.json', dict(status='complete', version=version, finished_at=now()))
        print(encoded(dict(event='refresh_complete', version=version, start=data['start'], end=data['end'],
                           tables=manifest['tables'], seconds=round((datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds(), 2))), flush=True)
        # Keep two published generations. Discover obsolete versions only on the reader.
        keep = {version} | ({previous['version']} if previous else set())
        try:
            old = reader.query(["SELECT HEX(JSON_OBJECT('version',version)) FROM ads_ai." + RUN_TABLE +
                                " WHERE version NOT IN (" + ','.join('0x' + v.encode().hex() for v in keep) +
                                ') ORDER BY version LIMIT 3'])
            writer.cleanup([row['version'] for row in old if row['version'] not in keep])
            for path in (root / 'snapshots').glob('*.sqlite3'):
                if path.stem not in keep and time.time() - path.stat().st_mtime > 7200:
                    path.unlink()
        except Exception as exc:
            print(encoded(dict(event='cleanup_deferred', error_code=type(exc).__name__)), flush=True)
        return manifest
    except Exception as exc:
        atomic_json(root / 'status.json', dict(status='failed', version=version, finished_at=now(), error_code=type(exc).__name__))
        if writer:
            with contextlib.suppress(Exception):
                writer.finish(version, {'error_code': type(exc).__name__}, status='failed')
        raise
    finally:
        if writer:
            writer.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default=DEFAULT_ROOT)
    parser.add_argument('--env-file', default='/root/drama_material_service/.env')
    parser.add_argument('--start')
    parser.add_argument('--end')
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--install-schema', action='store_true')
    args = parser.parse_args(argv)
    import fcntl
    Path(args.root).mkdir(parents=True, exist_ok=True)
    with (Path(args.root) / 'refresh.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('{"event":"refresh_already_running"}', flush=True)
            return 0
        env = environment(args.env_file)
        if args.install_schema:
            writer = Writer(env)
            try:
                writer.install_schema()
            finally:
                writer.close()
            print(encoded(dict(event='schema_installed', tables=TABLES)))
        else:
            refresh(env, args.root, args.start, args.end, full=args.full)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
