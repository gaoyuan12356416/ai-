"""Read DramaWave ad metadata and spend from the gated CPU read replica.

All timestamps used for discovery are Beijing time. Report days are the ad
backend's dt buckets. No query on the publisher's request path depends on this.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from .library import CST, DAY, LAUNCH_MARGIN, language, valid, valid_id

LOG = logging.getLogger(__name__)
ENV = Path("/root/drama_material_service/.env")
DB = ("101.32.56.53", "63350")


def _query(*statements):
    # One bounded connection per batch, following the same gate as TT assignment.
    if not statements or any(";" in s or not s.lstrip().upper().startswith("SELECT ") for s in statements):
        raise ValueError("read_only_query_required")
    conf = {}
    for line in ENV.read_text(encoding="utf-8").splitlines():
        if line.startswith("ADMIN_MAPPING_MYSQL_") and "=" in line:
            key, value = line.split("=", 1)
            conf[key[len("ADMIN_MAPPING_MYSQL_") :]] = value.strip().strip('"').strip("'")
    if (conf.get("HOST"), conf.get("PORT")) != DB:
        raise RuntimeError("invalid_catalog_endpoint")
    env = dict(os.environ)
    env.pop("SQL_GATE_BYPASS", None)
    env.update(
        MYSQL_PWD=conf["PASSWORD"],
        SQL_GATE_JOB_NAME="drama-ad-copy",
        SQL_GATE_JOB_LABEL="drama-ad-copy",
        SQL_GATE_EXEC_TIMEOUT_SECONDS="65",
        SQL_GATE_WAIT_TIMEOUT_SECONDS="60",
        SQL_GATE_RETRY_DELAYS_SECONDS="",
    )
    sql = (
        "SET SESSION time_zone='+08:00'; SET SESSION MAX_EXECUTION_TIME=20000; "
        "START TRANSACTION READ ONLY; SELECT @@read_only;\n" + ";\n".join(statements) + ";\nROLLBACK;"
    )
    for attempt in range(2):
        result = subprocess.run(
            [
                "/usr/local/bin/mysql-gated",
                "--protocol=TCP",
                "-h",
                DB[0],
                "-P",
                DB[1],
                "-u",
                conf["USER"],
                "--compress",
                "--skip-reconnect",
                "--connect-timeout=5",
                "--default-character-set=utf8mb4",
                "-N",
                "-B",
                "-r",
                "kunlunads_dev",
            ],
            input=sql,
            env=env,
            encoding="utf-8",
            capture_output=True,
            timeout=135,
        )
        if not result.returncode:
            lines = iter(result.stdout.splitlines())
            if next(lines, None) != "1":
                raise RuntimeError("catalog_read_only_required")
            return [json.loads(bytes.fromhex(line).decode("utf-8")) for line in lines if line]
        code = re.search(r"\bERROR (\d+)", result.stderr)
        reason = code.group(1) if code else "exit_%s" % result.returncode
        if attempt or reason not in {"2002", "2003", "2006", "2013"}:
            raise RuntimeError("catalog_query_" + reason)
        time.sleep(1)


def _strings(values):
    # Hex literals remain inert even for a malformed or quoted external ID.
    return "(" + ",".join("0x" + s.encode("utf-8").hex() for s in sorted(values)) + ")"


def _batches(values, size=400):
    values = sorted(set(values))
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _routes():
    rows = _query("""SELECT HEX(JSON_ARRAY(id,name,landing_id,landing_app))
                     FROM ads_apps_setting WHERE id=1479 OR
                     (ads_app_id=1479 AND name LIKE 'W2aPage[%')""")
    products, pages = {1479}, defaultdict(set)
    for product, name, landing, raw in rows:
        if product == 1479:
            if name != "Dramawave":
                raise RuntimeError("catalog_product_mismatch")
            continue
        products.add(int(product))
        if landing and raw:
            try:
                mapping = json.loads(raw)
            except ValueError:
                LOG.warning("ad_copy_bad_landing_config product_id=%s", product)
                continue
            if isinstance(mapping, dict):
                for app in mapping.values():
                    if isinstance(app, str) and app:
                        pages["[w2a]" + app].add(int(landing))
    if not pages or not any(row[0] == 1479 for row in rows):
        raise RuntimeError("catalog_missing_routes")
    return products, pages


def _report_sql(day, pages):
    # Bound by (app_id,dt). Each insight row is summed once, not joined
    # to many creatives, accounts or localized versions of a series.
    day = date.fromisoformat(day).isoformat()
    apps = {"Dramawave", *pages}
    predicates = ["app_id='Dramawave'"]
    for app, ids in pages.items():
        predicates.append(
            "(app_id=0x%s AND w2a_page_id IN (%s))"
            % (app.encode().hex(), ",".join(str(int(x)) for x in sorted(ids)))
        )
    return f"""SELECT HEX(JSON_ARRAY(CAST(MAX(BINARY data_source_id) AS CHAR),
                          CAST(SUM(spend) AS CHAR)))
       FROM ads_custom_source_insight FORCE INDEX(`as`)
       WHERE dt='{day}' AND app_id IN {_strings(apps)} AND platform IN (0,3)
       AND data_source=6 AND data_source_id NOT IN ('','0','NULL')
       AND ({" OR ".join(predicates)})
       GROUP BY BINARY data_source_id"""


def spend(days: list[str]) -> dict[str, dict[str, float]]:
    """Return complete nonempty daily buckets in dollars. Omit unavailable days."""
    if not days:
        return {}
    _, pages = _routes()
    result = {}
    for day in sorted(set(days), reverse=True):
        try:
            rows = _query(_report_sql(day, pages))
        except (RuntimeError, subprocess.TimeoutExpired) as ex:
            LOG.warning("ad_copy_report_unavailable day=%s type=%s", day, type(ex).__name__)
            continue
        if rows:
            result[day] = {cid: float(amount) for cid, amount in rows if cid and amount is not None}
    if not result:
        raise RuntimeError("catalog_spend_unavailable")
    return result


def _numbers(raw):
    return {int(x) for x in str(raw or "").split(",") if re.fullmatch(r"[0-9]{1,20}", x) and int(x)}


def _scheduled(products, pages):
    # Explicitly queued materials plus recently created/active campaigns,
    # including ads already scheduled but with no spend yet.
    ids = "(" + ",".join("'%d'" % x for x in sorted(products)) + ")"
    fb = (
        """SELECT HEX(JSON_ARRAY('src',target_ids))
            FROM ads_template_make_queue FORCE INDEX(sc)
            WHERE status IN (0,1,4) AND product IN %s
            AND (created_at>=NOW()-INTERVAL 7 DAY OR publish_time>=NOW())"""
        % ids
    )
    tt = (
        """SELECT HEX(JSON_ARRAY('src',source_ids))
            FROM tiktok_publish_template_queue FORCE INDEX(idx_sc)
            WHERE status IN (0,1,2) AND product IN %s AND created_at>=NOW()-INTERVAL 7 DAY"""
        % ids
    )
    manual = """SELECT HEX(JSON_ARRAY(id_type,id_value))
                FROM ads_manual_publishs_queue FORCE INDEX(se)
                WHERE status IN (0,1) AND app_id=1479
                AND (exec_time>=UNIX_TIMESTAMP() OR created_at>=NOW()-INTERVAL 1 DAY)
                AND (platform='' OR FIND_IN_SET('facebook',platform) OR FIND_IN_SET('tiktok',platform))"""
    planned = """SELECT HEX(JSON_ARRAY(id_type,limit_value))
                 FROM ads_auto_publishs_queue WHERE app_id=1479 AND execute_switch=1
                 AND limit_value<>'' AND (platform='' OR FIND_IN_SET('facebook',platform)
                 OR FIND_IN_SET('tiktok',platform))"""
    created = """SELECT DISTINCT HEX(JSON_ARRAY('cid',content_id))
                 FROM ads_auto_publishs_ad_statistics FORCE INDEX(dpcqapce)
                 WHERE dt>=CURDATE()-INTERVAL 1 DAY AND platform IN (0,3)
                 AND app_id IN %s AND ad_cnt>0""" % _strings({"Dramawave", *pages})
    sources, series, cids = set(), set(), set()
    for kind, raw in _query(fb, tt, manual, planned, created):
        if kind == "src":
            sources.update(_numbers(raw))
        elif kind == 1:
            series.update(_numbers(raw))
        elif kind in (0, "cid"):
            cids.update(x.strip() for x in (raw or "").split(",") if valid(x.strip(), "en"))
    for part in _batches(sources):
        sql = """SELECT DISTINCT HEX(JSON_ARRAY(m.data_source_id))
                 FROM ads_source s FORCE INDEX(PRIMARY)
                 JOIN ads_custom_source m ON m.id=CAST(s.source_id AS UNSIGNED)
                    AND BINARY s.source_id=BINARY CAST(m.id AS CHAR)
                 WHERE s.id IN (%s) AND s.source_type=3 AND m.data_source=6""" % ",".join(map(str, part))
        cids.update(r[0] for r in _query(sql) if r[0])
    for part in _batches(series):
        sql = """SELECT DISTINCT HEX(JSON_ARRAY(content_id)) FROM ads_drama_info FORCE INDEX(scoo)
                 WHERE app_id=1479 AND series_code IN (%s)""" % ",".join("'%d'" % x for x in part)
        cids.update(r[0] for r in _query(sql) if r[0])
    return cids


def _metadata(index, condition):
    # Use the first episode of the exact version. The full six-column
    # index prefix avoids scanning every episode for a synopsis.
    return f"""SELECT DISTINCT HEX(JSON_ARRAY(a.content_id,a.language,a.name,
                        LEFT(r.`desc`,5400),LEFT(r.labels,600),
                        a.drama_status,a.deploy_time,UNIX_TIMESTAMP(a.created_at)))
       FROM ads_drama_info a FORCE INDEX({index})
       LEFT JOIN ads_drama_resource r FORCE INDEX(actcld)
         ON r.app=a.app AND r.content_id=a.content_id AND r.type=2
         AND r.country=a.country AND r.language=a.language AND r.sub_number=1
         AND r.app_id=1479 AND BINARY r.content_id=BINARY a.content_id
       WHERE a.app_id=1479 AND a.release_status=1 AND a.drama_status IN (1,2,3)
       AND {condition}"""


def _merge(rows, wanted, planned, heat, since, now):
    grouped = defaultdict(list)
    inferred = defaultdict(set)
    for cid, tag, name, desc, labels, status, deploy, created in rows:
        lang = language(tag)
        if not valid(cid, lang):
            continue
        infer = (cid, "") in wanted
        if infer:
            inferred[cid].add(lang)
        # Explicit lookup is case-sensitive, independent of SQL collation.
        fresh = int(created or 0) >= since
        live = int(status) in (2, 3) and int(deploy or 0) <= now
        # Explicit plans may precede the launch time. Unscheduled old dramas
        # with spend only qualify when still eligible for delivery.
        selected = cid in planned or (cid in heat and live)
        if not (fresh or infer or (cid, lang) in wanted or selected):
            continue
        prio = 3 if selected else 2 if live else 1
        grouped[cid, lang].append(
            (prio, (name or "").strip(), (desc or "").strip(), labels or "", int(created or 0))
        )
    result = []
    ambiguous = {cid for cid, langs in inferred.items() if len(langs) > 1}
    for cid in ambiguous:
        LOG.warning("ad_copy_ambiguous_language id=%s", cid)
    for (cid, lang), versions in grouped.items():
        if cid in ambiguous:
            continue
        names = {r[1] for r in versions if r[1]}
        descriptions = {r[2] for r in versions if r[2]}
        if len(names) > 1 or len(descriptions) > 1:
            LOG.warning("ad_copy_ambiguous_version id=%s language=%s", cid, lang)
            continue
        result.append(
            dict(
                drama_id=cid,
                language=lang,
                name=next(iter(names), ""),
                description=next(iter(descriptions), ""),
                labels=next((r[3] for r in versions if r[3]), ""),
                priority=max(r[0] for r in versions),
                created=max(r[4] for r in versions),
                spend_7d=float(heat.get(cid, 0)),
            )
        )
    return sorted(result, key=lambda r: (-r["priority"], -r["spend_7d"], r["drama_id"], r["language"]))


def launch_window(now):
    """Only IDs and clocks. A late release may have been imported months before."""
    now = int(now)
    rows = _query(f"""SELECT HEX(JSON_ARRAY(content_id,drama_status,published_at,
                    scheduled_publish_time,UNIX_TIMESTAMP(created_at)))
            FROM ads_drama_info FORCE INDEX(app_id)
            WHERE app_id=1479 AND release_status=1 AND drama_status IN (1,2,3)
            AND (published_at BETWEEN {now - 7 * DAY} AND {now + DAY}
              OR scheduled_publish_time BETWEEN {now - LAUNCH_MARGIN} AND {now + DAY}
              OR created_at>=FROM_UNIXTIME({now - DAY}))""")
    clocks = {}
    for cid, status, published, scheduled, created in rows:
        if not valid_id(cid):
            continue
        published, scheduled, created = int(published or 0), int(scheduled or 0), int(created or 0)
        live = published if status == 3 and now - 7 * DAY <= published <= now else 0
        # Pending releases in this catalog normally use a future published_at.
        # The release status can trail the advertised start by several scans.
        # Retain the planned clock briefly without claiming a confirmed release.
        earliest = now - LAUNCH_MARGIN if status == 2 else now + 1
        plan = scheduled if scheduled > now else published
        if plan < earliest:
            plan = scheduled
        due = plan if not live and earliest <= plan <= now + DAY else 0
        created = created if now - DAY <= created <= now else 0
        if not (live or due or created):
            continue
        old, first, target = clocks.get(cid, (0, 0, 0))
        first = min(first, live) if first and live else first or live
        target = min(target, due) if target and due else target or due
        clocks[cid] = max(created, old), first, 0 if first else target
    return clocks


def launch_details(ids, now):
    """One bounded indexed lookup. Only fetched for missing or incomplete entries."""
    if not ids:
        return []
    wanted = {(cid, "") for cid in ids}
    rows = _query(_metadata("ac", f"a.content_id IN {_strings(ids)}"))
    return _merge([r for r in rows if r[0] in ids], wanted, set(), {}, now + 1, now)


def discover(since: int, requested: list[tuple[str, str]], recent=None) -> list[dict]:
    """Incremental ingest or initial/daily hot-set refresh. No ledger writes."""
    now = int(time.time())
    after = max(0, int(since) - 600) if since else now - 86400
    wanted = {
        (cid, language(lang))
        for cid, lang in requested
        if (lang == "" and valid_id(cid)) or valid(cid, language(lang))
    }
    heat, planned = defaultdict(Decimal), set()
    if not since:
        if recent is None:
            today = datetime.fromtimestamp(now, CST).date()
            recent = spend([(today - timedelta(days=i)).isoformat() for i in range(7)])
        start = (datetime.fromtimestamp(now, CST).date() - timedelta(days=6)).isoformat()
        for day, amounts in recent.items():
            if day < start:
                continue
            for cid, amount in amounts.items():
                if valid(cid, "en") and amount > 0:
                    heat[cid] += Decimal(str(amount))
        try:
            planned.update(_scheduled(*_routes()))
        except (RuntimeError, subprocess.TimeoutExpired) as ex:
            LOG.warning("ad_copy_schedule_unavailable type=%s", type(ex).__name__)
    rows = _query(_metadata("rc", f"a.created_at>=FROM_UNIXTIME({after})"))
    known = {r[0] for r in rows}
    # A new row alone cannot prove which language belongs to an unqualified
    # ID. Include its older, still-eligible versions in the exact lookup too.
    known.difference_update(cid for cid, lang in wanted if not lang)
    for part in _batches((planned | set(heat) | {cid for cid, _ in wanted}) - known):
        exact = set(part)
        rows.extend(r for r in _query(_metadata("ac", f"a.content_id IN {_strings(part)}")) if r[0] in exact)
    return _merge(rows, wanted, planned, heat, after, now)
