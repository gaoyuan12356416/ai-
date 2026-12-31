"""Read the English public NetShort charts independently of the credentialed CPS API."""
import http.client
import json
import re
import urllib.robotparser
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser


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


def read_public(path):
    # Fixed host and paths, no redirects, no login, CPS headers or browser cookies.
    conn = http.client.HTTPSConnection("netshort.com", timeout=12)
    try:
        conn.request("GET", path, headers={"User-Agent": AGENT, "Accept-Language": "en-US,en;q=0.9"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ChartError("官网返回 HTTP %d" % response.status)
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


def refresh_due(store, stop, *, now=None, fetch=read_public):
    # The service already wakes hourly. Each UTC day starts at 08:00 Beijing time.
    now = now or datetime.now(timezone.utc)
    day = now.date().isoformat()
    due = []
    with store._connect() as db:
        for board in BOARDS:
            last = db.execute("""SELECT day,attempted_at,error FROM toplist_snapshots WHERE board=?
                                 ORDER BY day DESC LIMIT 1""", (board,)).fetchone()
            if last:
                if last["day"] == day and not last["error"]:
                    continue
                if last["error"]:
                    delay = timedelta(hours=3) if "403" in last["error"] else timedelta(minutes=55)
                    if now - datetime.fromisoformat(last["attempted_at"].replace("Z", "+00:00")) < delay:
                        continue
            due.append(board)
    if not due or stop.is_set():
        return
    rules = urllib.robotparser.RobotFileParser()
    policy_error = ""
    try:
        rules.parse(fetch("/robots.txt").splitlines())
    except Exception as exc:
        policy_error = _message(exc)
    for board in due:
        if stop.is_set():
            return
        path = BOARDS[board]
        items, error = None, ""
        try:
            if policy_error:
                raise ChartError(policy_error)
            if not rules.can_fetch(AGENT, SITE + path):
                raise ChartError("官网访问规则限制")
            items = json.dumps(parse(board, fetch(path)), ensure_ascii=False)
        except Exception as exc:
            error = _message(exc)
        stamp = now.isoformat(timespec="seconds").replace("+00:00", "Z")
        with store._connect(write=True) as db:
            db.execute("""INSERT INTO toplist_snapshots(board,day,attempted_at,items,error)
                          VALUES(?,?,?,?,?) ON CONFLICT(board,day) DO UPDATE SET
                          attempted_at=excluded.attempted_at, items=excluded.items, error=excluded.error
                          WHERE toplist_snapshots.items IS NULL""", (board, day, stamp, items, error))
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
