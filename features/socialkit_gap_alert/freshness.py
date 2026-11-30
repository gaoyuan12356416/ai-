"""Pin the two completed morning refreshes used for the Beijing daily digest."""
from datetime import timedelta
import json
from pathlib import Path

from .collector import comparison_period, utc


class SourcesNotReady(RuntimeError):
    pass


def daily_versions(app, socialkit_root, now):
    now = utc(now)
    sk_root = Path(socialkit_root)
    own_root = Path(app.get("SOCIAL_ANALYTICS_WAREHOUSE_ROOT") or "/mnt/data-disk/social-analytics-warehouse")
    day = comparison_period(now.date().isoformat())["end"]
    # Beijing 11:00 SocialKit and 11:05 warehouse are the source runs for 11:30.
    morning = now.replace(hour=3, minute=0, second=0, microsecond=0)
    try:
        sk = json.loads((sk_root / "current.json").read_text())
        own = json.loads((own_root / "current.json").read_text())
        sk_status = json.loads((sk_root / "status.json").read_text())
        own_status = json.loads((own_root / "status.json").read_text())
        detail = sk["date_manifest"][day]
        if (sk_status.get("refresh_status") != "complete" or sk_status.get("version") != sk["version"]
                or detail["state"] != "complete" or detail["version"] != sk["version"]
                or utc(sk_status["last_attempt"]) < morning
                or not max(morning, now-timedelta(hours=2)) <= utc(detail["refreshed_at"]) <= now):
            raise SourcesNotReady("socialkit_refresh_not_ready")
        if (own_status.get("status") != "complete" or own_status.get("version") != own["version"]
                or utc(own["started_at"]) < morning + timedelta(minutes=5)
                or not max(morning, now-timedelta(hours=2)) <= utc(own["generated_at"]) <= now):
            raise SourcesNotReady("warehouse_refresh_not_ready")
        return {"socialkit": sk["version"], "warehouse": own["version"]}
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise SourcesNotReady("refresh_evidence_unavailable") from exc


def require_report_versions(report, versions, now):
    if report.get("errors"):
        codes = ",".join(f"{platform}={code}" for platform, code in sorted(report["errors"].items()))
        raise SourcesNotReady("comparison_source_errors:" + codes)
    if (report.get("date") != now.date().isoformat() or report.get("period") != comparison_period(report["date"])
            or report.get("socialkit", {}).get("version") != versions["socialkit"]
            or report.get("warehouse_version") != versions["warehouse"]):
        raise SourcesNotReady("comparison_sources_incomplete_or_changed")
