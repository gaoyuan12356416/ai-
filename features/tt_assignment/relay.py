"""Forward only the TT assignment and QA status routes to the selected local socket."""
import asyncio
import json

SOCKET = "/data/tt-assignment/selected.sock"


async def request(method, path, authorization, body):
    reader, writer = await asyncio.open_unix_connection(SOCKET)
    try:
        writer.write(method+b" "+path+b" HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"+
                     b"Authorization: "+authorization+b"\r\nContent-Type: application/json\r\nContent-Length: "+
                     str(len(body)).encode()+b"\r\n\r\n"+body)
        await writer.drain()
        header = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")
        status = int(header[0].split()[1])
        length = next(int(line.split(b":",1)[1]) for line in header if line.lower().startswith(b"content-length:"))
        if not 0 <= length <= 256*1024:
            raise ValueError("tt_response_length")
        return status,json.loads(await reader.readexactly(length))
    finally:
        writer.close()
        await writer.wait_closed()
