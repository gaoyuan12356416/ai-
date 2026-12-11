"""The Page management switch is independent of the story-caption preference."""
from time import time

from . import store

ENDPOINT = "fb_ai_label"


def setting():
    with store.connection(readonly=True) as db:
        row = db.execute("SELECT enabled FROM switches WHERE endpoint=? ORDER BY id DESC LIMIT 1",
                         (ENDPOINT,)).fetchone()
    return bool(row[0]) if row else True


def change_setting(enabled, actor):
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT enabled FROM switches WHERE endpoint=? ORDER BY id DESC LIMIT 1",
                         (ENDPOINT,)).fetchone()
        if (bool(old[0]) if old else True) != enabled:
            db.execute("INSERT INTO switches(endpoint,enabled,marks,actor,at) VALUES(?,?,?,?,?)",
                       (ENDPOINT, enabled, "{}", actor, time()))
    return enabled
