"""Durable batch queue. No image or credential bytes are stored in SQLite."""
import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager


class ApiError(Exception):
    def __init__(self, code, message, http_status=400):
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status


def normalize(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list) or not payload["items"]:
        raise ApiError("invalid_request", "items 必须是非空数组")
    if set(payload) - {"request_id", "items"}:
        raise ApiError("invalid_request", "请求包含未知字段")
    request_id = payload.get("request_id")
    if request_id is not None and (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200):
        raise ApiError("invalid_request", "request_id 必须为 1 到 200 字符的字符串")
    items = []
    for i, item in enumerate(payload["items"]):
        if not isinstance(item, dict) or set(item) != {"image_urls", "prompt"}:
            raise ApiError("invalid_request", "items[%d] 必须包含 image_urls 和 prompt" % i)
        prompt, urls = item["prompt"], item["image_urls"]
        if not isinstance(prompt, str) or not prompt.strip():
            raise ApiError("invalid_request", "items[%d].prompt 必须是非空字符串" % i)
        if not isinstance(urls, list) or not urls:
            raise ApiError("invalid_request", "items[%d].image_urls 必须是非空数组" % i)
        images = []
        for j, image in enumerate(urls):
            if isinstance(image, str) and image.strip():
                # Preserve the legacy canonical payload, including its idempotency hash.
                images.append(image.strip())
            elif isinstance(image, dict) and {"image_url", "title"} <= image.keys() <= {"image_url", "title", "image_id"}:
                if not isinstance(image["image_url"], str) or not image["image_url"].strip():
                    raise ApiError("invalid_request", "items[%d].image_urls[%d].image_url 必须是非空字符串" % (i, j))
                if not isinstance(image["title"], str) or not image["title"].strip():
                    raise ApiError("invalid_request", "items[%d].image_urls[%d].title 必须是非空字符串" % (i, j))
                reference = {"image_url": image["image_url"].strip(), "title": image["title"]}
                if "image_id" in image:
                    image_id = image["image_id"]
                    if not (type(image_id) is int or isinstance(image_id, str) and image_id.strip()):
                        raise ApiError("invalid_request", "items[%d].image_urls[%d].image_id 必须是非空字符串或整数" % (i, j))
                    reference["image_id"] = image_id
                # Omit the field from the canonical payload when it was not supplied.
                images.append(reference)
            else:
                raise ApiError("invalid_request", "items[%d].image_urls[%d] 必须是 URL 字符串或包含 image_url 和 title 的对象" % (i, j))
        items.append({"prompt": prompt, "image_urls": images})
    canonical = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return request_id, items, hashlib.sha256(canonical.encode()).hexdigest()


def normalize_retry(payload):
    if not isinstance(payload, dict) or set(payload) != {"task_id", "request_id", "items"}:
        raise ApiError("invalid_request", "重试请求必须包含 task_id、request_id 和 items")
    task_id, request_id, items = payload["task_id"], payload["request_id"], payload["items"]
    if not isinstance(task_id, str) or not re.fullmatch(r"ig_[0-9a-f]{32}", task_id):
        raise ApiError("invalid_request", "task_id 格式无效")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200:
        raise ApiError("invalid_request", "重试 request_id 必须为 1 到 200 字符的字符串")
    if not isinstance(items, list) or not items:
        raise ApiError("invalid_request", "items 必须是非空数组")
    try:
        canonical = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError):
        raise ApiError("invalid_request", "重试内容不是有效 JSON")
    return task_id, request_id, items, hashlib.sha256(canonical.encode()).hexdigest()


def retry_entries(items):
    """A bad image/group is reported locally; independent images can be accepted."""
    for i, group in enumerate(items):
        if (not isinstance(group, dict) or set(group) != {"prompt", "image_urls"}
                or not isinstance(group.get("prompt"), str) or not group["prompt"].strip()
                or not isinstance(group.get("image_urls"), list) or not group["image_urls"]):
            yield {"request_item_index": i, "request_image_index": None}, None, ApiError("invalid_request", "该组必须包含非空 prompt 和 image_urls")
            continue
        for j, image in enumerate(group["image_urls"]):
            identity = {"request_item_index": i, "request_image_index": j}
            try:
                if (not isinstance(image, dict) or not {"image_url", "title"} <= image.keys()
                        or set(image) - {"image_url", "title", "image_id", "item_index", "image_index"}):
                    raise ApiError("invalid_request", "重试图片必须为包含 image_url、title 和原图片定位信息的对象")
                image_id = image.get("image_id")
                if image_id is None or type(image_id) is int or isinstance(image_id, str):
                    identity["image_id"] = image_id
                if any(not isinstance(image[k], str) or not image[k].strip() for k in ("image_url", "title")):
                    raise ApiError("invalid_request", "image_url 和 title 必须为非空字符串")
                indexed = "item_index" in image or "image_index" in image
                if indexed:
                    if any(type(image.get(k)) is not int or image[k] < 0 for k in ("item_index", "image_index")):
                        raise ApiError("invalid_image_locator", "必须同时提供原图片非负整数 item_index 和 image_index")
                    identity.update({k: image[k] for k in ("item_index", "image_index")})
                if "image_id" in image and not (type(image_id) is int or isinstance(image_id, str) and image_id.strip() or image_id is None and indexed):
                    raise ApiError("invalid_image_locator", "image_id 必须为原字符串或整数；无 ID 的图片请使用原索引")
                if not indexed and image_id is None:
                    raise ApiError("invalid_image_locator", "必须提供原 image_id，或原 item_index 和 image_index")
                value = dict(image, image_url=image["image_url"].strip(), prompt=group["prompt"])
                yield identity, value, None
            except ApiError as exc:
                yield identity, None, exc


class Store:
    def __init__(self, path):
        self.path = str(path)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY, principal TEXT NOT NULL,
                    request_id TEXT, payload_hash TEXT NOT NULL,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    UNIQUE(principal,request_id)
                );
                CREATE TABLE IF NOT EXISTS images (
                    task_id TEXT NOT NULL REFERENCES tasks(task_id), ordinal INTEGER NOT NULL,
                    item_index INTEGER NOT NULL, image_index INTEGER NOT NULL,
                    image_url TEXT NOT NULL, prompt TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued', stage TEXT NOT NULL DEFAULT 'queued',
                    attempt_id TEXT, cos_url TEXT, error_json TEXT, updated_at REAL NOT NULL,
                    image_id_json TEXT,
                    PRIMARY KEY(task_id,ordinal)
                );
                CREATE INDEX IF NOT EXISTS images_queue ON images(state,task_id,ordinal);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, ordinal INTEGER,
                    event TEXT NOT NULL, detail TEXT, created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS retry_requests (
                    task_id TEXT NOT NULL REFERENCES tasks(task_id), principal TEXT NOT NULL,
                    request_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
                    receipt_json TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(task_id,principal,request_id)
                );
            """)
            # Serialize the additive migration if API and worker start together.
            db.execute("BEGIN IMMEDIATE")
            if not any(column["name"] == "image_id_json" for column in db.execute("PRAGMA table_info(images)")):
                db.execute("ALTER TABLE images ADD COLUMN image_id_json TEXT")
            if not any(column["name"] == "generation" for column in db.execute("PRAGMA table_info(images)")):
                db.execute("ALTER TABLE images ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")

    def submit(self, principal, payload):
        request_id, items, digest = normalize(payload)
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if request_id is not None:
                old = db.execute("SELECT * FROM tasks WHERE principal=? AND request_id=?", (principal, request_id)).fetchone()
                if old:
                    if old["payload_hash"] != digest:
                        raise ApiError("idempotency_conflict", "request_id 已用于不同的请求内容", 409)
                    return old["task_id"], False
            task_id = "ig_" + uuid.uuid4().hex
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?)", (task_id, principal, request_id, digest, now, now))
            ordinal = 0
            for i, item in enumerate(items):
                for j, image in enumerate(item["image_urls"]):
                    image_id_json = None
                    if isinstance(image, dict):
                        url = image["image_url"]
                        prompt = "图片标题：%s\n\n生图提示词：%s" % (image["title"], item["prompt"])
                        if "image_id" in image:
                            # TEXT with JSON encoding preserves leading zeros and integer precision.
                            image_id_json = json.dumps(image["image_id"], ensure_ascii=False)
                    else:
                        url, prompt = image, item["prompt"]
                    db.execute(
                        "INSERT INTO images(task_id,ordinal,item_index,image_index,image_url,prompt,updated_at,image_id_json) VALUES(?,?,?,?,?,?,?,?)",
                        (task_id, ordinal, i, j, url, prompt, now, image_id_json),
                    )
                    ordinal += 1
            db.execute("INSERT INTO events(task_id,event,created_at) VALUES(?,?,?)", (task_id, "accepted", now))
        return task_id, True

    def query(self, principal, task_id):
        with self.connect() as db:
            db.execute("BEGIN")
            return self._query(db, principal, task_id)

    def _query(self, db, principal, task_id):
        task = db.execute("SELECT * FROM tasks WHERE task_id=? AND principal=?", (task_id, principal)).fetchone()
        if not task:
            raise ApiError("task_not_found", "任务不存在", 404)
        images = db.execute("SELECT * FROM images WHERE task_id=? ORDER BY ordinal", (task_id,)).fetchall()
        total = len(images)
        succeeded = sum(i["state"] == "succeeded" for i in images)
        failed = sum(i["state"] == "failed" for i in images)
        completed = succeeded + failed
        done = completed == total
        if done:
            status = "succeeded" if succeeded == total else "failed" if failed == total else "partial_failed"
        else:
            status = "queued" if all(i["state"] == "queued" for i in images) else "running"
        results = None
        if done:
            results = [{
                "item_index": image["item_index"],
                "image_index": image["image_index"],
                "image_id": json.loads(image["image_id_json"]) if image["image_id_json"] is not None else None,
                "status": image["state"],
                "cos_url": image["cos_url"],
                "error": json.loads(image["error_json"]) if image["error_json"] else None,
            } for image in images]
        return dict(task_id=task_id, status=status, done=done, total=total, completed=completed, succeeded=succeeded, failed=failed, results=results)

    def retry(self, principal, payload):
        task_id, request_id, items, digest = normalize_retry(payload)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._query(db, principal, task_id)  # Authorize before returning any receipt.
            old = db.execute("SELECT * FROM retry_requests WHERE task_id=? AND principal=? AND request_id=?", (task_id, principal, request_id)).fetchone()
            if old:
                if old["payload_hash"] != digest:
                    raise ApiError("idempotency_conflict", "重试 request_id 已用于不同的请求内容", 409)
                return dict(self._query(db, principal, task_id), request_id=request_id, **json.loads(old["receipt_json"])), 200
            rows = [dict(row) for row in db.execute("SELECT * FROM images WHERE task_id=? ORDER BY ordinal", (task_id,))]
            by_index = {(row["item_index"], row["image_index"]): row for row in rows}
            by_id = {}
            for row in rows:
                if row["image_id_json"] is not None:
                    key = json.dumps(json.loads(row["image_id_json"]), ensure_ascii=False)
                    by_id.setdefault(key, []).append(row)
            accepted, skipped, seen = [], [], set()
            now = time.time()
            for identity, image, error in retry_entries(items):
                try:
                    if error:
                        raise error
                    if "item_index" in image:
                        row = by_index.get((image["item_index"], image["image_index"]))
                        if row is None:
                            raise ApiError("image_not_found", "原任务中不存在该索引的图片")
                        if "image_id" in image:
                            actual_id = json.loads(row["image_id_json"]) if row["image_id_json"] is not None else None
                            if type(actual_id) is not type(image["image_id"]) or actual_id != image["image_id"]:
                                raise ApiError("image_id_mismatch", "image_id 与原图片索引不匹配")
                    else:
                        matches = by_id.get(json.dumps(image["image_id"], ensure_ascii=False), [])
                        if not matches:
                            raise ApiError("image_not_found", "原任务中不存在该 image_id")
                        if len(matches) != 1:
                            raise ApiError("ambiguous_image_id", "该 image_id 对应多张图片，请补充原 item_index 和 image_index")
                        row = matches[0]
                    identity.update(item_index=row["item_index"], image_index=row["image_index"],
                                    image_id=json.loads(row["image_id_json"]) if row["image_id_json"] is not None else None)
                    if row["ordinal"] in seen:
                        raise ApiError("duplicate_image", "同一请求中该图片已出现，仅处理第一次")
                    seen.add(row["ordinal"])
                    if row["state"] not in ("succeeded", "failed"):
                        raise ApiError("image_in_progress", "该图片仍在排队或处理中，未重复启动")
                    generation = row["generation"] + 1
                    prompt = "图片标题：%s\n\n生图提示词：%s" % (image["title"], image["prompt"])
                    snapshot = {"request_id": request_id, "generation": generation, "previous": row, "input": image}
                    db.execute("INSERT INTO events(task_id,ordinal,event,detail,created_at) VALUES(?,?,?,?,?)",
                               (task_id, row["ordinal"], "retry_requested", json.dumps(snapshot, ensure_ascii=False), now))
                    db.execute("UPDATE images SET image_url=?,prompt=?,state='queued',stage='queued',attempt_id=NULL,cos_url=NULL,error_json=NULL,generation=?,updated_at=? WHERE task_id=? AND ordinal=?",
                               (image["image_url"], prompt, generation, now, task_id, row["ordinal"]))
                    accepted.append(identity)
                except ApiError as exc:
                    skipped.append(dict(identity, error={"code": exc.code, "message": exc.message}))
            receipt = {"accepted": accepted, "skipped": skipped}
            if accepted:
                db.execute("INSERT INTO retry_requests VALUES(?,?,?,?,?,?)", (task_id, principal, request_id, digest, json.dumps(receipt, ensure_ascii=False), now))
                db.execute("UPDATE tasks SET updated_at=? WHERE task_id=?", (now, task_id))
            response = dict(self._query(db, principal, task_id), request_id=request_id, **receipt)
            if not accepted:
                response["error"] = {"code": "no_retry_images", "message": "没有可受理的图片，请检查 skipped 中的原因"}
            return response, 202 if accepted else 409

    def next_image(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Finish or reconcile the previous claim before accepting another one.
            row = db.execute("SELECT * FROM images WHERE state='running' ORDER BY updated_at LIMIT 1").fetchone()
            if row:
                return dict(row), False
            row = db.execute("SELECT * FROM images WHERE state='queued' ORDER BY updated_at,task_id,ordinal LIMIT 1").fetchone()
            if not row:
                return None, False
            attempt = uuid.uuid4().hex
            db.execute("UPDATE images SET state='running',stage='preparing',attempt_id=?,updated_at=? WHERE task_id=? AND ordinal=? AND state='queued'", (attempt, time.time(), row["task_id"], row["ordinal"]))
            result = dict(row)
            result.update(state="running", stage="preparing", attempt_id=attempt)
            return result, True

    def update(self, row, stage, state="running", cos_url=None, error=None):
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("UPDATE images SET stage=?,state=?,cos_url=?,error_json=?,updated_at=? WHERE task_id=? AND ordinal=? AND attempt_id=? AND generation=? AND state='running'", (stage, state, cos_url, json.dumps(error, ensure_ascii=False) if error else None, now, row["task_id"], row["ordinal"], row["attempt_id"], row.get("generation", 0)))
            if cursor.rowcount != 1:
                raise RuntimeError("claim no longer belongs to this attempt")
            db.execute("UPDATE tasks SET updated_at=? WHERE task_id=?", (now, row["task_id"]))
            db.execute("INSERT INTO events(task_id,ordinal,event,detail,created_at) VALUES(?,?,?,?,?)", (row["task_id"], row["ordinal"], stage, json.dumps(error, ensure_ascii=False) if error else None, now))
