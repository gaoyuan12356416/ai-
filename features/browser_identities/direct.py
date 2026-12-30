"""RFB byte stream over a reliable ordered RTC data channel.

Only an authorized, pinned manager connection can start a peer connection.
The manager keeps the original web session open and revalidates the grant.
No VNC credentials or proxy configuration are sent to the web client.
"""
import asyncio
import ipaddress

from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription

from .gateway import authenticate_desktop
from .pool import frame


def public_sdp(sdp):
    if not isinstance(sdp, str) or not 1 <= len(sdp) <= 12288:
        raise ValueError("bad data-only description")
    lines, count, media = [], 0, 0
    for line in sdp.splitlines():
        if line.startswith("m="):
            if not line.startswith("m=application ") or "webrtc-datachannel" not in line:
                raise ValueError("unexpected media")
            media += 1
        if line.startswith("a=candidate:"):
            parts = line.split()
            if len(parts) < 8 or parts[2].lower() != "udp" or parts[7] not in ("srflx", "prflx", "host"):
                continue
            try:
                addr = ipaddress.ip_address(parts[4])
                port = int(parts[5])
            except ValueError:
                continue
            if not addr.is_global or addr.is_multicast or addr.version != 4 or not 1024 <= port <= 65535:
                continue
            if count >= 8:
                continue
            count += 1
            line = " ".join(parts[:8])
        if line.startswith("c=IN "):
            line = "c=IN IP4 0.0.0.0"
        lines.append(line)
    if not count or media != 1:
        raise ValueError("no public data path")
    return "\r\n".join(lines) + "\r\n"


async def direct(reader, writer, path, password, offer):
    offer = public_sdp(offer)
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[
        RTCIceServer(urls="stun:stun.l.google.com:19302")]))
    channel = pc.createDataChannel("desktop", ordered=True, negotiated=True, id=0)
    queue = asyncio.Queue(maxsize=128)
    ended = asyncio.Event()
    tasks = []
    desktop = None

    @channel.on("message")
    def message(data):
        if ended.is_set():
            return
        if queue.full() or len(data) > 65536:
            ended.set()
            return
        queue.put_nowait(data)

    @channel.on("close")
    def closed():
        ended.set()

    @pc.on("connectionstatechange")
    def connection():
        if pc.connectionState in ("failed", "closed"):
            ended.set()

    async def grant():
        # The manager revokes by closing this exact connection, including on
        # takeover, logout, or a new WSS session. Bound a silent partition.
        while await asyncio.wait_for(reader.readexactly(1), 10) == b"+":
            pass

    async def serve():
        nonlocal desktop
        await pc.setRemoteDescription(RTCSessionDescription(sdp=offer, type="offer"))
        # Let the viewer initiate DTLS after it nominates the candidate pair.
        # An active answer stalled at DTLS on the production Chrome/HK path.
        answer = await pc.createAnswer()
        await pc.setLocalDescription(RTCSessionDescription(
            sdp=answer.sdp.replace("a=setup:active", "a=setup:passive"), type="answer"))
        writer.write(frame({"ok": True, "answer": public_sdp(pc.localDescription.sdp)}))
        await writer.drain()
        if await asyncio.wait_for(queue.get(), 7) != "ready":
            return
        source, desktop = await asyncio.open_unix_connection(path)
        await asyncio.wait_for(authenticate_desktop(source, desktop, password), 4)
        if ended.is_set() or reader.at_eof():
            return
        writer.write(frame({"ok": True}))
        await writer.drain()
        channel.send(b"RFB 003.008\n")
        if await asyncio.wait_for(queue.get(), 5) != b"RFB 003.008\n":
            return
        channel.send(b"\x01\x01")
        if await asyncio.wait_for(queue.get(), 5) != b"\x01":
            return
        channel.send(bytes(4))

        async def send_screen():
            while not ended.is_set():
                while channel.bufferedAmount > 262144:
                    await asyncio.sleep(.008)
                buf = await source.read(16384)
                if not buf:
                    return
                channel.send(buf)

        async def send_input():
            while not ended.is_set():
                data = await queue.get()
                if not isinstance(data, bytes) or reader.at_eof() or ended.is_set():
                    return
                desktop.write(data)
                await desktop.drain()

        pair = [asyncio.create_task(f()) for f in (send_screen, send_input)]
        try:
            await asyncio.wait(pair, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in pair:
                t.cancel()
            await asyncio.gather(*pair, return_exceptions=True)

    try:
        tasks = [asyncio.create_task(coro) for coro in (serve(), grant(), ended.wait())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        ended.set()
        if desktop:
            desktop.transport.abort()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        await pc.close()
