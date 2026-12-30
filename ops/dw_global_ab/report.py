"""Read fresh, replaceable UTC-day facts. Only compare labelled exposures."""
import json, os, re, sqlite3, subprocess, sys, time, uuid
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path
from split import STATE, BASE, SLOT, STOP
URL='https://ai.yingliangads.com/reports/dw-global-ab/'
OUT=BASE/'reports'
DAY=86400
BJ=timezone(timedelta(hours=8))
def iso(d):
    return datetime.fromtimestamp(d*DAY,timezone.utc).date().isoformat()

def save(path,obj):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj,ensure_ascii=False,sort_keys=True))
    os.replace(tmp,path)

def read_day(d,manual=False):
    sql=f"""SET SESSION MAX_EXECUTION_TIME=55000; SET SESSION time_zone='+00:00';
    START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY; SELECT @@read_only;
    SELECT HEX(JSON_OBJECT('tag',RIGHT(adset,29),'cid',campaign_id,'site',site_id,
    'kind',event_name,'user',IF(coalesce(user_id,'') in ('','0','null'),'',SHA2(user_id,256)),
    'first',install_time,'ts',event_time,'type',retargeting_conversion_type,
    'amount',ROUND(event_revenue_usd*10000)))
    FROM ads_drama_bills FORCE INDEX(idx_event_cursor_filter)
    WHERE event_time>={d*DAY} AND event_time<{(d+1)*DAY}
    AND site_id in ('2116','2284','2310','2250') AND app_id in ('id6670430706','com.dramawave.app')
    AND event_name in ('install','af_purchase','ad_revenue','refund')
    AND COALESCE(LOWER(TRIM(af_channel)),'')<>'socialkit' AND RIGHT(adset,29) LIKE '-vd3-%';
    SELECT 'WEB';
    SELECT HEX(JSON_OBJECT('tag',MIN(campaign_id),'users',sum(users),'p',sum(purchase_d0_count),
    'i',round(sum(revenue_iap_d0)*10000),'a',round(sum(revenue_iaa_d0)*10000),'n',COUNT(*),
    'invalid',SUM(users IS NULL OR purchase_d0_count IS NULL OR revenue_iap_d0 IS NULL OR revenue_iaa_d0 IS NULL)))
    FROM ads_popsreel_h5_revenues FORCE INDEX(dt) WHERE dt='{iso(d).replace('-','')}'
    AND BINARY campaign_name='gyshemei' GROUP BY BINARY campaign_id; COMMIT;"""
    lines=query(sql,manual)
    if 'WEB' not in lines:raise RuntimeError('web section unavailable')
    pos=lines.index('WEB')
    return decode(lines[:pos]),decode(lines[pos+1:])

def decode(part):
    return [json.loads(bytes.fromhex(line)) for line in part]

def query(sql,manual=False,timeout=105):
    args=['/usr/bin/mysql.real' if manual else '/usr/bin/mysql','--protocol=tcp','--host=101.32.56.53',
          '--port=63350','--user='+os.environ.get('MYSQL_USER','ads_aius'),'--connect-timeout=5',
          '--batch','--raw','--skip-column-names','kunlunads_dev']
    env={k:v for k,v in os.environ.items() if not k.startswith('FEISHU_')}
    env['MYSQL_PWD']=os.environ['MYSQL_PASSWORD']
    p=subprocess.run(args,input=sql,text=True,env=env,timeout=timeout,capture_output=True)
    lines=p.stdout.splitlines()
    if p.returncode or not lines or lines.pop(0)!='1':
        raise RuntimeError('missing or invalid read-only source')
    return lines

def ledger(day,state=STATE):
    with closing(sqlite3.connect(state.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
        db.execute('BEGIN')
        limit=(day+1)*DAY
        visits={v:(arm,t) for v,arm,t in db.execute('SELECT visitor,arm,at FROM visits WHERE at<?',(limit,))}
        links={alias:(v,pub,site,t) for alias,v,pub,site,t in db.execute(
            'SELECT alias,visitor,public,site,at FROM links WHERE at<?',(limit,))}
        hits={(d,a):n for d,a,n in db.execute('SELECT day,arm,n FROM hits WHERE day<=?',(day,))}
    return visits,links,hits

def evaluate(w,cut,ledger_data,days,facts=None):
    visitors,links,hits=ledger_data
    start=w['start']//DAY
    rows=defaultdict(Counter)
    byuser={}
    payers,old,first_web=set(),set(),{}
    # Optional, in-memory drilldown. Never persist browser, user or campaign keys.
    def record(v,d,first,new=0,i=0,a=0,p=0,refund=0,payer=''):
        arm=visitors[v][0]
        if first==d:
            rows[d,arm]['fresh']+=i+a
        if facts is not None:
            facts.append((v,d,first,new,i,a,p,refund,payer))
    excluded=Counter()
    missing=[]
    for v,(arm,at) in visitors.items():
        if not w['start']<=at<w['end']: raise ValueError('outside trial')
        rows[at//DAY,arm]['visits']+=1
    for d in range(start,cut+1):
        for arm in ('A','B'):rows[d,arm]['hits']=hits.get((d,arm),0)
        if d not in days:
            missing.append(iso(d)); continue
        app,web=days[d]
        if not web:missing.append(iso(d)+' H5')
        for x in sorted(app,key=lambda x:(x['ts'],x['kind']!='install')):
            tag=x['tag']
            if tag not in links:continue
            v,pub,site,when=links[tag]
            arm,t=visitors[v]
            if arm!='A' or pub!=str(x['cid']) or site!=str(x['site']):continue
            u=x['user']
            if not u or x['ts']//DAY!=d or not x['first']:
                excluded['unknown']+=1;continue
            if x['type']!='install' or x['first']<max(when,w['start']) or x['first']>x['ts']:
                if x['kind']=='install':old.add(v)
                if x['type']=='install' and x['kind']=='ad_revenue' and x['first']>x['ts']:
                    excluded['ad_time']+=int(x.get('amount') or 0)
                excluded['app_filtered']+=1;continue
            if d>t//DAY+6:continue
            if x['kind']=='install':
                if u not in byuser:
                    byuser[u]=(tag,x['first'])
                    rows[d,'A']['new']+=1
                    record(v,d,x['first']//DAY,new=1)
                continue
            if byuser.get(u)!=(tag,x['first']):
                excluded['unverified']+=1;continue
            if x.get('amount') is None:
                missing.append(iso(d)+' App');continue
            a=rows[d,'A']
            amount=int(x['amount'])
            if x['kind']=='af_purchase':
                a['i']+=amount
                if amount>0:
                    a['p']+=1;payers.add(u)
            elif x['kind']=='ad_revenue':a['a']+=amount
            elif x['kind']=='refund':a['refund']+=amount
            purchase=x['kind']=='af_purchase'
            paid=purchase and amount>0
            record(v,d,x['first']//DAY,i=amount if purchase else 0,
                   a=amount if x['kind']=='ad_revenue' else 0,p=int(paid),
                   refund=amount if x['kind']=='refund' else 0,payer=u if paid else '')
        for x in web:
            tag=x['tag']
            if tag not in links:continue
            v,_,_,at=links[tag]
            arm,entered=visitors[v]
            if arm!='B' or not (w['start']<=at<w['end'] and at//DAY<=d<=entered//DAY+6):continue
            if x.get('invalid') or any(x[k] is None for k in ('i','a','p','users')):
                missing.append(iso(d)+' H5');continue
            # New IDs only. A later row must follow a DNU signal on this exact key.
            if x['users']>0:first_web.setdefault(tag,d)
            if tag not in first_web:
                excluded['h5_unknown']+=x['i']+x['a'];continue
            b=rows[d,'B']
            for k in ('i','a','p'):b[k]+=int(x[k])
            b['new']+=int(x['users'])
            b['records']+=int(x['n'])
            record(v,d,first_web[tag],int(x['users']),int(x['i']),int(x['a']),int(x['p']))
        # A returning receipt on another day must not hide an unsynced new cohort.
        for arm,field,label in [('A','new','App'),('B','records','H5')]:
            if rows[d,arm]['visits'] and not rows[d,arm][field]:
                missing.append(iso(d)+' '+label)
    obj=dict(asof=iso(cut),missing=sorted(set(missing)),excluded=dict(excluded),days={},
             filtered=len(old),paying_users=len(payers),start=w['start'],end=w['end'])
    for arm,rate in [('A',55),('B',80)]:
        total=Counter()
        for d in range(start,cut+1):
            row=rows[d,arm]
            row['income']=(row['i']+row['a'])*rate
            total.update(row)
            obj['days'].setdefault(iso(d),{})[arm]=dict(row)
        obj[arm]=dict(total)
    return obj

def status(obj):
    if obj['missing']:return '来源待补齐'
    if any(not obj[k].get('visits') for k in 'AB'):return '待两组产生曝光'
    if not obj['A'].get('new') or not obj['B'].get('records'):return '待核对两组新增回传'
    if not obj['A'].get('p') and not obj['B'].get('p'):return '购买数据待观察'
    return '已同步快照'

def gap(obj):
    if status(obj)!='已同步快照':return None
    return (obj['B']['income']-obj['A']['income']*obj['B']['visits']/obj['A']['visits'])/1e6

def compose(obj,prior=None,stopped=False):
    a,b=Counter(obj['A']),Counter(obj['B'])
    asof=obj['asof']
    g=gap(obj)
    lines=['DramaWave 全球短链 A/B · '+asof+' UTC',
           ('已停止分流，继续核对回填' if stopped else '各 5% 独立入组，90% 不参与')+' · '+status(obj)]
    if obj['missing']:lines.append('待回传 '+'、'.join(obj['missing'])+'。只列已回传部分。')
    def group(arm,label,tot):
        lines.append('—— '+label+' ——')
        today=Counter(obj['days'][asof][arm])
        head='当日曝光 {:,} 次，首次入组 {:,}'.format(today['hits'],today['visits'])
        if asof in obj['missing'] or asof+(' App' if arm=='A' else ' H5') in obj['missing']:
            lines.append(head+'，当日转化和收入待核')
        else:
            lines.append(head+'，新增 {:,}，购买 {:,}'.format(today['new'],today['p']))
            rate=55 if arm=='A' else 80
            fresh=today['fresh']*rate
            lines.append('当日纯新增{}分成 {:.2f}，此前新增贡献 {:.2f}，当日合计 {:.2f} 美元'.format(
                '' if arm=='A' else '（估算）',fresh/1e6,(today['income']-fresh)/1e6,today['income']/1e6))
            lines.append('当日充值 {:.2f}，广告 {:.2f}，毛收入 {:.2f} 美元'.format(
                today['i']/1e4,today['a']/1e4,(today['i']+today['a'])/1e4))
        lines.append('累计曝光 {:,} 次，入组 {:,} 个浏览器'.format(tot['hits'],tot['visits']))
        if arm=='A':
            lines.append('新增安装用户 {:,}，付费 {:,} 人，购买 {:,} 笔'.format(tot['new'],obj['paying_users'],tot['p']))
        else:
            lines.append('H5 表新增用户数合计 {:,}，购买事件 {:,} 次，不能按人去重'.format(tot['new'],tot['p']))
        per='{:,.2f}'.format(tot['income']/1000/tot['visits']) if tot['visits'] and g is not None else '待核'
        lines.append('累计充值 {:,.2f}，广告 {:,.2f}，分成 {:,.2f}，每千个入组浏览器分成 {} 美元'.
                     format(tot['i']/1e4,tot['a']/1e4,tot['income']/1e6,per))
        if prior and not prior['missing'] and not obj['missing'] and prior['asof']<asof:
            earlier=sum(row[arm]['income'] for day,row in obj['days'].items() if day<=prior['asof'])
            lines.append('此前日期回填修正 {:+,.2f} 美元'.format((earlier-prior[arm]['income'])/1e6))
    group('A','A · App 对照 55%',a)
    group('B','B · H5 测试 80%',b)
    if g is not None:
        change='，每千个入组浏览器相对变化 {:+.1%}'.format(b['income']*a['visits']/(a['income']*b['visits'])-1) if a['income'] else ''
        lines.append('按同等入组量，H5 分成差额 {:+,.2f} 美元{}'.format(g,change))
        if g<=-25:lines.append('达到止损线' if g<=-200 else '达到预警线')
    else:lines.append('数据不足，暂不比较。金额为当前已回传部分。')
    lines.append('App 排除旧安装和再营销，过滤 {:,} 个浏览器。退款单列 {:,.2f} 美元。待核事件 {:,} 条。'.format(
        obj['filtered'],a['refund']/1e4,obj['excluded'].get('unverified',0)+obj['excluded'].get('unknown',0)))
    if obj['excluded'].get('ad_time'):
        lines.append('App 时间早于安装的广告回传 {:,.2f} 美元未计入。'.format(obj['excluded']['ad_time']/1e4))
    pending=obj['excluded'].get('h5_unknown',0)/1e4
    lines.append('H5 实验新 ID 在 revenues 表累计新增 {:,.2f} 美元，其中无新增用户信号的 {:,.2f} 美元未计入对比。快照去重，无法逐人排除老用户。'.format((b['i']+b['a'])/1e4+pending,pending))
    lines.append('按入组 UTC 日起 7 个统计日累计，未满首周的批次仍会变化。')
    lines.append('纯新增按 App 安装日、H5 标识首次出现新增信号日统计。晚到回传会修正历史。')
    lines.append('每日明细、累计与批次对比 '+URL)
    return '\n'.join(lines)

def deliver(day,body):
    import requests
    receipt=OUT/('send-'+day+'.json')
    if receipt.exists():return 'already claimed'
    target=os.environ['TRIAL_OPEN_ID']
    appid=os.environ['FEISHU_APP_ID']
    if not re.fullmatch('ou_[a-f0-9]{32}',target) or appid!=os.environ['TRIAL_BOT']:raise ValueError('recipient config')
    url='https://open.feishu.cn/open-apis/'
    auth=requests.post(url+'auth/v3/tenant_access_token/internal',json={'app_id':appid,'app_secret':os.environ['FEISHU_APP_SECRET']},timeout=12).json()
    headers={'Authorization':'Bearer '+auth['tenant_access_token']}
    key=str(uuid.uuid5(uuid.NAMESPACE_URL,'dw-global-28:'+day+':'+target))
    params=dict(receive_id=target,msg_type='text',uuid=key,content=json.dumps({'text':body},ensure_ascii=False))
    claim={'state':'pending','uuid':key,'at':int(time.time())}
    with receipt.open('x') as out:
        json.dump(claim,out);out.flush();os.fsync(out.fileno())
    result=requests.post(url+'im/v1/messages',params={'receive_id_type':'open_id'},headers=headers,
                         json=params,timeout=20,allow_redirects=False).json()
    mid=(result.get('data') or {}).get('message_id')
    if result.get('code')!=0 or not mid:
        save(receipt,dict(claim,state='check',code=result.get('code')))
        raise RuntimeError('verify receipt, never replay automatically')
    save(receipt,dict(claim,state='sent',message=mid))
    return 'sent'

def compute(w,d,facts=None):
    days={}
    for day in range(w['start']//DAY,d+1):
        try: days[day]=read_day(day)
        except Exception as e:print('source unavailable',iso(day),type(e).__name__,flush=True)
    return evaluate(w,d,ledger(d),days,facts)

def due(now):
    if not SLOT.is_file():return
    w=json.loads(SLOT.read_text())
    dt=datetime.fromtimestamp(now,BJ)
    when=dt.hour*60+dt.minute
    if when<610:return
    start=w['start']//DAY
    last=(w['end']-1)//DAY
    if STOP.is_file():last=min(last,int(STOP.stat().st_mtime)//DAY)
    d=now//DAY-1
    if not start<=d<=last+6:return
    name=iso(d)
    if (OUT/('send-'+name+'.json')).exists():return
    facts=None
    path=OUT/(name+'.json')
    if not path.exists() or when<630:
        facts=[]
        snap=compute(w,d,facts)
        save(path,snap)
    snap=json.loads(path.read_text())
    g=gap(snap)
    if g is not None and g<=-200 and now<w['end'] and not STOP.exists():
        save(STOP,dict(reason='loss',asof=name,usd=g))
    if facts is not None:
        try:
            from board import publish
            publish(snap,facts,now)
        except Exception as exc:
            print('dashboard retained previous version',type(exc).__name__,flush=True)
    if when>=630:
        prev=OUT/(iso(d-1)+'.json')
        prior=json.loads(prev.read_text()) if prev.exists() else None
        body=compose(snap,prior,STOP.exists() or now>=w['end'])
        if d==last+6:body+='\n本轮首周观察结束，金额以当前同步为准。'
        print(name,deliver(name,body))

if __name__=='__main__':
    if sys.argv[1:]==['due']:
        import fcntl
        with (OUT/'lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            due(int(time.time()))
    else:raise SystemExit('use due via service')
