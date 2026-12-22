"""Retire only the inventoried artifacts, using the private pre-cutover archives on the CPU."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
from pathlib import Path
import shutil
import sys
import zipfile

from cutover import BASE, DISK, LINK, NEW, PLAN, REPORT, SERVICE, TIMER, WORK, host, require, run

DIRECTORIES = ('ai-image-daily', 'ai-image-daily-v3', 'deploy/ai-image-daily', 'ai-ops-20261214/daily-preview')
PREFIXES = ('codex-artifacts/html/ai-image-daily/', 'codex-artifacts/html/dramawave-ai-image-daily/')


def publisher():
    # Reuse the verified bucket mapping and SDK settings, never archive credentials.
    logging.disable(logging.CRITICAL)
    sys.path.insert(0, str(REPORT/'ops/ai-image-daily'))
    import report
    return report.Publisher(report.config('/root/drama_material_service/.env'))


def inventory(pub):
    rows = {}
    for prefix in PREFIXES:
        marker = ''
        while True:
            page = pub.client.list_objects(Bucket=pub.bucket, Prefix=prefix, Marker=marker, MaxKeys=1000)
            for item in page.get('Contents', []):
                key = item['Key']
                require(key.startswith(prefix) and key not in rows, 'unexpected object')
                rows[key] = (int(item['Size']), item['ETag'].strip('"'), item['LastModified'])
            if str(page.get('IsTruncated')).lower() != 'true':
                break
            marker = page['NextMarker']
    return rows


def verify_archive(name):
    path = BASE/name
    expected = (BASE/(name+'.sha256')).read_text().split()[0]
    require(run('sha256sum', str(path)).split()[0] == expected, 'backup changed: '+name)


def manifest(z):
    meta = json.loads(z.read('manifest.json'))
    for key, entry in meta.items():
        require(key.startswith(PREFIXES) and '..' not in key and str(Path(key)) == key, key)
        require(hashlib.sha256(z.read(key)).hexdigest() == entry['sha256'], key)
    require(len(meta) == 2245 and sum(e['size'] for e in meta.values()) == 66290467,
            'inventory does not match reviewed report')
    return meta


def withdraw(apply):
    verify_archive('cos.zip')
    with zipfile.ZipFile(BASE/'cos.zip') as z:
        meta = manifest(z)
    pub = publisher()
    actual = inventory(pub)
    expected = {k: (m['size'], m['etag'], m['modified']) for k,m in meta.items()}
    require(actual == expected, 'COS changed; reconcile original receipts before proceeding')
    print('verified COS backup', len(meta))
    if not apply:
        return
    keys = sorted(meta, key=lambda k: (k not in [p+'index.html' for p in PREFIXES], k))
    with (BASE/'withdrawals.jsonl').open('x') as receipt:
        for offset in range(0, len(keys), 500):
            batch = keys[offset:offset+500]
            response = pub.client.delete_objects(Bucket=pub.bucket, Delete={
                'Quiet':'false', 'Object':[{'Key':k} for k in batch]})
            deleted = [r['Key'] for r in response.get('Deleted', [])]
            receipt.write(json.dumps(dict(deleted=deleted, errors=len(response.get('Error', []))))+'\n')
            receipt.flush()
            require(not response.get('Error') and set(deleted) == set(batch), 'check COS receipts')
    require(not inventory(pub), 'check remaining COS objects')
    print('COS empty; verified receipts', len(keys))


def cleanup():
    require(PLAN.is_file() and WORK.readlink() == NEW and not LINK.is_symlink(), 'switch first')
    for unit in (TIMER, SERVICE):
        require(run('systemctl','show',unit,'-p','LoadState','--value') == 'not-found', unit)
    verify_archive('state.tar.gz')
    for rel in DIRECTORIES:
        p = DISK/rel
        require(p.is_dir() and not p.is_symlink() and p.resolve() == p and not p.is_mount(), p)
    require(not (DISK/'ai-image-daily-v3/pending.json').exists(), 'outstanding publication')
    run('nice','-n','15','tar','-C',str(DISK),'-dzf',str(BASE/'state.tar.gz'))
    # Parse every archive member before deleting any copy, including file additions since backup.
    names = set(run('tar','-tzf',str(BASE/'state.tar.gz')).splitlines())
    live = set()
    for rel in DIRECTORIES:
        live.add(rel+'/')
        for f in (DISK/rel).rglob('*'):
            live.add(str(f.relative_to(DISK))+('/' if f.is_dir() and not f.is_symlink() else ''))
    require(live == names, 'changed storage inventory')
    withdraw(True)
    for rel in DIRECTORIES:
        shutil.rmtree(DISK/rel)
    print('removed verified directories', len(DIRECTORIES))


def recover():
    verify_archive('state.tar.gz')
    verify_archive('cos.zip')
    for rel in DIRECTORIES:
        d = DISK/rel
        require(not d.is_symlink() and d.parent.resolve() == d.parent, d)
        if not d.exists():
            run('tar','-C',str(DISK),'-xkzf',str(BASE/'state.tar.gz'),rel)
    # Refuse to rewind new business facts on a subsequent rollback.
    run('tar','-C',str(DISK),'-dzf',str(BASE/'state.tar.gz'))
    pub = publisher()
    with zipfile.ZipFile(BASE/'cos.zip') as z:
        meta = manifest(z)
        def identity(rows):
            return {k:v[:2] for k,v in rows.items()}
        wanted = {k:(m['size'],m['etag']) for k,m in meta.items()}
        existing = identity(inventory(pub))
        require(all(wanted.get(k) == v for k,v in existing.items()), 'new COS objects; reconcile first')
        def restore(key):
            pub.client.put_object(Bucket=pub.bucket, Key=key, Body=z.read(key),
                                  IfNoneMatch='*', **meta[key]['meta'])
        last = [p+'index.html' for p in PREFIXES]
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(restore, [k for k in meta if k not in existing and k not in last]))
        for k in last:
            if k not in existing:
                restore(k)
        require(identity(inventory(pub)) == wanted, 'COS recovery mismatch')


if __name__ == '__main__':
    host()
    if sys.argv[1:] == ['check']:
        withdraw(False)
    elif sys.argv[1:] == ['cleanup']:
        cleanup()
    else:
        raise SystemExit('use check or cleanup')
