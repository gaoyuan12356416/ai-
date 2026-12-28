"""Daily cover scheduler using the existing in-process authenticated screenshot worker."""
import argparse
import datetime as dt
import json
import sys
import threading

from run import STAGE, BatchAuth, load_backend


def report(**fields):
    print(json.dumps(fields, ensure_ascii=False, sort_keys=True), flush=True)


def schedule(app, actor, planner, daily, submit):
    # The API's normal accept path writes the task before starting its worker.
    # Never treat a local exception after acceptance as a definite rejection.
    def accept(_url, session, aid, cid, _timeout):
        try:
            result = app.submit_screenshot_job({"app_id": aid, "content_id": cid}, session)
        except Exception as exc:
            report(app_id=aid, content_id=cid, submit_error=type(exc).__name__)
            return 500, {}
        try:
            app.append_audit_log(session, "create_screenshot_job", "screenshot_job",
                                 result["job_id"], result)
        except Exception as exc:
            report(audit_error=type(exc).__name__, job_id=result.get("job_id"))
        return 202, result

    args = planner.build_parser().parse_args([])
    args.date = (dt.date.fromisoformat(daily.today()) - dt.timedelta(days=1)).isoformat()
    args.dry_run = not submit
    failures = 0
    accepted = []
    try:
        for profile in planner.DAILY_PROFILES:
            try:
                summary = daily.run_daily(planner.profile_args(args, profile), planner.fetch_candidates,
                                          lambda: actor, accept)
                accepted.extend(item["job_id"] for item in summary["submitted"])
                failures += summary["failed_count"]
                report(**summary)
            except Exception as exc:
                failures += 1
                report(app_id=profile["app_id"], scheduler_error=type(exc).__name__)
    finally:
        # Screenshot workers are daemon threads. Keep the process alive through
        # rendering, upload and ingestion confirmation, including partial batches.
        for worker in threading.enumerate():
            if worker.name.startswith("screenshot-job-"):
                worker.join()
    for job_id in accepted:
        try:
            status = app.fetch_screenshot_job_row(job_id)["status"]
        except Exception:
            status = "unknown"
        report(job_id=job_id, status=status)
        failures += int(status != "done")
    return int(bool(failures))


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--submit", action="store_true", help="Create eligible jobs. Default is a read-only preview.")
    args = cli.parse_args()
    app, _ = load_backend()
    sys.path.insert(0, str(STAGE / "scripts"))
    import auto_submit_cover_synthesis as planner
    from features import daily_screenshot as daily
    planner.load_env_file(planner.DEFAULT_ENV_FILE)
    actor = app.DramaMaterialHandler._api_token_session(BatchAuth())
    if not app.has_module_permission(actor, "cover_synthesis"):
        raise PermissionError("cover_synthesis")
    return schedule(app, actor, planner, daily, args.submit)


if __name__ == "__main__":
    sys.exit(main())
