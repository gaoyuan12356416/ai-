"""Local NetShort reports. Join only unambiguous link receipts, never multiply facts."""
import csv
import hashlib
from heapq import nlargest
import io
import json
from decimal import Decimal, InvalidOperation, localcontext

DIMENSIONS = dict(day="统计日期", story="剧目", link="链接 ID", source="子媒体",
                  channel="渠道号", account="子账号", actor="建链人")
MONEY = ("paidUsd", "afterFeeUsd", "adUsd")
METRICS = dict(paid="已支付订单数", refunded="已退款订单数", paidUsd="已支付金额 USD",
               afterFeeUsd="已支付税后金额 USD", adUsd="广告收益 USD")


def _label(row, current, name):
    if row["owner"] == current:
        return name or "本人"
    saved = json.loads(row["data"]).get("createdBy")
    return saved or "历史用户 " + hashlib.sha256(row["owner"].encode()).hexdigest()[:8]


def _add(acc, field, value):
    # An absent component makes that subtotal unknown. Never turn a missing amount into zero.
    if field in acc and acc[field] is None:
        return
    try:
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise InvalidOperation
        acc[field] = acc.get(field, Decimal(0)) + amount
    except InvalidOperation:
        acc[field] = None


def _pack(acc):
    result = {k: acc.get(k, 0) for k in ("paid", "refunded", "adRecords")}
    for k in MONEY:
        value = acc.get(k)
        result[k] = format(value, "f") if value is not None else None
    return result


def aggregate(store, owner, *, current, name, dims, start, end, q, page, size, export=False):
    if not 1 <= len(dims) <= 3 or len(set(dims)) != len(dims) or not set(dims) <= set(DIMENSIONS):
        raise ValueError("请选择一至三个不同的分组维度")
    groups, total, titles, daily = {}, {}, {}, {}
    terms = q.strip().casefold()
    with store._connect() as db, localcontext() as ctx:
        db.execute("BEGIN")
        ctx.prec = 48
        # Check conflicts across all owners before applying the viewer's permission.
        sources = {}
        for r in db.execute("""SELECT owner,link_id,data FROM links WHERE status='succeeded'
                              AND link_id IS NOT NULL AND link_id<>''"""):
            lid = r["link_id"]
            if lid in sources:
                sources[lid] = None
            elif owner is None or owner == r["owner"]:
                sources[lid] = (r["owner"], _label(r, current, name), json.loads(r["data"]))
            else:
                sources[lid] = None
        # Orders have a creation date but no paid date. Ads use the date/link view only.
        for kind, sql in (
                ("orders", "SELECT day,link_id,data FROM orders WHERE day BETWEEN ? AND ?"),
                ("detail", "SELECT day,link_id,data FROM ads WHERE kind='detail' AND day BETWEEN ? AND ?")):
            for r in db.execute(sql, (start, end)):
                lid = r["link_id"] or ""
                source = sources.get(lid)
                if owner is not None and not source:
                    continue
                actor, label, meta = source or ("", "未归属", {})
                data = json.loads(r["data"])
                sid = str(meta.get("shortPlayId") or data.get("theaterId") or "")
                if sid and sid not in titles:
                    match = db.execute("SELECT data FROM catalog WHERE story_id=? ORDER BY status DESC LIMIT 1",
                                       (sid,)).fetchone()
                    titles[sid] = json.loads(match[0]).get("shortPlayName") if match else ""
                story = ((titles.get(sid) or "剧目") + " · " + sid if sid else
                         "App" if str(meta.get("linkType")) == "2" else "未归属")
                values = dict(day=r["day"], story=story, link=lid or "未归属", actor=label,
                              source=meta.get("subChannel") or "未填写", channel=meta.get("channelNo") or "未归属",
                              account=meta.get("subId") or "未填写")
                if terms and terms not in "\n".join(map(str, (*values.values(), meta.get("customExt") or ""))).casefold():
                    continue
                key = tuple(actor if k == "actor" else values[k] for k in dims)
                labels, acc = groups.setdefault(key, ({k: values[k] for k in dims}, {}))
                buckets = (acc,) if export else (acc, total, daily.setdefault(r["day"], {}))
                for bucket in buckets:
                    if kind == "detail":
                        bucket["adRecords"] = bucket.get("adRecords", 0) + 1
                        _add(bucket, "adUsd", data.get("ad_revenue_dollars"))
                    elif str(data.get("orderStatus")) == "3":
                        bucket["refunded"] = bucket.get("refunded", 0) + 1
                    elif str(data.get("orderStatus")) == "2":
                        bucket["paid"] = bucket.get("paid", 0) + 1
                        _add(bucket, "paidUsd", data.get("orderAmount"))
                        _add(bucket, "afterFeeUsd", data.get("afterFeeAmount"))
    rows = [dict(labels, **_pack(acc)) for labels, acc in groups.values()]
    rows.sort(key=lambda row: tuple(row[k] for k in dims), reverse=dims[0] == "day")
    if export:
        return csv_download("effects", {**{k: DIMENSIONS[k] for k in dims}, **METRICS}, rows)
    # Rank the same permission-scoped snapshot as the table, before pagination.
    # Missing amounts cannot compete with observed zeros. No date is synthesized.
    rankings = {}
    for field in METRICS:
        eligible = (row for row in rows if row[field] is not None and
                    (field in MONEY or row[field] > 0))
        leaders = nlargest(10, eligible, key=lambda r: Decimal(r[field]))
        rankings[field] = [dict(labels=[r[d] for d in dims], value=r[field]) for r in leaders]
    trend = [dict(day=d, **_pack(daily[d])) for d in sorted(daily)]
    return dict(total=len(rows), summary=_pack(total), trend=trend, rankings=rankings,
                list=rows[(page-1)*size:page*size])


COLUMNS = {
    "catalog": dict(shortPlayId="短剧 ID", shortPlayLibraryRemark="剧目编号", shortPlayName="剧名", name_cn="中文名",
                    language="语言", status="上架状态", free_chapter_count="免费集数", totalEpisode="总集数",
                    publiced_at="来源上架时间", tags="标签", trendingRank="官网趋势榜名次",
                    recommendedRank="官网推荐榜名次", newRank="官网新剧榜名次"),
    "links": dict(linkId="链接 ID", shortPlayId="短剧 ID", channelNo="渠道号", subChannel="子媒体",
                  subId="子账号", customExt="备注", createdBy="建链人", linkType="链接类型", state="状态",
                  createdAt="创建时间 UTC", requestId="请求编号", linkUrl="推广长链", shortLinkUrl="推广短链",
                  expandLinkUrl="曝光链接"),
    "orders": dict(orderId="订单号", theaterId="剧目 ID", linkId="链接 ID", createTime="创建时间",
                   orderStatus="状态", refundTime="退款时间", orderAmount="支付金额 USD",
                   afterFeeAmount="税后金额 USD", currencyType="币种", amount="原币金额", language="语言",
                   campaign="归因活动", promotionCode="渠道推广码"),
    "summary": dict(date="收益日", ad_revenue_dollars="广告收益 USD"),
    "detail": dict(date="收益日", linkId="链接 ID", ad_revenue_dollars="广告收益 USD"),
    "campaign": dict(date="收益日", linkId="链接 ID", campaign="活动", ad_revenue_dollars="广告收益 USD")
}


class Download:
    def __init__(self, filename, content_type, chunks, close=None, size=None):
        self.filename, self.content_type = filename, content_type
        self.chunks, self.close, self.size = chunks, close, size


def _csv_value(key, v):
    if v is None:
        return ""
    if isinstance(v, list):
        v = " / ".join(map(str, v))
    text = str(v)
    # Keep long IDs intact and neutralize formula prefixes from third-party text.
    if (text.isdigit() and (len(text) > 14 or text.startswith("0") and len(text) > 1)
            or text.lstrip().startswith(("=", "-", "+", "@")) or text.startswith(("\t", "\r", "\n"))):
        if key in (*MONEY, "amount", "ad_revenue_dollars", "orderAmount", "afterFeeAmount"):
            try:
                if Decimal(text).is_finite():
                    return text
            except InvalidOperation:
                pass
        return "'" + text
    return text


def csv_download(kind, headers, rows):
    def chunks():
        buf = io.StringIO(newline="")
        buf.write("\ufeff")
        writer = csv.writer(buf)
        writer.writerow(headers.values())
        for row in rows:
            writer.writerow(_csv_value(k, row.get(k)) for k in headers)
            if buf.tell() >= 65536:
                yield buf.getvalue().encode("utf-8")
                buf.seek(0)
                buf.truncate()
        if buf.tell():
            yield buf.getvalue().encode("utf-8")
    return Download("netshort-"+kind+".csv", "text/csv; charset=utf-8", chunks())
