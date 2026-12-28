"""Synthetic integration data: no production credentials, no external I/O."""
from datetime import date
from pathlib import Path
from source import connect,parquet,WORK
import catalog as cat
import teams
import snapshot as snap


def fixtures():
    assert str(snap.ROOT)!='/mnt/data-disk/editor-insights'
    snap.DATA.mkdir(exist_ok=True,parents=True)
    snap.DAYS.mkdir(exist_ok=True,parents=True)
    cat.CAT.mkdir(exist_ok=True,parents=True)
    folder=snap.DATA/'20261228100000'
    folder.mkdir(exist_ok=True)
    with connect() as db:
        users=[(1,'小林'),(2,'小黄'),(3,'同名'),(4,'同名'),(5,'测试')]
        db.execute("create table users(uid int,uname varchar)")
        db.executemany("insert into users values(?,?)",users)
        parquet(db,'from users',cat.CAT/'users.parquet')
        parquet(db,"select 1 appkey,'A' appname,0 parent",cat.CAT/'apps.parquet')
        for k,spec in [('material',cat.MATERIAL),('drama',cat.DRAMA),('tags',cat.TAGS),('violations',cat.VIOLATIONS)]:
            (cat.CAT/k).mkdir(exist_ok=True)
            db.execute('create or replace temp table tab('+','.join(n+' '+t for n,t in spec[2].items())+')')
            if k=='material':
                for i in range(1,9):
                    nm=['迭代01','跑量迭代02','跑量迭代03','迭代04','未投放','反馈','未分组','=SUM(1)'][i-1]
                    db.execute("""insert into tab values(?,?,5,?,'A','en','c1',?,2,hex(cast(? as varchar)),hex('T'))""",
                               [i,1 if i<=5 else i-4,'2026-11-02' if i==6 else '2026-12-01',list(snap.TYPES)[(i-1)%6],nm])
            if k=='drama':
                db.execute("insert into tab values(1,1,'c1','41',hex('Title'),'3','1','1,2','2'),(2,1,'c1','41',hex('Title'),'3','1','1,2','2')")
            if k=='tags':
                db.execute("insert into tab values(1,3,'A','high_quality')")
            if k=='violations':
                db.execute("insert into tab values (11,'2026-12-03',1,null,null,1),(12,'2026-12-04',1,null,null,1),(13,'2026-12-04',null,1,null,1)")
            parquet(db,spec[-1],cat.CAT/k/'one.parquet')
        db.execute("create table paid(dt date,mid bigint,platform int,uid int,app varchar,spent decimal(20,2),income decimal(20,2))")
        db.execute("""insert into paid values('2026-12-02',1,0,1,'A',1000,250),('2026-12-03',2,0,1,'A',1000.01,500),
                   ('2026-12-02',3,0,1,'A',10000,100),('2026-12-02',4,3,1,'B',800,40),
                   ('2026-12-02',6,0,2,'A',500,100),('2026-12-04',6,0,2,'A',50,10),
                   ('2027-01-02',4,0,1,'A',9200.01,2900),('2026-12-29',0,1,0,'C',20,4)""")
        for day, in db.execute('select distinct dt from paid').fetchall():
            parquet(db,f"""select *, 5 initiator,'A' product, '5' optimizer,'VO' as event,0 adtype,
                  '41' series,'c1' as content,'en' lang from paid where dt='{day}'""",snap.DAYS/f'{day}.parquet')
        meta=snap.build(db,folder,dict(earliest='2026-11-01'))
        snap.atomic_json(snap.DATA/'current.json',dict(version=meta['version']))
        teams.init()
        teams.sync([['小林','甲'],['小黄','丙'],['同名','丁']],users,'2026-11-01')
        teams.sync([['小林','乙'],['小黄','丙'],['同名','丁']],users,'2027-01-01')
        return meta
