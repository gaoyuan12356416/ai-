"""Mobo social-catalog launch windows, using the catalogue's Beijing UI clock.

Only cdreader_koc_drama.source_publish_time supplies a Mobo launch time.
The provider stores unzoned YYYY-MM-DD HH:MM:SS text; never substitute a
product-package timestamp or depend on the SQL/server session timezone.
"""
from datetime import datetime, timedelta, timezone
import re

from features.drama_launch_window import bounds, is_range

TIME_SOURCE = 'cdreader_koc_drama.source_publish_time'
BEIJING = timezone(timedelta(hours=8))
_FORMAT = '%Y-%m-%d %H:%M:%S'


def parse(value):
    text = str(value or '').strip()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}', text):
        return 0
    try:
        return max(0, int(datetime.strptime(text, _FORMAT).replace(tzinfo=BEIJING).timestamp()))
    except (ValueError, OverflowError, OSError):
        return 0


def text_at(epoch):
    return datetime.fromtimestamp(int(epoch), BEIJING).strftime(_FORMAT)


def range_sql(lower, upper, *, inclusive=True, alias='d'):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', alias):
        raise ValueError('invalid catalog alias')
    op = '>=' if inclusive else '>'
    field = alias + '.source_publish_time'
    return f' AND {field}{op}%s AND {field}<=%s', (text_at(lower), text_at(upper))


def window_sql(window, now_epoch, *, alias='d'):
    if not window:
        return '', ()
    lower, upper = bounds(window, int(now_epoch))
    return range_sql(lower, upper, inclusive=is_range(window), alias=alias)


def matches(value, window, now_epoch):
    if not window:
        return True
    at = parse(value)
    lower, upper = bounds(window, int(now_epoch))
    return bool(at and (at >= lower if is_range(window) else at > lower) and at <= upper)
