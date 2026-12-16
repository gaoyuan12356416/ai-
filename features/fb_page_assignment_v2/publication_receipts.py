"""Look up native FB advertising receipts for the timeout examples on the CPU replica."""
import logging
import os
import re
import time

LOG = logging.getLogger(__name__)


def eligible(example):
    return bool(re.fullmatch(r"[1-9][0-9]{0,18}", str(example.get("external_task_id", "")))
                and re.fullmatch(r"[1-9][0-9]{0,18}", str(example.get("page_group_id", ""))))


def complete(payload, business):
    if not business.get("available"):
        return False
    confirmed = {(str(row["parent"]), str(row["pool"])) for row in business.get("rows", ())
                 if row["queues"] > 0 and row["confirmed_queues"] == row["queues"] and row["ads"] > 0}
    return all((str(e["external_task_id"]), str(e["page_group_id"])) in confirmed
               for e in payload["examples"] if eligible(e))


def snapshot(payload, reader=None):
    examples = [e for e in payload["examples"] if eligible(e)]
    if not examples:
        return {}
    # Match the original cross-template queue and its selected FB pool. Native
    # template IDs live in a different ID space and can collide with the caller ID.
    pairs = ",".join("(%d,%d)" % (int(e["external_task_id"]), int(e["page_group_id"])) for e in examples)
    sql = f"""SELECT HEX(JSON_OBJECT('parent', s.super_queue_id, 'pool', s.page_group_id,
                  'queues', COUNT(DISTINCT s.publish_queue_id),
                  'confirmed_queues', COUNT(DISTINCT IF(a.ad_id REGEXP '^[1-9][0-9]*$',s.publish_queue_id,NULL)),
                  'ads', COUNT(DISTINCT IF(a.ad_id REGEXP '^[1-9][0-9]*$',a.ad_id,NULL))))
              FROM kunlunads_dev.ads_cross_sub_template_accounts s FORCE INDEX(idx_sqid)
              JOIN kunlunads_dev.ads_template_make_queue t ON t.id=s.publish_queue_id AND t.template_make_id=s.template_id
              LEFT JOIN kunlunads_dev.ads_facebook_auto_created_data a FORCE INDEX(idx_queue_id)
                ON a.publish_queue_id=t.id
              WHERE s.super_queue_id IN ({",".join(str(int(e["external_task_id"])) for e in examples)})
                AND (s.super_queue_id,s.page_group_id) IN ({pairs})
                AND s.is_selected=1 AND s.template_type=1 AND s.publish_queue_id>0
              GROUP BY s.super_queue_id,s.page_group_id"""
    try:
        if reader is None:
            from features.fb_page_assignment.sources import Reader
            reader = Reader(os.environ)
        records = reader.query([sql])
    except Exception as exc:
        LOG.warning("Original publication receipt lookup unavailable: %s", type(exc).__name__)
        return {"checked": time.time(), "available": False}
    return {"checked": time.time(), "available": True, "rows": records}
