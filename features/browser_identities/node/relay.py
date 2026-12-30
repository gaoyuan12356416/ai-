"""Fixed-destination HTTP proxy connector. No TCP listener, DNS or direct fallback for Chrome."""
import asyncio
import base64
import ipaddress
import json
import socket
import os
import ssl
from pathlib import Path
from urllib.parse import urlsplit

UNAVAILABLE = b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"


def check_target(method, target):
    """Reject local destinations before forwarding. The enrolled endpoint must
    also reject private rebinding results and destinations in its own VPC."""
    if any(byte <= 32 or byte >= 127 for byte in target) or b"\\" in target:
        raise ValueError("invalid proxy destination")
    url = urlsplit((b"//" if method == b"CONNECT" else b"") + target)
    if not url.hostname or url.username is not None:
        raise ValueError("invalid proxy destination")
    if method == b"CONNECT" and (not url.port or url.path or url.query or url.fragment):
        raise ValueError("invalid tunnel target")
    host = url.hostname.decode("ascii").lower().rstrip(".")
    if not host or "%" in host or host in ("localhost", "metadata.tencentyun.com") or host.endswith(
            (".localhost", ".local", ".internal")):
        raise ValueError("local destination")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            address = ipaddress.ip_address(socket.inet_aton(host))
        except OSError:
            return
    if not address.is_global or address.is_multicast:
        raise ValueError("non-public address")


def upstream_headers(headers: bytes, credentials: bytes) -> bytes:
    """Drop client-supplied proxy credentials. Authenticate only to the enrolled proxy."""
    first, *fields = headers[:-4].split(b"\r\n")
    method, target, version = first.split(b" ")
    if version not in (b"HTTP/1.0", b"HTTP/1.1") or not target:
        raise ValueError("invalid proxy request")
    if method != b"CONNECT" and not target.lower().startswith((b"http://", b"ws://")):
        raise ValueError("only forward proxy requests are supported")
    check_target(method, target)
    filtered = [first]
    for field in fields:
        name, sep, _ = field.partition(b":")
        if not sep or not name or any(c < 33 or c >= 127 for c in name):
            raise ValueError("invalid header")
        if name.lower() in (b"proxy-authorization", b"proxy-connection"):
            continue
        if method != b"CONNECT" and name.lower() == b"connection":
            continue
        filtered.append(field)
    if credentials:
        filtered.append(b"Proxy-Authorization: Basic " + base64.b64encode(credentials))
    if method != b"CONNECT":
        filtered.extend((b"Connection: close", b"Proxy-Connection: close"))
    return b"\r\n".join(filtered) + b"\r\n\r\n"


async def pump(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def forward(src, client, proxy, credentials, tls, *, headers=None):
    dest = None
    tasks = []
    try:
        if headers is None:
            headers = await asyncio.wait_for(src.readuntil(b"\r\n\r\n"), timeout=20)
        outbound = upstream_headers(headers, credentials)
        response, dest = await asyncio.wait_for(
            asyncio.open_connection(proxy["host"], proxy["port"], ssl=tls), timeout=15)
        dest.write(outbound)
        await dest.drain()
        up = asyncio.create_task(pump(src, dest))
        down = asyncio.create_task(pump(response, client))
        tasks = [up, down]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if down not in done and not up.exception() and dest.can_write_eof():
            await asyncio.wait_for(down, timeout=30)
    except (ValueError, OSError, EOFError, asyncio.LimitOverrunError):
        if dest is None:
            client.write(UNAVAILABLE)
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if dest:
            dest.close()
        client.close()


async def serve():
    os.umask(0o077)
    proxy = json.loads(Path("/config/relay.json").read_text())
    credentials = b""
    if proxy.get("username"):
        credentials = (proxy["username"] + ":" + proxy["password"]).encode("utf-8")
    tls = ssl.create_default_context() if proxy["protocol"] == "https" else None
    server = await asyncio.start_unix_server(
        lambda reader, writer: forward(reader, writer, proxy, credentials, tls),
        path="/egress/proxy.sock",
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve())
