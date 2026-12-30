"""Optional CPU workers. The default, without configuration or prior placement, stays local.

BROWSER_POOL_CONFIG points at a private operator-managed JSON file. A single-node
pilot needs only {"local_capacity": 2}. For additional workers supply:
  "tls": {"ca": "...", "cert": "...", "key": "..."},
  "workers": [{"id": "cpu-2", "host": "10.0.0.3", "port": 9443,
               "sha256": "<DER leaf certificate SHA-256 in hex>", "capacity": 20}]
Never share the SQLite database between active managers. Back up pool.sqlite3
with the identity store. Removing a worker makes its profiles unavailable;
changing a binding requires an offline, verified migration of its data.
"""
import asyncio
import hashlib
import hmac
import json
import os
import re
import socket
import sqlite3
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .runtime import Runtime, _docker, _proxy_config


def configured_runtime(root):
    path = os.environ.get("BROWSER_POOL_CONFIG")
    if not path:
        if (Path(root) / "pool.sqlite3").exists():
            # Do not launch remote profiles locally or stop serving the running
            # local desktops because a configuration file was deactivated.
            return Pool(root, {"local_capacity": 0})
        return Runtime(root)
    return Pool(root, json.loads(Path(path).read_text(encoding="utf-8")))


def tls_context(settings, server=False):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=settings["ca"])
    context.load_cert_chain(settings["cert"], settings["key"])
    return context


def check_peer(connection, pin):
    actual = hashlib.sha256(connection.getpeercert(binary_form=True)).hexdigest()
    if not hmac.compare_digest(actual, pin.lower()):
        raise ssl.SSLError("节点证书不匹配")


def frame(data):
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(raw) > 16384:
        raise ValueError("节点请求过长")
    return raw


def _response(raw):
    if not raw.endswith(b"\n") or len(raw) > 16384:
        raise RuntimeError("运行节点回执未知")
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise RuntimeError("运行节点未确认操作")
    return result


def _healthy(local):
    return _docker("image", "inspect", "--format", "{{.Id}}", local.image, timeout=4).startswith("sha256:")


class _Remote:
    def __init__(self, worker, tls):
        self.host, self.port = worker["host"], int(worker["port"])
        self.managed_exit = bool(worker.get("managed_exit"))
        self.direct = bool(worker.get("direct"))
        self.pin, self.tls = worker["sha256"].lower(), tls
        if (not re.fullmatch(r"[0-9a-f]{64}", self.pin)
                or not re.fullmatch(r"[A-Za-z0-9.:-]+", self.host) or not 0 < self.port <= 65535):
            raise ValueError("节点地址或证书指纹无效")

    def call(self, op, **fields):
        with socket.create_connection((self.host, self.port), timeout=4) as sock:
            with self.tls.wrap_socket(sock, server_hostname=self.host) as secure:
                check_peer(secure, self.pin)
                secure.settimeout({"health": 5, "probe_exit": 18}.get(op, 90))
                secure.sendall(frame({"op": op, **fields}))
                with secure.makefile("rb") as stream:
                    return _response(stream.readline(16385))

    async def open_desktop(self, pid, view_only, storage_id, offer=None):
        writer = None
        try:
            async with asyncio.timeout(15):
                reader, writer = await asyncio.open_connection(
                    self.host, self.port, ssl=self.tls, server_hostname=self.host, limit=16384)
                check_peer(writer.get_extra_info("ssl_object"), self.pin)
                message = dict(op="direct" if offer else "desktop", id=pid,
                               view_only=view_only, storage_id=storage_id)
                if offer:
                    message["offer"] = offer
                writer.write(frame(message))
                await writer.drain()
                response = _response(await reader.readline())
                return reader, writer, response["answer" if offer else "password"]
        except BaseException:
            if writer:
                writer.close()
            raise


class Pool:
    def __init__(self, root, config):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.local = Runtime(root)
        self.exit_config = config if config.get("exit_port") else None
        self._locks = [threading.Lock() for _ in range(128)]
        self.workers = {"local": ("本机 CPU", int(config["local_capacity"]), None)}
        self.worker_exits = {}
        remotes = config.get("workers", [])
        tls = tls_context(config["tls"]) if remotes else None
        for worker in remotes:
            key = worker["id"]
            if key in self.workers or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
                raise ValueError("运行节点编号无效或重复")
            self.workers[key] = (worker.get("name", key), int(worker["capacity"]), _Remote(worker, tls))
            remote = self.workers[key][2]
            for proxy_id, endpoint in worker.get("worker_exits", {}).items():
                if not remote.managed_exit or proxy_id in self.worker_exits:
                    raise ValueError("代理的运行节点配置冲突")
                self.worker_exits[proxy_id] = remote, _proxy_config(endpoint)
        if any(limit < 0 for _, limit, _ in self.workers.values()):
            raise ValueError("运行容量不能为负数")
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS placement(
                  profile TEXT PRIMARY KEY, node TEXT NOT NULL, storage_id TEXT NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('stopped','reserved','running')));
                CREATE INDEX IF NOT EXISTS placement_count ON placement(node,state);
                CREATE TABLE IF NOT EXISTS paused(node TEXT PRIMARY KEY);
            """)

    def exit_worker(self, proxy):
        """Use the same authorization source for the startup probe and live traffic."""
        route = self.worker_exits.get(proxy["id"])
        if not route:
            return None
        remote, expected = route
        if expected != _proxy_config(proxy) or expected["username"] or expected["protocol"] != "http":
            raise RuntimeError("节点代理绑定已变化，请复检")
        return remote

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.root / "pool.sqlite3", timeout=8)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def _health(self, node):
        try:
            remote = self.workers[node][2]
            if remote:
                response = remote.call("health")
                storage_id = response["storage_id"]
                if not isinstance(storage_id, str) or not storage_id:
                    return None
                with self._db() as db:
                    mismatch = db.execute(
                        "SELECT 1 FROM placement WHERE node=? AND storage_id<>? LIMIT 1",
                        (node, storage_id)).fetchone()
                return None if mismatch else storage_id
            return "local" if _healthy(self.local) else None
        except (RuntimeError, OSError, ValueError, KeyError):
            return None

    def _health_all(self):
        with ThreadPoolExecutor(max_workers=min(8, len(self.workers))) as tasks:
            return dict(zip(self.workers, tasks.map(self._health, self.workers)))

    @staticmethod
    def _stats(db):
        return {r["node"]: dict(r) for r in db.execute("""
            SELECT node, count(*) AS assigned, sum(state='running') AS running,
                   sum(state='reserved') AS reserved FROM placement GROUP BY node""")}

    def nodes(self):
        health = self._health_all()
        with self._db() as db:
            stats = self._stats(db)
            paused = {r["node"] for r in db.execute("SELECT node FROM paused")}
        now = datetime.now(timezone.utc).isoformat()
        inventory = dict(self.workers)
        for old in stats.keys() - self.workers.keys():
            inventory[old] = (old + "（未配置）", 0, None)
        return [
            dict(id=node, name=name, local=node == "local", healthy=bool(health.get(node)),
                 capacity=capacity, paused=node in paused or node not in self.workers, checked_at=now,
                 **{key: stats.get(node, {}).get(key, 0) for key in ("assigned", "running", "reserved")})
            for node, (name, capacity, _) in inventory.items()
        ]

    def pause(self, node_id, paused):
        if node_id not in self.workers:
            raise KeyError(node_id)
        if type(paused) is not bool:
            raise ValueError("暂停状态必须是布尔值")
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO paused VALUES(?)" if paused else
                       "DELETE FROM paused WHERE node=?", (node_id,))
        return next(r for r in self.nodes() if r["id"] == node_id)

    def placement(self, pid):
        from contextlib import closing
        with closing(sqlite3.connect(self.root / "pool.sqlite3", timeout=4)) as db:
            db.row_factory = sqlite3.Row
            return db.execute("SELECT * FROM placement WHERE profile=?", (pid,)).fetchone()

    def display_route(self, pid):
        row = self.placement(pid)
        if not row or row["node"] not in self.workers:
            return "", False
        name, _, remote = self.workers[row["node"]]
        return name, bool(remote and remote.direct)

    async def open_direct(self, pid, view_only, offer):
        row = await asyncio.to_thread(self.placement, pid)
        remote = self.workers[row["node"]][2] if row else None
        if not remote or not remote.direct:
            raise RuntimeError("direct transport unavailable")
        return await remote.open_desktop(pid, view_only, row["storage_id"], offer)

    def _lookup(self, pid):
        with self._db() as db:
            row = db.execute("SELECT * FROM placement WHERE profile=?", (pid,)).fetchone()
            if row is None:
                # An earlier single-node installation has no pool ledger. Recognize
                # its existing data even if the local node has since been paused.
                digest = hashlib.sha256(pid.encode()).hexdigest()[:24]
                if (self.root / digest / "home").is_dir():
                    db.execute("INSERT INTO placement VALUES(?,'local','local','reserved')", (pid,))
                    row = db.execute("SELECT * FROM placement WHERE profile=?", (pid,)).fetchone()
            if row and row["node"] not in self.workers:
                raise RuntimeError("原运行节点未配置，保留原身份目录")
            return row

    def _reserve(self, pid, row):
        health = {} if row else self._health_all()
        with self._db() as db:
            stats = self._stats(db)
            candidates = []
            paused = {r["node"] for r in db.execute("SELECT node FROM paused")}
            for node, (_, capacity, _) in self.workers.items():
                if row and node != row["node"]:
                    continue
                if not row and (node in paused or not health[node]):
                    continue
                counts = stats.get(node, {})
                used = counts.get("running", 0) + counts.get("reserved", 0)
                if used < capacity:
                    candidates.append((used / capacity, node))
            if not candidates:
                raise RuntimeError("原节点容量不足" if row else "暂无可分配的运行节点")
            _, node = min(candidates)
            if row:
                db.execute("UPDATE placement SET state='reserved' WHERE profile=?", (pid,))
            else:
                db.execute("INSERT INTO placement VALUES(?,?,?,'reserved')", (pid, node, health[node]))
            return db.execute("SELECT * FROM placement WHERE profile=?", (pid,)).fetchone()

    def _invoke(self, pid, op, profile=None, proxy=None):
        # Never hold the SQLite write transaction across Docker or network I/O.
        # A timed-out start keeps the slot and original worker until inspected.
        pid = str(pid)
        with self._locks[hash(pid) % len(self._locks)]:
            row = self._lookup(pid)
            if op == "ensure" and (not row or row["state"] == "stopped"):
                row = self._reserve(pid, row)
            if not row:
                return dict(profile_id=pid, instance_id="", state="stopped", running=False)
            remote = self.workers[row["node"]][2]
            if remote:
                fields = {"id": pid, "storage_id": row["storage_id"]}
                if op == "ensure":
                    if getattr(remote, "managed_exit", False):
                        fields.update(ua=profile.get("ua", ""), firefox=self.local.is_firefox_pilot(pid))
                    else:
                        fields.update(ua=profile.get("ua", ""), proxy=_proxy_config(proxy))
                result = remote.call(op, **fields)["result"]
            elif op == "ensure":
                result = self.local.ensure(profile, proxy)
            else:
                result = getattr(self.local, op)(pid)
            state = result["state"]
            if str(result["profile_id"]) != pid or state not in ("starting", "running", "stopped"):
                raise RuntimeError("节点响应与原身份不一致")
            with self._db() as db:
                db.execute("UPDATE placement SET state=? WHERE profile=?",
                           ("reserved" if state == "starting" else state, pid))
            return {**result, "node_id": row["node"]}

    def inspect(self, profile_id):
        return self._invoke(profile_id, "inspect")

    def ensure(self, profile, proxy):
        return self._invoke(profile["id"], "ensure", profile, proxy)

    def stop(self, profile_id):
        return self._invoke(profile_id, "stop")

    def target(self, profile_id, view_only):
        row = self._lookup(str(profile_id))
        if not row or row["node"] != "local":
            raise RuntimeError("该身份没有本机桌面")
        return self.local.target(profile_id, view_only)

    async def open_desktop(self, pid, view_only):
        row = await asyncio.to_thread(self._lookup, str(pid))
        if not row:
            raise RuntimeError("该身份尚未分配")
        remote = self.workers[row["node"]][2]
        if remote:
            return await remote.open_desktop(str(pid), view_only, row["storage_id"])
        path, _, password = await asyncio.to_thread(self.local.target, pid, view_only)
        reader, writer = await asyncio.open_unix_connection(path)
        return reader, writer, password
