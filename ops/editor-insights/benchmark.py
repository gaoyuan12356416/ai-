"""Benchmark the report in-process without credentials. A rehearsal never publishes."""
from datetime import date,timedelta
import argparse
import os
from pathlib import Path
import tempfile
import time
import zipfile
import io

import report,excel,snapshot as snap
from source import WORK,HISTORY,connect,parquet,atomic_json,log


def run():
    meta=report.edition()
    latest=date.fromisoformat(meta['latest'])
    week={'from':str(latest-timedelta(days=6)),'to':str(latest)}
    month={'from':str(latest-timedelta(days=30)),'to':str(latest)}
    sample={'from':'2026-12-27','to':'2026-12-28','editors':['415','478','492','567'],'platforms':list(report.PLATFORMS)}
    for k,f in [('week',week),('repeat',week),('31days',month),('keyword',dict(month,words=['迭代','跑量迭代'])),
                 ('cohort',dict(month,madeFrom='2026-11-01',madeTo='2026-11-30')),
                 ('four',sample),('closed',dict(sample,to='2026-12-27'))]:
        body=dict(filters=f)
        ts=time.perf_counter()
        r=report.query(body)
        log(k,'ms',round(1000*(time.perf_counter()-ts)),'cache',r['cached'],'rows',len(r['rows']))
        if k in ('four','closed'):
            for row in r['rows']:
                log('check',row['id'],[row[m] for m in report.METRICS])
        if k=='31days':
            ts=time.perf_counter()
            x=excel.render(r,body)
            log('xlsx ms',round(1000*(time.perf_counter()-ts)),len(x),'valid',zipfile.ZipFile(io.BytesIO(x)).testzip() is None)


def rehearse():
    with tempfile.TemporaryDirectory(dir=WORK) as tmp,connect('5GB',4) as db:
        root=Path(tmp)
        db.execute(f"set temp_directory='{root}/spill'")
        report.DATA=snap.DATA=root
        snap.DAYS=root/'days'
        snap.DAYS.mkdir()
        old=snap.CAT
        snap.CAT=root/'catalog'
        snap.CAT.mkdir()
        for name in ('users.parquet','apps.parquet','material'):
            (snap.CAT/name).symlink_to(old/name)
        for name,spec in [('drama',snap.catalog.DRAMA),('tags',snap.catalog.TAGS),('violations',snap.catalog.VIOLATIONS)]:
            dst=snap.CAT/name
            dst.mkdir()
            if (old/name).exists():
                for p in (old/name).glob('*.parquet'):
                    os.link(p,dst/p.name)
            if not list(dst.glob('*.parquet')):
                db.execute('create or replace temp table tab ('+','.join(k+' '+t for k,t in spec[2].items())+')')
                parquet(db,spec[-1],dst/'zero.parquet')
        db.execute(f"""create temp table sample as select * from '{HISTORY}/*.parquet' where dt>='2026-11-15'""")
        for day, in db.execute('select distinct dt from sample').fetchall():
            parquet(db,f"from sample where dt='{day}'",snap.DAYS/f'{day}.parquet')
        db.execute('drop table sample')
        snap.publish(db,{'earliest':'2026-11-15'})
        run()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--rehearse',action='store_true')
    if parser.parse_args().rehearse:
        rehearse()
    else:
        run()
