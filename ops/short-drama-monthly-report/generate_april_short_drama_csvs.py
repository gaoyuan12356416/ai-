#!/usr/bin/env python3
import argparse
import calendar
import csv
import json
import os
import subprocess
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib import parse, request

from qcloud_cos import CosConfig, CosS3Client


MYSQL = [
    "mysql",
    "-h101.32.56.53",
    "-P63350",
    "-uads_aius",
    "--default-character-set=utf8mb4",
    "-N",
    "-B",
    "--quick",
    "-e",
]

START = "2026-04-01"
END = "2026-04-30"
END_EXCLUSIVE = "2026-05-01"
PRODUCTS = ["Dramawave", "FreeReels", "MoboShort", "Drama-comics", "bestreels"]
OUT_DIR = Path("/root/codex_test/output")
ENV_PATH = Path("/root/drama_material_service/.env")
FEISHU_CONFIG_PATH = Path("/root/.codex/plugins/feishu/config.json")
FEISHU_BASE_URL = "https://open.feishu.cn/open-apis"
WU_JIAN_OPEN_ID = "ou_5154245a11fadca7625bf77ce3840cea"


def sql_safe_text(expr):
    return "REPLACE(REPLACE(REPLACE(COALESCE(CAST({} AS CHAR), ''), CHAR(9), ' '), CHAR(13), ' '), CHAR(10), ' ')".format(expr)


def run_mysql(sql, expected_columns=None):
    env = os.environ.copy()
    env["MYSQL_PWD"] = (
        env.get("SHORT_DRAMA_REPORT_MYSQL_PASSWORD")
        or env.get("MYSQL_PWD")
        or load_env(ENV_PATH).get("ADMIN_MAPPING_MYSQL_PASSWORD", "")
    )
    if not env["MYSQL_PWD"]:
        raise RuntimeError("missing monthly report MySQL password")
    proc = subprocess.run(
        MYSQL + [" ".join(sql.split())],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        env=env,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip())
    lines = proc.stdout.rstrip("\n").split("\n") if proc.stdout else []
    rows = list(csv.reader(lines, delimiter="\t"))
    if expected_columns is not None:
        bad_rows = [row for row in rows if len(row) != expected_columns]
        if bad_rows:
            sample = bad_rows[0]
            raise RuntimeError(
                "mysql returned malformed row: expected {} columns, got {}: {!r}".format(
                    expected_columns,
                    len(sample),
                    sample,
                )
            )
    return rows


def dec(value):
    if value in (None, "", "NULL"):
        return Decimal("0")
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return Decimal("0")


def quote(value):
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def chunks(items, size):
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i : i + size]


def iter_dates(start, end):
    current = datetime.strptime(start, "%Y-%m-%d").date()
    last = datetime.strptime(end, "%Y-%m-%d").date()
    while current <= last:
        yield current.isoformat()
        current += timedelta(days=1)


def clean_id(value):
    value = str(value or "").strip()
    if not value or value == "NULL":
        return ""
    digits = []
    for ch in value:
        if ch.isdigit():
            digits.append(ch)
        else:
            break
    return "".join(digits)


def clean_resource_id(value):
    value = str(value or "").strip()
    numeric = clean_id(value)
    if numeric:
        return numeric
    if value and value != "NULL":
        return value
    return ""


def fetch_material_metrics():
    merged = {}
    for product in PRODUCTS:
        for dt in iter_dates(START, END):
            data = run_mysql(
                """
                SELECT
                  product,
                  CASE
                    WHEN CAST(resource_id AS CHAR) REGEXP '^[1-9][0-9]*$' THEN CAST(resource_id AS CHAR)
                    ELSE CONCAT('unknown:', COALESCE(CAST(resource_id AS CHAR), ''), ':source:', COALESCE(CAST(source_id AS CHAR), ''), ':user:', COALESCE(CAST(user_id AS CHAR), ''), ':initiator:', COALESCE(CAST(initiator AS CHAR), ''))
                  END AS resource_id,
                  MAX({resource_name}) AS resource_name,
                  CAST(MAX(source_id) AS CHAR) AS source_id,
                  CAST(MAX(user_id) AS CHAR) AS user_id,
                  CAST(MAX(initiator) AS CHAR) AS initiator,
                  SUM(spend) AS spend,
                  SUM(af_revenue0) AS d0_revenue,
                  SUM(af_revenue) AS revenue,
                  COALESCE(SUM(event_count2), 0) AS event2
                FROM kunlunads_dev.ads_custom_source_insight FORCE INDEX (pss)
                WHERE product = {product}
                  AND dt = {dt}
                  AND (spend > 0 OR af_revenue0 > 0 OR af_revenue > 0 OR event_count2 > 0)
                GROUP BY product, 2
                """.format(
                    product=quote(product),
                    dt=quote(dt),
                    resource_name=sql_safe_text("resource_name"),
                ),
                expected_columns=10,
            )
            keys = [
                "product",
                "resource_id",
                "resource_name",
                "source_id",
                "user_id",
                "initiator",
                "spend",
                "d0_revenue",
                "revenue",
                "event2",
            ]
            for row in data:
                item = dict(zip(keys, row))
                rid = clean_resource_id(item.get("resource_id"))
                if not rid:
                    continue
                key = (item["product"], rid)
                if key not in merged:
                    merged[key] = {
                        "product": item["product"],
                        "resource_id": rid,
                        "resource_name": item.get("resource_name") or "",
                        "source_id": clean_id(item.get("source_id")),
                        "user_id": clean_id(item.get("user_id")),
                        "initiator": clean_id(item.get("initiator")),
                        "spend_dec": Decimal("0"),
                        "d0_revenue_dec": Decimal("0"),
                        "revenue_dec": Decimal("0"),
                        "event2_dec": Decimal("0"),
                    }
                target = merged[key]
                if item.get("resource_name"):
                    target["resource_name"] = item["resource_name"]
                for field in ("source_id", "user_id", "initiator"):
                    cleaned = clean_id(item.get(field))
                    if cleaned:
                        target[field] = cleaned
                target["spend_dec"] += dec(item.get("spend"))
                target["d0_revenue_dec"] += dec(item.get("d0_revenue"))
                target["revenue_dec"] += dec(item.get("revenue"))
                target["event2_dec"] += dec(item.get("event2"))
    return list(merged.values())


def fetch_source_meta(resource_ids):
    meta = {}
    ids = sorted({clean_id(x) for x in resource_ids if clean_id(x) and clean_id(x) != "0"}, key=int)
    for group in chunks(ids, 1000):
        rows = run_mysql(
            """
            SET SESSION time_zone = '+08:00';
            SELECT
              CAST(id AS CHAR),
              {name},
              {url},
              {cover},
              CAST(COALESCE(user_id, 0) AS CHAR),
              CAST(COALESCE(initiator, 0) AS CHAR),
              {product},
              {uploaded_at},
              {content_id}
            FROM kunlunads_dev.ads_custom_source
            WHERE id IN ({ids})
            """.format(
                ids=",".join(group),
                name=sql_safe_text("name"),
                url=sql_safe_text("url"),
                cover=sql_safe_text("cover"),
                product=sql_safe_text("product"),
                uploaded_at=sql_safe_text("DATE_FORMAT(created_at, '%Y-%m-%d %H:%i:%s')"),
                content_id=sql_safe_text("NULLIF(data_source_id, '0')"),
            ),
            expected_columns=9,
        )
        for row in rows:
            rid, name, url, cover, user_id, initiator, product, uploaded_at, content_id = row
            meta[clean_id(rid)] = {
                "name": name,
                "url": url,
                "cover": cover,
                "user_id": clean_id(user_id),
                "initiator": clean_id(initiator),
                "product": product,
                "uploaded_at": uploaded_at,
                "content_id": content_id.strip(),
            }
    series_codes = fetch_drama_series_codes(item["content_id"] for item in meta.values())
    for item in meta.values():
        item["series_code"] = series_codes.get(item["content_id"], "")
    return meta


def fetch_drama_series_codes(content_ids):
    ids = sorted({str(value or "").strip() for value in content_ids} - {"", "0"})
    candidates = defaultdict(set)
    # The drama catalog avoids scanning every episode. Some products only keep
    # their alphanumeric series_code on resource rows, so resolve those there.
    for table, batch_size in (
        ("ads_drama_info", 500),
        ("ads_drama_resource FORCE INDEX (content_id)", 50),
    ):
        missing = [content_id for content_id in ids if not candidates[content_id]]
        for group in chunks(missing, batch_size):
            rows = run_mysql(
                """
                SELECT DISTINCT {content_id} COLLATE utf8mb4_bin, {series_code} COLLATE utf8mb4_bin
                FROM kunlunads_dev.{table}
                WHERE content_id IN ({ids})
                """.format(
                    table=table,
                    ids=",".join(quote(value) for value in group),
                    content_id=sql_safe_text("content_id"),
                    series_code=sql_safe_text("series_code"),
                ),
                expected_columns=2,
            )
            for content_id, series_code in rows:
                series_code = series_code.strip()
                if series_code and series_code != "0":
                    candidates[content_id.strip()].add(series_code)
    result = {
        content_id: next(iter(candidates[content_id]))
        for content_id in ids
        if len(candidates[content_id]) == 1
    }
    unresolved = len(ids) - len(result)
    if unresolved:
        print("series_code_missing_or_conflicting={}".format(unresolved))
    return result


def fetch_user_names(user_ids):
    names = {}
    ids = sorted({clean_id(x) for x in user_ids if clean_id(x)}, key=int)
    for group in chunks(ids, 1000):
        rows = run_mysql(
            """
            SELECT
              CAST(user_id AS CHAR),
              {name}
            FROM kunlunads_dev.admin_user_group
            WHERE user_id IN ({ids})
            GROUP BY user_id
            """.format(
                ids=",".join(group),
                name=sql_safe_text("SUBSTRING_INDEX(GROUP_CONCAT(name ORDER BY updated_at DESC SEPARATOR '||'), '||', 1)"),
            ),
            expected_columns=2,
        )
        for user_id, name in rows:
            if name:
                names[clean_id(user_id)] = name
        missing = [x for x in group if x not in names]
        if missing:
            fallback = run_mysql(
                """
                SELECT CAST(id AS CHAR), {name}
                FROM kunlunads_dev.admin_users
                WHERE id IN ({ids})
                """.format(ids=",".join(missing), name=sql_safe_text("COALESCE(NULLIF(name, ''), username, '')")),
                expected_columns=2,
            )
            for user_id, name in fallback:
                if name:
                    names[clean_id(user_id)] = name
    return names


def fetch_violation_resource_ids():
    violation_ids = set()
    fb_rows = run_mysql(
        """
        SELECT DISTINCT
          CAST(COALESCE(NULLIF(a.original_source_id, ''), NULLIF(a.source_id, '')) AS UNSIGNED)
        FROM kunlunads_dev.ads_facebook_violations v
        JOIN kunlunads_dev.ads_facebook_auto_created_data a FORCE INDEX (ad_id)
          ON a.ad_id = (CONVERT(CAST(v.ad_id AS CHAR) USING utf8mb4) COLLATE utf8mb4_unicode_ci)
        WHERE v.delete_status = 0
        """,
        expected_columns=1,
    )
    for row in fb_rows:
        rid = clean_id(row[0] if row else "")
        if rid and rid != "0":
            violation_ids.add(rid)
    return violation_ids


def fmt_decimal(value):
    return str(dec(value).quantize(Decimal("0.01")))


def load_env(path):
    env = {}
    if not path.exists():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        env[key.strip()] = value
    return env


def previous_month_range(today=None):
    today = today or date.today()
    first_this_month = today.replace(day=1)
    last_previous_month = first_this_month - timedelta(days=1)
    first_previous_month = last_previous_month.replace(day=1)
    end_exclusive = last_previous_month + timedelta(days=1)
    return first_previous_month, last_previous_month, end_exclusive


def month_range(month):
    if not month:
        return previous_month_range()
    try:
        year, month_num = [int(x) for x in month.split("-", 1)]
        start = date(year, month_num, 1)
    except Exception:
        raise ValueError("--month must use YYYY-MM, for example 2026-04")
    last_day = calendar.monthrange(start.year, start.month)[1]
    end = date(start.year, start.month, last_day)
    end_exclusive = end + timedelta(days=1)
    return start, end, end_exclusive


def month_token(start):
    return start.strftime("%Y-%m")


def cos_report_folder(start):
    month_name = calendar.month_name[start.month].lower()
    return "short_drama_{}_{}".format(month_name, start.year)


def upload_to_cos(path, report_folder):
    env = load_env(ENV_PATH)
    required = ["COS_SECRET_ID", "COS_SECRET_KEY", "COS_BUCKET", "COS_REGION", "COS_DOMAIN"]
    missing = [key for key in required if not env.get(key)]
    if missing:
        raise RuntimeError("missing COS config: " + ",".join(missing))
    prefix = env.get("COS_PREFIX", "drama-materials").strip().strip("/")
    key = "{}/reports/{}/{}".format(prefix, report_folder, path.name) if prefix else "reports/{}/{}".format(report_folder, path.name)
    client = CosS3Client(
        CosConfig(
            Region=env["COS_REGION"],
            SecretId=env["COS_SECRET_ID"],
            SecretKey=env["COS_SECRET_KEY"],
        )
    )
    with path.open("rb") as fp:
        client.put_object(
            Bucket=env["COS_BUCKET"],
            Body=fp,
            Key=key,
            EnableMD5=True,
            ACL="public-read",
            ContentType="text/csv; charset=utf-8",
        )
    return "https://{}/{}".format(env["COS_DOMAIN"].strip().strip("/"), key)


def post_json(url, payload, token=""):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = request.Request(url, data=data, headers=headers, method="POST")
    with request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_feishu_config():
    if FEISHU_CONFIG_PATH.exists():
        return json.loads(FEISHU_CONFIG_PATH.read_text())
    return {
        "appId": os.environ.get("FEISHU_APP_ID", ""),
        "appSecret": os.environ.get("FEISHU_APP_SECRET", ""),
        "domain": "https://open.feishu.cn",
    }


def fetch_feishu_tenant_token():
    config = load_feishu_config()
    app_id = config.get("appId") or os.environ.get("FEISHU_APP_ID", "")
    app_secret = config.get("appSecret") or os.environ.get("FEISHU_APP_SECRET", "")
    domain = (config.get("domain") or "https://open.feishu.cn").rstrip("/")
    if not app_id or not app_secret:
        raise RuntimeError("missing Feishu app config")
    data = post_json(
        domain + "/open-apis/auth/v3/tenant_access_token/internal",
        {"app_id": app_id, "app_secret": app_secret},
    )
    if data.get("code") != 0:
        raise RuntimeError(json.dumps(data, ensure_ascii=False))
    return domain + "/open-apis", str(data["tenant_access_token"])


def post_to_feishu_app(text, open_id):
    base_url, token = fetch_feishu_tenant_token()
    url = base_url + "/im/v1/messages?" + parse.urlencode({"receive_id_type": "open_id"})
    payload = {
        "receive_id": open_id,
        "msg_type": "text",
        "content": json.dumps({"text": text}, ensure_ascii=False),
    }
    data = post_json(url, payload, token=token)
    return data


def verify_url(url):
    for method in ("HEAD", "GET"):
        try:
            req = request.Request(url, method=method)
            with request.urlopen(req, timeout=20) as resp:
                if 200 <= resp.getcode() < 400:
                    return resp.getcode()
        except Exception:
            continue
    return 0


def build_feishu_message(result):
    lines = [
        "短剧素材月报已生成｜{} 至 {}".format(result["start"], result["end"]),
        "",
        "统计口径：产品包含 `{}`；违规列已忽略 TT，只按 Facebook 违规统计；当月有消耗且历史曾被 FB 判违规的素材均标记为违规，不限制违规发生月份。".format(" / ".join(PRODUCTS)),
        "",
        "1. 素材层级统计 CSV",
        "`{}` 行".format(result["material_rows"]),
        result["material_url"],
        "",
        "2. 短剧运营业绩统计 CSV",
        "`{}` 行".format(result["operator_rows"]),
        result["operator_url"],
        "",
        "产品消耗校验：",
    ]
    for product in PRODUCTS:
        summary = result["product_summary"].get(product, {})
        lines.append("- {}：`{}`".format(product, summary.get("spend", "0.00")))
    lines.extend(
        [
            "",
            "当前素材表中 Facebook 违规标记为“是”的行数：`{}`。".format(result["violated_material_rows"]),
            "链接校验：素材表 `{}`，运营表 `{}`。".format(result["material_url_status"], result["operator_url_status"]),
        ]
    )
    return "\n".join(lines)


def generate_report():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    materials = fetch_material_metrics()
    source_meta = fetch_source_meta(row["resource_id"] for row in materials)
    violation_ids = fetch_violation_resource_ids()

    user_ids = set()
    for row in materials:
        meta = source_meta.get(row["resource_id"], {})
        user_ids.add(meta.get("user_id") or row.get("user_id"))
        user_ids.add(meta.get("initiator") or row.get("initiator"))
    user_names = fetch_user_names(user_ids)

    token = month_token(datetime.strptime(START, "%Y-%m-%d").date())
    material_path = OUT_DIR / "short_drama_material_stats_{}.csv".format(token)
    operator_path = OUT_DIR / "short_drama_operator_stats_{}.csv".format(token)

    operator = defaultdict(lambda: {"spend": Decimal("0"), "revenue": Decimal("0")})
    material_rows = []
    for row in materials:
        rid = row["resource_id"]
        meta = source_meta.get(rid, {})
        uploader_id = meta.get("user_id") or row.get("user_id")
        initiator_id = meta.get("initiator") or row.get("initiator")
        product = row.get("product")
        name = meta.get("name") or row.get("resource_name") or "未知素材(resource_id={})".format(rid or "空")
        preview = meta.get("url") or meta.get("cover") or ""
        uploader = user_names.get(uploader_id, uploader_id if uploader_id and uploader_id != "0" else "未知")
        initiator = user_names.get(initiator_id, initiator_id if initiator_id and initiator_id != "0" else "未知")
        violation = "是" if rid in violation_ids else "否"
        material_rows.append(
            [
                name,
                uploader,
                initiator,
                preview,
                product,
                fmt_decimal(row["spend_dec"]),
                fmt_decimal(row["d0_revenue_dec"]),
                str(int(row["event2_dec"])),
                violation,
                meta.get("series_code") or "",
                meta.get("uploaded_at") or "",
            ]
        )
        key = (initiator, product)
        operator[key]["spend"] += row["spend_dec"]
        operator[key]["revenue"] += row["revenue_dec"]

    material_rows.sort(key=lambda x: dec(x[5]), reverse=True)
    with material_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["素材名", "上传人", "发起人", "素材预览链接", "投放产品", "消耗", "D0 revenue", "event2", "违规", "资源id", "素材上传时间"])
        writer.writerows(material_rows)

    operator_rows = [
        [initiator, product, fmt_decimal(values["spend"]), fmt_decimal(values["revenue"])]
        for (initiator, product), values in operator.items()
    ]
    operator_rows.sort(key=lambda x: dec(x[2]), reverse=True)
    with operator_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["发起人", "投放产品", "消耗", "revenue"])
        writer.writerows(operator_rows)

    report_folder = cos_report_folder(datetime.strptime(START, "%Y-%m-%d").date())
    material_url = upload_to_cos(material_path, report_folder)
    operator_url = upload_to_cos(operator_path, report_folder)
    material_url_status = verify_url(material_url)
    operator_url_status = verify_url(operator_url)

    product_summary = {}
    for product in PRODUCTS:
        spend = sum(row["spend_dec"] for row in materials if row["product"].lower() == product.lower())
        revenue = sum(row["revenue_dec"] for row in materials if row["product"].lower() == product.lower())
        product_summary[product] = {"spend": fmt_decimal(spend), "revenue": fmt_decimal(revenue)}
    violated_material_rows = sum(1 for row in material_rows if row[8] == "是")

    result = {
        "start": START,
        "end": END,
        "end_exclusive": END_EXCLUSIVE,
        "products": PRODUCTS,
        "material_path": str(material_path),
        "operator_path": str(operator_path),
        "material_url": material_url,
        "operator_url": operator_url,
        "material_url_status": material_url_status,
        "operator_url_status": operator_url_status,
        "material_rows": len(material_rows),
        "operator_rows": len(operator_rows),
        "product_summary": product_summary,
        "violated_material_rows": violated_material_rows,
    }

    print("material_path={}".format(material_path))
    print("operator_path={}".format(operator_path))
    print("material_url={}".format(material_url))
    print("operator_url={}".format(operator_url))
    print("material_rows={}".format(len(material_rows)))
    print("operator_rows={}".format(len(operator_rows)))
    for product in PRODUCTS:
        summary = product_summary[product]
        print("summary\t{}\t{}\t{}".format(product, summary["spend"], summary["revenue"]))
    print("violated_material_rows={}".format(violated_material_rows))
    print("material_url_status={}".format(material_url_status))
    print("operator_url_status={}".format(operator_url_status))
    return result


def parse_args():
    parser = argparse.ArgumentParser(description="Generate short drama material monthly CSV reports.")
    parser.add_argument("--month", help="Report month in YYYY-MM. Defaults to previous calendar month.")
    parser.add_argument("--send-feishu", action="store_true", help="Send the generated report summary by Feishu app DM.")
    parser.add_argument("--recipient-open-id", default=os.environ.get("SHORT_DRAMA_REPORT_OPEN_ID", WU_JIAN_OPEN_ID))
    parser.add_argument("--recipient-name", default=os.environ.get("SHORT_DRAMA_REPORT_RECIPIENT", "吴健"))
    return parser.parse_args()


def main():
    global START, END, END_EXCLUSIVE
    args = parse_args()
    start, end, end_exclusive = month_range(args.month)
    START = start.isoformat()
    END = end.isoformat()
    END_EXCLUSIVE = end_exclusive.isoformat()
    result = generate_report()
    if args.send_feishu:
        response = post_to_feishu_app(build_feishu_message(result), args.recipient_open_id)
        print("feishu_recipient={}".format(args.recipient_name))
        print("feishu_response={}".format(json.dumps(response, ensure_ascii=False)))
        if response.get("code") != 0:
            raise RuntimeError(json.dumps(response, ensure_ascii=False))


if __name__ == "__main__":
    main()
