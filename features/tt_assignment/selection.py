"""Select from verified channels only. Persist load separately from measured income."""

from collections import Counter, defaultdict
import random

# Only requests with both matches and trial candidates use this quota.
TRIAL_INTERVAL = 10
NEAR_BEST_PERCENT = 85


class Usage:
    def __init__(self):
        self.loads = Counter()
        self.turns = Counter()
        self.focus = {}


def affinity(ch, audience, themes):
    """Discount small samples continuously. A valid match never becomes zero."""
    organic = ch["branches"].get(audience, {})
    paid = ch.get("paid", {}).get(audience, {})
    points = sum(organic.get(t, 0) for t in themes)
    cents = max(0, ch["cents"])
    # Five dollars of cumulative income is the midpoint, not an admission gate.
    points = points * (cents + 50) / (cents + 500)
    ad_points = sum(paid.get(t, 0) for t in themes)
    return max(points, ad_points)


def profiled(ch):
    return bool(ch["branches"] or ch.get("paid"))


def choose(ids, facts, channels, usage=None, *, single_asset=False):
    """One result per input position. A shared queue consumes only one allocation."""
    usage = usage if usage is not None else Usage()
    lanes = defaultdict(list)
    for channel in channels:
        lanes[channel["language"]].append(channel)
    results, audit = [], []
    groups = [ids] if single_asset else ([cid] for cid in ids)
    for group in groups:
        requested = [facts[cid] for cid in dict.fromkeys(group)]
        lang, audience, _ = requested[0]
        same = lanes.get(lang, []) if lang else []
        stage, eligible = "no_language", []
        if any(v[0] != lang for v in requested):
            stage, same = "mixed_languages", []
        if same:
            empty = [c for c in same if not profiled(c)]
            scores = []
            interests = [(a, set(t)) for _, a, t in requested]
            for ch in same:
                # A shared identity has to fit every title, including the weakest match.
                score = min(affinity(ch, a, ts) for a, ts in interests)
                if score > 0:
                    scores.append((score, ch))
            if scores:
                best = max(s for s, _ in scores)
                stage = "profile"
                eligible = [c for s, c in scores if s * 100 >= best * NEAR_BEST_PERCENT]
                # A first small conversion should not end discovery. Only matching
                # thin profiles outside the competitive set can join this trial.
                trial = empty + [
                    c
                    for s, c in scores
                    if s * 100 < best * NEAR_BEST_PERCENT and max(c["cents"], c.get("paid_spend", 0)) < 500
                ]
                if trial:
                    usage.turns[lang] += 1
                    if usage.turns[lang] % TRIAL_INTERVAL == 0:
                        stage, eligible = "trial", trial
            elif empty:
                stage, eligible = "empty_profile", empty
            elif single_asset and len(requested) > 1:
                stage = "no_common_profile"
            else:
                lowest = min(ch["cents"] for ch in same)
                stage = "lowest_income"
                eligible = [ch for ch in same if ch["cents"] == lowest]
        asset = bc = None
        if eligible:
            focus = audience if all(a == audience for _, a, _ in requested) else ""

            def priority(ch):
                key = (lang, ch["asset_id"])
                # Prefer the same audience within a day, but never starve a new account.
                previous = usage.focus.get(key)
                mismatch = int(bool(focus and previous and previous != focus))
                untested = stage in ("trial", "empty_profile") and not ch.get("paid_ads")
                return usage.loads[key] + mismatch, usage.loads[key], not untested

            best = min(map(priority, eligible))
            selected = random.choice([c for c in eligible if priority(c) == best])
            asset, bc = selected["asset_id"], selected["bc_id"]
            key = (lang, asset)
            usage.loads[key] += 1
            if focus and stage in ("trial", "empty_profile"):
                usage.focus.setdefault(key, focus)
        for cid in group:
            results.append(dict(drama_id=cid, asset_id=asset, bc_id=bc))
            audit.append(stage)
    return results, audit
