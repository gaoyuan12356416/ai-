"""Hourly refresh and one-off local cache replay."""
import argparse
import datetime as dt
import fcntl
import logging
import os
import subprocess
import time

from catalog import ROOT, CACHE, Registry, catalog, import_parts, unpack
from facts import build_days
from facebook import Reader
from source import TZ, collect


def main():
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(message)s')
    parser = argparse.ArgumentParser()
    parser.add_argument('--reuse',action='store_true',help='assemble from already collected day inputs')
    parser.add_argument('--facts-only',action='store_true')
    parser.add_argument('--force',action='store_true')
    parser.add_argument('--budget',type=int,default=720)
    parser.add_argument('--recent',type=int,default=0)
    opt = parser.parse_args()
    os.umask(0o077)
    if not os.path.ismount('/mnt/data-disk'):
        raise RuntimeError('data disk not mounted')
    lock = (ROOT/'refresh.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    today = dt.datetime.now(TZ).date()
    days = [today.replace(day=i).isoformat() for i in range(1,today.day+1)]
    started = time.monotonic()
    db = catalog(ROOT/'catalog.db')
    if (ROOT/'stage').exists():
        for i, (part,count) in enumerate(import_parts(db,ROOT)):
            if not i%25:
                logging.info('ingested %s names=%d',part,count)
    if (ROOT/'rescue.gz').is_file() and not db.execute("SELECT 1 FROM imports WHERE part='rescue'").fetchone():
        with db:
            Registry(db).extra(unpack(ROOT/'rescue.gz'))
            db.execute("INSERT INTO imports VALUES('rescue')")
    if not opt.reuse:
        collect(days[-opt.recent:])
    reader = Reader()
    inputs = build_days(db,days,reader.orphans,force=opt.force)
    if not opt.facts_only:
        from publish import publish
        publish(db, days, inputs, reader, opt.budget)
    db.close()
    logging.info('finished %s-%s in %.1fs',days[0],days[-1],time.monotonic()-started)


if __name__=='__main__':
    main()
