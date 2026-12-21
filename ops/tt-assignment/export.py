"""Run in the deployed TT promotion environment. Publish only a complete selection snapshot."""

import argparse
from collections import Counter, defaultdict
from bindings import name, reconcile, eligible_members, dramawave_assets
import paid
import published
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
            row = db.execute(
                "SELECT access_token FROM tt_business_api_tokens "
                "WHERE token_key='native_growth_default' AND status=1"
            ).fetchone()
        self.session = requests.Session()
        self.session.headers.update({"Access-Token": row[0]})

    def close(self):
        self.session.close()

    def pages(self, route, key, page_size=50, **params):
        page, items = 1, []
        while True:
            reply = self.session.get(
                "https://business-api.tiktok.com/open_api/v1.3/" + route,
                params=dict(params, page=page, page_size=page_size),
                timeout=(4, 12),
            )
            reply.raise_for_status()
            value = reply.json()
            if value.get("code") != 0:
                raise RuntimeError("business_api_%s_%s" % (route, value.get("code")))
            data = value["data"]
            items.extend(data[key])
            info = data.get("page_info") or {}
            if page >= int(info.get("total_page") or 1):
                if route == "bc/asset/get/" and len({str(r["asset_id"]) for r in items}) != int(
                    info["total_number"]
                ):
                    raise ValueError("incomplete_business_assets")
                return items
            page += 1

    def bindings(self, active, previous, now):
        found = defaultdict(list)
        issues = {}
        for bc in sorted({bc for bc, aid in active}):
            labels = defaultdict(set)
            # Names sometimes disappear on one page even with a complete list of IDs.
            for attempt in range(3):
                try:
                    rows = self.pages("bc/asset/get/", "list", bc_id=bc, asset_type="TT_ACCOUNT")
                except ValueError:
                    if attempt == 2:
                        raise
                    continue
                live = {str(r["asset_id"]): r for r in rows}
                for aid, row in live.items():
                    if name(row.get("asset_name")):
                        labels[aid].add(name(row["asset_name"]))
                if all(labels[a] for a in live if (bc, a) in active):
                    break
            if not live:
                continue
            identities = []
            observed = set()
            expected = {
                label
                for aid in live
                if (bc, aid) in active
                for label in labels[aid] or {active[bc, aid]}
                if label
            }
            ads = self.pages_first_advertisers(bc)
            succeeded = False
            for advertiser in ads:
                try:
                    batch = self.pages(
                        "identity/get/",
                        "identity_list",
                        advertiser_id=advertiser,
                        identity_authorized_bc_id=bc,
                        identity_type="BC_AUTH_TT",
                    )
                except (requests.RequestException, RuntimeError):
                    continue
                succeeded = True
                identities.extend(batch)
                observed.update(
                    name(i.get("display_name"))
                    for i in batch
                    if str(i.get("identity_authorized_bc_id")) == bc and i.get("username")
                )
                if expected <= observed:
                    break
            if ads and not succeeded:
                raise RuntimeError("advertising_identity_source_unavailable")
            matches, reasons = reconcile(bc, active, live, labels, identities, previous, now)
            issues.update(reasons)
            for user, item in matches.items():
                found[user].append(item)
        for user, items in found.items():
            if len(items) != 1:
                issues[user] = "multiple_assets"
        return {user: v[0] for user, v in found.items() if len(v) == 1}, issues

    def pages_first_advertisers(self, bc):
        reply = self.session.get(
            "https://business-api.tiktok.com/open_api/v1.3/bc/asset/get/",
            params=dict(bc_id=bc, asset_type="ADVERTISER", page=1, page_size=50),
            timeout=(4, 12),
        )
        reply.raise_for_status()
        value = reply.json()
        if value.get("code") != 0:
            raise RuntimeError("bc_advertisers_unavailable")
        return [str(row["asset_id"]) for row in value["data"]["list"]][:6]


def extract(args):
    from features.tt_promotion import backend_auth
    from features.tt_promotion.channels import promotion_db

    with closing(readonly(promotion_db())) as db:
        row = db.execute(
            "SELECT account_ids_json FROM promotion_channel_directory WHERE tenant=?", (args.tenant,)
        ).fetchone()
        if row is None:
            raise ValueError("tenant_directory_missing")
        members = set(json.loads(row[0]))
        settings = {
            cid: (lang, enabled)
            for cid, lang, enabled in db.execute(
                "SELECT account_id,language,enabled FROM promotion_channel_setting WHERE tenant=?",
                (args.tenant,),
            )
        }
    status = backend_auth.request("status", args.tenant)
    candidates, skipped = eligible_members(members, settings, status["items"])
    accounts = public_accounts()
    if not accounts.get("account_source_available", True):
        raise ValueError("account_catalog_unavailable")
    base = {str(a.get("source_account_id") or a["account_id"]): a for a in accounts["items"]}
    reader = Reader(environment(args.env))
    rows = reader.query(
        [
            "SELECT HEX(JSON_OBJECT('asset',asset_id,'bc',bc_id,'apps',app_id,'label',asset_name,"
            "'since',UNIX_TIMESTAMP(created_at))) "
            "FROM kunlunads_dev.ads_tiktok_account_assets WHERE status=1"
        ],
        timeout=20,
    )
    active = {(str(r["bc"]), str(r["asset"])): name(r["label"]) for r in rows}
    allowed = dramawave_assets(rows)
    added = {(str(r["bc"]), str(r["asset"])): r["since"] or 0 for r in rows}
    authorized = {str(r["channel_id"]): r["last_authorized_at"] for r in status["items"]}
    previous = {}
    if args.output.is_file():
        try:
            previous = json.loads(gzip.decompress(args.output.read_bytes()))
        except (ValueError, OSError, EOFError):
            print("tt_previous_snapshot_unreadable", flush=True)
    old = {c["asset_id"]: c for c in previous.get("channels", [])}
    now = int(time.time())
    with closing(Business(args.token_db)) as business:
        bindings, issues = business.bindings(active, old, now)
    portraits = profiles_for_accounts(
        members, dict(tenant_key=args.tenant, user_id="tt-assignment", role="admin")
    )
    if portraits["meta"].get("windows", {}).get("all", {}).get("status") != "complete":
        raise RuntimeError("portrait_incomplete")
    channels, by_user = [], {}
    for cid, user in candidates.items():
        account = base.get(cid, {})
        binding = bindings.get(user)
        if not binding:
            skipped[cid] = issues.get(user, "bc_identity_missing")
            continue
        pair = binding["bc_id"], binding["asset_id"]
        if pair not in allowed:
            skipped[cid] = "product_not_1479"
            continue
        lang = (
            settings.get(cid, (None, None))[0]
            or (account.get("account_settings") or {}).get("drama_language")
            or "en"
        )
        window = portraits["accounts"][cid]["windows"]["all"]
        valid = [a for a in window["audiences"] if a.get("matchable") and (a["revenue_cents"] or 0) > 0]
        top = max((a["revenue_cents"] for a in valid), default=0)
        branches = {
            a["key"]: {
                t["key"]: t["share_bp"]
                for t in a["children"]
                if t.get("matchable") and (t["share_bp"] or 0) > 0
            }
            for a in valid
            if a["revenue_cents"] == top
        }
        binding.pop("label")
        asset = binding["asset_id"]
        since = max(added[pair], authorized[cid])
        prior = old.get(asset, {})
        if binding["cached_name"] and (cid != prior.get("channel") or since > binding["verified"]):
            skipped[cid] = "reauthorization_pending_name"
            continue
        if prior.get("proof") and prior["proof"] != binding["proof"]:
            since = now
        elif prior.get("proof") == binding["proof"]:
            since = max(prior.get("since", 0), since)
        channels.append(
            dict(
                channel=cid,
                language=norm(lang),
                cents=window["revenue_cents"],
                since=since,
                branches={k: v for k, v in branches.items() if v},
                **binding,
            )
        )
        by_user[pair[0], user] = channels[-1]
    if len({v["asset_id"] for v in channels}) != len(channels):
        raise RuntimeError("duplicate_channel_asset_binding")
    # Use the income snapshot for warm topics, and independently verify the catalog language.
    income = json.loads(Path(args.portraits, "current.json").read_bytes())
    if income["meta"]["version"] != portraits["meta"]["version"]:
        raise RuntimeError("portrait_version_changed")
    warm = {}
    titles = list(income["classifications"])
    for offset in range(0, len(titles), 100):
        batch = titles[offset : offset + 100]
        values = ",".join("0x" + c.encode().hex() for c in batch)
        langs = defaultdict(set)
        for r in reader.query(
            [
                "SELECT DISTINCT HEX(JSON_OBJECT('cid',content_id,'lang',language)) "
                "FROM kunlunads_dev.ads_drama_info FORCE INDEX(ac) WHERE app_id=1479 "
                "AND content_id IN (" + values + ")"
            ],
            timeout=30,
        ):
            langs[r["cid"]].add(norm(r["lang"]))
        for cid in batch:
            if len(langs[cid]) != 1:
                warm[cid] = ["", "", []]
                continue
            lang = next(iter(langs[cid]))
            p = next((p for l, p in income["classifications"][cid].items() if norm(l) == lang), {})
            warm[cid] = [lang, p.get("audience", ""), p.get("themes", [])]
    directions = defaultdict(list)
    with closing(readonly(args.audience)) as db:
        for cid, langs, aud in db.execute(
            "SELECT content_id,languages_json,audience FROM drama_audience "
            "WHERE app_id=1479 AND status='matched'"
        ):
            directions[aud, tuple(sorted(norm(l) for l in json.loads(langs)))].append(cid)
    def resolve(keys, audit):
        return published.resolve(keys, by_user, lambda: Business(args.token_db), audit)

    paid_at, audit = paid.enrich(reader, channels, resolve, previous, now)
    return dict(
        format=1,
        portrait=portraits["meta"]["version"],
        channels=channels,
        unmapped=sorted(skipped),
        skipped=skipped,
        checked_at=now,
        paid_at=paid_at,
        paid_source=paid.SOURCE,
        paid_audit=audit,
        product_id=1479,
        warm=warm,
        directions=[[a, l, ids] for (a, l), ids in directions.items()],
        aliases=ALIASES,
        themes=TAG_THEME,
    )


def norm(value):
    key = str(value or "").strip().lower().replace("_", "-")
    return {"jp": "ja", "pt": "pt-br"}.get(key, key)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tenant", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--portraits", default="/mnt/data-disk/tt-promotion/profiles")
    p.add_argument("--env", default="/root/drama_material_service/.env")
    p.add_argument("--audience", default="/mnt/data-disk/drama-audience/catalog.sqlite3")
    p.add_argument("--token-db", default="/root/codex_test/tt_business_api_tokens.sqlite3")
    args = p.parse_args()
    data = extract(args)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    packed = gzip.compress(raw, compresslevel=3, mtime=0)
    for path, value in [
        (args.output, packed),
        (args.output.with_suffix(".sha256"), hashlib.sha256(packed).hexdigest().encode()),
    ]:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    print(
        json.dumps(
            dict(
                portrait=data["portrait"],
                channels=len(data["channels"]),
                unmapped=data["unmapped"],
                reasons=dict(Counter(data["skipped"].values())),
                cached=sum(c["cached_name"] for c in data["channels"]),
                languages=dict(Counter(c["language"] for c in data["channels"])),
                paid=sum(bool(c.get("paid")) for c in data["channels"]),
                paid_audit=data["paid_audit"],
                warm=len(data["warm"]),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )
    )


if __name__ == "__main__":
    main()
