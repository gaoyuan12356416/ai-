"""Compare already authorized Mobo receipts without exposing account or link identifiers."""
from collections import Counter, defaultdict
from decimal import Decimal
from statistics import median

MAX_GAP = 2 * 3600
METRICS = ('views', 'clicks', 'click_yield', 'interaction_yield', 'revenue')


def _key(row, scope):
    if not row['lang'] or row['lang'] == 'unknown':
        return None
    identity = row['story'] if scope == 'story' else row['account']
    if not identity or scope == 'near' and row.get('second') is None:
        return None
    return row['day'], row['lang'], identity


def _measure(values, metric):
    """A numerator and exposure must be observable on the same post."""
    if metric.endswith('_yield'):
        if not values['views']:
            return None
        keys = ('clicks',) if metric == 'click_yield' else ('likes', 'comments')
        if any(values[k] is None for k in keys):
            return None
        return sum(values[k] for k in keys)*1000, values['views']
    value = values[metric]
    if value is None:
        return None
    return Decimal(value), 1


def _average(vectors):
    return tuple(sum(column, Decimal(0))/len(vectors) for column in zip(*vectors))


def _result(vector, n, controls):
    a, exposure, b, reference = vector
    return dict(ai=round(float(a/exposure), 8), other=round(float(b/reference), 8),
                posts=n, controls=controls)


def _compare(matches):
    """Weight controls equally within a post, posts within a cut, then cuts equally.

    For yields, take the ratio of the standardized totals, never the mean of
    individual ratios from tiny posts. Each metric has its own paired coverage.
    """
    per_cut = defaultdict(dict)
    summary = {}
    for metric in METRICS:
        vectors = []
        ai_posts, control_posts = {}, {}
        for mid, pairs in matches.items():
            samples = []
            controls = set()
            for (post, values), peers in pairs:
                own = _measure(values, metric)
                if own is None:
                    continue
                usable = [(peer['idx'], v, _measure(v, metric)) for peer, v in peers]
                usable = [(i, v, x) for i, v, x in usable if x is not None]
                if not usable:
                    continue
                samples.append((*own, *_average([x for _, _, x in usable])))
                ai_posts[post['idx']] = values
                controls.update(i for i, _, _ in usable)
                control_posts.update((i, v) for i, v, _ in usable)
            if samples:
                vector = _average(samples)
                vectors.append(vector)
                per_cut[mid][metric] = _result(vector, len(samples), len(controls))
                if metric == 'clicks':
                    per_cut[mid][metric]['total'] = sum(int(x[0]) for x in samples)
        if not vectors:
            continue
        score = _result(_average(vectors), len(ai_posts), len(control_posts))
        score['materials'] = len(vectors)
        if metric == 'clicks':
            score['median'] = round(float(median(x[0] for x in vectors)), 3)
            score['other_median'] = round(float(median(x[2] for x in vectors)), 3)
            score['total'] = sum(v['clicks'] for v in ai_posts.values())
        elif metric == 'revenue':
            # Actual distinct order counts, not synthetic orders multiplied by control reuse.
            for key, rows in [('orders', ai_posts), ('other_orders', control_posts)]:
                score[key] = sum(v['orders'] for v in rows.values()) if all(
                    v['orders'] is not None for v in rows.values()) else None
            score['positive'] = sum(Decimal(v['revenue']) > 0 for v in ai_posts.values())
            score['other_positive'] = sum(Decimal(v['revenue']) > 0 for v in control_posts.values())
        summary[metric] = score
    return summary, per_cut


def _platform(rows, observed, channel, scope):
    originals = [p for p in rows if p['platform'] == channel and p['batch']]
    ai = [(p, v) for p, v in observed if p['platform'] == channel and p['batch']]
    controls = defaultdict(list)
    for p, v in observed:
        if p['platform'] == channel and not p['batch']:
            key = _key(p, scope)
            if key is not None:
                controls[key].append((p, v))

    matched = defaultdict(list)
    peers_used = {}
    missing_time = 0
    for post, values in ai:
        peers = controls.get(_key(post, scope), ())
        if scope == 'near':
            if post.get('second') is None:
                missing_time += 1
                continue
            peers = [(peer, v) for peer, v in peers if abs(post['second']-peer['second']) <= MAX_GAP]
        if peers:
            matched[post['mid']].append(((post, values), peers))
            peers_used.update((peer['idx'], peer) for peer, _ in peers)

    summary, per_cut = _compare(matched)
    total = Counter(p['mid'] for p in originals)
    mature = Counter(p['mid'] for p, _ in ai)
    items = []
    for mid, post in {p['mid']:p for p in originals}.items():
        pairs = matched.get(mid, ())
        refs = {peer['idx']:peer for _, peers in pairs for peer, _ in peers}
        # A few frequently paired examples are enough to locate the source material.
        examples = Counter(p['mid'] for p in refs.values()).most_common(3)
        titles = {p['mid']:p['title'] for p in refs.values()}
        items.append(dict(mid=mid, title=post['title'], batch=post['batch'], lang=post['lang'],
                          story=post['story'], posts=total[mid], mature=mature[mid], paired=len(pairs),
                          controls=len(refs), metrics=per_cut.get(mid, {}),
                          examples=[dict(mid=k, title=titles[k], posts=n) for k,n in examples]))
    return dict(platform=channel, posts=len(originals), materials=len(total), mature=len(ai),
                paired=sum(len(rows) for rows in matched.values()), paired_materials=len(matched),
                control_posts=len(peers_used), control_materials=len({p['mid'] for p in peers_used.values()}),
                days=sorted({p['day'] for p in peers_used.values()}), missing_time=missing_time,
                metrics=summary, items=items)


def diagnose(base, observed, channel, scope):
    platforms = ('fb','x') if channel == 'all' else (channel,)
    results = []
    for plat in platforms:
        report = _platform(base, observed, plat, scope)
        # Show how much the time window changes click results on this exact snapshot.
        # Never merge the reference into the selected cohort or broaden its permissions.
        if scope in ('near', 'account') and report['mature']:
            alternate = 'account' if scope == 'near' else 'near'
            other = _platform(base, observed, plat, alternate)
            report['alternate_clicks'] = other['metrics'].get('clicks')
        results.append(report)
    return results
