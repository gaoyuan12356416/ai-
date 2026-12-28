"""Backfill Kunlun's archived 新增 and 再营销 breakouts, newest complete dates first."""
from datetime import date,timedelta
from pathlib import Path
import json
import os
import time

from snapshot import DATA,read
from source import WORK,EFFECT_SELECT,EFFECT_WHERE,atomic_json,effect_page,mysql,log


def load():
    import fcntl
    os.umask(0o027)
    with (WORK/'split.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        root=DATA/'split'
        root.mkdir(exist_ok=True)
        bounds=[]
        for mode in (1,2):
            ds=mysql("SELECT min(dt),max(dt) from ads_custom_source_type_insight force index(dd) where data_type="+str(mode)).decode().strip()
            bounds.append([date.fromisoformat(s) for s in ds.split('\t')])
            (root/str(mode)).mkdir(exist_ok=True)
        day=latest=min(x[1] for x in bounds)
        earliest=max(x[0] for x in bounds)
        checkpoint=read(root/'range.json',{})
        key=latest.isoformat()
        if checkpoint.get('end')==key:
            day=date.fromisoformat(checkpoint['start'])-timedelta(days=1)
        limit=int(os.environ.get('EDITOR_ARCHIVE_DAYS','0'))
        completed=0
        while day>=earliest:
            if limit and completed>=limit:
                return
            # A single gated reader. No queries on the source are made by the web handler.
            for mode in (1,2):
                if os.environ.get('EDITOR_ARCHIVE_UNIT') and not Path(os.environ['EDITOR_ARCHIVE_UNIT']).exists():
                    return
                folder=root/str(mode)
                out=folder/(str(day)+'.parquet')
                if out.exists():
                    continue
                q=EFFECT_SELECT.replace('ads_custom_source_insight','ads_custom_source_type_insight')
                q+=f" FORCE INDEX(dddad) WHERE data_type={mode} and dt='{day}' AND "+EFFECT_WHERE
                n,_=effect_page(q,out,seconds=100)
                log('archived',day,mode,n)
            atomic_json(root/'range.json',dict(start=str(day),end=key))
            day-=timedelta(days=1)
            completed+=1
        log('archive complete',earliest,latest)


if __name__=='__main__':
    load()
