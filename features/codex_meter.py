"""Content-free Codex attempt receipts. SQLite files are independent of the job ledgers."""
import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

DATA = Path("/mnt/data-disk")
LEDGERS = {
    "ad": DATA / "drama-ad-copy/state/codex-usage.sqlite3",
    "story": DATA / "story-copy/codex-usage.sqlite3",
    "mobo": DATA / "mobo-ai-cut/codex-usage.sqlite3",
    "tt": DATA / "tt-promotion/codex-usage.sqlite3",
    "youtube": DATA / "pipeline-node-cpu/pipeline-dispatch/codex-usage.sqlite3",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_event (
  event_id TEXT PRIMARY KEY, recorded REAL NOT NULL, stage TEXT NOT NULL, model TEXT,
  outcome TEXT NOT NULL, input_tokens INTEGER, cached_input_tokens INTEGER,
  output_tokens INTEGER, reasoning_tokens INTEGER, total_tokens INTEGER, ref_hash TEXT
);
CREATE INDEX IF NOT EXISTS usage_at ON usage_event(recorded);
CREATE INDEX IF NOT EXISTS usage_ref ON usage_event(ref_hash);
CREATE TABLE IF NOT EXISTS meter_start (id INTEGER PRIMARY KEY, installed REAL NOT NULL);
"""


def initialize(path):
    # Explicit install only. Writers never create a DB on a missing mount.
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT OR IGNORE INTO meter_start VALUES(1,?)", (time.time(),))


def digest(value):
    return hashlib.sha256(str(value).encode()).hexdigest() if value else None


def number(value):
    return value if type(value) is int and 0 <= value < 2**62 else None


def normalize(usage):
    """Cached input and reasoning are subsets, never additional charges."""
    if not isinstance(usage, dict):
        usage = {}
    i, c, o, r, total = (number(usage.get(snake, usage.get(camel))) for snake, camel in (
        ("input_tokens", "inputTokens"), ("cached_input_tokens", "cachedInputTokens"),
        ("output_tokens", "outputTokens"), ("reasoning_output_tokens", "reasoningOutputTokens"),
        ("total_tokens", "totalTokens")))
    if i is not None and o is not None:
        total = i + o
    if i is None or (c is not None and c > i):
        c = None
    if o is None or (r is not None and r > o):
        r = None
    return i, c, o, r, total


def cli_receipt(stdout):
    # Each exec has one fresh ephemeral thread. Only terminal event usage is
    # data. Never inspect tool payloads, model text, images, or stderr.
    thread = None
    usage = None
    for line in (stdout or "").splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "thread.started":
            thread = event.get("thread_id")
        if event.get("type") in ("turn.completed", "turn.failed") and isinstance(event.get("usage"), dict):
            usage = event["usage"]
    return thread, usage


def record(project, stage, model, outcome, *, stdout=None, usage=None, ref=None):
    """Call exactly once per provider execution, before output validation or retries."""
    try:
        thread = None
        if stdout is not None:
            thread, usage = cli_receipt(stdout)
        elif isinstance(usage, dict):
            # New app-server thread for each actual attempt, including retries.
            thread = usage.get("_meter_thread")
        counts = normalize(usage)
        # New TT attempt, including a fallback, uses a fresh ID. CLI duplicates
        # with the same thread collapse, even across a replayed local receipt.
        event_id = digest(thread) or uuid.uuid4().hex
        path = LEDGERS[project]
        safe_model = model if re.fullmatch(r"[a-zA-Z0-9._-]{1,80}", str(model or "")) else None
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.5)) as db, db:
            db.execute("""INSERT INTO usage_event VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(event_id) DO UPDATE SET
                    input_tokens=excluded.input_tokens,cached_input_tokens=excluded.cached_input_tokens,
                    output_tokens=excluded.output_tokens,reasoning_tokens=excluded.reasoning_tokens,
                    total_tokens=excluded.total_tokens,outcome=excluded.outcome
                WHERE usage_event.total_tokens IS NULL AND excluded.total_tokens IS NOT NULL""",
                (event_id, time.time(), stage, safe_model, outcome, *counts, digest(ref or thread)))
        if counts[-1] is None:
            logging.warning("Codex usage unavailable project=%s stage=%s result=%s", project, stage, outcome)
    except Exception as error:
        logging.warning("Codex usage write failed project=%s type=%s", project, type(error).__name__)
