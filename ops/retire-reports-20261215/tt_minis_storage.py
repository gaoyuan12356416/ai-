#!/usr/bin/env python3
"""Preserve the data-disk launcher used by unrelated analysis jobs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

MOUNT = Path('/mnt/data-disk')
EXPECTED_UUID = '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
STORAGE = MOUNT / 'tt-minis-storage'


def prepare_storage():
    uuid = subprocess.check_output(
        ['findmnt', '-no', 'UUID', '-T', str(MOUNT)], timeout=5, text=True
    ).strip()
    if not MOUNT.is_mount() or uuid != EXPECTED_UUID:
        raise RuntimeError('Data disk missing or UUID mismatch')
    if not os.access(MOUNT, os.W_OK) or shutil.disk_usage(MOUNT).free < 1024**3:
        raise RuntimeError('Data disk not writable or insufficient space')
    tmp = STORAGE / 'tmp'
    if tmp.resolve() != tmp:
        raise RuntimeError('Unexpected scratch path')
    tmp.mkdir(parents=True, exist_ok=True)
    if tmp.stat().st_dev != MOUNT.stat().st_dev:
        raise RuntimeError('Scratch device mismatch')
    os.environ.update(TMPDIR=str(tmp), SQLITE_TMPDIR=str(tmp))
    return tmp


def main(args):
    if args == ['check']:
        print(json.dumps({'ok': True, 'tmp': str(prepare_storage())}))
    elif args and args[0] == 'exec':
        cmd = args[2:] if args[1:2] == ['--'] else args[1:]
        if not cmd:
            raise SystemExit('exec requires a command')
        prepare_storage()
        os.execvp(cmd[0], cmd)
    else:
        raise SystemExit('The TT Minis dashboard was retired. Only check and exec remain.')


if __name__ == '__main__':
    main(sys.argv[1:])
