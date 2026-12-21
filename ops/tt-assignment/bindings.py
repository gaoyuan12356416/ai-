"""Map only a current, unique username to a current advertising asset in its own BC."""

from collections import Counter, defaultdict
import hashlib

NAME_GRACE = 6 * 3600


def dramawave_assets(rows):
    # An asset's product list belongs to this exact BC binding. Never match a substring.
    return {
        (str(row["bc"]), str(row["asset"]))
        for row in rows
        if "1479" in {part.strip() for part in str(row.get("apps") or "").split(",")}
    }


def name(value):
    return str(value or "").strip().casefold()


def handle(value):
    return name(value).lstrip("@")


def proof(bc, asset, username, label):
    return hashlib.sha256("\0".join([bc, asset, username, label]).encode()).hexdigest()


def reconcile(bc, active, live, labels, identities, previous, now):
    """Missing display text alone is recoverable. Conflicting evidence always wins."""
    by_label = defaultdict(set)
    by_handle = defaultdict(set)
    for i in identities:
        if str(i.get("identity_authorized_bc_id")) != bc:
            continue
        label = name(i.get("display_name"))
        username = handle(i.get("username"))
        if username and label:
            by_label[label].add(username)
            by_handle[username].add((label, i.get("available_status") == "AVAILABLE"))
    assets = defaultdict(set)
    for aid in live:
        for label in labels.get(aid) or {active.get((bc, aid), "")}:
            if label:
                assets[label].add(aid)
    matches = {}
    issues = {}
    for username, pairs in by_handle.items():
        if len(pairs) != 1:
            issues[username] = "identity_conflict"
            continue
        label, available = next(iter(pairs))
        if not available:
            issues[username] = "identity_unavailable"
            continue
        if len(by_label[label]) != 1 or len(assets[label]) > 1:
            issues[username] = "ambiguous_label"
            continue
        if not assets[label]:
            issues[username] = "asset_missing"
            continue
        aid = next(iter(assets[label]))
        if live[aid].get("ad_creation_eligible") is False:
            issues[username] = "bc_ad_ineligible"
            continue
        if (bc, aid) not in active:
            issues[username] = "asset_inactive"
            continue
        present = labels.get(aid, set())
        direct = handle(live[aid].get("tt_asset_handle"))
        if (direct and direct != username) or (present and present != {label}):
            issues[username] = "identity_changed"
            continue
        signature = proof(bc, aid, username, label)
        verified = now
        if not present:
            prior = previous.get(aid, {})
            verified = prior.get("verified", 0)
            if prior.get("proof") != signature or not 0 <= now - verified <= NAME_GRACE:
                issues[username] = "pending_name"
                continue
        matches[username] = dict(
            asset_id=aid, bc_id=bc, proof=signature, verified=verified, cached_name=not bool(present), label=label
        )
    return matches, issues


def eligible_members(members, settings, status):
    bindings = {str(r["channel_id"]): r for r in status}
    names = Counter(handle(r.get("username")) for r in status)
    valid, skipped = {}, {}
    for cid in sorted(members):
        row = bindings.get(cid, {})
        user = handle(row.get("username"))
        if settings.get(cid, (None, None))[1] == 0:
            skipped[cid] = "disabled"
        elif not row.get("backend_authorized") or not user:
            skipped[cid] = "backend_unavailable"
        elif names[user] != 1:
            skipped[cid] = "ambiguous_backend"
        else:
            valid[cid] = user
    return valid, skipped
