"""NetShort snapshots and durable per-actor link creation receipts."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from .insights import COLUMNS, csv_download
from .toplists import catalog_boards
import json
from pathlib import Path
import sqlite3


_ADS = ("summary", "detail", "campaign")
_PAYLOAD = ("channelNo", "shortPlayId", "linkType", "subChannel", "subId", "customExt")
_RESULT = ("linkId", "linkUrl", "shortLinkUrl", "expandLinkUrl")
_STRINGS = ("businessId", "shortPlayId", "orderId", "theaterId", "chapterId", "linkId",
            "clickId", "subId", "video_id", "orderAmount", "afterFeeAmount", "amount",
            "ad_revenue_dollars")


def _json(row):
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _record(source):
    row = dict(source)
    for key in _STRINGS:
        if row.get(key) is not None:
            row[key] = str(row[key])
    return row


def _search(row, *fields):
    return "\n".join(str(row[k]) for k in fields if row.get(k) is not None).casefold()


def _required(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("缺少必要的记录标识")
    return value


def _date(value):
    if not isinstance(value, str) or len(value) != 10 or date.fromisoformat(value).isoformat() != value:
        raise ValueError("日期格式应为 YYYY-MM-DD")
    return value


def _created_day(row):
    # The API filters on payment time, but only documents creation time in the receipt.
    try:
        return _date(str(row.get("createTime") or "")[:10])
    except ValueError:
        return ""


class Store:
    def __init__(self, path, *, existing=False):
        self.path = Path(path)
        if existing:
            # Reconciliation must not create a database or initialize other services' files.
            if not self.path.is_file():
                raise FileNotFoundError
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS catalog (
                    story_id TEXT NOT NULL, language TEXT NOT NULL, status INTEGER NOT NULL,
                    search TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(story_id, language)
                );
                CREATE INDEX IF NOT EXISTS ns_catalog_published ON catalog(
                    status DESC, coalesce(json_extract(data,'$.publiced_at'),json_extract(data,'$.publishTime'),'') DESC,
                    story_id DESC, language);
                CREATE INDEX IF NOT EXISTS ns_catalog_code ON catalog(json_extract(data,'$.shortPlayLibraryRemark'));
                CREATE TABLE IF NOT EXISTS toplist_snapshots (
                    board TEXT NOT NULL, day TEXT NOT NULL, attempted_at TEXT NOT NULL,
                    items TEXT, error TEXT NOT NULL, resume_at TEXT NOT NULL, PRIMARY KEY(board, day)
                );
                CREATE TABLE IF NOT EXISTS links (
                    owner TEXT NOT NULL, request_id TEXT NOT NULL, payload TEXT NOT NULL,
                    day TEXT NOT NULL, status TEXT NOT NULL, link_id TEXT,
                    search TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(owner, request_id)
                );
                CREATE INDEX IF NOT EXISTS links_by_id ON links(link_id, owner);
                CREATE INDEX IF NOT EXISTS ns_owner_story ON links(owner,json_extract(data,'$.shortPlayId'));
                CREATE TABLE IF NOT EXISTS link_reconciliations (
                    owner TEXT NOT NULL, request_id TEXT NOT NULL, evidence TEXT NOT NULL,
                    resolved_at TEXT NOT NULL, previous_data TEXT NOT NULL,
                    PRIMARY KEY(owner, request_id)
                );
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY, day TEXT NOT NULL, link_id TEXT, status TEXT,
                    language TEXT, search TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS orders_by_day ON orders(day DESC);
                CREATE INDEX IF NOT EXISTS orders_by_link ON orders(link_id, day DESC);
                CREATE TABLE IF NOT EXISTS ads (
                    kind TEXT NOT NULL, day TEXT NOT NULL, link_id TEXT,
                    search TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ads_by_day ON ads(kind, day DESC);
                CREATE INDEX IF NOT EXISTS ads_by_link ON ads(kind, link_id, day DESC);
            """)

    @contextmanager
    def _connect(self, *, write=False):
        # No connection crosses the boundary between HTTP handlers and background sync.
        db = sqlite3.connect(str(self.path), timeout=15, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def replace_catalog(self, rows):
        # Exhaust the provider iterator before taking a write lock or deleting old data.
        entries = {}
        for source in rows:
            row = _record(source)
            key = (_required(row.get("shortPlayId")), str(row.get("language") or ""))
            if str(row.get("status")) not in ("0", "1"):
                raise ValueError("剧目上下架状态无效，已保留原剧库")
            row["status"] = int(row["status"])
            search = _search(row, "shortPlayId", "businessId", "shortPlayName",
                             "name_cn", "nameCn", "shortPlayLibraryRemark")
            entry = (*key, row["status"], search, _json(row))
            if key in entries and entries[key] != entry:
                raise ValueError("同一剧目及语种的记录冲突，已保留原剧库")
            entries[key] = entry
        with self._connect(write=True) as db:
            db.execute("DELETE FROM catalog")
            db.executemany("INSERT INTO catalog(story_id,language,status,search,data) VALUES(?,?,?,?,?)",
                           entries.values())
        return len(entries)

    def catalog_stats(self):
        with self._connect() as db:
            rows = db.execute("SELECT language, COUNT(*), SUM(status) FROM catalog "
                              "GROUP BY language ORDER BY language").fetchall()
        return dict(total=sum(r[1] for r in rows), active=sum(r[2] for r in rows),
                    languages=[r[0] for r in rows if r[0]])

    def get_story(self, story_id):
        with self._connect() as db:
            row = db.execute("SELECT data FROM catalog WHERE story_id=? "
                             "ORDER BY status DESC, language LIMIT 1", (str(story_id),)).fetchone()
        return json.loads(row[0]) if row else None

    def replace_report(self, kind, start, end, rows):
        if _date(start) > _date(end):
            raise ValueError("起始日期不能晚于结束日期")
        if kind == "orders":
            entries = {}
            for source in rows:
                row = _record(source)
                order = _required(row.get("orderId"))
                search = _search(row, "orderId", "theaterId", "linkId", "campaign", "clickId")
                entries[order] = (order, _created_day(row), row.get("linkId"), row.get("orderStatus"),
                                  row.get("language"), search, _json(row))
            # A paid-date query cannot tell us which creation dates are complete. Late tax
            # updates and refunds replace a matching order only, never a whole local day.
            with self._connect(write=True) as db:
                db.executemany("""
                    INSERT INTO orders(order_id,day,link_id,status,language,search,data)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET
                    day=excluded.day, link_id=excluded.link_id, status=excluded.status,
                    language=excluded.language, search=excluded.search, data=excluded.data
                """, entries.values())
            return len(entries)
        if kind not in _ADS:
            raise ValueError("未知报表")
        entries, seen = [], set()
        for source in rows:
            row = _record(source)
            day = _date(row.get("date"))
            if not start <= day <= end:
                raise ValueError("广告日期超出查询范围，已保留原快照")
            # A date-only cursor may repeat part of the previous day's groups.
            # Rows without a link cannot be matched and remain global only.
            if kind == "summary" or row.get("linkId"):
                key = (day, None if kind == "summary" else row["linkId"],
                       row.get("campaign") if kind == "campaign" else None)
                if key in seen:
                    raise ValueError("广告分组重复，已保留原快照")
                seen.add(key)
            entries.append((kind, day, row.get("linkId"), _search(row, "linkId", "campaign"), _json(row)))
        with self._connect(write=True) as db:
            db.execute("DELETE FROM ads WHERE kind=? AND day BETWEEN ? AND ?", (kind, start, end))
            db.executemany("INSERT INTO ads(kind,day,link_id,search,data) VALUES(?,?,?,?,?)", entries)
        return len(entries)

    def get_link(self, owner, request_id):
        with self._connect() as db:
            row = db.execute("SELECT data FROM links WHERE owner=? AND request_id=?",
                             (_required(owner), _required(request_id))).fetchone()
        return json.loads(row[0]) if row else None

    def begin_link(self, owner, request_id, payload, *, reuse=False, actor=''):
        key = (_required(owner), _required(request_id))
        if set(payload).difference(_PAYLOAD):
            raise ValueError("不支持的建链参数")
        payload = _record(payload)
        with self._connect(write=True) as db:
            old = db.execute("SELECT payload,data FROM links WHERE owner=? AND request_id=?", key).fetchone()
            if old:
                if old["payload"] != _json(payload):
                    raise ValueError("同一请求标识不能更改建链参数")
                return False, json.loads(old["data"])
            if reuse:
                prior = db.execute("""SELECT data FROM links WHERE owner=? AND payload=?
                                      AND status IN ('pending','unknown','succeeded')
                                      ORDER BY status='succeeded',rowid DESC LIMIT 1""",
                                   (owner, _json(payload))).fetchone()
                if prior:
                    return False, dict(json.loads(prior[0]), reused=True)
            stamp = _now()
            row = dict(payload, requestId=request_id, createdAt=stamp, state="pending", error="", traceId="")
            if actor:
                row["createdBy"] = actor
            db.execute("""
                INSERT INTO links(owner,request_id,payload,day,status,search,data)
                VALUES(?,?,?,?,'pending',?,?)
            """, (*key, _json(payload), stamp[:10], _search(row, "requestId", *_PAYLOAD), _json(row)))
        return True, row

    @staticmethod
    def _save_receipt(db, key, row, state, result, error, trace_id):
        if state == "succeeded":
            row.update(_record({k: result[k] for k in _RESULT if k in (result or {})}))
            _required(row.get("linkId"))
            _required(row.get("linkUrl"))
        row.update(state=state, error=error, traceId=trace_id)
        db.execute("""UPDATE links SET status=?,link_id=?,search=?,data=?
                      WHERE owner=? AND request_id=?""",
                   (state, row.get("linkId"), _search(row, "requestId", "linkId", *_PAYLOAD),
                    _json(row), *key))
        return row

    def finish_link(self, owner, request_id, state, result=None, error="", trace_id=""):
        if state not in ("succeeded", "unknown", "rejected"):
            raise ValueError("无效的建链状态")
        key = (_required(owner), _required(request_id))
        with self._connect(write=True) as db:
            old = db.execute("SELECT data FROM links WHERE owner=? AND request_id=?", key).fetchone()
            if not old:
                raise ValueError("找不到本次建链请求")
            row = json.loads(old[0])
            if row["state"] != "pending":
                return row
            return self._save_receipt(db, key, row, state, result, error, trace_id)

    def mark_interrupted(self):
        """Run only on single-service startup, before accepting new HTTP requests."""
        with self._connect(write=True) as db:
            pending = db.execute("SELECT owner,request_id,data FROM links WHERE status='pending'").fetchall()
            for previous in pending:
                row = json.loads(previous["data"])
                self._save_receipt(db, (previous["owner"], previous["request_id"]), row,
                                   "unknown", None, "建链期间服务中断，结果待核对", row["traceId"])
            return len(pending)

    def resolve_link(self, owner, request_id, result, *, evidence):
        """Attach an operator-verified upstream receipt without resending a request."""
        key = (_required(owner), _required(request_id))
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 128 or not evidence.isprintable():
            raise ValueError("须提供 1 至 128 个字符的核对凭据编号")
        with self._connect(write=True) as db:
            old = db.execute("SELECT data FROM links WHERE owner=? AND request_id=? AND status='unknown'",
                             key).fetchone()
            if not old:
                raise ValueError("只能核对结果未知的建链请求")
            row = json.loads(old[0])
            db.execute("""INSERT INTO link_reconciliations(owner,request_id,evidence,resolved_at,previous_data)
                          VALUES(?,?,?,?,?)""", (*key, evidence.strip(), _now(), old[0]))
            return self._save_receipt(db, key, row, "succeeded", result, "", row["traceId"])

    def list_rows(self, kind, owner=None, *, page=1, size=30, start="", end="", q="",
                  language="", status="", link_id="", recent="", tag="", code="", story="", actor=None,
                  output="", refund=False, board=""):
        if kind not in ("catalog", "links", "orders", *_ADS):
            raise ValueError("未知列表")
        if page < 1 or size < 1:
            raise ValueError("分页参数无效")
        table = "ads" if kind in _ADS else kind
        where, args = [], []

        def add(expr, *params):
            where.append(expr)
            args.extend(params)

        if table == "ads":
            add("kind=?", kind)
        if owner is not None:
            _required(owner)
            if kind == "links":
                add("owner=?", owner)
            elif kind == "summary":
                return {"list": [], "total": 0}
            elif kind != "catalog":
                # Never infer ownership from the short play, campaign or arbitrary text.
                # A reused ID shared by multiple owners can only be reconciled globally.
                add("""link_id IN (
                    SELECT a.link_id FROM links a WHERE a.owner=? AND a.status='succeeded'
                    AND NOT EXISTS (SELECT 1 FROM links b WHERE b.link_id=a.link_id
                                    AND b.status='succeeded' AND b.owner<>a.owner)
                )""", owner)
        if q:
            add("instr(search,?)>0", str(q).casefold())
        if language and kind in ("catalog", "orders"):
            add("language=?", language)
        if status not in (None, "") and table != "ads":
            add("status=?", str(status))
        published = "coalesce(json_extract(data,'$.publiced_at'),json_extract(data,'$.publishTime'),'')"
        if kind == "catalog":
            if recent:
                # Source catalogue timestamps are unzoned wall times, aligned with the Beijing catalogue.
                now = datetime.now(timezone(timedelta(hours=8)))
                add(published + " BETWEEN ? AND ?", (now - timedelta(hours=int(recent))).strftime("%Y-%m-%d %H:%M:%S"),
                    now.strftime("%Y-%m-%d %H:%M:%S"))
            if tag:
                add("instr(lower(json_extract(data,'$.tags')),lower(?))>0", tag)
            if code:
                add("json_extract(data,'$.shortPlayLibraryRemark')=?", code)
        elif kind == "links" and story:
            add("json_extract(data,'$.shortPlayId')=?", story)
        day = "day"
        if kind == "orders" and refund:
            day = "substr(json_extract(data,'$.refundTime'),1,10)"
            add("status='3'")
        if kind != "catalog":
            if link_id not in (None, ""):
                add("link_id=?", str(link_id))
            if start:
                add(day+">=?", _date(start))
            if end:
                add(day+"<>'' AND "+day+"<=?", _date(end))
        clause = " WHERE " + " AND ".join(where) if where else ""
        order = {"catalog": "status DESC," + published + " DESC,story_id DESC,language",
                 "links": "rowid DESC"}.get(kind, day+" DESC,rowid")

        def selection(db):
            # The badge, rank order, total and exports use the very same snapshot.
            db.execute("BEGIN")
            boards, ranks = catalog_boards(db) if kind == "catalog" else ({}, {})
            source, sort, params = table, order, args
            if board:
                positions = {sid: hits[board] for sid, hits in ranks.items() if board in hits}
                # Iterate the small list first, then use the catalog primary key for each ID.
                source = "json_each(?) AS ranked CROSS JOIN catalog ON story_id=ranked.key AND language='en_US'"
                sort, params = "ranked.value", [_json(positions), *args]
            return " FROM " + source + clause, " ORDER BY " + sort, params, boards, ranks

        def row_ranks(row, ranks):
            return ranks.get(row["shortPlayId"], {}) if row.get("language") == "en_US" else {}

        if output == "csv":
            def export_rows():
                with self._connect() as db:
                    source, sort, params, _, ranks = selection(db)
                    for entry in db.execute("SELECT data" + source + sort, params):
                        row = json.loads(entry[0])
                        if kind == "catalog":
                            for name, position in row_ranks(row, ranks).items():
                                row[name+"Rank"] = position
                        yield row
            return csv_download(kind, COLUMNS[kind], export_rows())
        with self._connect() as db:
            source, sort, params, boards, ranks = selection(db)
            if kind == "catalog" and output in ("ids", "codes"):
                col = "story_id" if output == "ids" else "json_extract(data,'$.shortPlayLibraryRemark')"
                ids = dict.fromkeys(str(r[0]) for r in db.execute("SELECT " + col + source + sort, params) if r[0])
                return {"ids": list(ids), "total": len(ids)}
            total = db.execute("SELECT COUNT(*)" + source, params).fetchone()[0]
            rows = [json.loads(r[0]) for r in db.execute("SELECT data" + source + sort +
                    " LIMIT ? OFFSET ?", (*params, size, (page - 1) * size))]
            if kind == "catalog":
                for row in rows:
                    if hits := row_ranks(row, ranks):
                        row["toplistRanks"] = hits
            if kind == "catalog" and rows and actor:
                ids = [r["shortPlayId"] for r in rows]
                sql = """SELECT json_extract(data,'$.shortPlayId'),count(*) FROM links WHERE owner=?
                         AND status IN ('succeeded','pending','unknown')
                         AND json_extract(data,'$.shortPlayId') IN (""" + ",".join("?" for _ in ids) + ") GROUP BY 1"
                counts = dict(db.execute(sql, (actor, *ids)))
                for row in rows:
                    if row["shortPlayId"] in counts:
                        row["myLinks"] = counts[row["shortPlayId"]]
        result = {"list": rows, "total": total}
        if kind == "catalog":
            result["boards"] = boards
        return result
