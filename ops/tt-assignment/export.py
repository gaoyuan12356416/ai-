"""Run in the deployed TT promotion environment. Publish only a complete selection snapshot."""
import argparse
from collections import defaultdict
from contextlib import closing
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

import requests
from features.tt_promotion.channels import public_accounts
from features.tt_promotion.profiles import profiles_for_accounts
from features.social_analytics.warehouse_refresh import Reader, environment
from features.x_tag_revenue.tags import ALIASES
from features.x_tag_revenue.taxonomy import TAG_THEME


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


class Business:
    def __init__(self, path):
        with closing(readonly(path)) as db:
            row = db.execute("SELECT access_token FROM tt_business_api_tokens "
                             "WHERE token_key='native_growth_default' AND status=1").fetchone()
        self.session = requests.Session()
        self.session.headers.update({"Access-Token": row[0]})

    def pages(self, route, key, **params):
        page, items = 1, []
        while True:
            reply = self.session.get("https://business-api.tiktok.com/open_api/v1.3/" + route,
                                     params=dict(params, page=page, page_size=50), timeout=(4, 12))
            reply.raise_for_status()
            value = reply.json()
            if value.get("code") != 0:
                raise RuntimeError("business_api_%s_%s" % (route, value.get("code")))
            data = value["data"]
            items.extend(data[key])
            info = data.get("page_info") or {}
            if page >= int(info.get("total_page") or 1):
                if route == "bc/asset/get/" and len({str(r["asset_id"]) for r in items}) != int(info["total_number"]):
                    raise ValueError("incomplete_business_assets")
                return items
            page += 1

    def asset_labels(self, bc, active):
        labels = defaultdict(set)
        # BC sometimes omits a real account's display name on just one read.
        # Reconcile complete inventories, using only IDs still present on the last read.
        for attempt in range(3):
            try:
                rows = self.pages("bc/asset/get/", "list", bc_id=bc, asset_type="TT_ACCOUNT")
            except ValueError:
                if attempt == 2:
                    raise
                continue
            current = {str(r["asset_id"]) for r in rows}
            for row in rows:
                label = str(row.get("asset_name") or "").strip().casefold()
                if label:
                    labels[str(row["asset_id"])].add(label)
            if all(labels[aid] for aid in current if (bc, aid) in active):
                break
        by_name = defaultdict(set)
        for aid in current:
            for label in labels[aid]:
                by_name[label].add(aid)
        # Ambiguous names and mid-refresh renames cannot establish an identity.
        return {name: ids for name, ids in by_name.items() if len(ids) == 1 and len(labels[next(iter(ids))]) == 1}

    def bindings(self, active):
        matches = defaultdict(set)
        for bc in sorted({bc for bc, aid in active}):
            unique_assets = self.asset_labels(bc, active)
            if not unique_assets:
                continue
            ads = self.pages_first_advertisers(bc)
            handles = defaultdict(set)
            succeeded = False
            for advertiser in ads:
                try:
                    ids = self.pages("identity/get/", "identity_list", advertiser_id=advertiser,
                                     identity_authorized_bc_id=bc, identity_type="BC_AUTH_TT")
                except (requests.RequestException, RuntimeError):
                    continue
                succeeded = True
                for identity in ids:
                    if str(identity.get("identity_authorized_bc_id")) == bc and identity.get("username"):
                        handles[str(identity["display_name"]).strip().casefold()].add(
                            identity["username"].lstrip("@").casefold())
                if all(len(handles.get(label, ())) == 1 for label in unique_assets):
                    break
            if ads and not succeeded:
                raise RuntimeError("advertising_identity_source_unavailable")
            for label, assets in unique_assets.items():
                if len(assets) == 1 and len(handles.get(label, ())) == 1:
                    aid = next(iter(assets))
                    if (bc, aid) in active:
                        matches[next(iter(handles[label]))].add(aid)
        return {key: next(iter(ids)) for key, ids in matches.items() if len(ids) == 1}

    def pages_first_advertisers(self, bc):
        reply = self.session.get("https://business-api.tiktok.com/open_api/v1.3/bc/asset/get/",
                                 params=dict(bc_id=bc, asset_type="ADVERTISER", page=1, page_size=50),
                                 timeout=(4, 12))
        reply.raise_for_status()
        value = reply.json()
        if value.get("code") != 0:
            raise RuntimeError("bc_advertisers_unavailable")
        return [str(row["asset_id"]) for row in value["data"]["list"]][:6]


def extract(args):
    from features.tt_promotion.channels import promotion_db
    with closing(readonly(promotion_db())) as db:
        row = db.execute("SELECT account_ids_json FROM promotion_channel_directory WHERE tenant=?",
                         (args.tenant,)).fetchone()
        if row is None:
            raise ValueError("tenant_directory_missing")
        members = set(json.loads(row[0]))
        overrides = dict(db.execute("SELECT account_id,language FROM promotion_channel_setting WHERE tenant=?",
                                    (args.tenant,)))
    with closing(readonly(args.accounts)) as db:
        handles = dict(db.execute("SELECT channel_id,username FROM channel_bindings WHERE tenant=?", (args.tenant,)))
    accounts = public_accounts()
    if not accounts.get("account_source_available", True):
        raise ValueError("account_catalog_unavailable")
    base = {str(a.get("source_account_id") or a["account_id"]): a for a in accounts["items"]}
    reader = Reader(environment(args.env))
    rows = reader.query(["SELECT HEX(JSON_OBJECT('asset',asset_id,'bc',bc_id)) "
                         "FROM kunlunads_dev.ads_tiktok_account_assets WHERE status=1"], timeout=20)
    bindings = Business(args.token_db).bindings({(str(r["bc"]),str(r["asset"])) for r in rows})
    portraits = profiles_for_accounts(members, dict(tenant_key=args.tenant, user_id="tt-assignment", role="admin"))
    if portraits["meta"].get("windows", {}).get("all", {}).get("status") != "complete":
        raise RuntimeError("portrait_incomplete")
    channels, unmapped = [], []
    for cid in sorted(members):
        account = base.get(cid, {})
        handle = str(handles.get(cid) or account.get("username") or "").lstrip("@").casefold()
        asset = bindings.get(handle)
        if not asset:
            unmapped.append(cid)
            continue
        lang = overrides.get(cid) or (account.get("account_settings") or {}).get("drama_language") or "en"
        window = portraits["accounts"][cid]["windows"]["all"]
        valid = [a for a in window["audiences"] if a.get("matchable") and (a["revenue_cents"] or 0)>0]
        top = max((a["revenue_cents"] for a in valid), default=0)
        branches = {a["key"]: {t["key"]:t["share_bp"] for t in a["children"]
                              if t.get("matchable") and (t["share_bp"] or 0)>0}
                    for a in valid if a["revenue_cents"] == top}
        channels.append(dict(channel=cid, asset_id=asset, language=norm(lang), cents=window["revenue_cents"],
                             branches=branches))
    if len({v["asset_id"] for v in channels}) != len(channels):
        raise RuntimeError("duplicate_channel_asset_binding")
    # Use the income snapshot for warm topics, and independently verify the catalog language.
    income = json.loads(Path(args.portraits, "current.json").read_bytes())
    if income["meta"]["version"] != portraits["meta"]["version"]:
        raise RuntimeError("portrait_version_changed")
    warm = {}
    titles = list(income["classifications"])
    for offset in range(0,len(titles),100):
        batch = titles[offset:offset + 100]
        values = ",".join("0x"+c.encode().hex() for c in batch)
        langs = defaultdict(set)
        for r in reader.query(["SELECT DISTINCT HEX(JSON_OBJECT('cid',content_id,'lang',language)) "
                               "FROM kunlunads_dev.ads_drama_info FORCE INDEX(ac) WHERE app_id=1479 "
                               "AND content_id IN (" + values + ")"], timeout=30):
            langs[r["cid"]].add(norm(r["lang"]))
        for cid in batch:
            if len(langs[cid]) != 1:
                warm[cid] = ["","",[]]
                continue
            lang = next(iter(langs[cid]))
            p = next((p for l,p in income["classifications"][cid].items() if norm(l)==lang),{})
            warm[cid] = [lang,p.get("audience",""),p.get("themes",[])]
    directions = defaultdict(list)
    with closing(readonly(args.audience)) as db:
        for cid,langs,aud in db.execute("SELECT content_id,languages_json,audience FROM drama_audience "
                                        "WHERE app_id=1479 AND status='matched'"):
            directions[aud,tuple(sorted(norm(l) for l in json.loads(langs)))].append(cid)
    return dict(format=1, portrait=portraits["meta"]["version"], channels=channels, unmapped=unmapped,
                warm=warm, directions=[[a,l,ids] for (a,l),ids in directions.items()],
                aliases=ALIASES, themes=TAG_THEME)


def norm(value):
    key = str(value or "").strip().lower().replace("_","-")
    return {"jp":"ja","pt":"pt-br"}.get(key,key)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tenant", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--accounts",default="/mnt/data-disk/tt-accounts/state/accounts.sqlite3")
    p.add_argument("--portraits",default="/mnt/data-disk/tt-promotion/profiles")
    p.add_argument("--env",default="/root/drama_material_service/.env")
    p.add_argument("--audience",default="/mnt/data-disk/drama-audience/catalog.sqlite3")
    p.add_argument("--token-db",default="/root/codex_test/tt_business_api_tokens.sqlite3")
    args = p.parse_args()
    data = extract(args)
    raw = json.dumps(data,ensure_ascii=False,separators=(",",":")).encode()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    packed = gzip.compress(raw,compresslevel=3,mtime=0)
    for path, value in [(args.output, packed), (args.output.with_suffix(".sha256"), hashlib.sha256(packed).hexdigest().encode())]:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            f.write(value); f.flush(); os.fsync(f.fileno())
        os.replace(f.name,path)
    print(json.dumps(dict(portrait=data["portrait"], channels=len(data["channels"]),
                          unmapped=data["unmapped"], warm=len(data["warm"]), sha256=hashlib.sha256(raw).hexdigest())))


if __name__ == "__main__":
    main()
