"""Backed by the edited file's actual decoded timeline and the matching intake receipt."""
import argparse
from collections import Counter
from datetime import datetime
from common import ROOT, APP, COS, EDITOR, require, sha, setup
from cut_report import slots
from director import verdict
import material_duration as store


def proof(slot):
    qa, req = slot['qa'], slot['req']
    require(verdict(qa, slot['mark']), 'review mismatch')
    require(req['url'].startswith(COS) and req['url'].endswith('/' + req['name'])
            and req['content_sign'] == sha('mobo-social-creative-v1|' + str(req['content_id']) + '|' + qa['sha'])
            and str(req['user_id']) == str(EDITOR) and str(req['initiator']) == str(EDITOR)
            and str(slot.get('receipt') or '').isdigit()
            and str(slot.get('material') or '').isdigit(), 'intake identity')
    return dict(sha=qa["sha"], receipt=slot['receipt'])


def record(slot):
    return store.remember(slot['material'], slot['req']['url'], slot['qa']['duration'], **proof(slot))


def resolve(slot, official):
    if not store.missing(official):
        value = store.number(official)
        require(value is not None, "invalid official duration")
        source = "catalog"
    elif not slot.get("mark"):
        return None, "pending"
    else:
        value = store.lookup(slot["material"], slot["req"]["url"], **proof(slot))
        if not value:
            return None, "pending"
        source = "edit_qa"
    require(abs(value - slot["qa"]["duration"]) <= (1.1 if source == "catalog" else 0.001),
            "duration mismatch")
    return value, source


def check(day, seed=False):
    # No URL fetch or third-party write. Never give the worker unbound local numbers.
    seq = [s for s in slots(ROOT/'days'/day) if s.get("material") and s.get("receipt")
           and s['state'] in ('verified','waiting_duration')]
    ids = [str(s['material']) for s in seq]
    receipts = [str(s['receipt']) for s in seq]
    require(0 < len(ids) == len(set(ids)) == len(set(receipts)) <= 50
            and all(i.isascii() and i.isdigit() for i in ids + receipts), 'identity')
    rt = setup()
    query = """SELECT JSON_ARRAY(s.id,s.content_sign,s.url,s.name,s.remark,s.video_duration,s.user_id,
      s.initiator,s.product,s.data_source_id,s.language,a.id)
      FROM DB.ads_custom_source s JOIN DB.ads_source a ON a.source_id=s.id AND a.source_type=3
      WHERE s.data_source=6 AND s.type=2 AND s.is_delete=0 AND s.id IN (""" + ','.join(ids) + (
        ') AND a.id IN (' + ','.join(receipts) + ')')
    rs = rt.q(query)
    rows = {str(row[0]):row[1:] for row in rs}
    require(len(rows)==len(rs)==len(seq), 'missing bound receipt')
    for s in seq:
        proof(s)
        sign,url,name,remark,official,uid,owner,product,sid,lang,receipt = rows[str(s["material"])]
        req = s["req"]
        require((sign,url,name,remark,lang)==tuple(req[k] for k in
                 ("content_sign","url","name","remark","language"))
                and (str(uid),str(owner),product,str(sid),str(receipt))==
                (str(EDITOR),str(EDITOR),APP,str(req["content_id"]),str(s["receipt"])), 'catalog changed')
        if not store.missing(official):
            resolve(s, official)
    stats=Counter()
    for s in seq:
        if seed:
            require(record(s), "record conflict or unavailable")
        official = rows[str(s['material'])][4]
        duration,origin=resolve(s,official)
        stats[origin]+=1
        shadow,_=resolve(s,0)
        stats['stored']+=int(bool(shadow))
    print(day,dict(stats))


if __name__ == "__main__":
    args=argparse.ArgumentParser()
    args.add_argument('date')
    args.add_argument('--seed',action='store_true')
    opt=args.parse_args()
    require(datetime.strptime(opt.date,'%Y%m%d').strftime('%Y%m%d')==opt.date,'date')
    check(opt.date,opt.seed)
