"""One decision per input position, using a single verified account generation."""
from collections import Counter, defaultdict
import random


def choose(ids, facts, channels):
    lanes = defaultdict(list)
    for channel in channels:
        lanes[channel["language"]].append(channel)
    assigned = Counter()
    results, audit = [], []
    for cid in ids:
        lang, audience, themes = facts[cid]
        stage, eligible = "no_language", []
        same = lanes.get(lang, []) if lang else []
        if same:
            scores = []
            for ch in same:
                branch = ch["branches"].get(audience, {})
                score = sum(branch.get(theme, 0) for theme in set(themes))
                if score > 0:
                    scores.append((score, ch))
            if scores:
                highest = max(score for score, _ in scores)
                stage, eligible = "profile", [ch for score, ch in scores if score == highest]
            else:
                eligible = [ch for ch in same if not ch["branches"]]
                stage = "empty_profile"
                if not eligible:
                    lowest = min(ch["cents"] for ch in same)
                    stage, eligible = "lowest_income", [ch for ch in same if ch["cents"] == lowest]
        asset = None
        if eligible:
            load = min(assigned[ch["asset_id"]] for ch in eligible)
            asset = random.choice([ch["asset_id"] for ch in eligible if assigned[ch["asset_id"]] == load])
            assigned[asset] += 1
        results.append(dict(drama_id=cid, asset_id=asset))
        audit.append(stage)
    return results, audit
