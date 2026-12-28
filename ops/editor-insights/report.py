"""Query a pinned edition. SQL values are bound, including keywords and all filter IDs."""
from collections import OrderedDict,defaultdict
from datetime import date, datetime, timedelta
import json
import re
import threading
import tempfile
import time

from source import connect
from snapshot import DATA,TYPES,PLATFORMS,read
import teams

METRICS={'produced':'制作数','paid':'消耗素材数','running':'跑量素材数','hot':'爆款素材数',
         'spent':'花费','income':'D0 收入','roas':'D0 ROAS','violations':'FB 违规次数'}
FILTERS={'from':'统计起日','to':'统计止日','madeFrom':'创建起日','madeTo':'创建止日',
         'series':'资源 ID','content':'Content ID','languages':'语言','products':'素材产品',
         'apps':'投放产品','platforms':'平台','editors':'剪辑师','teams':'运营组','words':'关键词',
         'title':'标题','owner':'优化负责组','op':'运营负责组','rounds':'短剧类型','statuses':'上架状态',
         'events':'投放类型','tag':'标签','optimizers':'优化师','adtypes':'广告类型','group':'维度','dataType':'数据类型','compare':'当期超千对照'}
ARR={'series','content','languages','products','apps','platforms','editors','teams','words','rounds',
     'statuses','events','optimizers','adtypes','owner','op'}
CACHE=OrderedDict()
LOCK=threading.Lock()
WORKERS=threading.BoundedSemaphore(3)
STRIPES=[threading.Lock() for i in range(23)]
CATS=list(TYPES.values())


def edition(version=None):
    latest=read(DATA/'current.json',{}).get('version')
    if not latest:
        raise RuntimeError('数据尚未就绪')
    version=version or latest
    if not isinstance(version,str) or not re.fullmatch('[0-9]{14}',version):
        raise ValueError('数据版本无效')
    meta=read(DATA/version/'meta.json')
    if not meta:
        raise ValueError('查询版本已过期，请先刷新查询')
    return meta


def options():
    meta=edition()
    rev=teams.revision()
    meta.update(teams=sorted({teams.NONE}|{r['team'] for r in teams.records(rev)}),revision=rev,
                split=read(DATA/'split'/'range.json'),sync=read(DATA/'teams.json',{}),status=read(DATA/'status.json',{}),
                stale=(datetime.now()-datetime.fromisoformat(meta['updated'])).total_seconds()>7200)
    return meta


def clean(data):
    if not isinstance(data,dict):
        raise ValueError('无效的筛选条件')
    f={}
    for key in FILTERS:
        val=data.get(key)
        if not val:
            continue
        if key in ARR:
            if isinstance(val,str):
                val=re.split(r'[,，、\n]+',val)
            if not isinstance(val,list) or len(val)>(40 if key=='words' else 1500):
                raise ValueError('请减少'+FILTERS[key]+'数量')
            values=list(dict.fromkeys(str(x).strip() for x in val if str(x).strip()))
            if values:
                f[key]=values if key=='words' else sorted(values)
        elif isinstance(val,str):
            f[key]=val.strip()
        else:
            raise ValueError('请检查'+FILTERS[key])
    for start,end in [('from','to'),('madeFrom','madeTo')]:
        if start=='madeFrom' and not (f.get(start) or f.get(end)):
            continue
        if not (f.get(start) and f.get(end)) or date.fromisoformat(f[start])>date.fromisoformat(f[end]):
            raise ValueError('请填写有效的起止日期')
    if 'platforms' in f and not set(f['platforms'])<=set(PLATFORMS):
        raise ValueError('无效的平台')
    if f.get('group','editor') not in ['editor','initiator','team']:
        raise ValueError('无效的分组')
    if f.get('dataType','0') not in ['0','1','2']:
        raise ValueError('无效的数据类型')
    return f


def view_days(db,folder,f):
    kind=f.get('dataType','0')
    days=folder/'days'
    if kind!='0':
        days=DATA/'split'/kind
        info=read(days.parent/'range.json',{})
        if not info or f['from']<info['start'] or f['to']>info['end']:
            raise ValueError('旧版新增和再营销数据未覆盖所选日期，请选择统一口径或调整日期')
    chosen=sorted(p.as_posix() for p in days.glob('*.parquet') if f['from']<=p.stem<=f['to'])
    if chosen:
        db.read_parquet(chosen).create_view('effects')
    else:
        sample=next((folder/'days').glob('*.parquet'))
        db.execute(f"create view effects as select * from '{sample.as_posix()}' where false")


def run_sql(db,meta,rev,f):
    folder=DATA/meta['version']
    quick=(f['from']>=meta.get('quickFrom','9999-12-31') and f.get('dataType','0')=='0'
           and not any(k in f for k in ('products','languages','series','content','statuses','rounds','op',
                                        'owner','title','tag','apps','optimizers','adtypes','events'))
           and set(f.get('platforms',PLATFORMS))==set(PLATFORMS))
    if quick:
        db.execute(f"create view effects as from '{folder.as_posix()}/quick/*.parquet'")
    else:
        view_days(db,folder,f)
    db.execute(f"create view materials as from '{folder.as_posix()}/materials/*.parquet'")
    db.execute(f"create view issues as from '{folder.as_posix()}/events.parquet'")
    teams.periods(db,rev)
    params={'start':date.fromisoformat(f['from']),'finish':date.fromisoformat(f['to']),
            'born':date.fromisoformat(f.get('madeFrom',f['from'])),'bornend':date.fromisoformat(f.get('madeTo',f['to'])),
            'earliest':date.fromisoformat(meta['earliest'])}
    def bind(key,val):
        params[key]=val
        return '$'+key
    def within(column,key,numeric=False):
        if key not in f:
            return 'true'
        value=[int(v) for v in f[key]] if numeric else f[key]
        return f'list_contains({bind(key,value)},{column})'
    def combine(items):
        return ' and '.join('('+v+')' for v in items) or 'true'
    def filters(src,paid=False):
        conditions=[within(src+'.uid','editors',True)]
        for column,key in [('product','products'),('lang','languages'),('series','series'),('content','content')]:
            expr=f'{src}.{column}'
            if paid:
                expr=f"coalesce(nullif({expr},''),m.{column})"
            conditions.append(within(expr,key))
        for column,key in [('drama_status','statuses'),('resource_round','rounds')]:
            conditions.append(within('m.'+column,key))
        for key in ['owner','op']:
            if key in f:
                conditions.append(f"list_has_any(string_split(m.{key},','),{bind(key,f[key])})")
        for key,col in [('title','title'),('tag','tags')]:
            if key in f:
                conditions.append(f"contains(lower(m.{col}),lower({bind(key,f[key])}))")
        if 'madeFrom' in f:
            conditions.append('m.made between $born and $bornend')
        return combine(conditions)
    words=f.get('words',[])
    keyword="''"
    if words:
        clauses=[]
        for i,word in enumerate(sorted(words,key=len,reverse=True)):
            p=bind('word'+str(i),word)
            clauses.append(f"when contains(lower(m.matname),lower({p})) then {p}")
        keyword='case '+' '.join(clauses)+' end'
    group=f.get('group','editor')
    def who(src):
        return '0' if group=='team' else f"coalesce({src}.{'initiator' if group=='initiator' else 'uid'},0)"
    fb='0' in f.get('platforms',PLATFORMS)
    paid_filters=[filters('p',True),within('p.platform','platforms',True),within('p.app','apps'),
                  within('p.optimizer','optimizers'),within('p.event','events'),within('p.adtype','adtypes',True)]
    prod=f"""select m.made dt,m.uid,{who('m')} person,m.mid,m.category,{keyword} kw,
            1 born,m.running,m.hot,false has_spend,0 spent,0 income,0 violations
            from materials m where m.made between $born and $bornend and {filters('m')}"""
    paid=f"""select p.dt,coalesce(p.uid,0),{who('p')},p.mid,coalesce(m.category,'其他'),{keyword},
            0,false,false,p.spent>0,p.spent,p.income,0
            from effects p left join materials m on p.mid=m.mid
            where p.dt between $start and $finish and {combine(paid_filters)}"""
    if quick:
        paid=f"""select p.dt,coalesce(p.uid,0),{who('p')},p.mid,coalesce(p.category,'其他'),{keyword.replace('m.matname','p.matname')},
            0,false,false,p.has_spend,p.spent,p.income,0
            from effects p where p.dt between $start and $finish and {within('p.uid','editors',True)}"""
        if 'madeFrom' in f:
            paid+=' and p.made between $born and $bornend'
        params.pop('platforms',None)
    if fb and quick:
        paid+=f""" union all select m.dt,m.uid,{who('m')},m.mid,m.category,{keyword},0,false,false,false,0,0,1
           from issues m where m.dt between $start and $finish and {filters('m')}"""
    elif fb:
        # The event source only has ad ID, date, app and material. Restrict paid-only
        # attributes to observed placements of that material on the same day and app.
        others=[within('x.optimizer','optimizers'),within('x.event','events'),within('x.adtype','adtypes',True)]
        eligible=''
        if any(key in f for key in ('optimizers','events','adtypes')):
            eligible=f""" and exists (select 1 from effects x where x.mid=v.mid and x.platform=0
                         and x.dt=v.dt and x.app=v.app and {combine(others)})"""
        paid+=f""" union all select v.dt,m.uid,{who('m')},m.mid,m.category,{keyword},0,false,false,false,0,0,1
           from issues v join materials m using(mid)
           where v.dt between $start and $finish and {filters('m')} and {within('v.app','apps')} {eligible}"""
    team_filter=within("coalesce(t.team,'未分组')",'teams')
    # Count distinct paid IDs in the grand total itself, including transfers.
    sql=f"""with lines as ({prod} union all {paid}), attributed as (
         select l.*,coalesce(t.team,'未分组') team from lines l left join membership t
         on l.uid=t.uid and l.dt>=t.effective and l.dt<t.until_day
         where l.kw is not null and {team_filter})
      select grouping(person),person,team,kw,category,
        sum(born),count(distinct mid) filter(where mid>0 and has_spend),
        sum(running::int),sum(hot::int),sum(spent),sum(income),sum(violations),
        count(*) filter(where born=1 and dt<$earliest and not running),
        count(*) filter(where born=1 and dt<$earliest and not hot)
      from attributed group by grouping sets ((person,team,kw,category),(person,team,kw),())"""
    compare=f.get('compare')=='1'
    if compare:
        # The legacy comparison uses the selected delivery window, including its filters.
        # Reaggregate by ID inside each grouping set to handle a transfer in the period.
        sql=sql.split("select grouping(person)",1)[0]+"""
        , per_id as (
           select grouping(person) grand,person,team,kw,category,mid,sum(born) n,
             max((mid>0 and has_spend)::int) paid_count,sum(running::int) runners,sum(hot::int) hits,
             sum(spent) spend_sum,sum(income) income_sum,sum(violations) issues,
             count(*) filter(where born=1 and dt<$earliest and not running) unknown_run,
             count(*) filter(where born=1 and dt<$earliest and not hot) unknown_hot
           from attributed group by grouping sets ((person,team,kw,category,mid),(person,team,kw,mid),(mid)))
        select grand,person,team,kw,category,sum(n),sum(paid_count),sum(runners),sum(hits),
              sum(spend_sum),sum(income_sum),sum(issues),sum(unknown_run),sum(unknown_hot),
              count(*) filter(where mid>0 and spend_sum>1000) from per_id group by all"""
    rows=db.execute(sql,params).fetchall()
    result=defaultdict(dict)
    blank={k:0 for k in METRICS}
    blank['roas']=None
    if compare:
        blank['quality']=0
    if not fb:
        blank['violations']=None
    total=blank.copy()
    for overall,pid,team,word,category,n,paidcnt,running,hot,spent,income,violations,unknown_run,unknown_hot,*extra in rows:
        metrics=dict(produced=n or 0,paid=paidcnt or 0,running=None if unknown_run else running or 0,
                     hot=None if unknown_hot else hot or 0,spent=float(spent or 0),income=float(income or 0),
                     roas=float(income/spent) if spent else None,violations=(violations or 0) if fb else None)
        if compare:
            metrics['quality']=extra[0]
        if overall:
            total=metrics
        else:
            result[pid,team,word][category]=metrics
    output=[]
    for (pid,team,word),parts in sorted(result.items()):
        person=meta['users'].get(str(pid),'ID '+str(pid)) if group!='team' else '全部'
        output.append(dict(id=pid,name=person,team=team,word=word,**parts[None],
                           details={c:parts.get(c,blank) for c in CATS}))
    output.sort(key=lambda r:-r['spent'])
    return dict(rows=output,total=total,version=meta['version'],revision=rev,updated=meta['updated'],
                latest=meta['latest'],earliest=meta['earliest'],filters=f)


def query(body):
    ts=time.perf_counter()
    meta=edition(body.get('version'))
    rev=teams.revision()
    if body.get('revision') is not None:
        requested=int(body['revision'])
        if not 0<=requested<=rev:
            raise ValueError('分组版本无效')
        rev=requested
    f=clean(body.get('filters'))
    if f['from']>meta['latest'] or f['to']<meta['earliest']:
        raise ValueError('投放数据覆盖 '+meta['earliest']+' 至 '+meta['latest']+'，请选择有数据的统计时间')
    key=(meta['version'],rev,json.dumps(f,sort_keys=True,ensure_ascii=False))
    with STRIPES[hash(key)%len(STRIPES)]:
        with LOCK:
            value=CACHE.get(key)
            hit=value is not None
            if hit:
                CACHE.move_to_end(key)
        if not hit:
            with WORKERS,tempfile.TemporaryDirectory(dir=teams.STATE) as spill,connect('2300MB',4) as db:
                db.execute('set temp_directory=?',[spill])
                value=run_sql(db,meta,rev,f)
            with LOCK:
                CACHE[key]=value
                while len(CACHE)>80 or sum(len(v['rows']) for v in CACHE.values())>32000:
                    CACHE.popitem(last=False)
    return dict(value,cached=hit,elapsed=round((time.perf_counter()-ts)*1000))
