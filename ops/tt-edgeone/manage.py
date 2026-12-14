"""Scoped origin deployment, IP-range refresh and ledger-preserving rollback."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
from cloud import call, HOST, ROOT, ZONE

SOURCE = Path(__file__).resolve().parents[2]
ANALYTICS = Path('/mnt/data-disk/tt-landing-analytics')
MANIFEST = ROOT/'origin-manifest.json'
FORMAT = Path('/etc/nginx/conf.d/00-tt-edgeone-format.conf')
ORIGIN = Path('/etc/nginx/default.d/00-tt-edgeone-origin.conf')
LOG_LOCATION = Path('/etc/nginx/snippets/tt-edgeone-log-ingest.conf')
GY = Path('/etc/nginx/conf.d/gy.g2flow.com.conf')
CURRENT = ANALYTICS/'current'
COLLECTOR_OVERRIDE = Path('/etc/systemd/system/tt-landing-collect.service.d/zz-tt-edgeone.conf')
COLLECTOR_CONFIG = '[Service]\nWorkingDirectory=/mnt/data-disk/tt-landing-analytics/current\n'


def run(*args):
    return subprocess.check_output([str(x) for x in args], stderr=subprocess.STDOUT, text=True)


def atomic(path, data, mode=0o644):
    path = Path(path)
    temporary = path.with_name('.' + path.name + '.tt-edgeone-new')
    temporary.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def networks():
    response = call('DescribeOriginACL', {'ZoneId':ZONE})
    info = response['OriginACLInfo']
    assert info['Status'] == 'online' and HOST in info['L7Hosts']
    values = []
    for key in ('CurrentOriginACL','NextOriginACL'):
        if info.get(key):
            for family in ('IPv4','IPv6'):
                values += info[key]['EntireAddresses'].get(family, [])
    nets = sorted({str(ipaddress.ip_network(value)) for value in values})
    assert nets and all(ipaddress.ip_network(n).prefixlen > 0 for n in nets)
    return nets, response


def configs(nets):
    geo = 'geo $realip_remote_addr $tt_eo_trusted {\n    default 0;\n' + ''.join('    %s 1;\n' % n for n in nets) + '}\n'
    fmt = geo + '''map "$host:$tt_eo_trusted" $tt_eo_request_id {
    default "-";
    "ai.yingliangads.com:1" $http_eo_log_uuid;
}
log_format tt_edgeone '$remote_addr - $remote_user [$time_local] "$request" '
                      '$status $body_bytes_sent "$http_referer" '
                      '"$http_user_agent" "$http_x_forwarded_for" "eo=$tt_eo_request_id"';
log_format tt_edgeone_delivery '$time_iso8601 status=$status upstream=$upstream_status '
                              'bytes=$request_length seconds=$request_time';
'''
    origin = ('# Only the AI/default vhosts include this directory.\nreal_ip_header EO-Connecting-IP;\n'
              'real_ip_recursive off;\n' + ''.join('set_real_ip_from %s;\n' % n for n in nets)
              + 'access_log /var/log/nginx/access.log tt_edgeone;\n' + '''
location = /__edgeone_canary {
    access_log off;
    client_max_body_size 32m;
    proxy_pass http://127.0.0.1:18948;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_cache off;
    proxy_read_timeout 180s;
}
''')
    logs = '''location = /__edgeone_log_ingest {
    access_log /var/log/nginx/tt-edgeone-delivery.log tt_edgeone_delivery;
    client_max_body_size 32m;
    proxy_pass http://127.0.0.1:18948;
    proxy_cache off;
    proxy_read_timeout 40s;
}
'''
    return fmt, origin, logs


def prepare():
    assert run('findmnt','-no','UUID','/mnt/data-disk').strip() == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage(ANALYTICS).free > 512*1024**2
    ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(ROOT, 0o700)


def deploy():
    prepare()
    assert not MANIFEST.exists(), 'Deployment already has a manifest; use explicit resume/readback.'
    revision = run('git','-C',SOURCE,'rev-parse','HEAD').strip()
    previous = CURRENT.resolve()
    assert previous.name == 'b7a44ac90dc253119c44586e3330abd2355c7c0f', 'Analytics release changed; merge current implementation.'
    # The report currently running must be replaced; publishing services are not touched.
    nets, receipt = networks()
    fmt, origin, logs = configs(nets)
    for path in (FORMAT, ORIGIN, LOG_LOCATION):
        assert not path.exists(), 'Existing EdgeOne source configuration requires review.'
    gy = GY.read_text()
    assert 'tt-edgeone-log-ingest.conf' not in gy
    gy_new, count = re.subn(r'(server_name\s+gy\.g2flow\.com\s*;)',
                            r'\1\n    include /etc/nginx/snippets/tt-edgeone-log-ingest.conf;', gy)
    assert count in (1,2), 'Unexpected direct log delivery virtual host'
    changes = {FORMAT:fmt, ORIGIN:origin, LOG_LOCATION:logs, GY:gy_new,
               Path('/etc/systemd/system/tt-edgeone-log-receiver.service'):(SOURCE/'deploy/tt-edgeone-log-receiver.service').read_text()}
    COLLECTOR_OVERRIDE.parent.mkdir(parents=True, exist_ok=True)
    changes[COLLECTOR_OVERRIDE] = COLLECTOR_CONFIG
    for dest in (Path('/usr/share/nginx/html'), Path('/root/drama_material_service/static')):
        target = dest/'tt-landing-report.js'
        assert digest(target) == digest(previous/'static/tt-landing-report.js'), 'Report asset changed'
        changes[target] = (SOURCE/'static/tt-landing-report.js').read_bytes()
    for name in ('tt-edgeone-ip-sync.service','tt-edgeone-ip-sync.timer'):
        changes[Path('/etc/systemd/system')/name] = (SOURCE/'deploy'/name).read_text()
    records = []
    for i,(path,data) in enumerate(changes.items()):
        backup = ROOT/('origin-backup-%s' % i)
        old = digest(path)
        if old is not None:
            shutil.copy2(path, backup)
        raw = data if isinstance(data,bytes) else data.encode()
        records.append(dict(path=str(path),old=old,new=hashlib.sha256(raw).hexdigest(),backup=str(backup)))
    manifest = dict(revision=revision,previous=str(previous),source=str(SOURCE),files=records)
    atomic(MANIFEST,json.dumps(manifest,indent=2),0o600)
    atomic(ROOT/'origin-acl.json',json.dumps(receipt,indent=2),0o600)
    private = ANALYTICS/'edgeone-private.json'
    assert not private.exists(), 'Preserve the existing delivery credential'
    atomic(private,json.dumps(dict(access_id='tt-edgeone-' + secrets.token_hex(8),
                                   access_key=secrets.token_hex(16),canary_enabled=True)),0o600)
    for path,data in changes.items():
        atomic(path,data)
    try:
        print(run('nginx','-t').strip())
    except Exception:
        restore_files(manifest)
        raise
    new = CURRENT.with_name('current.edgeone-new')
    new.symlink_to(SOURCE,target_is_directory=True)
    os.replace(new,CURRENT)
    print(run('systemctl','daemon-reload').strip())
    print(run('systemctl','enable','--now','tt-edgeone-log-receiver.service','tt-edgeone-ip-sync.timer').strip())
    print(run('systemctl','restart','tt-landing-report.service').strip())
    print(run('systemctl','reload','nginx').strip())
    print(run('systemctl','start','tt-landing-collect.service').strip())
    print(json.dumps(dict(revision=revision,previous=str(previous),networks=len(nets),dns_changed=False)))


def restore_files(manifest):
    for item in reversed(manifest['files']):
        path = Path(item['path'])
        assert digest(path) in (item['new'],item['old']), 'Concurrent config update: ' + str(path)
        if item['old'] is not None:
            atomic(path,Path(item['backup']).read_bytes())
        elif path.exists():
            path.unlink()


def collector():
    """Resume an installed rollout when an older service drop-in overrides its code."""
    manifest = json.loads(MANIFEST.read_text())
    assert CURRENT.resolve() == SOURCE
    records = [x for x in manifest['files'] if x['path'] == str(COLLECTOR_OVERRIDE)]
    if not records:
        assert not COLLECTOR_OVERRIDE.exists(), 'Preserve concurrent collector configuration'
        manifest['files'].append(dict(path=str(COLLECTOR_OVERRIDE), old=None,
            new=hashlib.sha256(COLLECTOR_CONFIG.encode()).hexdigest(),
            backup=str(ROOT/'origin-backup-collector')))
        atomic(MANIFEST, json.dumps(manifest, indent=2), 0o600)
    COLLECTOR_OVERRIDE.parent.mkdir(parents=True, exist_ok=True)
    atomic(COLLECTOR_OVERRIDE, COLLECTOR_CONFIG)
    run('systemctl', 'daemon-reload')
    actual = run('systemctl', 'show', 'tt-landing-collect.service', '-p', 'WorkingDirectory', '--value').strip()
    assert actual == str(CURRENT)
    print(run('systemctl', 'start', 'tt-landing-collect.service').strip())
    print('Collector uses the EdgeOne-aware release; existing ranking behavior retained.')


def rollback():
    manifest = json.loads(MANIFEST.read_text())
    # DNS must be rolled back first. Keep event and edge delivery databases intact.
    dns = call('DescribeRecord',{'Domain':'yingliangads.com','RecordId':2279687298},'dnspod')['RecordInfo']
    assert dns['RecordType'] == 'A' and dns['Value'] == '43.166.187.96'
    assert CURRENT.resolve() == Path(manifest['source'])
    run('systemctl','disable','--now','tt-edgeone-ip-sync.timer','tt-edgeone-log-receiver.service')
    restore_files(manifest)
    new = CURRENT.with_name('current.edgeone-rollback')
    new.symlink_to(manifest['previous'],target_is_directory=True)
    os.replace(new,CURRENT)
    run('nginx','-t')
    run('systemctl','daemon-reload')
    run('systemctl','restart','tt-landing-report.service')
    run('systemctl','reload','nginx')
    print('Restored origin config and report code; all ledgers retained.')


def sync():
    prepare()
    manifest = json.loads(MANIFEST.read_text())
    assert CURRENT.resolve() == Path(manifest['source'])
    nets, receipt = networks()
    fmt, origin, logs = configs(nets)
    updates = {FORMAT:fmt, ORIGIN:origin, LOG_LOCATION:logs}
    originals = {p:p.read_bytes() for p in updates}
    if all(originals[p] == data.encode() for p,data in updates.items()):
        print('Origin ranges unchanged')
        return
    for p,data in updates.items():
        old = next(x for x in manifest['files'] if x['path'] == str(p))
        assert digest(p) == old['new'], 'Concurrent origin configuration change'
        atomic(p,data)
    try:
        run('nginx','-t')
        run('systemctl','reload','nginx')
    except Exception:
        for p,data in originals.items():
            atomic(p,data)
        raise
    for record in manifest['files']:
        if Path(record['path']) in updates:
            record['new'] = digest(Path(record['path']))
    atomic(MANIFEST,json.dumps(manifest,indent=2),0o600)
    atomic(ROOT/'origin-acl.json',json.dumps(receipt,indent=2),0o600)
    print('Updated trusted origin ranges',len(nets))


def finalize():
    p = ANALYTICS/'edgeone-private.json'
    data = json.loads(p.read_text())
    data['canary_enabled'] = False
    atomic(p,json.dumps(data),0o600)
    print('Temporary compatibility canary disabled')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('action',choices=['deploy','rollback','sync','finalize','collector'])
    a = p.parse_args()
    globals()[a.action]()
