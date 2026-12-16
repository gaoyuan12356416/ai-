"""Per-run capacity for each original FB material, counted in distinct Pages."""
from collections import Counter

from .mobo_paid_metrics import priority


EXHAUSTED = 'fb_auto_batch_materials_exhausted'
EXHAUSTED_TEXT = '本批符合该 Page 条件的原始素材均已达到账号分配上限'


def effective_limit(config):
    if 'max_pages_per_material' in config:
        return config['max_pages_per_material']
    return 1 if priority(config) else 0


class MaterialQuota:
    def __init__(self, config, conn=None, run_id=None, *, track_usage=False):
        self.limit = effective_limit(config)
        self.track_usage = track_usage
        self.counts = Counter()
        if run_id is not None and (self.limit or track_usage):
            # A slot conflict stores the attempted ID for diagnosis only. All
            # actual assignments still count even if execution later failed.
            self.counts.update(dict(conn.execute("""
                SELECT material_id, COUNT(DISTINCT page_id) FROM fb_auto_task
                WHERE run_id=? AND material_id<>'' AND skip_reason<>'fb_auto_page_task_conflict'
                GROUP BY material_id
            """, (run_id,))))
        self.full = {mid for mid, count in self.counts.items() if self.limit and count >= self.limit}

    def record(self, material_id):
        if self.limit or self.track_usage:
            self.counts[material_id] += 1
            if self.limit and self.counts[material_id] >= self.limit:
                self.full.add(material_id)


def candidate_headroom(config, page_count):
    """Up to this many other eligible originals can fill before a Page chooses."""
    limit = config.get('max_pages_per_material', 0)
    return max(0, page_count - 1) // limit if limit else 0


def candidate_depth(config, page_count, max_reserved):
    extra = 0 if priority(config) else candidate_headroom(config, page_count)
    cooling = config.get('drama_cooldown_hours')
    limit = min(5000, max(1000 if cooling else 500, max_reserved + 100 + extra))
    return limit, min(limit, 20 + extra) if cooling else 0
