"""Scoped overlays for the public-ID-aware warehouse and the two web readers."""
import importlib.util
import os
from pathlib import Path
import shutil
import sys

spec = importlib.util.spec_from_file_location('traffic', Path(__file__).parents[1]/'social-traffic-1221/deploy.py')
traffic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(traffic)
r = traffic.release
r.change_files = traffic.change
r.FILES = {'report.py':'3d7bd3570c06f945e44933fa51d8f40430097852',
           'routes.py':'2a5c5903c14583ce3b20af13cc6a71cb3972cd88'}
r.FALLBACK = r.FILES.copy()
r.ASSETS = {}
WAREHOUSE = Path('/opt/social-analytics-warehouse/current')
PREVIOUS = r.BASE / 'previous-warehouse'
NEXT = r.BASE / 'warehouse'
IDS = Path('features/public_link_ids.py')
ADAPTER = r.BASE.parent / '1f5fba382711373aacaed5901a5d64fbfaf28b68/source/ops/public_links/public_link_ids.py'
OLD = {r.MODULE/'warehouse_refresh.py':'6cb6d17cc9298ead7f19441181eadd729b3ed1d1',
       r.MODULE/'warehouse_incremental.py':'2018d33bb796f1c735cdc46cad6d121eb25ca693',
       r.MODULE/'tiktok_language.py':None, IDS:'aac83d3afcfc7c5ecc52cb937b9236d93cc3c490'}


def payloads(old):
    for name, blob in OLD.items():
        if r.blob(old/name) != blob:
            raise RuntimeError('Collector baseline changed: '+str(name))
    if r.blob(ADAPTER) != '8bcd439369ef52531e4108876657ae78d31b0385':
        raise RuntimeError('Unexpected public ID adapter')
    # Replace just the refresh block. The composite release also has the
    # production public-ID and 2310 patches outside this region.
    name = r.MODULE / 'warehouse_refresh.py'
    previous, source = (old/name).read_text(), (r.SOURCE/name).read_text()
    start, stop = '            baseline.extend(data)', '        # Only for the just-read window.'
    def block(text):
        return text[text.index(start):text.index(stop)]
    added = ("        from .tiktok_language import enrich_languages\n",
             "        languages = enrich_languages(data, reader, baseline)\n",
             "        manifest['tiktok_effect_languages'] = languages\n")
    expected = block(source)
    for line in added:
        expected = expected.replace(line, '')
    if expected != block(previous):
        raise RuntimeError('Collector refresh block drift')
    files = {name: previous.replace(block(previous),block(source)).encode(), IDS:ADAPTER.read_bytes()}
    for path in OLD.keys() - files.keys():
        files[path] = (r.SOURCE/path).read_bytes()
    return files


def collector(action):
    if action == 'prepare':
        old = WAREHOUSE.resolve(strict=True)
        files = payloads(old)
        PREVIOUS.write_text(str(old))
        shutil.copytree(old, NEXT, symlinks=True, ignore=shutil.ignore_patterns('__pycache__'))
        for name, raw in files.items():
            (NEXT/name).write_bytes(raw)
        r.run(sys.executable, '-B', '-c', 'from features.social_analytics import warehouse_refresh, '
              'warehouse_incremental, tiktok_language; from features import public_link_ids', cwd=NEXT)
        return
    old = Path(PREVIOUS.read_text())
    if WAREHOUSE.resolve(strict=True) != (old if action == 'apply' else NEXT):
        raise RuntimeError('Collector changed')
    for name, raw in payloads(old).items():
        if (NEXT/name).read_bytes() != raw:
            raise RuntimeError('Collector candidate changed: '+str(name))
    if action != 'check-rollback':
        tmp = WAREHOUSE.with_name('new-tt-'+str(os.getpid()))
        tmp.symlink_to(old if action == 'rollback' else NEXT)
        os.replace(tmp, WAREHOUSE)
    print(action, WAREHOUSE.resolve())


if __name__ == '__main__':
    scope, action = sys.argv[1:]
    if action not in ('prepare','apply','rollback','check-rollback'):
        raise SystemExit('Use prepare, apply, rollback or check-rollback')
    if scope == 'warehouse':
        collector(action)
    else:
        link = {'cpu':r.CPU,'hk':r.HK}[scope]
        if action == 'prepare':
            traffic.prepare(link)
        else:
            r.switch(link, rollback=action!='apply', check=action=='check-rollback')
