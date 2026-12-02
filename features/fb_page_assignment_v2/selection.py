"""Batch lookups share facts. Decisions and their tie-breaking counters are per sub-batch."""
from __future__ import annotations

from collections import Counter, defaultdict, OrderedDict
from dataclasses import dataclass, field
from heapq import nsmallest
import hashlib
import os
import sqlite3
import time
import threading
import traceback

from features.fb_page_assignment.runtime import log
from features.fb_page_assignment.selector import KNOWN_AUDIENCES, _load_order, _match, _number, _profile
from features.fb_page_portrait.same_drama import matching_resources, verified_hotdrama_links
from .catalog import Reads, SelectionError, TABLE, check_deadline, page_states, pool_products, dramas_for_pools
from .snapshot import Catalog, canon, language, topics

POLICY = "positive-profile-v2.2-direct"
STATES = ("page_id", "language", "status", "forbidden_status", "is_permission",
          "active_ad_count", "fan_ccount", "updated_at")

try:
    import resource
except ImportError:  # Development on Windows
    resource = None


def worker_faults():
    if resource is not None and hasattr(resource, "RUSAGE_THREAD"):
        return resource.getrusage(resource.RUSAGE_THREAD).ru_majflt
    return None


@dataclass
class SelectionCatalog:
    data: dict
    profiles: dict
    cold: OrderedDict = field(default_factory=OrderedDict)
    hot_links: OrderedDict = field(default_factory=OrderedDict)

    @classmethod
    def prepare(cls, data):
        # Keep the decision branches. The rest of the raw Page tree can be freed
        # by the loader before the new version becomes visible to a request.
        profiles = {pid: _profile(page) for pid, page in data["pages"].items()}
        return cls({key: data[key] for key in ("directions", "warm", "aliases", "themes")}, profiles)


def log_dependency_failure(step, exc, requests):
    # Never log a driver message, SQL, request body or frame locals.
    stack = []
    for frame, lineno in traceback.walk_tb(exc.__traceback__):
        module = frame.f_globals.get("__name__", "")
        if module.startswith(("features.fb_page_assignment_v2.", "features.hk_sql_budget.", "pymysql.")):
            stack.append(f"{module}.{frame.f_code.co_name}:{lineno}")
    cause = exc.__cause__ or exc
    code = cause.args[0] if cause.args and type(cause.args[0]) is int else None
    busy = isinstance(cause, sqlite3.OperationalError) and str(cause) in ("database is locked", "database table is locked")
    log("v2_selection_dependency_failure", step=step, category=type(cause).__name__,
        driver_code=code, sqlite_busy=busy, frames=stack,
        request_ids=[r["request_id"] for r in requests if r.get("request_id")])


def eligible_pages(raw, profiles, deadline=None):
    lanes = defaultdict(list)
    for index, row in enumerate(raw):
        if index % 128 == 0:
            check_deadline(deadline)
        pid, lang, status, forbidden, permission, active, fans, _ = row
        if (_number(status), _number(forbidden), _number(permission)) != (0, 0, 1):
            continue
        p = profiles.get(pid)
        if p is not None and p["kind"] == "profiled":
            lanes[lang].append(dict(page_id=pid, profile=p, active_ad_count=_number(active),
                                    fan_ccount=_number(fans)))
    return lanes


def decide(ids, dramas, lanes, score_cache=None, deadline=None):
    allocations, output = Counter(), []
    score_cache = {} if score_cache is None else score_cache
    for idx, cid in enumerate(ids, 1):
        check_deadline(deadline)
        d = dramas[cid]
        row = dict(drama_id=cid, item_index=idx, page_id=None, status="unmatched",
                   selection_stage="none", error_code=d.get("error") or "no_profile_match",
                   error_message="", diagnostics={})
        output.append(row)
        if d.get("error"):
            continue
        audience, themes = d["audience"], tuple(sorted(set(d["themes"])))
        if d.get("theme_source") == "no_eligible_audience":
            row["diagnostics"]["coverage_gap"] = "no_eligible_page_audience"
            continue
        if audience not in KNOWN_AUDIENCES or not themes:
            row["error_code"] = "drama_profile_missing"
            row["diagnostics"]["coverage_gap"] = ("missing_drama_audience"
                if audience not in KNOWN_AUDIENCES else "missing_drama_themes")
            continue
        stages = [("", "fallback_profile")]
        if d["language"]:
            stages.insert(0, (d["language"], "language_profile"))
        for lang, stage in stages:
            key = (lang, audience, themes)
            if key not in score_cache:
                scored = []
                has_audience = False
                wanted = set(themes)
                for index, page in enumerate(lanes.get(lang, ())):
                    if index % 128 == 0:
                        check_deadline(deadline)
                    if audience not in page["profile"]["branches"]:
                        continue
                    has_audience = True
                    score = _match(page, audience, wanted)[0]
                    if score > 0:
                        scored.append((score, page))
                score_cache[key] = (has_audience, scored)
            has_audience, scored = score_cache[key]
            if not scored:
                if has_audience:
                    row["diagnostics"]["coverage_gap"] = "no_matching_page_theme"
                continue
            ranked = nsmallest(3, scored,
                               key=lambda pair: (-pair[0], _load_order(pair[1], allocations)))
            score, page = min(ranked, key=lambda pair: _load_order(pair[1], allocations))
            pid = page["page_id"]
            row.update(page_id=pid, selection_stage=stage, status="assigned", error_code="",
                       diagnostics={"match_score_bp": score, "batch_assigned_count": allocations[pid]})
            allocations[pid] += 1
            break
        if row["page_id"] is None:
            row["diagnostics"].setdefault("coverage_gap", "no_eligible_page_audience")
    return output


class Selector:
    def __init__(self, catalog=None, connection=None, freeze=None):
        if connection is None:
            from features.hk_sql_budget import budget_connection
            connection = budget_connection
        if freeze is None:
            from .ledger import freeze_candidates
            freeze = freeze_candidates
        self.catalog = catalog or Catalog(prepare=SelectionCatalog.prepare)
        self.connection, self.freeze = connection, freeze
        self._snapshot = None
        self._retired = []
        self._selecting = threading.Lock()
        self._background = False
        self._stop = threading.Event()

    def _refresh(self):
        head, current = self.catalog.current()
        changed = self._snapshot is None or head["sha256"] != self._snapshot[0]["sha256"]
        if changed:
            state = current if isinstance(current, SelectionCatalog) else SelectionCatalog.prepare(current)
            if self._snapshot is not None:
                self._retired.append(self._snapshot)
            self._snapshot = (head, state)
        if self._retired and self._selecting.acquire(blocking=False):
            # No reader can still acquire a retired generation. Release large
            # objects on the refresh thread, outside the short handoff lock.
            retired, self._retired = self._retired, []
            self._selecting.release()
            retired.clear()
        return changed

    def start_refresh(self, interval=2):
        self._background = True
        last_error = [None, 0.]
        def refresh():
            start=time.monotonic()
            try:
                if self._refresh() or last_error[0]:
                    log('v2_catalog_warmed', sha256=self._snapshot[0]['sha256'],
                        elapsed_ms=round((time.monotonic()-start)*1000,1),
                        page_count=len(self._snapshot[1].profiles))
                last_error[0] = None
            except Exception as exc:
                kind=type(exc).__name__
                if kind != last_error[0] or start-last_error[1] >= 60:
                    log('v2_catalog_refresh_failed', category=kind,
                        retained_sha256=self._snapshot[0]['sha256'] if self._snapshot else None)
                    last_error[:]=[kind,start]
        refresh()
        def loop():
            while not self._stop.wait(interval):refresh()
        self._thread=threading.Thread(target=loop,name='page-catalog-warm',daemon=True)
        self._thread.start()

    def stop_refresh(self):
        self._stop.set()
        if hasattr(self,'_thread'):self._thread.join(timeout=5)

    def preload(self):
        if not self._background:
            self._refresh()
        snapshot=self._snapshot
        if snapshot is None:raise SelectionError(503,'catalog_not_ready')
        return snapshot

    def hotdrama_misses(self, catalog, facts, deadline):
        """Enrich out-of-catalog titles only after verifying the existing cross-product identity rule."""
        directions = catalog.data["directions"]
        wanted = set()
        for fact in facts.values():
            if fact.get("app") != 3302:
                continue
            cid, lang = fact["id"], fact["language"]
            own = directions.get("3302", {}).get(cid)
            donor = directions.get("1479", {}).get(cid)
            if (donor and lang in donor[1] and donor[0] in KNOWN_AUDIENCES
                    and (not own or (lang not in own[1] and own[0] == donor[0]))):
                wanted.add((cid, lang))
        cache = catalog.hot_links
        missing = sorted(wanted - cache.keys())
        failed = set()
        for offset in range(0, len(missing), 4):
            part = missing[offset:offset+4]
            ids = {cid for cid, _ in part}
            check_deadline(deadline)
            try:
                with self.connection(role="read", deadline=deadline) as conn, conn.cursor() as cur:
                    reader = Reads(cur, deadline)
                    infos = reader.many("SELECT DISTINCT app_id,content_id,language,series_code FROM " + TABLE +
                        "ads_drama_info FORCE INDEX(ac) WHERE app_id IN (1479,3302) AND content_id IN ({ids})",
                        ids, timeout=3000)
                    links = verified_hotdrama_links(infos)
                    linked = {cid for cid, lang in part if (3302, cid, lang) in links}
                    resources = reader.many("SELECT DISTINCT app_id,content_id,series_code,language,labels FROM " +
                        TABLE + "ads_drama_resource FORCE INDEX(content_id) WHERE app_id IN (1479,3302) "
                        "AND content_id IN ({ids}) LIMIT 20001", linked, timeout=3000)
                    if len(resources) >= 20001:
                        raise SelectionError(503, "resource_row_limit")
            except Exception:
                check_deadline(deadline)
                failed.update(part)
                continue
            by_identity = defaultdict(list)
            for row in resources:
                by_identity[int(row["app_id"]), str(row["content_id"]), language(row["language"])].append(row)
            for cid, lang in part:
                link = links.get((3302, cid, lang))
                result = None
                if link:
                    series = link["series_code"]
                    result = dict(audience=directions["1479"][cid][0], series_code=series,
                                  themes=[], theme_app=None)
                    own = by_identity[3302, cid, lang]
                    source = by_identity[1479, cid, lang]
                    if own and any(r.get("labels") not in (None, "", "[]", []) for r in own):
                        verified, source_app = matching_resources(own, series), 3302
                    elif not own or matching_resources(own, series):
                        verified, source_app = matching_resources(source, series), 1479
                    else:
                        verified, source_app = [], None
                    if verified:
                        result.update(themes=topics(verified, catalog.data["aliases"], catalog.data["themes"]).get(lang, []),
                                      theme_app=source_app)
                cache[cid, lang] = result
            while len(cache) > 8192:
                cache.popitem(last=False)
        for fact in facts.values():
            if fact.get("app") != 3302:
                continue
            key = (fact["id"], fact["language"])
            if key in failed:
                fact["lookup_failed"] = True
            elif key in wanted and cache.get(key):
                fact["verified_profile"] = cache[key]

    def hydrate(self, catalog, facts, groups, requests, viable, deadline):
        """Only exact misses with known authoritative direction need resource rows.
        The normal path uses versioned themes. Misses are deduplicated and read four
        titles at a time; a failed optional read must never become a business null.
        """
        data, cold = catalog.data, catalog.cold
        self.hotdrama_misses(catalog, facts, deadline)
        cold_ids = defaultdict(set)
        for i in viable:
            req = requests[i]
            for cid in req["drama_ids"]:
                check_deadline(deadline)
                d = facts[req["page_group_id"], cid]
                if d.get("error"):
                    continue
                app, lang = str(d["app"]), d["language"]
                direction = data["directions"].get(app, {}).get(cid)
                d["audience"] = direction[0] if direction and lang in direction[1] else "__unknown__"
                link = d.get("verified_profile")
                if link:
                    d["audience"] = link["audience"]
                    d["direction_source"] = "verified_dramawave_identity"
                warm = data["warm"].get(app, {})
                if warm.get(cid, {}).get(lang) or (not link and lang in warm.get(cid, {})):
                    d["themes"] = warm[cid][lang]
                    d["theme_source"] = "published"
                elif link:
                    d["themes"] = link["themes"]
                    d["theme_source"] = "verified_resource"
                elif (app, cid) in cold:
                    d["themes"] = cold[app, cid].get(lang, [])
                    d["theme_source"] = "indexed_lookup"
                else:
                    d["themes"] = []
                    if d["audience"] in KNOWN_AUDIENCES:
                        lanes = groups[req["page_group_id"]][0]
                        if any(d["audience"] in p["profile"]["branches"]
                               for key in (lang, "") for p in lanes.get(key, ())):
                            cold_ids[app].add(cid)
                        else:
                            d["theme_source"] = "no_eligible_audience"
        failed = set()
        for app, ids in cold_ids.items():
            ids = sorted(ids)
            for offset in range(0, len(ids), 4):
                part = ids[offset:offset+4]
                check_deadline(deadline)
                try:
                    with self.connection(role="read", deadline=deadline) as conn, conn.cursor() as cur:
                        rows = Reads(cur, deadline).many(
                            "SELECT DISTINCT content_id,series_code,language,labels FROM " + TABLE +
                            "ads_drama_resource FORCE INDEX(content_id) WHERE app_id=%s AND "
                            "content_id IN ({ids}) LIMIT 20001", part, before=(int(app),), timeout=3000)
                        if len(rows) >= 20001:
                            raise SelectionError(503, "resource_row_limit")
                    classified = defaultdict(list)
                    for row in rows:
                        classified[str(row["content_id"])].append(row)
                    for cid in part:
                        cold[app, cid] = topics(classified[cid], data["aliases"], data["themes"])
                    while len(cold) > 8192:
                        cold.popitem(last=False)
                except Exception:
                    check_deadline(deadline)
                    failed.update((app, cid) for cid in part)
        for (_, cid), d in facts.items():
            if d.get("error") or d.get("theme_source") in ("published", "no_eligible_audience", "verified_resource"):
                continue
            key = (str(d["app"]), cid)
            if key in failed:
                d["lookup_failed"] = True
            elif key in cold:
                d["themes"] = cold[key].get(d["language"], [])
                d["theme_source"] = "indexed_lookup"

    def select_batch(self, requests, deadline):
        # Each process serves one batch at a time. The refresh thread never waits
        # for this lock or holds it while building or freeing a generation.
        if not self._background:
            return self._select_batch(requests, deadline)
        with self._selecting:
            return self._select_batch(requests, deadline)

    def _select_batch(self, requests, deadline):
        errors = [None] * len(requests)
        if not requests:
            return errors
        started = previous = time.monotonic()
        cpu_start, faults_start = time.thread_time(), worker_faults()
        timings = {}
        page_read = {}
        failed_stage = None
        step = 'load_catalog'
        def mark(next_step, *, check=True):
            nonlocal previous, step
            if check:
                check_deadline(deadline)
            now=time.monotonic();timings[step]=round((now-previous)*1000,1)
            previous,step=now,next_step
        try:
            check_deadline(deadline)
            head, catalog = self.preload()
            mark('open_read_connection')
            with self.connection(role="read", deadline=deadline) as conn, conn.cursor() as cur:
                reader = Reads(cur, deadline)
                mark('read_pool_products')
                products = pool_products(reader, {req["page_group_id"] for req in requests})
                viable = set()
                for i, req in enumerate(requests):
                    if req["page_group_id"] not in products:
                        errors[i] = SelectionError(403, "publication_pool_unavailable")
                    else:
                        viable.add(i)
                if not viable:
                    return errors
                mark('read_page_states')
                pools = page_states(reader, set(products), products=products, deadline=deadline, metrics=page_read)
                valid_inputs = defaultdict(set)
                for i in viable:
                    valid_inputs[requests[i]["page_group_id"]].update(requests[i]["drama_ids"])
                mark('read_pool_dramas')
                facts = dramas_for_pools(reader, products, valid_inputs)
                mark('close_read_connection')
            mark('prepare_candidates')
            groups = {}
            for group, raw in pools.items():
                frozen = self.freeze(raw)
                check_deadline(deadline)
                groups[group] = (eligible_pages(raw, catalog.profiles, deadline), frozen,
                                 getattr(frozen, "digest", None) or hashlib.sha256(canon(raw)).hexdigest(), {})
            mark('resolve_drama_profiles')
            self.hydrate(catalog, facts, groups, requests, viable, deadline)
            mark('rank_pages')
            for i in viable:
                req = requests[i]
                ids, gid = req["drama_ids"], req["page_group_id"]
                dramas = {cid: facts[gid, cid] for cid in ids}
                if any(d.get("lookup_failed") for d in dramas.values()):
                    errors[i] = SelectionError(503, "drama_theme_lookup_failed")
                    continue
                lanes, candidates, digest, scores = groups[gid]
                rows = decide(ids, dramas, lanes, scores, deadline)
                errors[i] = dict(rows=rows, snapshot=dict(
                    policy=POLICY, catalog_version=head["version"], catalog_sha256=head["sha256"],
                    pool_group_id=gid, pool_app_id=products[gid], candidate_sha256=digest, candidate_fields=STATES,
                    candidates=candidates, dramas=dramas))
        except Exception as exc:
            failed_stage = step
            code = ("selection_deadline" if time.monotonic() >= deadline else
                    exc.code if isinstance(exc, SelectionError) else "selection_dependency_unavailable")
            if not isinstance(exc, SelectionError):
                log_dependency_failure(step, exc, requests)
            for i in range(len(requests)):
                if errors[i] is None:
                    errors[i] = SelectionError(503, code)
        finally:
            mark('complete', check=False)
            faults_end = worker_faults()
            log('v2_selection_timing', elapsed_ms=round((time.monotonic()-started)*1000,1),
                stages_ms=timings, remaining_at_start_ms=round((deadline-started)*1000,1),
                worker_pid=os.getpid(), cpu_ms=round((time.thread_time()-cpu_start)*1000,1),
                major_faults=None if faults_start is None else faults_end-faults_start,
                deadline_overrun_ms=round(max(0., time.monotonic()-deadline)*1000,1),
                failed_stage=failed_stage, page_read=page_read,
                request_ids=[r['request_id'] for r in requests if r.get('request_id')])
        return errors
