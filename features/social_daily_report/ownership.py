"""Daily performance grouping, after frozen campaign and payer resolution."""
from collections import defaultdict
import json
from pathlib import Path

from features.social_analytics.tiktok_scope import UNASSIGNED, site_tenant
from .billing import Bucket, _patch
from .collector import METRICS, _add, metrics


CONFIG = Path(__file__).resolve().parents[2] / "deploy" / "social-daily-owners.json"


def apply_rules(report, financials, catalog):
    """Keep the source campaign ledger separate from this broadcast's credit."""
    if not CONFIG.is_file():
        return report
    rules = json.loads(CONFIG.read_text(encoding="utf-8"))
    tenant = rules["tenant"]
    departed = {(tenant, user_id) for user_id in rules["departed_user_ids"]}
    recipient = tenant, rules["tt_user_id"]
    # Use the original site-only bucket before any former employee is regrouped.
    transfer = financials["tt_unassigned"]
    tt = report["platforms"].get("tiktok")
    credit = bool(tt and tenant and recipient[1] and site_tenant(catalog) == tenant and recipient not in departed)
    pending = _unassigned(report, financials, departed, Bucket() if credit else transfer)

    if tt:
        assigned = Bucket()
        for person in report["rows"]:
            key = person["owner_tenant"], person["owner"], "tiktok"
            if key in financials["groups"]:
                assigned.merge(financials["groups"][key])
        if credit and (transfer.orders or transfer.revenue_cents or transfer.iaa_cents):
            _credit(report, financials, recipient, transfer)
            assigned.merge(transfer)
        tt.update(assigned_income=assigned.public(), unassigned_income=pending.public())
    report["daily_attribution"] = dict(tt_recipient="郜远" if credit else None)
    if report["quality"].get("complete"):
        _check_totals(report)
    return report


def _credit(report, financials, recipient, transfer):
    person = next((p for p in report["rows"] if (p["owner_tenant"], p["owner"]) == recipient), None)
    if person is None:
        person = dict(owner_tenant=recipient[0], owner=recipient[1], name="郜远", platforms={},
                      data_status="complete", **dict.fromkeys(METRICS, 0))
        report["rows"].append(person)
    platform = person["platforms"].setdefault("tiktok", dict.fromkeys(METRICS, 0))
    person["tt_credit"] = transfer.public()
    for row, prior in ((person, financials["owners"].get(recipient)),
                       (platform, financials["groups"].get(recipient + ("tiktok",)))):
        updated = Bucket()
        if prior:
            updated.merge(prior)
        updated.merge(transfer)
        _patch(row, updated)
    report["rows"].sort(key=lambda p: (-p["revenue_cents"], -(p["published_count"] or 0),
                                      p["name"], p["owner_tenant"], p["owner"]))


def _check_totals(report):
    # Conversions are distinct payers per scope and cannot be summed.
    rows = list(report["rows"])
    if report.get("unassigned"):
        rows.append(report["unassigned"])
    for platform, value in report["platforms"].items():
        parts = [p["platforms"][platform] for p in rows if platform in p["platforms"]]
        for field in ("iap_cents", "iaa_cents", "revenue_cents", "refund_cents",
                      "installs", "clicks", "views", "published_count"):
            if sum(p[field] for p in parts) != value["totals"][field]:
                raise ValueError("billing_reconciliation_failed")


def _unassigned(report, financials, departed, tt_remaining):
    """Group unassigned effects once, retaining the original rows in shared_report."""
    result = dict(platforms={}, data_status="complete", **dict.fromkeys(METRICS))
    money = defaultdict(Bucket)
    kept = []

    def include(platform, row, bucket, status):
        target = result["platforms"].setdefault(platform, dict.fromkeys(METRICS))
        _add(target, row)
        money[platform].merge(bucket)
        if status != "complete":
            result["data_status"] = "partial"

    for person in report["rows"]:
        identity = person["owner_tenant"], person["owner"]
        if identity not in departed and person["owner"] != "__unassigned_x_pool__":
            kept.append(person)
            continue
        for platform, row in person["platforms"].items():
            bucket = financials["groups"].get(identity + (platform,), Bucket())
            include(platform, row, bucket, person["data_status"])
    report["rows"] = kept

    # Site-only traffic has no personal publishing evidence. Crediting income
    # cannot manufacture clicks, installations or publications for its recipient.
    for row in report["shared_report"]["all_rows"]:
        if row["platform"] == "tiktok" and row["owner"] == UNASSIGNED:
            include("tiktok", metrics(row), Bucket(), row["data_status"])
    if tt_remaining.revenue_cents or tt_remaining.iaa_cents or tt_remaining.orders:
        money["tiktok"].merge(tt_remaining)
        result["platforms"].setdefault("tiktok", dict.fromkeys(METRICS, 0))

    total = Bucket()
    for platform, row in result["platforms"].items():
        _patch(row, money[platform])
        _add(result, row)
        total.merge(money[platform])
    if result["platforms"]:
        _patch(result, total)
        report["unassigned"] = result
    return money.get("tiktok", Bucket())
