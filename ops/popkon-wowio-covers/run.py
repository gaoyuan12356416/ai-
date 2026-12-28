"""Run only the approved cover batch. No listener, cron changes or API restart."""
import argparse
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading

LIVE = Path("/root/drama_material_service")
STAGE = Path(__file__).resolve().parents[2]
TARGETS = (
    ("3434", "391161677753810944", "Plus-Size Luna, Two Alphas Said No"),
    ("3613", "391161682203975680", "My Sister Wanted My Fiance I Said Yes"),
    ("3434", "392243835318767616", "Go Feral for Me, Alpha King"),
    ("3613", "392559825718026240", "On Christmas Eve, He Gave My Seat to her Dog"),
    ("3434", "391438598169366528", "The Little Wolf Pup Ayla Who Came Knocking"),
    ("3613", "392525734209585152", "He Gave His Ex My Seat"),
)


def load_backend():
    # Inherit only the job settings of the current API. Never log secret values.
    pid = int(subprocess.check_output(
        ["systemctl", "show", "drama-material-api", "-p", "MainPID", "--value"]))
    keys = ("DRAMA_DB_", "ADMIN_MAPPING_MYSQL_", "AD_MATERIAL_SOURCE_", "COS_",
            "DRAMA_SCREENSHOT_", "CODEX_SCREENSHOT_", "SCREENSHOT_", "AI_COVER_SOURCE_",
            "DRAMA_JOB_", "DRAMA_PUBLIC_", "DRAMA_SOURCE_", "JOB_AUTO_RETRY_")
    for item in Path("/proc/%d/environ" % pid).read_bytes().split(b"\0"):
        key, _, val = item.partition(b"=")
        if key.decode().startswith(keys):
            os.environ[key.decode()] = val.decode()
    if os.environ.get("DRAMA_DB_PORT") != "63350":
        raise RuntimeError("expected the read replica")
    os.chdir(LIVE)
    sys.path.insert(0, str(LIVE))
    import features
    features.__path__.insert(0, str(STAGE / "features"))
    import app
    from features import cover_material_source as upload, screenshot_products as products
    if any(Path(mod.__file__).resolve().parent != STAGE / "features" for mod in (upload, products)):
        raise RuntimeError("incorrect module resolution")
    # Use the existing upload configuration checks without making any POST.
    upload.Client(os.environ)
    upload.Catalog(os.environ)
    return app, upload


class BatchAuth:
    def _request_api_token(self):
        from scripts.auto_submit_cover_synthesis import api_token
        return api_token()


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--submit", action="store_true")
    args = cli.parse_args()
    app, upload = load_backend()
    actor = app.DramaMaterialHandler._api_token_session(BatchAuth())
    if not app.has_module_permission(actor, "cover_synthesis"):
        raise PermissionError("cover_synthesis")
    jobs = []
    failures = []
    try:
        for aid, cid, title in TARGETS:
            try:
                existing = app.find_duplicate_screenshot_job(aid, cid)
                if existing:
                    print("existing", aid, cid, existing["job_id"], existing["status"], flush=True)
                    jobs.append(existing["job_id"])
                    continue
                source = app.validate_screenshot_request(aid, cid)
                if (source["drama_name"] != title or source["app_id"] != aid
                        or source["app"] != upload.PRODUCTS[int(aid)]
                        or upload.canonical_language(source["language"]) != "en"):
                    raise ValueError("unexpected product, drama or language")
                print("ready", aid, cid, title, flush=True)
                if not args.submit:
                    continue
                result = app.submit_screenshot_job(dict(app_id=aid, content_id=cid), actor)
                jobs.append(result["job_id"])
                print("submitted", aid, cid, result["job_id"], flush=True)
                app.append_audit_log(actor, "create_screenshot_job", "screenshot_job",
                                     result["job_id"], result)
            except Exception as exc:
                failures.append(cid)
                print("check", aid, cid, type(exc).__name__, flush=True)
                logging.exception("Cover batch item %s", cid)
    finally:
        # Native workers are daemon threads. Join them before closing the batch.
        for worker in threading.enumerate():
            if worker.name.startswith("screenshot-job-"):
                worker.join()
    for jid in jobs:
        status = app.fetch_screenshot_job_row(jid)["status"]
        print("result", jid, status, flush=True)
        if status != "done":
            failures.append(jid)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
