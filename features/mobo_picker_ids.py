"""Manual picker only. Never translate IDs on draft, resolve or publish."""
import re

NUMBERS = re.compile(r'[0-9]{1,19}(?:[\s,，;；]+[0-9]{1,19})*')
MOBO_PRODUCTS = "('moboreels','社媒moboreel')"


def expand(mysql, numbers, *, keep_all=False):
    """Match delimited import IDs, preserving direct IDs and ambiguous variants."""
    if not 1 <= len(numbers) <= 200 or any(not re.fullmatch('[0-9]{1,19}', n) for n in numbers):
        raise ValueError('素材编号格式无效或数量超限')
    marks = ','.join('%s' for _ in numbers)
    pattern = '#(' + '|'.join(numbers) + ')#'
    rows = mysql.select(f"""SELECT mid,filename FROM ((SELECT CAST(s.id AS CHAR) mid,s.name filename
        FROM `{mysql.schema}`.ads_custom_source s FORCE INDEX(ads_custom_source_product)
        WHERE s.product='社媒moboreel' AND s.type=2 AND s.data_source=6
          AND s.is_delete=0 AND s.name REGEXP %s
        ORDER BY s.id DESC LIMIT 201)
        UNION ALL
        (SELECT CAST(s.id AS CHAR) mid,NULL filename
         FROM `{mysql.schema}`.ads_custom_source s
         WHERE s.id IN ({marks}) AND s.type=2 AND s.product IN {MOBO_PRODUCTS})) candidates""",
        [pattern, *numbers])
    direct_hits = {r['mid'] for r in rows if r['filename'] is None}
    rows = [r for r in rows if r['filename'] is not None]
    if not rows:
        return numbers
    if len(rows) > 200:
        raise ValueError('匹配结果过多，请分批搜索')
    matched = {n for row in rows for n in re.findall(r'(?<=#)[0-9]+(?=#)', row['filename'])}
    direct = set(numbers) if keep_all else set(numbers) - matched
    direct.update(direct_hits)
    result = list(dict.fromkeys([n for n in numbers if n in direct] + [r['mid'] for r in rows]))
    if len(result) > 200:
        raise ValueError('匹配结果过多，请分批搜索')
    return result
