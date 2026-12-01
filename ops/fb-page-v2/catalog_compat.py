"""Re-encode the latest catalog for rollback without reverting classification facts."""
from pathlib import Path
import argparse
import gzip
import fcntl
from features.fb_page_assignment_v2.snapshot import manifest, read_bundle, canon, sha, atomic


def legacy(home):
    with (home/'publish.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        head=manifest(home/'current.json')
        data,_=read_bundle(home,head)
        data.pop('direction_encoding',None)
        raw=canon(data);packed=gzip.compress(raw,compresslevel=4,mtime=0)
        result=dict(head,sha256=sha(raw),packed_sha256=sha(packed))
        result.pop('catalog_layout',None)
        if manifest(home/'current.json')!=head:raise RuntimeError('catalog_changed_retry')
        atomic(home/(result['sha256']+'.json.gz'),packed)
        atomic(home/'current.json',canon(result))
        print(canon(result).decode())


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('home',type=Path);a=p.parse_args();legacy(a.home)
