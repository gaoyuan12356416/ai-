"""Account-bound AI publication receipts. No profile/feed discovery."""
from typing import NamedTuple
from engine import Monitor, reason


class Target(NamedTuple):
    identity: object
    posts: tuple
    unresolved: tuple = ()


class Inventory(dict):
    def __init__(self):
        super().__init__()
        self.waiting = self.waiting_posts = self.unresolved = 0

    def include(self, account, identity, ids, authorized, unresolved=()):
        posts = tuple(dict.fromkeys(ids))
        unresolved = tuple(dict.fromkeys(unresolved))
        if not posts and not unresolved:
            return
        self.unresolved += len(unresolved)
        if not authorized:
            self.waiting += 1
            self.waiting_posts += len(posts)
            return
        self[str(account)] = Target(identity, posts, unresolved)


class ScopedMonitor(Monitor):
    def login(self):
        target = self.info
        self.info = target.identity
        self.posts = target.posts
        self.valid_posts = set(self.posts)
        self.unresolved = target.unresolved
        # Discard only obsolete feed cursors. The event and restore journals survive.
        if self.pos.get("scope") != "ai":
            self.pos = {"scope": "ai"}
        self.pos.update(ai_checked=0, ai_total=len(self.posts))
        self.authorize()

    def visit(self, c):
        if c.post in self.valid_posts:
            super().visit(c)

    def apply(self, c):
        if c.post in self.valid_posts:
            super().apply(c)

    def issue(self, exc):
        self.err = reason(exc)
        if any(s in self.err for s in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded",
                                       "http_429", "http_401", "40130")):
            raise exc
