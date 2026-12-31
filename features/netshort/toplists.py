"""Read the English public NetShort charts independently of the credentialed CPS API."""
import http.client
import json
import re
import urllib.robotparser
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit


SITE = "https://netshort.com"
AGENT = "YingliangAds-NetShortCatalog/1.0 (+https://ai.yingliangads.com/)"
BOARDS = {
    "trending": "/toplist/trending-short-dramas",
    "recommended": "/toplist/recommended-short-dramas",
    "new": "/toplist/new-short-drama-releases",
}
MAX_BYTES = 2 * 1024 * 1024


class ChartError(Exception):
    """Only include safe, user-visible diagnostics."""


class HttpFailure(ChartError):
    def __init__(self, code, retry_after="", challenge=False):
        super().__init__("官网返回 HTTP %d" % code)
        self.code, self.retry_after, self.challenge = code, retry_after, challenge

    def cooldown(self, now):
        if self.retry_after:
            try:
                if self.retry_after.isdigit():
                    return now + timedelta(seconds=int(self.retry_after))
                return parsedate_to_datetime(self.retry_after).astimezone(timezone.utc)
            except (ValueError, TypeError, OverflowError):
                pass
        return now + timedelta(days=1) if self.code == 429 or self.challenge else None


def read_public(path, *, proxy=""):
    # Fixed host and paths, no redirects, no login, CPS headers or browser cookies.
    if proxy:
        endpoint = urlsplit(proxy)
        if (endpoint.scheme != "http" or not endpoint.hostname or not endpoint.port or endpoint.username is not None
                or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment):
            raise ChartError("备用出口配置无效")
        conn = http.client.HTTPSConnection(endpoint.hostname, endpoint.port, timeout=12)
        conn.set_tunnel("netshort.com", 443)
    else:
        conn = http.client.HTTPSConnection("netshort.com", timeout=12)
    try:
        conn.request("GET", path, headers={"User-Agent": AGENT, "Accept-Language": "en-US,en;q=0.9"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise HttpFailure(response.status, response.getheader("Retry-After", ""),
                                  response.getheader("cf-mitigated") == "challenge")
            expected = "text/plain" if path == "/robots.txt" else "text/html"
            raw = response.read(MAX_BYTES + 1)
            if not raw or len(raw) > MAX_BYTES or response.headers.get_content_type() != expected:
                raise ChartError("官网响应格式异常")
            return raw.decode("utf-8-sig")
    finally:
        conn.close()


class _Lists(HTMLParser):
    def __init__(self):
        super().__init__()
        self.linked = False
        self.lists = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.linked = dict(attrs).get("type") == "application/ld+json"

    def handle_endtag(self, tag):
        if tag == "script":
            self.linked = False

    def handle_data(self, data):
        if not self.linked:
            return
        try:
            payload = json.loads(data)
        except ValueError:
            return
        nodes = payload.get("@graph", [payload]) if isinstance(payload, dict) else payload
        if isinstance(nodes, list):
            self.lists.extend(x for x in nodes if isinstance(x, dict) and x.get("@type") == "ItemList")


def parse(board, html):
    parser = _Lists()
    parser.feed(html)
    parser.close()
    target = SITE + BOARDS[board] + "#itemlist"
    matches = [x for x in parser.lists if x.get("@id") == target]
    if len(matches) != 1:
        raise ChartError("未找到对应榜单，官网页面可能已变更")
    source = matches[0]
    rows = source.get("itemListElement")
    if not isinstance(rows, list) or not rows or len(rows) != source.get("numberOfItems"):
        raise ChartError("官网榜单不完整")
    items = []
    for row in rows:
        item = row.get("item") if isinstance(row, dict) else None
        if not isinstance(item, dict) or type(row.get("position")) is not int:
            raise ChartError("榜单名次或剧目信息缺失")
        match = re.fullmatch(r"https://netshort\.com/full-episodes/[^/?#]+-([0-9]+)", str(item.get("url")))
        title = item.get("name")
        if not match or not isinstance(title, str) or not title.strip():
            raise ChartError("榜单短剧 ID 或剧名缺失")
        items.append(dict(id=match[1], position=row["position"], title=title.strip()))
    items.sort(key=lambda x: x["position"])
    if (len({x["id"] for x in items}) != len(items)
            or any(i != x["position"] for i, x in enumerate(items, 1))):
        raise ChartError("榜单剧目重复或名次不连续")
    return items


def _message(exc):
    if isinstance(exc, ChartError):
        return str(exc)
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "官网连接失败或超时"
    return "榜单解析异常"


def refresh_due(store, stop, *, now=None, fetch=read_public, proxy=""):
    # The service already wakes hourly. Each UTC day starts at 08:00 Beijing time.
    def clock():
        return now or datetime.now(timezone.utc)

    day = clock().date().isoformat()
    due = []
    with store._connect() as db:
        until = db.execute("SELECT MAX(resume_at) FROM toplist_snapshots").fetchone()[0]
        if until and clock() < datetime.fromisoformat(until):
            return
        for board in BOARDS:
            if not db.execute("SELECT 1 FROM toplist_snapshots WHERE board=? AND day=?", (board, day)).fetchone():
                due.append(board)
    if not due or stop.is_set():
        return
    rules = urllib.robotparser.RobotFileParser()
    pause, resume_at = "", ""
    backup_used = False
    try:
        rules.parse(fetch("/robots.txt").splitlines())
    except Exception as exc:
        pause = _message(exc)
        if isinstance(exc, HttpFailure):
            until = exc.cooldown(clock())
            resume_at = until.isoformat() if until else ""
    for board in due:
        if stop.is_set():
            return
        path = BOARDS[board]
        items, error = None, ""
        try:
            if pause:
                raise ChartError(pause)
            if not rules.can_fetch(AGENT, SITE + path):
                raise ChartError("官网访问规则限制")
            if stop.wait(30):
                return
            try:
                page = fetch(path)
            except HttpFailure as exc:
                # One optional alternate network attempt per run. Never retry a
                # challenge or throttle, or send the CPS client's credentials.
                if exc.code != 403 or exc.challenge or exc.retry_after or not proxy or backup_used:
                    raise
                if stop.wait(60):
                    return
                backup_used = True
                print("NetShort toplist", board, "403, trying configured backup once", flush=True)
                page = fetch(path, proxy=proxy)
            items = json.dumps(parse(board, page), ensure_ascii=False)
        except Exception as exc:
            error = _message(exc)
            if isinstance(exc, HttpFailure):
                until = exc.cooldown(clock())
                if until:
                    resume_at = until.isoformat()
                    pause = error + "，当日剩余榜单暂停"
        stamp = clock().isoformat(timespec="seconds").replace("+00:00", "Z")
        with store._connect(write=True) as db:
            db.execute("""INSERT INTO toplist_snapshots(board,day,attempted_at,items,error,resume_at)
                          VALUES(?,?,?,?,?,?) ON CONFLICT(board,day) DO NOTHING""",
                       (board, day, stamp, items, error, resume_at))
        print("NetShort toplist", board, day, error or "ok", flush=True)


def catalog_boards(db):
    """Resolve each public ID on the current CPS snapshot, including late arrivals."""
    boards, ranks = {}, {}
    for board, path in BOARDS.items():
        latest = db.execute("""SELECT attempted_at,error FROM toplist_snapshots WHERE board=?
                               ORDER BY day DESC LIMIT 1""", (board,)).fetchone()
        good = db.execute("""SELECT attempted_at,items FROM toplist_snapshots WHERE board=? AND items IS NOT NULL
                             ORDER BY day DESC LIMIT 1""", (board,)).fetchone()
        items = json.loads(good["items"]) if good else []
        active, missing = 0, []
        for item in items:
            row = db.execute("SELECT status FROM catalog WHERE story_id=? AND language='en_US'",
                             (item["id"],)).fetchone()
            if not row:
                missing.append(item)
                continue
            active += row["status"]
            ranks.setdefault(item["id"], {})[board] = item["position"]
        boards[board] = dict(url=SITE + path, total=len(items), active=active, missing=missing,
                             lastSuccessAt=good["attempted_at"] if good else "",
                             attemptedAt=latest["attempted_at"] if latest else "",
                             error=latest["error"] if latest else "")
    return boards, ranks
