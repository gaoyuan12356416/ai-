(() => {
  'use strict';
  const el = id => document.getElementById('tt-' + id);
  const panel = el('landing');
  if (!panel) return;
  // The shared dashboard otherwise stops at yesterday. Only override its default
  // for a direct A/B link, never a date range that the viewer selected.
  if (location.hash==='#tt-ab') {
    const url=new URL(location.href);
    if(!url.searchParams.has('start')&&!url.searchParams.has('end')){
      const today=new Date();
      url.searchParams.set('end',today.toISOString().slice(0,10));
      today.setUTCDate(today.getUTCDate()-6);
      url.searchParams.set('start',today.toISOString().slice(0,10));
      history.replaceState(null,'',url);
    }
  }
  if (!el('view').querySelector('option[value="clip"]')) {
    const option=new Option('本轮 A/B 转化','clip');
    option.hidden=option.disabled=true;el('view').append(option);
  }
  if (!el('compare')) {
    const compare=document.createElement('button');
    compare.type='button';compare.id='tt-compare';compare.className='btn btn-secondary';
    compare.textContent='本轮 A/B 对比';el('export').before(compare);
  }
  const outcomes=['tracked','eligible','activations','activated_visits','activation_rate','orders','iap','iaa','revenue'];
  const metrics = {
    clip:['pv','converted','visit_rate','tracked','eligible','activated_visits','visit_activation',
          'mature_pv','activated_24h','rate_24h','activations','orders','iap','iaa','revenue'],
    site: ['pv','converted','site_installs','site_orders','site_iap','site_iaa','site_revenue','site_status'],
    outcomes: ['pv','converted',...outcomes],
    lookup: ['pv','uv','page_error','search','featured','other','search_uv','hit','miss','limited','failed','rate','matched'],
    actions: ['ready','lists','guide','invalid','attempts','ui_errors','shown','continued','opened','outbound','click_rate','submitted','empty','converted','visit_rate']
  };
  const allowed = new Set(['start','end','owner','platform','drama','channel','link_type','language','publish_template','search']);
  const fmt = (k,v) => {
    if (v == null) return '—';
    if (k==='site_status') return v;
    if (['iap','iaa','revenue'].includes(k.replace(/^site_/,''))) return '$'+Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4});
    return Number(v).toLocaleString('zh-CN') + (['rate','click_rate','visit_rate','activation_rate','visit_activation','rate_24h'].includes(k) ? '%' : '');
  };
  const date = s => s ? s.replace('T',' ').replace('Z',' UTC') : '尚无数据';
  const node = (tag, str) => { const item=document.createElement(tag); item.textContent=str; return item; };
  let base, authFailure, ctrl, data, page=0, group='day', term='', firstAnchor=true;
  let preferredView='site';
  const cuts = new Map();
  const pageSize=25;

  function outcomeText(key, values) {
    if (['activations','revenue'].includes(key) && values[key]==null) {
      if (values.tracked && !values.eligible) return '待回传';
      if (values.outbound && !values.tracked) return '无标识';
    }
    return fmt(key,values[key]);
  }

  function clear() {
    ctrl?.abort(); ctrl=null; base=null; data=null; page=0; term=''; cuts.clear();
    panel.hidden=true; el('result').hidden=true; el('term').value='';
    for (const key of ['state','body','head','kpis','period','coverage','cuts','page']) el(key).replaceChildren();
  }
  function load(q, denied) {
    const platforms=q.getAll('platform');
    if (platforms.length && !platforms.includes('tiktok')) { clear(); return; }
    base=new URLSearchParams();
    for (const [key,value] of q) if (allowed.has(key)) base.append(key,value);
    authFailure=denied; panel.hidden=false;
    if (firstAnchor && ['#tt-landing','#tt-ab'].includes(location.hash)) {
      if (location.hash==='#tt-ab') group='clip_ab';
      firstAnchor=false;
      requestAnimationFrame(() => { if (!panel.hidden) panel.scrollIntoView(); });
    }
    void refresh();
  }
  function summary() {
    const t=data.total.metrics;
    const option=el('view').querySelector('option[value="site"]');
    const available=!!(option && data.columns.site_installs);
    if (option) option.hidden=option.disabled=!available;
    const compare=el('view').querySelector('option[value="clip"]');
    if(compare) compare.hidden=compare.disabled=!data.clip_ab;
    el('view').value=(data.clip_ab && (preferredView==='site'||preferredView==='clip'))?'clip':
      (preferredView==='site'&&!available || preferredView==='clip'?'outcomes':preferredView);
    const site=el('view').value==='site';
    const amounts=site?['site_installs','site_iap','site_revenue']:data.clip_ab?['activated_visits','visit_activation','rate_24h']:['activations','revenue'];
    el('kpis').replaceChildren(...['pv','uv','search','rate','featured','outbound',...amounts].map(k => {
      const card=node('div',''); card.append(node('span',data.columns[k]),node('strong',outcomeText(k,t))); return card;
    }));
    const select=el('group');
    select.replaceChildren(...Object.entries(data.dimensions).map(([value,name]) => new Option(name,value)));
    select.value=group;
    const through='日志更新至 '+date(data.through);
    el('period').textContent=base.get('start')+' 至 '+base.get('end')+' · UTC · '+through;
    const notes=['历史访问和查找从 '+date(data.first)+' 起可用','浏览器互动从 '+date(data.tracking_since)+' 起采集'];
    if (data.visits_since) notes.push('可核对的访问记录从 '+date(data.visits_since)+' 起统计');
    if (!data.site_visible) notes.push('当前账号仅查看自己能归属到帖的记录');
    if (data.outcomes?.refreshed) notes.push('激活与收入上次核对时间为 '+date(data.outcomes.refreshed));
    if (data.edge_delivery?.last_received) notes.push('CDN 访问日志最近接收于 '+date(data.edge_delivery.last_received)+'，近期数据可能随日志补齐');
    el('coverage').textContent=notes.join('。')+'。';
    const status=[];
    if (data.clip_ab) {
      status.push('本轮按首次分组各 50%，A 为原版，B 为 OneLink 直跳并写剪贴板。按 UTC 打开日统计，排除机器人和工具');
      status.push('访问激活率按已回传的激活访问去重计算。24h 指标只统计已满 24 小时且日志和安装回执覆盖的访问，未齐时显示 —');
      if (data.outcomes?.through) status.push('安装回执截至 '+date(data.outcomes.through));
    } else if (site) {
      status.push('安装和收入按 TikTok 全渠道的 UTC 发生日统计，访问和出站仅统计中间页');
      if (data.visits_since && base.get('start')<data.visits_since.slice(0,10)) status.push('本表渠道账单从 '+data.visits_since.slice(0,10)+' 起汇总');
      if (t.site_status!=='已结算') status.push('渠道账单'+t.site_status+'，合计仅含已回传数据');
    } else if (el('view').value==='outcomes') {
      status.push('仅统计可核对的中间页转化，激活和后续收入归回 UTC 出站日');
    }
    if (data.total.history!=='full') status.push(data.total.history==='none'?'所选期间没有可用日志':'所选期间日志仅覆盖部分时段，合计为已观测数量');
    if (data.total.telemetry!=='full') status.push(data.total.telemetry==='none'?'所选期间尚无页面互动采集':'页面互动仅覆盖部分时段');
    if (data.scoped) status.push('当前范围展示可唯一归属的记录');
    if (data.outcomes?.refreshed && Date.now()-Date.parse(data.outcomes.refreshed)>45*60*1000) status.push('激活与收入刷新延迟，显示上次核对结果');
    if (data.outcomes?.through && Date.now()-Date.parse(data.outcomes.through)>2*60*60*1000 && base.get('end')>=data.outcomes.through.slice(0,10)) status.push('站点最新激活距今已超过两小时，近期转化可能尚未回传');
    if (data.through && Date.now()-Date.parse(data.through)>20*60*1000) status.push('采集更新延迟');
    if (data.edge_delivery?.last_received && Date.now()-Date.parse(data.edge_delivery.last_received)>20*60*1000) status.push('CDN 访问日志接收延迟，近期访问量暂不完整');
    el('state').textContent=data.in_range===false?(data.clip_ab?'所选时段尚未采集到本轮 A/B 访问。':'所选时段没有可核对的访问记录。'):status.join('。');
    el('cuts').replaceChildren(...Array.from(cuts,([key,cut]) => {
      const button=node('button',data.dimensions[key]+' · '+cut.label+' ×'); button.type='button';
      button.addEventListener('click',() => { cuts.delete(key); void refresh(); }); return button;
    }));
  }
  function table() {
    if (!data) return;
    const columns=metrics[el('view').value], header=node('tr','');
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
      data=payload;page=0;summary();table();el('result').hidden=false;
    } catch (err) {
      if(ctrl!==current || err.name==='AbortError') return;
      const retry=node('button','重试');retry.type='button';retry.addEventListener('click',refresh);
      el('state').replaceChildren(document.createTextNode('暂时无法读取中间页数据。 '),retry);
    }
  }
  el('group').addEventListener('change',()=>{
    group=el('group').value;
    if(group==='clip_ab'){preferredView='clip';cuts.delete('clip_ab');}
    else if(!cuts.has('clip_ab') && preferredView==='clip')preferredView='site';
    void refresh();
  });
  el('compare')?.addEventListener('click',()=>{
    group='clip_ab'; preferredView='clip';cuts.clear();term='';el('term').value='';void refresh();
  });
  el('view').addEventListener('change',()=>{preferredView=el('view').value;if(data){summary();table();}});
  el('controls').addEventListener('submit',e=>{e.preventDefault();term=el('term').value.trim();void refresh();});
  el('prev').addEventListener('click',()=>{if(page){--page;table();}});
  el('next').addEventListener('click',()=>{if(data && (page+1)*pageSize<data.rows.length){++page;table();}});
  el('export').addEventListener('click',()=>{
    if(!data) return;
    const keys=Object.keys(data.columns);
    const quote=value=>{let s=String(value??'');if(/^[\s]*[=+\-@]/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"';};
    const coverage={full:'完整',partial:'部分时段',none:'未采集'};
    const header=k=>(outcomes.includes(k)?(data.clip_ab?'访问日 · ':'出站日 · '):'')+data.columns[k];
    const lines=[[data.dimensions[group],'分组值','日志覆盖','互动覆盖',...keys.map(header)],
      ...data.rows.map(row=>[row.label,row.key,coverage[row.history],coverage[row.telemetry],...keys.map(k=>row.metrics[k])])];
    const blob=new Blob(['\uFEFF',lines.map(row=>row.map(quote).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'});
    const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='TT中间页_'+base.get('start')+'_'+base.get('end')+'_'+group+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
  });
  window.TTLandingReport={clear,load};
})();
