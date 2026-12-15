"""Template upload filters use the material's original ads_custom_source.created_at."""
from datetime import datetime, timedelta, timezone
import re

BEIJING = timezone(timedelta(hours=8))


def normalize(value):
    """Store fixed Beijing minutes or a moving number of 24-hour periods."""
    if value is None or value == {}:
        return None
    if not isinstance(value, dict) or set(value) - {'start', 'end', 'recent_days'}:
        raise ValueError('素材上传时间筛选无效')
    if 'recent_days' in value:
        days = value['recent_days']
        if len(value) != 1 or type(days) is not int or not 1 <= days <= 3650:
            raise ValueError('最近上传天数须为 1 至 3650 的整数，不能与固定时间同时使用')
        return {'recent_days': days}
    result = {}
    for key in ('start', 'end'):
        text = value.get(key)
        if text in (None, ''):
            continue
        try:
            if not isinstance(text, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}', text):
                raise ValueError
            if datetime.fromisoformat(text).isoformat(timespec='minutes') != text:
                raise ValueError
        except ValueError:
            raise ValueError('素材上传时间无效，请填写有效的北京时间') from None
        result[key] = text
    if 'start' in result and 'end' in result and result['start'] > result['end']:
        raise ValueError('素材上传开始时间不能晚于结束时间')
    return result or None


def bounds(rule, now_epoch):
    """Half-open epoch seconds. An end of 13:45 includes 13:45:59."""
    if not rule:
        return None
    if 'recent_days' in rule:
        return now_epoch - rule['recent_days'] * 86400, now_epoch + 1

    def epoch(key):
        return int(datetime.fromisoformat(rule[key]).replace(tzinfo=BEIJING).timestamp())

    return (epoch('start') if 'start' in rule else None,
            epoch('end') + 60 if 'end' in rule else None)


def predicate(interval):
    """The DB column is TIMESTAMP. Bind seconds independently of session time zone."""
    if not interval:
        return '', ()
    parts, args = [], []
    for op, bound in zip(('>=', '<'), interval):
        if bound is not None:
            parts.append(f' AND UNIX_TIMESTAMP(s.created_at) {op} %s')
            args.append(bound)
    return ''.join(parts), tuple(args)


def matches(interval, uploaded_at):
    if not interval:
        return True
    start, stop = interval
    return (uploaded_at is not None and uploaded_at > 0
            and (start is None or uploaded_at >= start)
            and (stop is None or uploaded_at < stop))
