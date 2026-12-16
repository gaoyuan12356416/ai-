"""Pin the inventory dialog update to the live Shorts page and shared asset versions."""
import argparse
import importlib.util
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT/'ops/youtube-shorts-1216/deploy_static.py'
spec = importlib.util.spec_from_file_location('static_installer', TOOL)
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
ui.BASE = '5564a9726e0a5eb59b316d1bc6aa9da0f1796e23'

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
