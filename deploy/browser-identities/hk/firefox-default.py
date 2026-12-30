"""Use a proven image for future profiles and one stopped Chrome identity.

Run inside the staged release with the manager venv. Undo only these two
markers. Browser data, existing bindings and profiles created since stay intact.
"""
import json
import os
import re
import sys
from pathlib import Path

release = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(release))

from features.browser_identities.runtime import firefox_marker
from features.browser_identities.store import Store


def main(action, source_id=None, target_id=None):
    os.umask(0o077)
    root = release.parent.parent
    state = root / "state"
    backup = root / "rollouts" / ("firefox-" + release.name)
    manifest = backup / "firefox.json"
    if not (state / "browser.sqlite3").is_file() or action not in ("apply", "rollback"):
        raise SystemExit("Expected a staged manager release and apply or rollback")
    store = Store(state)
    template = store.firefox_template
    if action == "rollback":
        config = json.loads(manifest.read_text())
        target_id, image = config["target"], config["image"]
    else:
        source = firefox_marker(template.parent, source_id)
        if not source_id or not target_id or source.is_symlink():
            raise SystemExit("Specify the Firefox reference and the stopped target profile IDs")
        image = source.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise SystemExit("Invalid image")
    target = firefox_marker(template.parent, target_id)
    with store._db(write=True) as db:
        row = db.execute("SELECT * FROM profiles WHERE id=?", (target_id,)).fetchone()
        if (not row or row["desired"] != "stopped" or row["state"] != "stopped"
                or row["pending"] is not None or target.parent.is_symlink()
                or target.with_name("windows-pilot.image").exists()):
            raise SystemExit("The target is not a stopped, stable desktop")
        if action == "apply":
            if target.exists() or target.is_symlink() or template.exists() or template.is_symlink():
                raise SystemExit("An existing engine selection would be overwritten")
            backup.mkdir(parents=True, exist_ok=True)
            with manifest.open("x") as dst:
                json.dump(dict(target=target_id, image=image), dst)
            with template.open("x", encoding="ascii") as dst:
                dst.write(image + "\n")
            try:
                store._initialize_browser(target_id)
            except Exception:
                template.rename(backup / "failed-default.image")
                raise
        else:
            for path in (template, target):
                if path.is_symlink() or path.read_text(encoding="ascii").strip() != image:
                    raise SystemExit("Selection changed after rollout")
            for path in (template, target):
                path.rename(backup / path.name)
        engine = "Firefox" if action == "apply" else "Chrome"
        store._log(db, dict(id="system", name="系统", tenant=row["tenant"]),
                   "profile.browser", target_id, engine)
        print(row["name"], engine, "default", store.default_browser)


if __name__ == "__main__":
    main(*sys.argv[1:])
