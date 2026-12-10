"""Run the TT worker behind the private V2 ingress; each instance owns its ledger."""
import argparse
import asyncio
import os
from pathlib import Path
import signal
import sqlite3
from contextlib import closing

from features.fb_page_assignment_v2.server import Endpoint
from .service import Service


class Local:
    def allows(self, peer):
        return peer=="127.0.0.1"


async def serve(args):
    mode = "qa" if args.qa else "production"
    app = Service(args.root,args.snapshot)
    if not app.current:
        raise RuntimeError("tt_snapshot_not_ready")

    def diagnostics():
        with closing(sqlite3.connect(app.db)) as db:
            n = db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
        return dict(mode="tt_assignment_qa",version=app.current.version,receipts=n)

    token = (args.root/"qa-bearer").read_text().strip() if args.qa else os.environ["FB_PAGE_ASSIGNMENT_API_TOKEN"]
    endpoint = Endpoint(None,token,Local(),diagnostics=diagnostics if args.qa else None,tt=app)
    end = asyncio.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig,end.set)
    args.socket.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    # systemd owns a single instance for each socket name.
    if args.socket.is_socket():
        args.socket.unlink()
    async with await asyncio.start_unix_server(endpoint.serve,str(args.socket),backlog=2048):
        args.socket.chmod(0o600)
        print("ready",mode,app.current.version,flush=True)
        await end.wait()
        endpoint.stopping=True
    if endpoint.clients:
        await asyncio.gather(*tuple(endpoint.clients),return_exceptions=True)
    await asyncio.to_thread(app.close)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--snapshot",type=Path,required=True)
    p.add_argument("--socket",type=Path,required=True)
    p.add_argument("--qa",action="store_true")
    asyncio.run(serve(p.parse_args()))
