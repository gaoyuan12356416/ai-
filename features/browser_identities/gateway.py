"""Single-writer desktop grants. The browser never receives node credentials."""
import asyncio
import json
import secrets
import time
from dataclasses import dataclass, field

from aiohttp import WSMsgType, web
from Crypto.Cipher import DES

from .store import DomainError, require


async def authenticate_desktop(reader, writer, password):
    """Terminate TigerVNC's local RFB 3.8 authentication on the Unix socket."""
    hello = await reader.readexactly(12)
    if hello != b"RFB 003.008\n":
        raise ValueError("unsupported desktop")
    writer.write(hello)
    count = (await reader.readexactly(1))[0]
    if 2 not in await reader.readexactly(count):
        raise ValueError("VncAuth unavailable")
    writer.write(b"\x02")
    challenge = await reader.readexactly(16)
    # RFB VncAuth encodes the bit order within each password byte in reverse.
    key = bytes(int(f"{c:08b}"[::-1], 2) for c in password.encode("ascii")[:8].ljust(8, b"\0"))
    writer.write(DES.new(key, DES.MODE_ECB).encrypt(challenge))
    await writer.drain()
    if await reader.readexactly(4) != bytes(4):
        raise ValueError("desktop refused connection")


@dataclass
class Link:
    actor: dict
    session: str
    cid: str
    profile: str
    version: int
    control: bool
    until: float
    ws: object = None
    writer: object = None
    dead: bool = False


@dataclass
class Room:
    version: int = 0
    controller: object = None
    links: dict = field(default_factory=dict)
    idle_since: float = field(default_factory=time.monotonic)


class Gateway:
    """All grant mutations are synchronous on one asyncio loop, including revocation."""
    def __init__(self, store, runtime):
        self.store, self.runtime = store, runtime
        self.rooms, self.tickets = {}, {}

    def room(self, pid):
        return self.rooms.setdefault(pid, Room())

    def revoke(self, link):
        if link.dead:
            return
        link.dead = True
        room = self.room(link.profile)
        room.links.pop(link.cid, None)
        if link.writer:
            # Reject already-buffered input as well as future messages.
            link.writer.transport.abort()
        if room.controller is link:
            room.controller = None
            room.version += 1
        if not room.links:
            room.idle_since = time.monotonic()
        if link.ws is not None:
            asyncio.create_task(link.ws.close(code=4001, message=b"grant ended"))
        if link.writer:
            self.store.audit(link.actor, "control.end" if link.control else "view.end", link.profile)

    def disconnect(self, pid):
        for link in list(self.room(pid).links.values()):
            self.revoke(link)

    def expire(self):
        for key, link in list(self.tickets.items()):
            if link.dead or time.monotonic() > link.until:
                self.tickets.pop(key, None)
                self.revoke(link)

    def status(self, pid, session="", cid=""):
        room = self.room(pid)
        owner = room.controller
        mine = owner and owner.cid == cid and session == owner.session
        return dict(controller=owner.actor["name"] if owner else "", version=room.version,
                    mode="control" if mine else "view",
                    viewers=sum(1 for x in room.links.values() if x.writer and not x.control))

    def issue(self, profile, actor, session, data):
        pid = profile["id"]
        require(profile["state"] == "running" and profile["desired"] == "running",
                "身份尚未运行，请刷新后重试", 409)
        self.expire()
        room = self.room(pid)
        action = data.get("action") or "open"
        require(action in ("open", "reconnect", "release", "resume", "takeover"), "未知操作")
        old = room.links.get(str(data.get("connection_id", "")))
        if old and (old.session != session or old.actor["id"] != actor["id"]):
            raise DomainError(403, "该连接不属于当前会话")
        if action in ("takeover", "release", "resume"):
            require(old and not old.dead and data.get("version") == room.version,
                    "控制权已变更，请刷新", 409)
        if action == "takeover":
            require(actor.get("admin"), "仅管理员可接管", 403)
            if room.controller:
                self.revoke(room.controller)
        if action == "release":
            require(old is room.controller, "当前页面没有控制权", 409)
        if action == "resume":
            require(room.controller is None, "已有操作人", 409)
        if old:
            self.revoke(old)
        # A stale reconnect must never steal input, even after a disconnect.
        control = action in ("takeover", "resume") or (
            action == "open" and room.controller is None and profile["owner_id"] == actor["id"])
        if control:
            room.version += 1
        cid, ticket = secrets.token_urlsafe(20), secrets.token_urlsafe(32)
        link = Link(actor, session, cid, pid, room.version, control, time.monotonic() + 25)
        if control:
            room.controller = link
        room.links[cid] = link
        self.tickets[ticket] = link
        self.store.audit(actor, "control." + action if control or action == "release" else "view.open", pid)
        return dict(self.status(pid, session, cid), ticket=ticket, connection_id=cid)

    def redeem(self, ticket, actor, session):
        link = self.tickets.get(ticket)
        require(link and not link.dead and link.until >= time.monotonic() and
                link.session == session and link.actor["id"] == actor["id"] and
                link.actor["admin"] == actor["admin"], "凭据已失效", 403)
        self.tickets.pop(ticket)
        return link

    async def _direct(self, link, offer, ws, revalidate):
        """Keep the same WSS grant authoritative while only RFB bytes go direct."""
        tasks = []
        writer = None
        active = False
        try:
            reader, writer, answer = await self.runtime.open_direct(
                link.profile, not link.control, offer)
            if link.dead:
                return True
            link.writer = writer
            writer.write(b"+")
            await writer.drain()
            await ws.send_json({"answer": answer})
            ack = await asyncio.wait_for(reader.readline(), 9)
            if not ack or json.loads(ack).get("ok") is not True:
                return False
            active = True

            async def watch():
                while not link.dead:
                    writer.write(b"+")
                    await writer.drain()
                    await asyncio.sleep(2)

            async def verify():
                while not link.dead:
                    await asyncio.sleep(9)
                    await revalidate(link)

            tasks = [asyncio.create_task(job) for job in
                     (watch(), verify(), reader.read(1), ws.receive())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            return True
        except (OSError, RuntimeError, ValueError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            return active
        finally:
            if writer:
                writer.transport.abort()
            if not active and link.writer is writer:
                link.writer = None
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def websocket(self, request, actor, session, revalidate):
        ws = web.WebSocketResponse(protocols=("binary",), heartbeat=20, compress=False,
                                   max_msg_size=2**20)
        await ws.prepare(request)
        link, tasks = None, []
        try:
            first = await ws.receive(timeout=8)
            if first.type != WSMsgType.TEXT or len(first.data) > 15000:
                return ws
            msg = json.loads(first.data)
            link = self.redeem(str(msg["ticket"]), actor, session)
            link.ws = ws
            await revalidate(link)
            if msg.get("offer"):
                if hasattr(self.runtime, "open_direct") and await self._direct(
                        link, msg["offer"], ws, revalidate):
                    return ws
                if link.dead or ws.closed:
                    return ws
                await revalidate(link)
                await ws.send_json({"relay": True})
            async with asyncio.timeout(12):
                if hasattr(self.runtime, "open_desktop"):
                    reader, writer, password = await self.runtime.open_desktop(link.profile, not link.control)
                else:
                    sock, _, password = await asyncio.to_thread(
                        self.runtime.target, link.profile, not link.control)
                    if link.dead:
                        return ws
                    reader, writer = await asyncio.open_unix_connection(sock)
                if link.dead:
                    writer.close()
                    return ws
                link.writer = writer
                await authenticate_desktop(reader, writer, password)
                await ws.send_bytes(b"RFB 003.008\n")
                if await ws.receive_bytes() != b"RFB 003.008\n":
                    return ws
                # The external WebSocket has already authenticated via Feishu + ticket.
                await ws.send_bytes(b"\x01\x01")
                if await ws.receive_bytes() != b"\x01":
                    return ws
                await ws.send_bytes(bytes(4))

            async def to_client():
                while not link.dead:
                    chunk = await reader.read(65536)
                    if not chunk:
                        break
                    await ws.send_bytes(chunk)

            async def to_server():
                async for msg in ws:
                    if msg.type != WSMsgType.BINARY or link.dead:
                        break
                    if link.control and self.room(link.profile).controller is not link:
                        break
                    # Viewers must be able to send framebuffer requests. Xvnc itself
                    # enforces its separate read-only authentication on this connection.
                    writer.write(msg.data)
                    await writer.drain()

            async def verify():
                while not link.dead:
                    await asyncio.sleep(10)
                    await revalidate(link)

            tasks = [asyncio.create_task(coro()) for coro in (to_client, to_server, verify)]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (DomainError, ConnectionError, OSError, ValueError, RuntimeError, TypeError,
                KeyError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            pass
        finally:
            if link:
                self.revoke(link)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await ws.close()
        return ws
