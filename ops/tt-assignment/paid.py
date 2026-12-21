"""Read paid outcomes separately from organic income. No recommendation counts as a conversion."""

from collections import Counter, defaultdict
from decimal import Decimal

SOURCE = "published_ad_v1"
REFRESH = 3600
MAX_AGE = 6 * 3600


def batch(reader, sql, values, size=300):
    values = sorted(set(str(i) for i in values))
    if not values:
        return []
    if not all(s.isascii() and s.isdecimal() for s in values):
        raise ValueError("non_numeric_source_id")
    statements = [sql.replace("{ids}", ",".join(values[i : i + size])) for i in range(0, len(values), size)]
    return reader.query(statements, timeout=40)


def source_rows(reader, channels, resolve, audit):
    # A queue gives title provenance only. Even two ads in it may use different identities.
    eligible = {c["asset_id"]: c for c in channels}
    languages = {c["language"] for c in channels}
    queues = reader.query(
        [
            """SELECT HEX(JSON_OBJECT('q',id,'src',source_ids,'created',UNIX_TIMESTAMP(created_at)))
        FROM kunlunads_dev.tiktok_publish_template_queue FORCE INDEX(idx_created_at)
        WHERE product='1479' AND status=4 AND created_at>=UTC_DATE()-INTERVAL 6 DAY
        ORDER BY created_at DESC LIMIT 20001"""
        ],
        timeout=25,
    )
    if len(queues) >= 20001:
        raise ValueError("paid_queue_limit")
    targets = {}
    for q in queues:
        sources = {s.strip() for s in (q["src"] or "").split(",")}
        if q["created"] and all(s.isascii() and s.isdecimal() for s in sources):
            targets[str(q["q"])] = q["created"], sources
    sources = {s for _, ids in targets.values() for s in ids}
    materials = batch(
        reader,
        """SELECT HEX(JSON_OBJECT('id',s.id,'cid',m.data_source_id,'lang',m.language))
        FROM kunlunads_dev.ads_source s FORCE INDEX(PRIMARY)
        JOIN kunlunads_dev.ads_custom_source m FORCE INDEX(PRIMARY) ON m.id=CAST(s.source_id AS UNSIGNED)
        WHERE s.id IN ({ids}) AND s.source_type=3 AND CAST(m.id AS BINARY)=BINARY s.source_id
        AND m.data_source=6 AND m.product='Dramawave' AND m.data_source_id<>''""",
        sources,
    )
    index = {str(s["id"]): (s["cid"], s["lang"]) for s in materials}
    accepted = {}
    for q, (created, ids) in targets.items():
        titles = {index.get(s) for s in ids}
        if len(titles) == 1 and None not in titles:
            cid, lang = next(iter(titles))
            if lang in languages:
                accepted[q] = (created, cid, lang)
    ads = batch(
        reader,
        """SELECT HEX(JSON_OBJECT('q',publish_queue_id,'aid',ad_id,'acc',ad_account_id,
            'campaign',campaign_id,'source',source_id))
        FROM kunlunads_dev.ads_tiktok_auto_created_data FORCE INDEX(idx_queue_id)
        WHERE publish_queue_id IN ({ids}) AND product_id=1479 AND is_copy=0 AND ad_id<>''""",
        accepted,
    )
    matches = defaultdict(set)
    for row in ads:
        q, ad = str(row["q"]), str(row["aid"])
        if q in accepted and ad.isascii() and ad.isdecimal() and int(ad) > 0:
            key = (ad, str(row["acc"]), str(row["campaign"]))
            matches[key].add(accepted[q] if str(row["source"]) in targets[q][1] else None)
    known = {k: next(iter(v)) for k, v in matches.items() if len(v) == 1 and None not in v}
    results = batch(
        reader,
        """SELECT HEX(JSON_OBJECT('aid',ad_id,'acc',advertiser_id,'campaign',campaign_id,
            'spend',SUM(stat_cost),'pay',SUM(COALESCE(purchase_value,0)+COALESCE(ad_impression_value,0))))
        FROM kunlunads_dev.ads_tiktok_insights FORCE INDEX(acs)
        WHERE ad_id IN ({ids}) AND category=2 AND product='Dramawave'
        AND start_date BETWEEN UTC_DATE()-INTERVAL 6 DAY AND UTC_DATE()
        GROUP BY ad_id,advertiser_id,campaign_id""",
        {k[0] for k in known},
    )
    spending = {}
    for r in results:
        key = str(r["aid"]), str(r["acc"]), str(r["campaign"])
        if key in known and r["spend"] and r["spend"] > 0:
            spending[key] = r
    audit["spending"] = len(spending)
    actual = resolve(spending.keys(), audit)
    facts = defaultdict(Counter)
    for key, r in spending.items():
        ch = eligible.get(actual.get(key))
        if not ch:
            audit["unresolved"] += 1
            continue
        created, cid, lang = known[key]
        if created < ch["since"] or lang != ch["language"]:
            audit["outside_language_or_period"] += 1
            continue
        record = facts[ch["asset_id"], cid, lang]
        record["spend"] += int(Decimal(str(r["spend"])) * 100)
        record["value"] += max(0, int(Decimal(str(r["pay"])) * 100))
        record["ads"] += 1
        audit["attributed"] += 1
    return facts


def profiles(facts, labels):
    """Only a leading audience and its themes, with shrinkage for small paid samples."""
    income, themes, total = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    for (aid, cid, lang), values in facts.items():
        total[aid].update(values)
        item = labels.get((cid, lang), {})
        audience = item.get("audience")
        tags = set(item.get("themes", ())) - {"", "__unknown__", "unknown"}
        if (
            not audience
            or audience in ("__unknown__", "unknown")
            or not tags
            or item.get("mapping_status") in ("ambiguous_drama_info", "missing_drama_info")
            or not values["value"]
        ):
            continue
        share = values["value"] / len(tags)
        income[aid][audience] += values["value"]
        for tag in tags:
            themes[aid, audience][tag] += share
    out = {}
    for aid, values in total.items():
        paid = {}
        value, spend = values["value"], values["spend"]
        confidence = value / (value + 500) * min(1, value / max(1, spend))
        for a, amount in income[aid].items():
            if amount == max(income[aid].values()):
                points = {t: round(10000 * confidence * n / amount) for t, n in themes[aid, a].items()}
                if any(points.values()):
                    paid[a] = {t: p for t, p in points.items() if p}
        out[aid] = dict(paid=paid, paid_spend=spend, paid_ads=values["ads"])
    return out


def enrich(reader, channels, resolve, previous, now):
    # Keep only evidence from the same verified identity and language.
    if previous.get("paid_source") != SOURCE:
        previous = {}
    prior = {c["asset_id"]: c for c in previous.get("channels", [])}
    last = previous.get("paid_at", 0)
    refresh = not last or now - last >= REFRESH
    if refresh:
        try:
            from features.tt_promotion.profiles import _catalog_labels

            audit = Counter()
            facts = source_rows(reader, channels, resolve, audit)
            titles = sorted({cid for (_, cid, _), v in facts.items() if v["value"]})
            tags = _catalog_labels(reader, titles) if titles else {}
            current = profiles(facts, tags)
        except Exception as exc:
            print("tt_paid_refresh_failed", type(exc).__name__, flush=True)
        else:
            for c in channels:
                c.update(current.get(c["asset_id"], {}))
            print("tt_paid_updated", len(current), "ads", sum(v["ads"] for v in facts.values()), flush=True)
            return now, dict(audit)
    if 0 <= now - last <= MAX_AGE:
        for c in channels:
            old = prior.get(c["asset_id"], {})
            if (
                c["bc_id"] == old.get("bc_id")
                and c["proof"] == old.get("proof")
                and c["language"] == old.get("language")
                and c["channel"] == old.get("channel")
                and c["since"] == old.get("since")
            ):
                c.update({k: old[k] for k in ("paid", "paid_ads", "paid_spend") if k in old})
        return last, previous.get("paid_audit", {})
    return 0, {}
