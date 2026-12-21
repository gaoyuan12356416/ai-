"""Run from a prepared or installed reader. No outbound traffic or writes."""
import csv
import hashlib
import io
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from features.gpu_offload.reports import render
from features.social_analytics import warehouse_reader as wr
from features.social_analytics.prepared_views import engine_id

root = Path(sys.argv[1])
manifest, path = snapshot = wr.current(root)
with wr.connect(path) as db:
    tenant = db.execute("SELECT json_extract(payload,'$.tenant'), COUNT(*) AS n FROM catalog "
                        "GROUP BY 1 ORDER BY n DESC LIMIT 1").fetchone()[0]
actor = dict(role="admin", tenant_key=tenant, user_id="prepared-tenant-view")


def get(start, end, group="date,platform", export=False, extra=""):
    target = "/api/social-analytics/" + ("export.csv" if export else "report")
    url = target + f"?start={start}&end={end}&group_by={group}&sort=clicks&ranking_metric=clicks" + extra
    response = render(root, actor, url, snapshot)
    assert response.status == 200, response.status
    if export:
        return list(csv.DictReader(io.StringIO(response.body.decode("utf-8-sig"))))
    return json.loads(response.body)


normal, start, end = "2026-12-17", "2026-12-18", "2026-12-21"
days = get(normal, end)
observed = []
for row in days["rows"]:
    obs = [row[k] for k in ("date", "platform", "installs", "conversions", "revenue_cents",
                            "iaa_cents", "published_count", "links", "refund_cents", "pay_rate")]
    obs += [row.get("received_" + k, row[k]) for k in ("clicks", "views")]
    observed.append(obs)
digest = hashlib.sha256(json.dumps(sorted(observed)).encode()).hexdigest()
print(json.dumps(dict(version=manifest["version"], engine=engine_id(), rows=len(observed),
                      receipt_hash=digest)), flush=True)
if sys.argv[2] == "baseline":
    sys.exit()
assert all(r["date"] == normal for r in days["ranking"])
assert len(days["rows"]) == 25 and len(days["ranking"]) == 5
assert days["trend"][0]["clicks"] and all(t["views"] is None for t in days["trend"][1:])
assert days["totals"]["install_rate"] is None
assert len(days["meta"]["traffic_incomplete_dates"]) == 5
assert all(len(v) == 4 for v in days["meta"]["traffic_incomplete_dates"].values())
assert len(get(normal, normal)["ranking"]) == 5
single = get(end, end, "platform")
assert not single["ranking"] and len(single["rows"]) == 5
for row in single["rows"]:
    assert row["traffic_incomplete"] and row["clicks"] is row["views"] is row["install_rate"] is None
    assert type(row["received_clicks"]) is int and type(row["received_views"]) is int
assert get(end, end, extra="&platform=youtube_shorts")["totals"]["traffic_incomplete"]
export = get(normal, end, export=True)
assert len(export) == 25
assert sum(row["点击安装率（%）"] == "暂不计算" for row in export) == 20
print(json.dumps(dict(verified=True, csv=True, ranking=True, mixed_range=True, days=days["meta"]["traffic_incomplete_dates"],
                      reported={r["platform"]: [r["received_clicks"], r["received_views"], r["installs"]]
                                for r in single["rows"]})))
