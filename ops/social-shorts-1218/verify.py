"""Read a single verified generation. Print counts only, without task or user identifiers."""
import json
from contextlib import closing
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from features.gpu_offload.reports import render
from features.social_analytics import report, warehouse_reader as reader


def verify(root, day):
    snapshot = reader.current(root)
    manifest, path = snapshot
    with closing(reader.connect(path)) as db:
        rows = [json.loads(r[0]) for r in db.execute(
            """SELECT payload FROM catalog WHERE json_extract(payload,'$.youtube_shorts')=1""")]
    evidence = [(r, f) for r in rows if not r.get("excluded") for f in r["publications"] if f["date"] == day]
    if not evidence:
        raise RuntimeError("Choose a date with confirmed Shorts in this snapshot")
    tenant = evidence[0][0]["tenant"]
    actor = dict(role="admin", tenant_key=tenant, user_id="prepared-tenant-view")
    expected = {f["id"] for r, f in evidence if r["tenant"] == tenant}
    suffix = "?start=" + day + "&end=" + day + "&group_by=date,platform"
    base = "/api/social-analytics/"

    def get(target):
        response = render(root, actor, base + target, snapshot)
        assert response.status == 200, (target, response.status)
        return response.body

    def query(*channels):
        return json.loads(get("report" + suffix + "".join("&platform=" + c for c in channels)))

    options = json.loads(get("options"))["options"]
    assert {v["value"] for v in options["platform"]} == set(report.PLATFORMS) | {report.SHORTS}
    both = query("youtube", report.SHORTS)
    ordinary, short = query("youtube"), query(report.SHORTS)
    full = query()
    assert short["totals"]["published_count"] == len(expected)
    assert set(short["meta"]["platforms"]) == {report.SHORTS}
    assert set(ordinary["meta"]["platforms"]) == {"youtube"}
    legacy = reader.build_report(dict(SOCIAL_ANALYTICS_WAREHOUSE_ROOT=root,
        SOCIAL_ANALYTICS_FROZEN_SNAPSHOT=snapshot, SOCIAL_ANALYTICS_LEGACY_YOUTUBE=True),
        actor, dict(start=[day], end=[day], platform=["youtube"], group_by=["date,platform"]))
    for key in (*report.FIELDS, "iaa_cents", "iap_cents", "published_count", "links", "cost_microusd"):
        values = [ordinary["totals"][key], short["totals"][key]]
        assert values == [full["platform_totals"][p][key] for p in ("youtube", report.SHORTS)], key
        assert legacy["totals"][key] == both["totals"][key] == (None if None in values else sum(values)), key
    exported = get("export.csv" + suffix + "&platform=" + report.SHORTS).decode("utf-8-sig")
    assert "youtube_shorts,YouTube Shorts" in exported and len(exported.splitlines()) == 2
    fields = ("published_count", "clicks", "views", "installs", "conversions", "revenue_cents", "iaa_cents")
    print(json.dumps(dict(version=manifest["version"], date=day, confirmed=len(expected),
        status=short["totals"]["data_status"], csv=True, balanced=True,
        totals={name: {k: data["totals"][k] for k in fields}
                for name, data in (("shorts", short), ("youtube", ordinary), ("both", both))})))


if __name__ == "__main__":
    verify(Path(sys.argv[1]), sys.argv[2])
