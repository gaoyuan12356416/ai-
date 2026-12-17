"""Run from the real publisher with an isolated bearer; compare every result to a frozen oracle."""
import argparse
import asyncio
import base64
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import random
import time
from urllib.parse import urlsplit
import uuid
import zlib

ROUTE="/api/integrations/v2/drama-tiktok-account-assignments"


async def run(args):
    u=urlsplit(args.origin)
    if u.hostname!="10.89.0.125" or u.port!=8944:
        raise ValueError("qa target")
    token=args.token_file.read_text().strip()
    async def http(method,path,payload=None):
        rd,wr=await asyncio.open_connection(u.hostname,u.port)
        try:
            body=json.dumps(payload).encode() if payload is not None else b""
            headers=(method+" "+path+" HTTP/1.1\r\nHost: "+u.hostname+"\r\nAuthorization: Bearer "+token+
                     "\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "+str(len(body))+"\r\n\r\n")
            wr.write(headers.encode()+body)
            await wr.drain()
            head=await rd.readuntil(b"\r\n\r\n")
            lines=head.decode().split("\r\n")
            size=int(next(l.split(":",1)[1] for l in lines if l.lower().startswith("content-length:")))
            return int(lines[0].split()[1]),json.loads((await rd.readexactly(size)).decode())
        finally:
            wr.close()
    inputs=json.loads(args.inputs.read_text())
    code,before=await http("GET","/qa/status")
    assert code==200 and before["mode"]=="tt_assignment_qa" and before["version"]==inputs["version"]
    trace=json.loads(Path(__file__).with_name("qa_trace.json").read_text())["profiles"][args.profile]
    raw=zlib.decompress(base64.b64decode(trace["rows_z"]))
    assert hashlib.sha256(raw).hexdigest()==trace["sha256"]
    events=json.loads(raw.decode())
    oracle=inputs["answers"]
    choices=list(sorted(oracle))
    rng=random.Random(31 if args.profile=="burst" else 123)
    run_id="ttqa-"+uuid.uuid4().hex
    jobs=[(sec,[rng.choice(choices) for _ in range(size)]) for sec,size,_,_,_ in events]
    timings=[]; errors=Counter(); stages=Counter(); statuses=Counter(); hashes={}
    async def one(index,scheduled,ids):
        try:
            external=run_id+"-"+str(index)
            status,res=await asyncio.wait_for(http("POST",ROUTE,dict(external_task_id=external,drama_ids=ids,include_details=True)),50)
            timings.append(time.monotonic()-scheduled)
            statuses[status]+=1
            if status!=200:
                raise ValueError("http_"+str(status))
            rows=res["results"]; task=res["task_id"]
            if not task.startswith("tt_") or task in hashes or [r["drama_id"] for r in rows]!=ids:
                raise ValueError("receipt_or_order")
            for row in rows:
                stage,pool,trial_pool=oracle[row["drama_id"]]
                observed=row["stage"]
                if observed=="trial" and trial_pool:
                    stage,pool="trial",trial_pool
                elif observed!=stage and not (observed=="unknown_language" and stage=="no_language"):
                    raise ValueError("wrong_stage")
                value=row["asset_id"]
                if pool:
                    if value not in pool:
                        raise ValueError("incorrect_"+stage+"_"+row["drama_id"])
                elif value is not None:
                    raise ValueError("unexpected_asset")
                if row["bc_id"] != (inputs["bc_by_asset"][value] if value is not None else None):
                    raise ValueError("incorrect_bc_id")
                stages[stage]+=1
            minimal=[dict(drama_id=r["drama_id"],asset_id=r["asset_id"],bc_id=r["bc_id"]) for r in rows]
            msg=json.dumps([external,task,minimal],sort_keys=True,separators=(",",":")).encode()
            hashes[task]=hashlib.sha256(msg).hexdigest()
        except Exception as exc:
            errors[str(exc)[:90] if isinstance(exc,ValueError) else type(exc).__name__]+=1
    start=time.monotonic()
    tasks=[]
    for i,(sec,ids) in enumerate(jobs):
        planned=start+sec/args.speed
        if planned>time.monotonic():
            await asyncio.sleep(planned-time.monotonic())
        tasks.append(asyncio.ensure_future(one(i,planned,ids)))
    await asyncio.gather(*tasks)
    elapsed=time.monotonic()-start
    code,after=await http("GET","/qa/status")
    ranks=sorted(timings)
    def q(p):
        return round(1000*ranks[max(0,math.ceil(len(ranks)*p)-1)],3) if ranks else None
    limits=(1470,1880) if args.profile=="burst" else (400,530)
    ok=(not errors and statuses[200]==len(jobs)==len(hashes)==after["receipts"]-before["receipts"]
        and after["version"]==before["version"] and sum(stages.values())==trace["items"]
        and q(.95)<=limits[0] and q(.99)<=limits[1])
    return dict(ok=ok,profile=args.profile,origin=u.hostname,run_id=run_id,version=before["version"],
                attempted=len(jobs),items=trace["items"],verified=sum(stages.values()),http_status=dict(statuses),
                errors=dict(errors),stages=dict(stages),p50_ms=q(.5),p95_ms=q(.95),p99_ms=q(.99),max_ms=q(1),
                elapsed_s=round(elapsed,3),receipts=len(hashes),cold_titles=inputs["cold_count"],
                receipt_digest=hashlib.sha256("".join(sorted(hashes.values())).encode()).hexdigest())


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for k in ("origin","profile"):p.add_argument("--"+k,required=True)
    for k in ("inputs","output","token-file"):p.add_argument("--"+k,type=Path,required=True)
    p.add_argument("--speed",type=float,default=1)
    p.add_argument("--drain-timeout",type=float)
    args=p.parse_args()
    result=asyncio.get_event_loop().run_until_complete(run(args))
    args.output.write_text(json.dumps(result))
    raise SystemExit(0 if result["ok"] else 2)
