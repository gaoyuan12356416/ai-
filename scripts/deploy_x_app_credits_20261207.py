"""Deploy only credits and the OAuth hook; retain every live publishing module.

Run from the exact GitHub checkout on CPU. Service activation uses installed
ExecStop/ExecStartPost barriers. Never restore a DB or credentials on rollback.
"""
import hashlib
import json
import os
from pathlib import Path
import py_compile
import shutil
import subprocess

SOURCE = Path(__file__).resolve().parents[1]
ROOT = Path('/mnt/data-disk/x-api-alignment-20261207')
OWNER = Path('/opt/x-post-automation/current')
MONITOR = Path('/mnt/data-disk/x-api-credit-monitor/current')
OLD = '    from features.x_accounts.credits import fetch_current_credits\n    return fetch_current_credits(os.environ.get("X_BILLING_BEARER_TOKEN", ""), OAUTH_APP_NAME)'
NEW = '    from features.x_accounts.credits import fetch_owner_credits\n    return fetch_owner_credits(sys.modules[__name__])'


def switch(link, target):
    tmp = link.with_name(link.name + '.credit-repair')
    tmp.symlink_to(target)
    tmp.replace(link)


def main():
    commit = subprocess.check_output(['git', '-C', str(SOURCE), 'rev-parse', 'HEAD'], text=True).strip()
    assert not subprocess.check_output(['git', '-C', str(SOURCE), 'status', '--porcelain'], text=True).strip()
    assert subprocess.check_output(['findmnt', '-no', 'UUID', '/mnt/data-disk'], text=True).strip() == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    ROOT.chmod(0o755)  # Service users can traverse releases; backups stay 0700.
    (ROOT/'backups').chmod(0o700)
    release = ROOT/'releases'/commit[:12]
    release.mkdir(parents=True, mode=0o755)
    previous_owner, previous_monitor = str(OWNER.resolve()), str(MONITOR.resolve())
    # Full independent copies, never hardlink mutable production source files.
    for label, origin in [('owner', OWNER), ('monitor', MONITOR)]:
        subprocess.run(['cp', '-a', '--reflink=auto', str(origin.resolve()), str(release/label)], check=True)
    candidate = release/'owner'
    oauth = candidate/'features/x_accounts/oauth_service.py'
    text = oauth.read_text()
    assert text.count(OLD) == 1
    oauth.write_text(text.replace(OLD, NEW))
    shutil.copy2(SOURCE/'features/x_accounts/credits.py', candidate/'features/x_accounts/credits.py')
    updated = [oauth, candidate/'features/x_accounts/credits.py']
    for rel in ['scripts/x_app_credit_monitor.py', 'scripts/x_live_credit_monitor.py']:
        updated.append(shutil.copy2(SOURCE/rel, release/'monitor'/rel))
    for p in updated:
        py_compile.compile(str(p), doraise=True)
    manifest = {'commit': commit, 'previous_owner': previous_owner, 'previous_monitor': previous_monitor,
                'candidate_owner': str(candidate), 'candidate_monitor': str(release/'monitor')}
    (ROOT/'code-deployment.json').write_text(json.dumps(manifest, indent=2))
    # Existing owner barrier drains all uploads that require its token service.
    subprocess.run(['systemctl', 'stop', 'x-post-automation.service'], check=True)
    try:
        switch(OWNER, candidate)
        subprocess.run(['systemctl', 'start', 'x-post-automation.service'], check=True)
    except BaseException:
        switch(OWNER, previous_owner)
        subprocess.run(['systemctl', 'start', 'x-post-automation.service'], check=True)
        raise
    pid = subprocess.check_output(['systemctl','show','x-post-automation.service','-p','MainPID','--value'],text=True).strip()
    env = dict(v.decode().split('=', 1) for v in (Path('/proc')/pid/'environ').read_bytes().split(b'\0') if b'=' in v)
    config = Path('/mnt/data-disk/x-api-credit-monitor/config.json')
    value = json.loads(config.read_text())
    value['expected_client_id_sha256'] = hashlib.sha256(env['X_CLIENT_ID'].encode()).hexdigest()
    tmp = config.with_suffix('.json.credit-repair')
    tmp.write_text(json.dumps(value, ensure_ascii=True)+'\n'); tmp.chmod(0o600); tmp.replace(config)
    switch(MONITOR, release/'monitor')
    # Rollback changes code/config only; keep live monitor state and all receipts.
    rollback = ROOT/'rollback-code.sh'
    rollback.write_text('#!/bin/sh\nset -eu\nsystemctl stop x-post-automation.service\nln -sfn '+previous_owner+' '+str(OWNER)+'\nsystemctl start x-post-automation.service\nln -sfn '+previous_monitor+' '+str(MONITOR)+'\ncp '+str(ROOT/'backups/config.json')+' '+str(config)+'\npython3 /opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py restore --baseline '+str(ROOT/'schedulers-before.json')+' --wait-seconds 25 --output '+str(ROOT/'schedulers-rollback.json')+'\n')
    rollback.chmod(0o700)
    print(json.dumps(manifest))


if __name__ == '__main__':
    main()
