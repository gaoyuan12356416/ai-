"""Isolated same-code TT endpoint for a publisher replay."""
import argparse
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from features.fb_page_assignment_v2.server import Endpoint, Sources
from features.tt_assignment.service import Service


async def main(args):
    service = Service(args.root,args.snapshot)
    def diagnostics():
        with closing(sqlite3.connect(service.db)) as db:
            n = db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
        return dict(mode="tt_assignment_qa",version=service.current.version if service.current else None,receipts=n)
    ep = Endpoint(None,(args.root/"qa-bearer").read_text().strip(),Sources(args.sources,args.bind),
                  diagnostics=diagnostics,tt=service)
    async with await asyncio.start_server(ep.serve,args.bind,args.port,backlog=2048):
        await asyncio.Event().wait()


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--snapshot",type=Path,required=True)
    p.add_argument("--sources",default="/data/fb-page-assignment-v2/config/publishers.json")
    p.add_argument("--bind",default="10.89.0.125")
    p.add_argument("--port",type=int,default=8945)
    asyncio.run(main(p.parse_args()))
