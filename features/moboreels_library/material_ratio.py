"""Classify the original MoboBoost asset labels before obtaining a signed URL."""
import re

RATIOS = ('all', '9:16', '4:5', 'other')
# The source uses a delimited format token immediately before the source number.
# A sequence such as 916 inside a drama code, date or source number is unrelated.
_FORMAT = re.compile(r'\$(916|45)\$(?=#|[^$]*$)')


def asset_ratio(name):
    match = _FORMAT.search(str(name or ''))
    if not match:
        return 'other'
    return '9:16' if match.group(1) == '916' else '4:5'


def ratio_counts(assets):
    counts = dict.fromkeys(RATIOS, 0)
    for asset in assets:
        counts['all'] += 1
        counts[asset_ratio(asset['name'])] += 1
    return counts


def select_assets(assets, ratio):
    if ratio not in RATIOS:
        raise ValueError('素材画幅无效')
    if ratio == 'all':
        return assets
    return [a for a in assets if asset_ratio(a['name']) == ratio]
