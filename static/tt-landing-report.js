(() => {
  'use strict';
  const el = id => document.getElementById('tt-' + id);
  const panel = el('landing');
  if (!panel) return;
  const outcomes=['tracked','eligible','activations','activated_visits','activation_rate','orders','iap','iaa','revenue'];
  const metrics = {
    outcomes: ['pv','converted',...outcomes],
    lookup: ['pv','uv','page_error','search','featured','other','search_uv','hit','miss','limited','failed','rate','matched'],
    actions: ['ready','lists','guide','invalid','attempts','ui_errors','shown','continued','opened','outbound','click_rate','submitted','empty','details','previews','saved','converted','visit_rate']
  };
  const allowed = new Set(['start','end','owner','platform','drama','channel','link_type','language','publish_template','search']);
  const fmt = (k,v) => {
    if (v == null) return '—';
    if (['iap','iaa','revenue','source_revenue'].includes(k)) return '$'+Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4});
    return Number(v).toLocaleString('zh-CN') + (['rate','click_rate','visit_rate','activation_rate'].includes(k) ? '%' : '');
  };
  const date = s => s ? s.replace('T',' ').replace('Z',' UTC') : '尚无数据';
  const node = (tag, str) => { const item=document.createElement(tag); item.textContent=str; return item; };
  let base, authFailure, ctrl, data, page=0, group='day', term='', firstAnchor=true;
  const cuts = new Map();
  const pageSize=25;

  function outcomeText(key, values) {
    if (['activations','revenue'].includes(key) && values[key]==null) {
      if (values.tracked && !values.eligible) return '待回传';
      if (values.converted && !values.tracked) return '无标识';
    }
    return fmt(key,values[key]);
  }

  function clear() {
    ctrl?.abort(); ctrl=null; base=null; data=null; page=0; term=''; cuts.clear();
    el('experiment')?.remove();
    el('bills')?.remove();
    panel.hidden=true; el('result').hidden=true; el('term').value='';
    for (const key of ['state','body','head','kpis','period','coverage','cuts','page']) el(key).replaceChildren();
  }
  function load(q, denied) {
    const platforms=q.getAll('platform');
    if (platforms.length && !platforms.includes('tiktok')) { clear(); return; }
    base=new URLSearchParams();
    for (const [key,value] of q) if (allowed.has(key)) base.append(key,value);
    authFailure=denied; panel.hidden=false;
    if (firstAnchor && location.hash==='#tt-landing') {
      firstAnchor=false;
      requestAnimationFrame(() => { if (!panel.hidden) panel.scrollIntoView(); });
    }
    void refresh();
  }
  function comparison(selected) {
    el('experiment')?.remove();
    const periods=[
      {label:data.abc_since?'A/B/C':'固定 A/B',rows:data.experiment,from:data.experiment_since,abc:!!data.abc_since,fixed:data.sticky},
      {label:'历史固定 A/B',rows:data.sticky_experiment,from:data.sticky_since,to:data.abc_since,fixed:true},
      {label:'历史按次 A/B',rows:data.previous_experiment,from:data.previous_since,to:data.sticky_since||data.experiment_since}
    ].filter(p=>p.rows?.length);
    const period=periods.find(p=>p.label===selected)||periods[0];
    if (!period) return;
    const {rows,fixed,abc,from,to}=period;
    const box=node('section',''), heading=node('div',''), scroll=node('div',''), grid=node('table','');
    box.id='tt-experiment';
    const title=node('strong','中间页 '+period.label+' 对比');
    heading.append(title,node('span',abc
      ? '首访 A、B、C 等概率分组 · 回访沿用首次版本'
      : fixed
      ? '首访 A、B 各 50% · 同一浏览器回访时沿用首次版本'
      : '历史数据 · 每次打开随机分组 · A、B 各 50%'));
    const columns=['pv','uv','converted','visit_rate',
      ...(abc?['tracked','eligible','activations','activation_rate','revenue','orders','iap','iaa']:[]),
      'ready','submitted','search','rate','shown','continued','opened','outbound','details','previews','saved','page_error'];
    const tr=node('tr',''),thead=node('thead',''),tbody=node('tbody','');
    const names={search:'搜索查找',converted:'有出站的访问',visit_rate:'出站率',shown:'搜索结果展示',
      tracked:'带标识出站',eligible:'可核对出站',revenue:'归因收入',iap:'内购收入',iaa:'广告收入'};
    for (const label of ['版本',...columns.map(k=>names[k]||data.columns[k])]) tr.append(node('th',label));
    thead.append(tr);
    for (const row of rows) {
      const line=node('tr',''),first=node('td',''),action=node('button',row.label);
      action.type='button';action.title='按版本查看每天的明细';
      action.addEventListener('click',()=>{
        if (abc) el('view').value='outcomes';
        cuts.set('variant',{value:row.key,label:row.label});group='day';void refresh();
      });
      first.append(action);line.append(first);
      for (const key of columns) {
        const v=['a','random_a','abc_a'].includes(row.key) && ['details','previews','saved'].includes(key)?null:row.metrics[key];
        const cell=node('td','');
        const value=['activations','revenue'].includes(key)?outcomeText(key,row.metrics):fmt(key,v);
        cell.append(['activations','revenue'].includes(key)?node('strong',value):value);
        line.append(cell);
      }
      tbody.append(line);
    }
    if (from) heading.append(node('span',to ? date(from)+' 至 '+date(to)+' 前' : '统计自 '+date(from)));
    if (abc && rows.length===3 && rows.every(row=>row.metrics.pv!=null)) {
      const total=rows.reduce((sum,row)=>sum+row.metrics.pv,0);
      if(total)heading.append(node('span','实际 PV 占比 '+rows.map(row=>
        row.key.slice(-1).toUpperCase()+' '+(100*row.metrics.pv/total).toFixed(1)+'%').join(' · ')));
    }
    for (const other of periods.filter(p=>p!==period)) {
      const toggle=node('button','查看'+other.label);
      toggle.type='button';
      toggle.className='btn btn-secondary';
      toggle.addEventListener('click',()=>comparison(other.label));
      heading.append(toggle);
    }
    const rates=new Map(rows.map(r=>[r.key.slice(-1).toUpperCase(),r.metrics.visit_rate]));
    for(const [target,base] of [['B','A'],['C','A'],['C','B']]){
      if(rates.get(base)==null || rates.get(target)==null)continue;
      const delta=Number((rates.get(target)-rates.get(base)).toFixed(2));
      heading.append(node('b',target+' 较 '+base+' 出站率 '+(delta>0?'+':'')+delta+' 个百分点'));
    }
    grid.append(thead,tbody);scroll.className='tt-scroll';scroll.append(grid);
    box.append(heading,scroll);
    if (abc) {
      const info=data.outcomes||{};
      const started=info.since ? date(info.since)+' 起按出站日归因。' : '';
      const latest=info.through ? '站点最新激活时间为 '+date(info.through)+'。' : '激活回传暂不可用。';
      const ads=info.iaa_day ? '最近广告账单为 '+info.iaa_day+' UTC。' : '广告收入待结算。';
      box.append(node('p',started+latest+ads+'归因收入为这些激活后续产生的内购和广告收入（USD）。'),
        node('p','出站激活率 = 有激活的出站访问 ÷ 可核对出站访问。仅统计带标识且已进入回传时段的访问。待回传和无标识均不计为零。'));
    } else box.append(node('p','历史 A/B 分流期间未记录出站归因标识，无法按版本核对激活与收入。'));
    box.append(
      node('p','出站率按有出站点击的访问数 ÷ 访问 PV 计算。同一次打开多次点击只算一次，详情和试看不算出站。'),
      node('p',fixed?'分组由浏览器 Cookie 保存。更换浏览器或清除 Cookie 后可能重新分组。日访客 UV 为估算值。':'按次分流期间，同一访客可能进入两组。'),
      node('p','仅比较可关联到版本的访问与操作，剔除已识别的机器人和工具。搜索提交含剧名和题材，命中率按搜索查找接口统计。点击版本看每日明细，选择“中间页版本”分组可导出对比。'));
    (el('bills')||el('kpis')).after(box);
  }
  function sourceBills() {
    const wasOpen=el('bills')?.open;
    el('bills')?.remove();
    const bills=data.bills;
    if (!bills) return;
    const box=node('details',''), title=node('summary',''), other=bills.by_source.other;
    box.id='tt-bills';
    box.open=!!wasOpen;
    const info=['按 UTC 发生日统计追剧码、搜索和推荐'];
    if (bills.provisional) info.push('含实时账单，尚未结算');
    if (bills.pending_ads) info.push(bills.pending_ads+' 天广告收入待结算');
    if (bills.missing_days) info.push(bills.missing_days+' 天暂无账单');
    if (other.activations || other.revenue) info.push('其他或未标明来源的 '+fmt('activations',other.activations)+' 次激活、'+fmt('revenue',other.revenue)+' 未计入');
    title.append(node('strong','来源账单明细'),node('span',info.join(' · ')));
    const keys=['activations','orders','iap','iaa','revenue'];
    const headers=['来源 / 日期（UTC）','激活','内购笔数','内购收入（USD）','广告收入（USD）','收入合计（USD）'];
    const rows=[['追剧码（TT）',bills.by_source.TT],['搜索（Search）',bills.by_source.Search],
      ['推荐（Featured）',bills.by_source.Featured],['三种来源合计',bills.known],
      ['其他或未标明来源（未计入）',other],['TikTok 全站',bills.site]];
    if (bills.daily.length>1) for (const day of bills.daily) {
      rows.push([day.day+' · 三种来源'+(day.provisional?'（实时）':''),day]);
    }
    const grid=node('table',''),scroll=node('div',''),head=grid.createTHead().insertRow(),body=grid.createTBody();
    for(const label of headers) head.append(node('th',label));
    for(const [label,values] of rows) {
      const tr=body.insertRow();
      if (values===bills.known) tr.className='tt-known';
      tr.append(node('td',label),...keys.map(k=>node('td',fmt(k,values[k]))));
    }
    scroll.className='tt-scroll';
    scroll.append(grid);
    const save=node('button','导出来源账单 CSV');
    save.type='button';save.className='btn btn-secondary';
    save.addEventListener('click',()=>download([headers,...rows.map(([label,v])=>[label,...keys.map(k=>v[k])])],'来源账单'));
    box.append(title,scroll,node('p','来源收入含当日发生的内购和广告收入，可能来自往日激活。版本归因按出站日累计，两处金额不能相加。'),save);
    el('kpis').after(box);
  }
  function summary() {
    sourceBills();
    comparison();
    const t=data.total.metrics;
    el('kpis').replaceChildren(...['pv','uv','search','rate','featured','outbound','activations','revenue'].map(k => {
      const card=node('div','');
      const source=data.bills && ['activations','revenue'].includes(k);
      const label=source?(k==='activations'?'来源激活':'来源收入（USD）'):data.columns[k];
      card.append(node('span',label),node('strong',source?fmt(k,data.bills.known[k]):outcomeText(k,t)));
      return card;
    }));
    const select=el('group');
    select.replaceChildren(...Object.entries(data.dimensions).map(([value,name]) => new Option(name,value)));
    select.value=group;
    const through='日志更新至 '+date(data.through);
    el('period').textContent=base.get('start')+' 至 '+base.get('end')+' · UTC · '+through;
    const notes=['历史访问和查找从 '+date(data.first)+' 起可用','浏览器互动从 '+date(data.tracking_since)+' 起采集'];
    if (!data.site_visible) notes.push('当前账号仅查看自己能归属到帖的记录');
    if (data.outcomes?.refreshed) notes.push('激活与收入上次核对时间为 '+date(data.outcomes.refreshed));
    if (data.edge_delivery?.last_received) notes.push('CDN 访问日志最近接收于 '+date(data.edge_delivery.last_received)+'，近期数据可能随日志补齐');
    el('coverage').textContent=notes.join('。')+'。';
    const status=[];
    if (data.total.history!=='full') status.push(data.total.history==='none'?'所选期间没有可用日志':'所选期间日志仅覆盖部分时段，合计为已观测数量');
    if (data.total.telemetry!=='full') status.push(data.total.telemetry==='none'?'所选期间尚无页面互动采集':'页面互动仅覆盖部分时段');
    if (data.scoped) status.push('当前范围展示可唯一归属的记录');
    if (data.outcomes?.refreshed && Date.now()-Date.parse(data.outcomes.refreshed)>45*60*1000) status.push('激活与收入刷新延迟，显示上次核对结果');
    if (data.outcomes?.through && Date.now()-Date.parse(data.outcomes.through)>2*60*60*1000 && base.get('end')>=data.outcomes.through.slice(0,10)) status.push('站点最新激活距今已超过两小时，近期转化可能尚未回传');
    if (data.through && Date.now()-Date.parse(data.through)>20*60*1000) status.push('采集更新延迟');
    if (data.edge_delivery?.last_received && Date.now()-Date.parse(data.edge_delivery.last_received)>20*60*1000) status.push('CDN 访问日志接收延迟，近期访问量暂不完整');
    el('state').textContent=status.join('。');
    el('cuts').replaceChildren(...Array.from(cuts,([key,cut]) => {
      const button=node('button',data.dimensions[key]+' · '+cut.label+' ×'); button.type='button';
      button.addEventListener('click',() => { cuts.delete(key); void refresh(); }); return button;
    }));
  }
  function table() {
    if (!data) return;
    const view=el('view').value, columns=[...metrics[view]], header=node('tr','');
    if (view==='outcomes' && data.columns.source_activations) columns.unshift('source_activations','source_revenue');
    for (const label of [data.dimensions[group],...columns.map(k=>data.columns[k])]) header.append(node('th',label));
    el('head').replaceChildren(header);
    const rows=data.rows.slice(page*pageSize,(page+1)*pageSize).map(row=>{
      const tr=node('tr',''), name=node('td',''), action=node('button',row.label); action.type='button';
      action.title='按此项筛选';
      action.addEventListener('click',()=>{cuts.set(group,{value:row.key,label:row.label});group=group==='day'?'source':'day';void refresh();});
      name.append(action);
      if (group==='day') {
        const h=el('view').value==='lookup'?row.history:row.telemetry;
        if(h!=='full') name.append(node('small',h==='none'?'未采集':'部分时段'));
      }
      tr.append(name,...columns.map(k=>node('td',outcomeText(k,row.metrics))));return tr;
    });
    el('body').replaceChildren(...rows);
    if (!rows.length) {const tr=node('tr',''),td=node('td','当前筛选没有已观测记录');td.colSpan=columns.length+1;tr.append(td);el('body').append(tr);}
    const pages=Math.max(1,Math.ceil(data.rows.length/pageSize));
    el('page').textContent='共 '+data.rows.length+' 项 · '+(page+1)+' / '+pages;
    el('prev').disabled=!page;el('next').disabled=page+1>=pages;
  }
  async function refresh() {
    if (!base) return;
    ctrl?.abort(); const current=new AbortController(); ctrl=current;
    const q=new URLSearchParams(base); q.set('by',group); if(term) q.set('term',term);
    for(const [key,cut] of cuts) q.append('cut',key+':'+cut.value);
    el('state').textContent='正在读取中间页数据…'; el('result').hidden=true; data=null;
    try {
      const res=await fetch('/api/social-analytics/tt-landing?'+q,{signal:current.signal,credentials:'same-origin',cache:'no-store'});
      if (ctrl!==current) return;
      if(res.status===401 || res.status===403) {const err=new Error(res.status===401?'登录已失效，请重新登录。':'当前账号暂无报表权限。');err.status=res.status;authFailure(err);return;}
      if(!res.ok) throw new Error('中间页数据读取失败');
      const payload=await res.json(); if(ctrl!==current)return;
      if (payload.by==='day' && payload.bills) {
        const daily=new Map(payload.bills.daily.map(d=>[d.day,d]));
        payload.columns.source_activations='来源激活（发生日）';
        payload.columns.source_revenue='来源收入（发生日，USD）';
        for (const row of payload.rows) {
          const bill=daily.get(row.key);
          row.metrics.source_activations=bill?.activations;
          row.metrics.source_revenue=bill?.revenue;
        }
      }
      data=payload;page=0;summary();table();el('result').hidden=false;
    } catch (err) {
      if(ctrl!==current || err.name==='AbortError') return;
      const retry=node('button','重试');retry.type='button';retry.addEventListener('click',refresh);
      el('state').replaceChildren(document.createTextNode('暂时无法读取中间页数据。 '),retry);
    }
  }
  el('group').addEventListener('change',()=>{group=el('group').value;void refresh();});
  el('view').addEventListener('change',table);
  el('controls').addEventListener('submit',e=>{e.preventDefault();term=el('term').value.trim();void refresh();});
  el('prev').addEventListener('click',()=>{if(page){--page;table();}});
  el('next').addEventListener('click',()=>{if(data && (page+1)*pageSize<data.rows.length){++page;table();}});
  function download(lines,suffix) {
    const quote=value=>{let s=String(value??'');if(/^[\s]*[=+\-@]/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"';};
    const blob=new Blob(['\uFEFF',lines.map(row=>row.map(quote).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'});
    const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='TT中间页_'+base.get('start')+'_'+base.get('end')+'_'+suffix+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
  }
  el('export').addEventListener('click',()=>{
    if(!data) return;
    const keys=Object.keys(data.columns);
    const coverage={full:'完整',partial:'部分时段',none:'未采集'};
    const lines=[[data.dimensions[group],'分组值','日志覆盖','互动覆盖',...keys.map(k=>data.columns[k])],
      ...data.rows.map(row=>[row.label,row.key,coverage[row.history],coverage[row.telemetry],...keys.map(k=>row.metrics[k])])];
    download(lines,group);
  });
  window.TTLandingReport={clear,load};
})();
