"""Pin the shared static-only installer to the activated navigation release."""
import argparse
import importlib.util
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT/'ops/youtube-shorts-1216/deploy_static.py'
spec = importlib.util.spec_from_file_location('static_installer', TOOL)
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
ui.BASE = 'cc123ec532119550b4ac1d6bf721811d8ecf91c5'

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('check','apply','verify','rollback'))
    parser.add_argument('commit')
    args = parser.parse_args()
    ui.require(ROOT.is_relative_to(ui.DISK) and subprocess.check_output(
        ['findmnt','-n','-o','UUID',str(ui.DISK)], text=True).strip()==ui.UUID, 'Wrong staging disk')
    script = Path(__file__).resolve()
    ui.require(ui.read(script)==ui.git('show','HEAD:'+script.relative_to(ROOT).as_posix()), 'Installer drift')
    ui.deploy(args.action, args.commit)
