"""Switch the two report assets and the local read-only gateway, leaving publishers running.

The staged directory contains backend/ (verified sources), compute/ (a copy of the
previous reader with just gateway.py, prepared_views.py and its revision updated)
and frontend/ (this checkout). Run with check, apply, check-rollback or rollback.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import deploy_ui as ui

BASE = Path(__file__).resolve().parents[3]
LINK = Path('/mnt/data-disk/gpu-backend-offload-20261123/social96/current')
READER = 'ai-backend-social96-compute.service'
TIMER = 'social-report-prepare-options.timer'
UNITS = [Path('/etc/systemd/system') / ('social-report-prepare-options.' + ext) for ext in ('service','timer')]
PREVIOUS = BASE / 'previous.json'
ui.BASE = BASE
ui.NAMES = ['social-analytics.js','social-analytics.html']


def systemctl(*args):
    subprocess.run(['systemctl', *args], check=True)


def switch(target):
    tmp = LINK.with_name('current.filters-' + str(os.getpid()))
    tmp.symlink_to(target)
    os.replace(tmp, LINK)
    systemctl('restart', READER)
    for _ in range(50):
        status = subprocess.run(['curl','-s','-o','/dev/null','--max-time','2','-w','%{http_code}',
                                 'http://127.0.0.1:19990/api/social-analytics/options'], stdout=subprocess.PIPE)
        if status.stdout == b'401':
            systemctl('is-active', READER)
            return
        time.sleep(.2)
    raise RuntimeError('read gateway did not become ready')


def verify(condition, path):
    if not condition:
        raise RuntimeError('unexpected release state: ' + str(path))


def main(action):
    if action in ('ui-check','ui-apply','ui-rollback'):
        ui.main(action[3:], 'filters')
        return
    if action not in ('check','apply','check-rollback','rollback'):
        raise ValueError(action)
    new = BASE / 'compute'
    sources = BASE / 'backend'
    modules = ['features/gpu_offload/gateway.py','features/gpu_offload/local_social.py',
               'features/social_analytics/prepared_views.py']
    for name in modules:
        verify(ui.digest(new / name) and ui.digest(new / name) == ui.digest(sources / name), name)
    if action in ('check-rollback','rollback'):
        previous = json.loads(PREVIOUS.read_text())
        old = Path(previous['path'])
        verify(LINK.resolve() == new and old.is_dir(), LINK)
        for name, sha in previous['files'].items():
            verify(ui.digest(old / name) == sha, name)
        for unit in UNITS:
            verify(ui.digest(unit) == ui.digest(sources / 'deploy' / unit.name), unit)
        for index, root in enumerate(ui.ROOTS):
            for name in ui.NAMES:
                before, after = ui.ASSETS[name]
                verify(ui.digest(root / name) == after, root / name)
                verify(ui.digest(BASE / 'ui-filters/before' / str(index) / name) == before, name)
        if action == 'check-rollback':
            print('Rollback verified', old)
            return
        ui.main('rollback','filters')
        if previous['installed_units']:
            systemctl('disable','--now',TIMER)
        switch(old)
        if previous['installed_units']:
            for unit in UNITS:
                unit.unlink()
            systemctl('daemon-reload')
        return

    old = LINK.resolve(strict=True)
    verify(old != new and not PREVIOUS.exists(), old)
    install_units = not any(unit.exists() for unit in UNITS)
    for unit in UNITS:
        verify(not unit.is_symlink(), unit)
        if not install_units:
            verify(ui.digest(unit) == ui.digest(sources / 'deploy' / unit.name), unit)
    if not install_units:
        systemctl('is-active', TIMER)
    ui.main('check','filters')
    if action == 'check':
        return
    PREVIOUS.write_text(json.dumps(dict(path=str(old), installed_units=install_units, files={
        name:ui.digest(old / name) for name in modules + ['runtime.json']}), indent=2))
    installed = []
    try:
        if install_units:
            for unit in UNITS:
                shutil.copyfile(sources / 'deploy' / unit.name,unit)
                installed.append(unit)
                unit.chmod(0o644)
            systemctl('daemon-reload')
        verify(LINK.resolve() == old, LINK)
        switch(new)
        if install_units:
            systemctl('enable','--now',TIMER)
        systemctl('is-active',TIMER)
        ui.main('apply','filters')
    except Exception:
        if LINK.resolve() == new:
            if install_units:
                subprocess.run(['systemctl','disable','--now',TIMER])
            switch(old)
        for unit in installed:
            if ui.digest(unit) == ui.digest(sources / 'deploy' / unit.name):
                unit.unlink()
        if installed:
            systemctl('daemon-reload')
        raise


if __name__ == '__main__':
    main(sys.argv[1])
