"""Hourly refresh. Publish a complete read-only set with one atomic pointer switch."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
import os
import shutil
import tempfile
import time

from source import (connect, log, ROOT, WORK, HISTORY, atomic_json, parquet, effect_page,
                    EFFECT_SELECT,EFFECT_WHERE,mysql,scalar)
import catalog
import teams

DAYS=WORK/'days'
DATA=ROOT/'data'
CAT=catalog.CAT
METADATA=WORK/'history.json'
TYPES={'fine cut':'精剪','cut mixed':'混剪','commentary':'解说','create second':'二创','image':'图片','slice':'切片'}
PLATFORMS={'0':'Facebook','1':'Google','3':'TikTok','6':'Kwai','9':'Apple'}


def read(path,default=None):
    return json.loads(path.read_text(encoding='utf8')) if path.exists() else default


def prepare(db):
    """Write historical partitions once. A partial bootstrap cannot become a complete version."""
    meta=read(METADATA,{})
    if not meta.get('finished'):
        raise RuntimeError('waiting for historical ranges')
    DAYS.mkdir(exist_ok=True)
    if not (DAYS/'ready.json').exists():
        log('partitioning complete history')
        with tempfile.TemporaryDirectory(dir=WORK) as folder:
            db.execute("set partitioned_write_max_open_files=48")
            db.execute(f"""copy (select *, strftime(dt,'%Y-%m') p from '{HISTORY}/*.parquet')
                         to '{folder}/by_month' (format parquet,partition_by(p),compression snappy)""")
            for month in sorted((Path(folder)/'by_month').iterdir()):
                path=f"'{month}/*.parquet'"
                days=db.execute(f"select distinct dt from {path} order by 1").fetchall()
                if all((DAYS/f'{d}.parquet').exists() for d, in days):
                    continue
                db.execute(f'create or replace temp table monthrows as select * exclude(p) from {path}')
                for d, in days:
                    parquet(db,f"select * from monthrows where dt=date '{d}'",DAYS/f'{d}.parquet')
                db.execute('drop table monthrows')
        atomic_json(DAYS/'ready.json',meta)
        log('history partitioned')
    return meta


def refresh_days(db,meta):
    start=datetime.fromisoformat(meta['started']).date()
    cursor=read(DAYS/'refresh.json',{'day':str(start),'ceiling':meta['ceiling']})
    last=date.fromisoformat(cursor['day'])
    end=date.today()
    first=date.fromisoformat(meta['earliest'])
    pending=set(end-timedelta(days=i) for i in range(max(3,(end-last).days+3)))
    # Include backdated inserts as well as the regular rolling window.
    high=scalar('SELECT max(id) from ads_custom_source_insight')
    if high<cursor['ceiling']:
        raise RuntimeError('delivery watermark moved backwards')
    for lo in range(cursor['ceiling'],high,42000000):
        hi=min(high,lo+42000000)
        raw=mysql(f"SELECT distinct dt FROM ads_custom_source_insight FORCE INDEX(PRIMARY) WHERE id>{lo} and id<={hi} and data_source=6",seconds=55)
        pending.update(date.fromisoformat(s) for s in raw.decode().splitlines())
    # Revisit older corrections in a rolling window, keeping the last verified file on failure.
    if (end-first).days>4:
        pending.add(first+timedelta(days=int(time.time()//3600)%((end-first).days-2)))
    for day in sorted(pending):
        out=DAYS/f'{day}.parquet'
        temp=WORK/f'{day}.candidate'
        q=EFFECT_SELECT+f" FORCE INDEX(stats_date) WHERE dt='{day}' AND "+EFFECT_WHERE
        try:
            rows,_=effect_page(q,temp,seconds=85)
        except RuntimeError as exc:
            if str(exc)!='mysql ERROR 3024':
                raise
            # One timed-out date previously delayed a whole edition. Retry just
            # that read through the SQL queue, without weakening the timeout.
            log('retry timed-out delivery date',day)
            rows,_=effect_page(q,temp,seconds=85)
        if not rows and out.exists() and db.execute(f"select 1 from '{out}' limit 1").fetchone():
            raise RuntimeError('source date unexpectedly empty '+str(day))
        temp.replace(out)
        log('refreshed day',day,rows)
    atomic_json(DAYS/'refresh.json',dict(day=str(end),ceiling=high))


def update_mapping(db):
    try:
        teams.init()
        status=teams.sync(teams.read_sheet(),db.execute(f"from '{CAT}/users.parquet'").fetchall())
        log('membership',status)
    except Exception as exc:
        log('mapping unavailable',type(exc).__name__)
        status=read(DATA/'teams.json',{})
        status['stale']=True
    atomic_json(DATA/'teams.json',status)


def basic_views(db,folder):
    for name in ['material','drama','tags','violations']:
        db.execute(f"create or replace view raw_{name} as from '{CAT}/{name}/*.parquet'")
    db.execute(f"create or replace view apps as from '{CAT}/apps.parquet'")
    db.execute(f"create or replace view effects as from '{folder}/days/*.parquet'")


def build(db,folder,meta):
    (folder/'days').mkdir()
    for path in DAYS.glob('*.parquet'):
        os.link(path,folder/'days'/path.name)
        if os.name=='posix' and os.getuid()==0:
            os.chown(path,-1,folder.stat().st_gid)
            os.chmod(path,0o640)
    basic_views(db,folder)
    log('building lifetime')
    db.execute("""create temp table lifetime as select mid,sum(spent) lifetime
                  from effects where mid>0 group by mid""")
    earliest,latest=db.execute("select min(dt),max(dt) from effects").fetchone()
    if not latest or earliest<date.fromisoformat(meta['earliest']):
        raise RuntimeError('unexpected date bounds')
    log('range',earliest,latest)
    # Resolve each product/content once. Repeated OS entries must not multiply production.
    db.execute("""create temp table shows as
        select d.* exclude(appkey),coalesce(p.appname,a.appname) product
        from raw_drama d left join apps a using(appkey) left join apps p on p.appkey=a.parent
        qualify row_number() over(partition by d.content,coalesce(p.appname,a.appname)
        order by (nullif(d.series,'') is not null) desc,pk desc)=1""")
    db.execute("""create temp table fallback as select content,any_value(nullif(series,'')) series
       from shows group by content having count(distinct nullif(series,''))=1""")
    db.execute("""create temp table labels as
        select mid, string_agg(distinct tag,',') labels from raw_tags group by mid""")
    cases=' '.join("when cat='"+k+"' then '"+v+"'" for k,v in TYPES.items())
    log('building materials')
    # Sort in smaller pieces to keep private memory bounded. Projecting only made,uid,category
    # and thresholds never reads the much larger title/name/tag columns on the query path.
    db.execute("""create temp table lookup as select mid,uid,initiator,made,product,lang,content,
        case """+cases+""" else '其他' end category from raw_material""")
    db.execute("""create temp table vmatch as select v.vid,v.dt,coalesce(d.mid,o.mid,b.mid) mid,a.appname app
       from raw_violations v left join lookup d on d.mid=v.direct
       left join lookup o on o.mid=v.orig left join lookup b on b.mid=v.via
       left join apps a on v.appkey=a.appkey""")
    parquet(db,"""select v.*,m.uid,m.initiator,m.category,m.made,n.matname
       from vmatch v join lookup m using(mid) join raw_material n using(mid) order by dt""",folder/'events.parquet')
    db.execute('drop table vmatch')
    (folder/'materials').mkdir()
    for year, in db.execute('select distinct coalesce(year(made),0) from lookup order by 1').fetchall():
        parquet(db,f"""select m.mid,coalesce(m.uid,0) uid,coalesce(m.initiator,0) initiator,m.made,
          m.product,m.lang,m.content,m.category,coalesce(l.lifetime,0)>1000 running,
          coalesce(l.lifetime,0)>10000 hot,coalesce(nullif(s.series,''),f.series) series,
          s.title,s.drama_status,s.resource_round,s.op,s.owner,n.matname,
          concat_ws(',',g.labels,n.tags) tags
          from (select * from lookup where coalesce(year(made),0)={year}) m
          left join lifetime l using(mid)
          left join shows s on m.product=s.product and s.content=m.content
          left join fallback f on f.content=m.content
          left join labels g on g.mid=m.mid
          join (select mid,matname,tags from raw_material where coalesce(year(made),0)={year}) n on n.mid=m.mid
          order by m.made,m.mid""",folder/'materials'/f'{year}.parquet')
        log('catalogue year',year)
    db.execute(f"create view materials as from '{folder}/materials/*.parquet'")
    # The common query avoids both the 5M-row material join and the much larger ad-grain scan.
    # Roll up within each day before joining searchable names. Fall back to full partitions for
    # placement filters. Group corrections remain live in both paths.
    db.execute("drop table lifetime")
    db.execute("drop table labels")
    db.execute("drop table shows")
    db.execute("drop table fallback")
    quick=folder/'quick'
    quick.mkdir()
    cutoff=date.fromisoformat(meta['earliest'])
    db.execute("""create temp table keys_for_day as select mid,category,made,matname
       from materials where mid in (select mid from effects where dt>=? and mid>0)""",[cutoff])
    months=sorted(set(p.stem[:7] for p in (folder/'days').glob('*.parquet') if p.stem>=str(cutoff)))
    for month in months:
        # Explicit monthly files avoid repeatedly enumerating the entire archive.
        daily=(folder/'days'/f'{month}-*.parquet').as_posix()
        parquet(db,f"""select p.*,m.category,m.made,m.matname from
             (select dt,mid,uid,initiator,sum(spent)::decimal(20,2) spent,
                     sum(income)::decimal(24,2) income,bool_or(spent>0) has_spend
              from '{daily}' group by all) p
             left join keys_for_day m on m.mid=p.mid order by p.dt,p.uid,p.mid""",quick/(month+'.parquet'))
    db.execute('drop table keys_for_day')
    amounts=db.execute(f"select sum(spent),sum(income) from '{quick}/*.parquet'").fetchone()
    if amounts!=db.execute("select sum(spent),sum(income) from effects").fetchone():
        raise RuntimeError('daily totals disagree with delivery data')
    log('daily aggregates verified',len(months),'months')
    db.execute(f"create view people as from '{CAT}/users.parquet'")
    total,first_made,last_made=db.execute("select count(*),min(made),max(made) from materials").fetchone()
    if not total or total!=db.execute('select count(*) from lookup').fetchone()[0]:
        raise RuntimeError('material cardinality changed')
    def options(key,dataset):
        return [row[0] for row in db.execute(f"select distinct {key} from {dataset} where {key}<>'' order by 1").fetchall()]
    users={str(i):u for i,u in db.execute('select uid,uname from people').fetchall()}
    users['0']='未归因'
    editors=[str(i) for i, in db.execute('select distinct uid from materials union select distinct uid from effects order by 1').fetchall()]
    data=dict(version=folder.name,updated=datetime.now().isoformat(timespec='seconds'),earliest=meta['earliest'],
              latest=str(latest),quickFrom=str(cutoff),firstMade=str(first_made),lastMade=str(last_made),total=total,
              products=options('product','materials'),languages=options('lang','materials'),
              apps=options('app','effects'),events=options('event','effects'),optimizers=options('optimizer','effects'),
              users=users,editors=editors,platforms=PLATFORMS,types=list(TYPES.values()))
    atomic_json(folder/'meta.json',data)
    return data


def category_since(meta):
    current=read(DATA/'current.json',{})
    if 'categorySync' in current:
        return int(current['categorySync']['until'])
    # On upgrade, cover edits all the way back to the initial import, not just
    # the last successful run of the old ID-only collector.
    start=datetime.fromisoformat(meta['started'])
    if start.tzinfo is None:
        start=start.replace(tzinfo=timezone(timedelta(hours=8)))
    return int(start.timestamp())


def publish(db,meta,category_sync=None):
    version=datetime.now().strftime('%Y%m%d%H%M%S')
    folder=DATA/version
    folder.mkdir()
    try:
        data=build(db,folder,meta)
        pointer=dict(version=version)
        if category_sync is not None:
            pointer['categorySync']=category_sync
        atomic_json(DATA/'current.json',pointer)
    except BaseException:
        shutil.rmtree(folder)
        raise
    log('published',version,data['total'],data['latest'])
    older=sorted(p for p in DATA.iterdir() if p.name.isdigit() and len(p.name)==14 and p.is_dir())
    for path in older[:-5]:
        if path.stat().st_mtime<time.time()-4*3600:
            shutil.rmtree(path)


def run():
    import fcntl
    DATA.mkdir(exist_ok=True)
    os.umask(0o027)
    with (WORK/'refresh.lock').open('a') as lock,connect('5GB',4) as db:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        db.execute(f"set temp_directory='{WORK}/spill'")
        try:
            meta=prepare(db)
            changes=catalog.collect(category_since=category_since(meta))
            update_mapping(db)
            refresh_days(db,meta)
            publish(db,meta,changes)
            atomic_json(DATA/'status.json',dict(ok=True,at=datetime.now().isoformat(timespec='seconds')))
        except Exception as exc:
            atomic_json(DATA/'status.json',dict(ok=False,at=datetime.now().isoformat(timespec='seconds')))
            log('refresh failed',type(exc).__name__,str(exc)[:125] if isinstance(exc,RuntimeError) else '')
            raise


if __name__=='__main__':
    run()
