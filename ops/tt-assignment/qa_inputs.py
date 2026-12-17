"""Construct the independent answer key from the TT catalog and source classifications."""
import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import random
from features.social_analytics.warehouse_refresh import Reader, environment
from features.tt_promotion.profiles import _catalog_labels
from features.x_tag_revenue.core import language


def candidates(lang,aud,themes,channels):
    lanes = [v for v in channels if lang and v["language"]==lang]
    if not lanes:
        return ["no_language",[],[]]
    scores = {}
    for v in lanes:
        shares=v["branches"].get(aud,{})
        points=sum(value for key,value in shares.items() if key in themes)
        paid = sum(n for t,n in v.get("paid",{}).get(aud,{}).items() if t in themes)
        cents=max(0,v["cents"])
        points=max(points*(cents+50)/(cents+500),paid)
        if points:
            scores[v["asset_id"]]=points
    empties=sorted(v["asset_id"] for v in lanes if not v["branches"] and not v.get("paid"))
    if scores:
        best=sorted(k for k,v in scores.items() if v+1e-8>=.85*max(scores.values()))
        thin=[v["asset_id"] for v in lanes if v["asset_id"] in scores and v["asset_id"] not in best
              and max(v["cents"],v.get("paid_spend",0))<500]
        return ["profile",best,sorted(empties+thin)]
    if empties:
        return ["empty_profile",empties,[]]
    lowest=min(v["cents"] for v in lanes)
    return ["lowest_income",sorted(v["asset_id"] for v in lanes if v["cents"]==lowest),[]]


def main():
    p=argparse.ArgumentParser()
    p.add_argument("snapshot",type=Path)
    p.add_argument("out",type=Path)
    args=p.parse_args()
    raw=args.snapshot.read_bytes()
    snap=json.loads(gzip.decompress(raw))
    rng=random.Random(20261210)
    reader=Reader(environment("/root/drama_material_service/.env"))
    # Recent IDs include previously unseen ads catalog titles independently of TT income.
    recent=reader.query(["SELECT HEX(JSON_OBJECT('id',content_id)) FROM kunlunads_dev.ads_drama_info "
                         "FORCE INDEX(PRIMARY) WHERE app_id=1479 ORDER BY id DESC LIMIT 4000"],timeout=30)
    cold=set(r["id"] for r in recent if r["id"]) - snap["warm"].keys()
    ids=sorted(snap["warm"])
    rng.shuffle(ids)
    ids=ids[:250]+rng.sample(sorted(cold),min(len(cold),80))
    tags=_catalog_labels(reader,ids)
    lanes=defaultdict(set)
    for start in range(0,len(ids),80):
        values=",".join("0x"+cid.encode().hex() for cid in ids[start:start+80])
        for r in reader.query(["SELECT DISTINCT HEX(JSON_OBJECT('id',content_id,'l',language)) FROM "
                               "kunlunads_dev.ads_drama_info FORCE INDEX(ac) WHERE app_id=1479 AND content_id "
                               "IN ("+values+")"],timeout=30):
            lanes[r["id"]].add(language(r["l"]))
    key={}
    for cid in ids:
        lang=next(iter(lanes[cid])) if len(lanes[cid])==1 else ""
        p=tags.get((cid,lang),{})
        key[cid]=candidates(lang,p.get("audience"),p.get("themes",[]),snap["channels"])
    if not any(v[0]=="profile" for v in key.values()):
        raise ValueError("positive controls missing")
    args.out.write_text(json.dumps(dict(version=hashlib.sha256(raw).hexdigest(),answers=key,
                                        bc_by_asset={c["asset_id"]:c["bc_id"] for c in snap["channels"]},
                                        cold_count=len(set(ids)-snap["warm"].keys()))))
    from collections import Counter
    print(len(key),dict(Counter(v[0] for v in key.values())))


if __name__=="__main__":
    main()
