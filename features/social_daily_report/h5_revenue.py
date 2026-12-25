"""PopsReel social revenue in integer USD cents, by source day and exact campaign.
Keep this wire format identical in both scheduled reports. D7 overlaps D0.
"""
from datetime import date

SOURCE = "kunlunads_dev.ads_popsreel_h5_revenues"
NAME = "gyshemei"
FIRST_DAY = "2026-12-25"
MAX_ROWS = 50001


def statement(day):
    dt = date.fromisoformat(day).strftime("%Y%m%d")
    # Do not filter by OS, since the same short link is used across multiple devices.
    # Include one control row even when the daily feed has no match or no data.
    return f"""SELECT HEX(JSON_OBJECT('type','control','feed',COUNT(*),
        'n',COUNT(IF(BINARY campaign_name='gyshemei',1,NULL)),
        'iap',CAST(COALESCE(SUM(IF(BINARY campaign_name='gyshemei',revenue_iap_d0,0)),0)*100 AS SIGNED),
        'iaa',CAST(COALESCE(SUM(IF(BINARY campaign_name='gyshemei',revenue_iaa_d0,0)),0)*100 AS SIGNED),
        'missing',COUNT(IF(BINARY campaign_name='gyshemei' AND
                          (revenue_iap_d0 IS NULL OR revenue_iaa_d0 IS NULL),1,NULL))))
        FROM {SOURCE} WHERE dt='{dt}'
        UNION ALL
        SELECT HEX(JSON_OBJECT('type','campaign','cid',MIN(COALESCE(campaign_id,'')),
        'n',COUNT(*),'iap',CAST(SUM(revenue_iap_d0)*100 AS SIGNED),
        'iaa',CAST(SUM(revenue_iaa_d0)*100 AS SIGNED)))
        FROM {SOURCE} WHERE dt='{dt}' AND BINARY campaign_name='gyshemei'
        GROUP BY BINARY COALESCE(campaign_id,'') LIMIT {MAX_ROWS+1}"""


def summarize(rows):
    if not rows or len(rows)>MAX_ROWS:
        raise ValueError('h5_row_limit_or_missing_control')
    controls=[r for r in rows if r.get('type')=='control']
    groups=[r for r in rows if r.get('type')=='campaign']
    if len(controls)!=1 or len(groups)+1!=len(rows) or len({r['cid'] for r in groups})!=len(groups):
        raise ValueError('h5_group_conflict')
    ctrl=controls[0]
    if ctrl['missing'] or any(type(r[k])!=int for r in rows for k in ('n','iap','iaa')):
        raise ValueError('h5_invalid_amount')
    if any(sum(r[k] for r in groups)!=ctrl[k] for k in ('n','iap','iaa')) or ctrl['n']>ctrl['feed']:
        raise ValueError('h5_reconciliation')
    state='pending' if not ctrl['feed'] else ('matched' if ctrl['n'] else 'no_match')
    return dict(source=SOURCE,campaign=NAME,state=state,records=ctrl['n'],campaigns=len(groups),
                iap_cents=ctrl['iap'],iaa_cents=ctrl['iaa'],gross_cents=ctrl['iap']+ctrl['iaa']),groups
