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


normal, end = "2026-12-17", "2026-12-21"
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
baseline = json.loads(Path(sys.argv[2]).read_text().splitlines()[0])
assert baseline["version"] == manifest["version"] and baseline["receipt_hash"] == digest
assert len(days["rows"]) == 25 and len(days["ranking"]) == 10
assert "traffic_incomplete_dates" not in days["meta"]
assert all(row["views"] is not None for row in days["trend"])
single = get(end, end, "platform")
assert len(single["ranking"]) == len(single["rows"]) == 5
for result in (days, single):
    assert "待补齐" not in json.dumps(result, ensure_ascii=False)
    for key in ("clicks", "views", "installs"):
        assert sum(row[key] for row in result["rows"]) == result["totals"][key]
    for row in [*result["rows"], *result["trend"], result["totals"]]:
        assert type(row["clicks"]) is int and type(row["views"]) is int
        rate = round(100 * row["installs"] / row["clicks"], 2) if row["clicks"] else None
        assert row["install_rate"] == rate
export = get(normal, end, export=True)
assert len(export) == len(days["rows"])
for row, text in zip(days["rows"], export):
    assert str(row["clicks"]) == text["落地页点击"] and str(row["views"]) == text["落地页访问"]
    assert "本组已回传点击（含正常日期）" not in text
print(json.dumps(dict(verified=True, csv=True, ranking=True, mixed_range=True,
                      reported={r["platform"]: [r["clicks"], r["views"], r["installs"]]
                                for r in single["rows"]},
                      totals=[single["totals"][k] for k in ("clicks", "views", "installs", "install_rate")],
                      source_complete=single["quality"].get("complete_except_iaa", single["quality"]["complete"]))))
