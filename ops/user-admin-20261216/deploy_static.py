"""Apply the user directory search and preset UI refinement on top of the API rollout."""
import argparse
import importlib.util
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("static_release", ROOT / "ops/youtube-shorts-1216/deploy_static.py")
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
ui.BASE = "56938fcdb1bdd86a7b6d4e3f2569307f7fb1a7bc"
ui.NAMES = ("admin-users.js", "admin-users.css", "index.html")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "apply", "verify", "rollback"))
    args = parser.parse_args()
    disk = subprocess.check_output(["findmnt", "-n", "-o", "UUID", str(ui.DISK)], text=True).strip()
    ui.require(ROOT.is_relative_to(ui.DISK) and disk == ui.UUID, "Wrong staging disk")
    script = Path(__file__).resolve()
    ui.require(ui.read(script) == ui.git("show", "HEAD:" + script.relative_to(ROOT).as_posix()), "Installer drift")
    subprocess.run(["node", "--check", str(ROOT / "static/admin-users.js")], check=True)
    ui.deploy(args.action, ui.git("rev-parse", "HEAD").decode().strip())
