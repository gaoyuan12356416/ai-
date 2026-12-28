"""Exact, case-sensitive ID filters for the read-only pool picker."""
from dataclasses import dataclass
import re

from .templates import WorkflowError


@dataclass(frozen=True)
class CardFilter:
    field: str
    ids: tuple
    before: str

    @classmethod
    def parse(cls, query):
        before = query.get('before', [''])[0]
        if before and not re.fullmatch(r'[1-9][0-9]{0,18}', before):
            raise WorkflowError('invalid_cursor', '请重新查询素材')
        fields = [name for name in ('content_ids', 'resource_ids', 'material_ids') if name in query]
        if len(fields) > 1:
            raise WorkflowError('invalid_filter', '请选择一种 ID 类型')
        if not fields:
            return cls('', (), before)
        field = fields[0]
        ids = tuple(sorted(set(filter(None, re.split(r'[,，\s]+', ' '.join(query[field]))))))
        pattern = r'[1-9][0-9]{0,18}' if field == 'material_ids' else r'[A-Za-z0-9_-]{1,128}'
        if not ids or any(key == '0' or not re.fullmatch(pattern, key) for key in ids):
            raise WorkflowError('invalid_filter', '请检查 ID，多个 ID 用逗号或空格分隔')
        return cls(field, ids, before)

    def condition(self):
        where = ' AND pool.id < ' + self.before if self.before else ''
        if self.field == 'material_ids':
            where += ' AND pool.id IN (' + ','.join(self.ids) + ')'
        return where

    def table(self, sql, direct):
        pool = '(' + sql + ') AS pool'
        if self.field not in ('content_ids', 'resource_ids'):
            return pool
        # The catalog can repeat a locale per app. Collapse those rows before
        # joining, and never transfer a series match to another product.
        by_resource = self.field == 'resource_ids'
        if by_resource:
            codes = ','.join("'" + key + "'" for key in self.ids)
            requested = f"""SELECT MIN(content_id) AS cid, app_id
                FROM kunlunads_dev.ads_drama_info
                WHERE series_code IN ({codes}) AND BINARY series_code IN ({codes})
                  AND content_id NOT IN ('','0') GROUP BY BINARY content_id, app_id"""
        else:
            requested = ' UNION ALL '.join(
                f"SELECT '{key}' COLLATE utf8mb4_unicode_ci AS cid" for key in self.ids)

        # Find candidates by index, then enforce the configured library SELECT
        # and byte-exact ID. The formal index starts with data_source. Get its
        # distinct prefixes from the index instead of assuming a single source.
        source = 'kunlunads_dev.ads_custom_source'
        prefix = ''
        if direct:
            lookup = 'FORCE INDEX(idx_tag_name) ON k.tag_name=req.cid'
        else:
            prefix = f'(SELECT DISTINCT data_source FROM {source} FORCE INDEX(idx_source_type_source_id)) ds STRAIGHT_JOIN'
            lookup = 'FORCE INDEX(idx_source_type_source_id) ON k.data_source=ds.data_source AND k.data_source_id=req.cid'
        app = ' AND pool.app_id=req.app_id' if by_resource else ''
        return f"""{prefix} ({requested}) req
            STRAIGHT_JOIN {source} k {lookup}
            STRAIGHT_JOIN {pool} ON pool.id=k.id AND BINARY pool.content_id=BINARY req.cid{app}"""

    @staticmethod
    def projection():
        return """,'resource_id',COALESCE((
            SELECT GROUP_CONCAT(DISTINCT i.series_code ORDER BY i.series_code SEPARATOR ', ')
            FROM kunlunads_dev.ads_drama_info i
            WHERE i.content_id=pool.content_id AND i.app_id=pool.app_id
              AND BINARY i.content_id=BINARY pool.content_id
              AND i.series_code NOT IN ('','0') AND i.content_id NOT IN ('','0')
        ),'')"""
