#!/usr/bin/env python3
"""Prepare yesterday's UTC social report at 10:25 and send from 10:30 Beijing."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.post_daily_report.delivery import DefiniteFailure, DeliveryUnknown, send_card
from features.social_daily_report.collector import (
    BEIJING, DB_PATH, ENV_PATH, X_DB_PATH, X_PROFILE_DB_PATH, FB_DB_PATH, FACEBOOK_ATTRIBUTION_DB_PATH,
    collect, read_publications,
)
from features.social_daily_report.delivery import SEND_AT, SocialDeliveryStore, deliver
from features.social_daily_report.readiness import check_counts, check_income, require_income
from features.social_daily_report.report import build_cards, payload_size, preview_html, require_complete
from features.social_daily_report import prepared
from features.social_analytics.report import ReportError
from scripts.post_daily_report import ensure_storage, atomic_write

CHAT_ID = "oc_7c683c5770aef2e6c84a456e52cad389"
INCOMPLETE = {"daily_report_income_pending", "daily_report_counts_pending", "daily_report_sources_incomplete", "daily_report_metrics_incomplete"}
COUNT_RECHECK_SECONDS = 10


def collection_failure(state, day, reason, **details):
    failure = dict(status="collection_failed", date=day, reason=reason,
                   checked_at=datetime.now(BEIJING).isoformat(), **details)
    folder = state / "failures" / day
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (datetime.now(BEIJING).strftime("%H%M%S-%f") + ".json")
    atomic_write(path, json.dumps(failure, ensure_ascii=False, indent=2))
    blocked = {}
    for name, platform in details.get("quality", {}).get("platforms", {}).items():
        for site, source in platform.get("sources", {}).items():
            if source.get("state") != "complete":
                reader = source.get("collector") or {}
                blocked[f"{name}:{site}"] = dict(state=source.get("state"),
                                                 conflicts=reader.get("conflict_count"),
                                                 freshness=reader.get("freshness"))
    print(json.dumps(dict(status="collection_failed", date=day, reason=reason,
                          blocked_sources=blocked,
                          diagnostic_path=str(path)), ensure_ascii=False), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", help="UTC report date YYYY-MM-DD, default yesterday")
    parser.add_argument("--state-dir", default="/mnt/data-disk/youtube-publisher-daily-report")
    parser.add_argument("--db", default=DB_PATH)
    parser.add_argument("--x-db", default=X_DB_PATH)
    parser.add_argument("--x-profile-db", default=X_PROFILE_DB_PATH)
    parser.add_argument("--fb-db", default=FB_DB_PATH)
    parser.add_argument("--facebook-attribution-db", default=FACEBOOK_ATTRIBUTION_DB_PATH)
    parser.add_argument("--env-file", default=ENV_PATH)
    parser.add_argument("--publication-timezone", choices=["UTC"], default="UTC")
    parser.add_argument("--feishu-config", default="/root/.codex/plugins/feishu/config.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send", action="store_true")
    mode.add_argument("--poll", action="store_true", help="Check registered daily reports and send those ready")
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--prepare", action="store_true", help="Precompute complete data without claiming or sending")
    args = parser.parse_args(argv)
    if args.poll and args.date:
        parser.error("--poll uses registered due dates")
    now = datetime.now(BEIJING)
    os.umask(0o077)
    state = Path(args.state_dir)
    ensure_storage(state)
    if not args.poll:
        day = date.fromisoformat(args.date or (now.date() - timedelta(days=1)).isoformat()).isoformat()
        return run_day(args, state, day, now)

    with closing(SocialDeliveryStore(state / "delivery.sqlite3")) as store:
        days = store.due_days(now, CHAT_ID)
    if not days:
        print(json.dumps(dict(status="no_pending_reports")))
    status = 0
    for day in days:
        try:
            poll_day(args, state, day, has_backlog=len(days) > 1)
        except Exception as exc:
            waiting = isinstance(exc, ValueError) and str(exc) in INCOMPLETE
            print(json.dumps(dict(date=day, status="waiting_for_data" if waiting else "failed",
                                  reason=str(exc) if waiting else type(exc).__name__)), flush=True)
            if not waiting:
                status = 1
    return status


def send_time(day):
    return datetime.combine(date.fromisoformat(day) + timedelta(days=1), SEND_AT, BEIJING)


def poll_day(args, state, day, *, has_backlog):
    """A systemd oneshot cannot receive another timer tick while still running."""
    now = datetime.now(BEIJING)
    cutoff = send_time(day)
    run_day(args, state, day, now)
    if now >= cutoff:
        return
    remaining = (cutoff - datetime.now(BEIJING)).total_seconds()
    # Normally the 10:30 tick handles delivery. Bridge the exit race or an
    # older pending report that could otherwise occupy the service at 10:30.
    if remaining > COUNT_RECHECK_SECONDS and not has_backlog:
        return
    if remaining > 0:
        time.sleep(remaining)
    now = datetime.now(BEIJING)
    if now >= cutoff:
        # The 10:30 check can invalidate an earlier preparation. Do not reuse
        # this CLI process's previous generation of channel data on a rebuild.
        from features.social_analytics import routes
        routes._cache.clear()
        # Some independent reporter releases query directly without a second cache.
        cache = sys.modules.get("features.social_analytics.query_cache")
        if cache is not None:
            cache.clear()
        # Repeat the sender's ledger, count and completeness checks under run.lock.
        run_day(args, state, day, now)


def checked_inputs(args, state, day, sources, *, prepare_until=None):
    """Use the wait for the count refresh to read local publication evidence once."""
    publications = None
    warmed = False
    while True:
        try:
            evidence, waiting = check_counts(day, args.env_file)
        except ReportError as exc:
            if not prepare_until or datetime.now(BEIJING) >= prepare_until:
                collection_failure(state, day, "count_source_query_failed", retryable=True)
                raise ValueError("daily_report_sources_incomplete") from exc
            print(json.dumps(dict(status="count_source_query_failed", date=day)), flush=True)
        else:
            if not waiting:
                print(json.dumps(dict(status="counts_updated", date=day, sites=evidence)), flush=True)
                return evidence, publications
            print(json.dumps(dict(status="counts_pending", date=day, sites=waiting,
                                  observed=evidence if not warmed else None)), flush=True)
            if not prepare_until or datetime.now(BEIJING) >= prepare_until:
                raise ValueError("daily_report_counts_pending")
        if not warmed:
            warmed = True
            started = time.monotonic()
            try:
                publications = read_publications(day, *sources)
                _, (_, errors) = publications
                if errors or any(meta.get("state") != "complete"
                                 for meta in getattr(errors, "source_metadata", {}).values()):
                    publications = None
            except Exception:
                # A failed speculative read must not poison the real collection.
                publications = None
            print(json.dumps(dict(status="publications_prepared" if publications else "publications_retry_needed",
                                  date=day, seconds=round(time.monotonic() - started, 2))), flush=True)
        else:
            remaining = (prepare_until - datetime.now(BEIJING)).total_seconds()
            if remaining > 0:
                time.sleep(min(COUNT_RECHECK_SECONDS, remaining))


def run_day(args, state, day, now):
    cutoff = send_time(day)
    prepare = args.prepare or (args.poll and now < cutoff)
    send = args.send or (args.poll and not prepare)
    if send and now < cutoff:
        raise RuntimeError("report_1030_cutoff_not_reached")
    store = handle = None
    try:
        if os.name == "posix":
            import fcntl
            # A manual preparation can run while the sender checks a complete snapshot.
            handle = (state / ("prepare.lock" if prepare else "run.lock")).open("a")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(json.dumps({"status": "already_running"}))
                return 0
        batch = None
        if send:
            store = SocialDeliveryStore(state / "delivery.sqlite3")
            prior = store.get(day, CHAT_ID)
            if prior and prior["status"] == "sent":
                print(json.dumps(dict(status="already_sent", date=day, message_id=prior["message_id"])))
                return 0
            if prior and prior["status"] in ("sending", "unknown"):
                raise DeliveryUnknown("prior_delivery_unconfirmed")
            if args.poll and prior:
                raise DefiniteFailure("prior_delivery_failed")
            if not args.poll and day != (now.date() - timedelta(days=1)).isoformat():
                raise RuntimeError("historical_delivery_not_enabled")
            batch = store.batch(day, CHAT_ID)
        if batch:
            report, cards = batch["report"], batch["cards"]
        else:
            report = None
            count_source = None
            publications = None
            sources = (args.db, args.env_file, args.x_db, args.fb_db,
                       args.facebook_attribution_db, args.x_profile_db)
            if send or prepare:
                count_source, publications = checked_inputs(
                    args, state, day, sources, prepare_until=cutoff if args.poll and prepare else None)
                try:
                    income, missing = check_income(day, args.env_file)
                except (ReportError, ValueError) as exc:
                    print(json.dumps(dict(status="income_query_failed", date=day, error=type(exc).__name__)), flush=True)
                    raise ValueError("daily_report_income_pending") from exc
                if missing:
                    print(json.dumps(dict(status="income_pending", date=day, missing=missing)), flush=True)
                    raise ValueError("daily_report_income_pending")
            if send:
                try:
                    report = prepared.load(state, day, CHAT_ID)
                except (OSError, ValueError, KeyError, TypeError):
                    print(json.dumps(dict(status="prepared_unavailable", date=day)), flush=True)
                if report is not None and report.get("count_source") != count_source:
                    print(json.dumps(dict(status="prepared_counts_changed", date=day)), flush=True)
                    report = None
                if report is not None and report.get("income_source", {}) != income:
                    print(json.dumps(dict(status="prepared_income_changed", date=day)), flush=True)
                    report = None
                if report is not None:
                    print(json.dumps(dict(status="using_prepared", date=day,
                                          prepared_at=report.get("prepared_at"))), flush=True)
            if report is None:
                options = {"query_budget_seconds": 480} if send or prepare else {}
                if publications is not None:
                    options["publications"] = publications
                try:
                    started = time.monotonic()
                    report = collect(day, *sources, **options)
                    print(json.dumps(dict(status="collected", date=day, reused_publications=publications is not None,
                                          seconds=round(time.monotonic() - started, 2))), flush=True)
                except Exception as exc:
                    # Collection has not claimed delivery. A source-level 503
                    # must reach the same bounded retry path as partial quality.
                    # Never expose arbitrary driver/config exception text.
                    safe_reasons = {
                        "AI 后台记录的 campaign ID 用户归属冲突",
                        "AI 后台发布记录缺少冻结来源 ID",
                        "AI 后台统计范围金额不守恒",
                        "日报采集时间预算已用完",
                    }
                    reason = str(exc) if isinstance(exc, ReportError) and str(exc) in safe_reasons else type(exc).__name__
                    retryable = isinstance(exc, ReportError) and exc.status == 503
                    collection_failure(state, day, reason, retryable=retryable,
                                       error_type=type(exc).__name__)
                    if retryable:
                        raise ValueError("daily_report_sources_incomplete") from exc
                    raise
            if send or prepare:
                report["count_source"] = count_source
                report["income_source"] = income
                try:
                    require_complete(report)
                    require_income(report, income)
                except ValueError as exc:
                    # Preserve safe source diagnostics before any batch is frozen.
                    collection_failure(state, day, str(exc), quality=report["quality"], retryable=True)
                    raise
            if prepare:
                report["prepared_at"] = datetime.now(BEIJING).isoformat()
            cards = build_cards(report, CHAT_ID)
            if prepare:
                path = prepared.save(state, day, CHAT_ID, report)
                print(json.dumps(dict(status="prepared", date=day, prepared_at=report["prepared_at"],
                                      path=str(path)), ensure_ascii=False), flush=True)
                return 0
            if store:
                store.freeze(day, CHAT_ID, report, cards)
        folder = state / ("reports" if send else "previews") / day
        folder.mkdir(parents=True, exist_ok=True)
        atomic_write(folder / "report.json", json.dumps(report, ensure_ascii=False, indent=2))
        atomic_write(folder / "cards.json", json.dumps(cards, ensure_ascii=False, indent=2))
        atomic_write(folder / "card.json", json.dumps(cards[0], ensure_ascii=False, separators=(",", ":")))
        atomic_write(folder / "preview.html", preview_html(cards))
        print(json.dumps(dict(
            status="ready", date=day, totals=report["totals"], fragments=len(cards),
            card_bytes=[payload_size(card, CHAT_ID) for card in cards], path=str(folder),
            cards_sha256=hashlib.sha256(json.dumps(cards, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        ), ensure_ascii=False), flush=True)
        if not send:
            return 0
        require_complete(report)
        receipt = deliver(store, day, CHAT_ID,
                          lambda card, request_uuid: send_card(args.feishu_config, CHAT_ID, card, request_uuid))
        atomic_write(folder / "receipt.json", json.dumps(receipt, ensure_ascii=False, indent=2))
        print(json.dumps(dict(date=day, **receipt), ensure_ascii=False), flush=True)
        return 0
    finally:
        if store:
            store.close()
        if handle:
            handle.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (DefiniteFailure, DeliveryUnknown) as exc:
        print(json.dumps(dict(status="failed", reason=str(exc))), file=sys.stderr)
        raise SystemExit(2)
    except Exception as exc:
        print(json.dumps(dict(status="failed", reason=type(exc).__name__)), file=sys.stderr)
        raise SystemExit(1)
