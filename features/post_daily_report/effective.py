"""Effective publishing demand, preserving the original frozen plan separately."""


def apply(channel):
    for row in channel.get('rows', []):
        if row.get('expected_basis') == 'effective-v1':
            continue
        skipped = row.get('policy_skipped', 0)
        row['planned_expected'] = row.get('expected')
        if 'known_expected' in row:
            row['known_planned_expected'] = row['known_expected']
            row['known_expected'] = max(0, row['known_expected'] - skipped)
        if row.get('expected') is not None:
            if skipped > row['expected']:
                raise ValueError('excluded targets exceed frozen plan')
            row['expected'] -= skipped
        row['excluded_before_publish'] = skipped
        row['expected_basis'] = 'effective-v1'
    channel['expected_basis'] = 'effective-v1'
    return channel
