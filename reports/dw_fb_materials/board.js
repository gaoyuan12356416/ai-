'use strict';
const $ = id => document.getElementById(id);
const base = '/reports/dw-fb-materials/';
const fields = ['series','name','title','cid','ad','video','creative','post','lang','mode','scope'];
const number = n => n.toLocaleString('en-US');
const usd = v => '$' + (v/100).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const roas = (sp,rev) => sp ? (100*rev/sp).toFixed(2)+'%' : '—';
const h = val => String(val ?? '').replace(/[<>&"']/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;',"'":'&#39;'}[c]));
const arrow = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 18 18 6M7 6h11v11"/></svg>';
const copySvg = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M5 16H3V3h13v2"/></svg>';
let model, wait, request, detailRequest, toastTimer, lastCheck = 0;
let page = 1, view = 'total', dir = 'desc', preset = 'yesterday';
let blocked = false;
function notify(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(()=>$('toast').hidden = true,2200);
}
function warning(text) {
  $('message').textContent = text;
  $('message').hidden = !text;
}
async function copy(url) {
  try { await navigator.clipboard.writeText(url); notify('链接已复制'); }
  catch { window.prompt('请复制链接',url); }
}
function dates(p,days) {
  const end = days.length-1;
  if (p==='yesterday') return [days[Math.max(0,end-1)],days[Math.max(0,end-1)]];
  return [days[p==='week'?Math.max(0,end-6):p==='month'?0:end],days[end]];
}
function choose(p) {
  preset = p;
  if (model) [$('start').value,$('end').value] = dates(p,model.days);
}
function toggleButtons(selector, key, value) {
  for (const button of document.querySelectorAll(selector)) {
    const selected = button.dataset[key]===value;
    button.classList.toggle('active',selected);
    button.setAttribute('aria-pressed',String(selected));
  }
}
function controls() {
  toggleButtons('[data-v]','v',view);
  toggleButtons('[data-p]','p',preset);
  $('direction').textContent = dir==='desc'?'↓ 降序':'↑ 升序';
}
function kpi(label, main, detail, focus=false) {
  return '<div class="panel kpi'+(focus?' focus':'')+'"><div>'+label+'</div><strong>'+main+'</strong><small>'+detail+'</small></div>';
}
function metrics(d) {
  const [sp,iaa,iap,users,orders,ads,credit] = d.totals;
  const many = d.start!==d.end;
  $('kpis').innerHTML =
    kpi('消耗',usd(sp),many?d.start.slice(5)+' 至 '+d.end.slice(5):d.start)+
    kpi('D0 ROAS',roas(sp,iaa+iap),'D0 收入 ÷ 消耗',true)+
    kpi('D0 收入',usd(iaa+iap),'IAA '+usd(iaa)+' · IAP '+usd(iap))+
    kpi('素材数',number(d.names),(many?'广告日计数 ':'广告 ')+number(ads)+' · 有归因 '+number(credit))+
    kpi('新增用户',number(users),'D0 购买 '+number(orders)+' 次');
}
function trendTable(data) {
  const values = new Map(data.trend.map(row=>[row[0],row.slice(1)]));
  const peak = Math.max(1,...data.trend.map(row=>row[2]));
  const days = data.days.filter(day=>day>=data.start && day<=data.end);
  const columns = ['日期','素材','广告','消耗','D0 ROAS','D0 收入','IAA','IAP','新增','购买'];
  return '<table class="trends"><thead><tr>'+columns.map((c,i)=>'<th class="'+(i?'numeric':'')+'"'+(i===3?' colspan="2"':'')+'>'+c+'</th>').join('')+
    '</tr></thead><tbody>'+days.slice().reverse().map(day=>{
      const [names,sp,iaa,iap,users,orders,ads] = values.get(day)||[0,0,0,0,0,0,0];
      return '<tr><td>'+h(day.slice(5))+'</td>'+num(number(names))+num(number(ads))+
        '<td class="bar"><i style="width:'+Math.round(100*sp/peak)+'%"></i></td>'+
        [usd(sp),roas(sp,iaa+iap),usd(iaa+iap),usd(iaa),usd(iap),number(users),number(orders)].map(x=>num(x)).join('')+'</tr>';
    }).join('')+'</tbody></table>';
}
function refs(ref) {
  const labels = ['参考广告 ID','原始视频 ID','发布视频 ID','创意 ID','帖子 ID'];
  const ids = labels.map((label,i)=>ref[i]?label+' '+h(ref[i]):'').filter(Boolean);
  return ids.length?'<details class="refs"><summary>查看编号</summary><p>'+ids.join('<br>')+'</p></details>':'';
}
const transfers = new Map();
const assetKey = r=>[r.mid,r.ref[0],r.ref[2]].join('-');
function actions(item,i) {
  if (!/^[1-9][0-9]{4,22}$/.test(item.ref[0])) return '';
  const state = transfers.get(assetKey(item)) || {};
  const disabled = state.busy?' disabled':'';
  return '<div class="links actions" data-key="'+h(assetKey(item))+'">'+
    '<button data-asset="download" data-i="'+i+'"'+disabled+'><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/></svg>下载素材</button>'+
    '<button class="send" data-asset="post" data-i="'+i+'"'+disabled+' title="带入 Facebook 视频发布页，手动确认发布">发 Post '+arrow+'</button>'+
    '<small role="status" class="'+(state.error?'gold':'')+'">'+h(state.text)+'</small></div>';
}
function feedback(key,state) {
  transfers.set(key,state);
  for (const el of document.querySelectorAll('.actions[data-key]')) {
    if (el.dataset.key!==key) continue;
    for (const b of el.querySelectorAll('button')) b.disabled=!!state.busy;
    const msg=el.querySelector('small');
    msg.textContent=state.text;
    msg.className=state.error?'gold':'';
  }
}
async function assetCall(path,body) {
  const r=await fetch(base+path,{method:'POST',cache:'no-store',credentials:'same-origin',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if (r.status===401 || r.status===403) {
    lock(r.status);
    throw Error('请重新核验权限');
  }
  if (!r.ok) throw Error([400,404,409,429].includes(r.status)?await r.text():'准备失败，请稍后重试');
  return await r.json();
}
async function useAsset(row,action) {
  const key=assetKey(row);
  if (transfers.get(key)?.busy) return;
  if (!row.same && !confirm('本行使用同名广告作为参考。确认使用广告 '+row.ref[0]+' 的预览视频？')) return;
  const post=action==='post';
  const tab=post?window.open('about:blank','_blank'):null;
  if(tab) {
    tab.opener=null;
    tab.document.title='Facebook 视频发布';
    tab.document.body.textContent='正在核对 B 组素材，请稍候…';
  }
  feedback(key,{busy:true,text:'核对广告预览中…'});
  try {
    let data=await assetCall('prepare',{mid:row.mid,ad:row.ref[0],video:row.ref[2]||''});
    if (!/^814[0-9]{10}$/.test(data.id)) throw Error('素材编号无效');
    if (post) {
      const url='/fb-video-publish.html#dwfb='+data.id;
      if (tab && !tab.closed) tab.location.replace(url);
      else if (!tab) location.assign(url);
      feedback(key,{text:tab?.closed?'已取消打开':'已转到视频发布页'});
      return;
    }
    for(let i=0;data.state!=='ready' && i<180;i++) {
      feedback(key,{busy:true,text:data.state==='queued'?'排队中…':'正在转存并校验视频…'});
      await new Promise(resolve=>setTimeout(resolve,Math.min(5000,1600+i*400)));
      if (blocked) return;
      data=await assetCall('asset-status',{id:data.id});
    }
    if (data.state!=='ready') throw Error('仍在准备，稍后可再次点击查看');
    const m=data.material;
    const a=document.createElement('a');
    a.href=base+'download?id='+encodeURIComponent(data.id);
    a.download='';
    document.body.append(a);
    a.click();
    a.remove();
    feedback(key,{text:m.quality+' · '+m.width+' × '+m.height+(m.has_audio?'':' · 无音轨')});
  } catch (e) {
    if(tab&&!tab.closed) tab.close();
    feedback(key,{error:true,text:e instanceof TypeError?'网络异常，请重试':e.message});
  }
}
function entrances(item,i) {
  const [ad,src,vid,creative,story,url,mode,path] = item.ref;
  const anchor = (href,label,cls) => '<a href="'+h(href)+'" class="'+cls+'" target="_blank" rel="noreferrer noopener">'+label+'</a>';
  const preview = /^https:\/\/fb\.me\/[a-zA-Z0-9_-]+$/.test(url)?url:'';
  const verified = mode===1 && /^\/[\w.-]+\/videos\/\d+\/$/.test(path);
  const watch = verified?'https://www.facebook.com'+path:
    mode===0 && /^\d+$/.test(vid)?'https://www.facebook.com/watch/?v='+vid:'';
  const parts = /^(\d+)_(\d+)$/.exec(story);
  const post = parts?'https://www.facebook.com/'+parts[1]+'/posts/'+parts[2]+'/':'';
  const primary = preview || post || watch;
  if (!primary) return '<small>链接待补</small>'+actions(item,i);
  let html = '<div class="links">';
  if (preview) html += anchor(preview,'广告预览'+arrow,'primary');
  if (watch) html += anchor(watch,verified?'看视频':'试开视频','good');
  if (post && (!preview || !watch)) html += anchor(post,'试开原帖',preview?'':'primary');
  html += '<button class="icon" aria-label="复制首选链接" title="复制首选链接" data-copy="'+h(primary)+'">'+copySvg+'</button></div>';
  const notes = [];
  if (!item.same) notes.push('同名广告参考');
  if (watch && !verified) notes.push('视频页待核对');
  if (!watch && preview) notes.push('优先看预览');
  if (notes.length) html+='<small class="gold">'+notes.join(' · ')+'</small>';
  return html+actions(item,i);
}
function heading(label,key,cls='numeric') {
  const active = ($('ordering').value || (view==='day'?'date':'spend'))===key;
  return '<th class="'+cls+'"><button data-order="'+key+'" aria-pressed="'+active+'">'+label+
    (active?(dir==='asc'?' ↑':' ↓'):'')+'</button></th>';
}
function num(value,label='') {
  return '<td class="numeric" data-title="'+label+'">'+value+'</td>';
}
function table(d) {
  const byDay = view==='day';
  $('cols').innerHTML = '<tr>'+(byDay?heading('日期','date',''):'<th>排名</th>')+
    '<th>素材名称</th><th>剧名 / 资源 ID</th>'+heading('消耗','spend')+heading('D0 ROAS','roas')+
    heading('D0 收入','revenue')+heading(d.start!==d.end&&!byDay?'广告日计数':'广告数','ads')+
    '<th>Facebook 入口</th></tr>';
  $('items').innerHTML = d.items.map((row,i)=>{
    const [sp,iaa,iap,users,orders,ads] = row.figures;
    const tag = row.lang?'<span class="tag">'+h(row.lang)+'</span>':'';
    const status = row.ref[6]===1?'<span class="good">已核对视频页</span>':'';
    return '<tr>'+ (byDay?'<td class="day">'+h(row.day.slice(5))+'</td>':'<td class="num mobile-hide">'+number((page-1)*d.size+i+1)+'</td>')+
      '<td class="name"><div class="filename">'+h(row.name)+'</div><div class="meta">'+tag+status+
      '<button class="detail" data-details="'+i+'">本月分日</button></div>'+refs(row.ref)+'</td>'+
      '<td class="drama">'+h(row.title||'未匹配剧名')+'<div class="meta"><span>资源 '+h(row.series||'—')+'</span><span>'+h(row.cid)+'</span></div></td>'+
      num('<b>'+usd(sp)+'</b><small>新增 '+number(users)+'</small>','消耗')+
      num('<b>'+roas(sp,iaa+iap)+'</b><small>购买 '+number(orders)+'</small>','D0 ROAS')+
      num('<b>'+usd(iaa+iap)+'</b><small>IAA '+usd(iaa)+'<br>IAP '+usd(iap)+'</small>','D0 收入')+
      num(number(ads),d.start!==d.end&&!byDay?'广告日计数':'广告数')+
      '<td>'+entrances(row,i)+'</td></tr>';
  }).join('');
  $('grid').hidden = !d.n;
  $('empty').hidden = !!d.n;
  $('pager').hidden = !d.n;
  $('result').textContent = '共 '+number(d.n)+(byDay?' 条明细':' 个素材');
  $('range').textContent = '显示 '+number((page-1)*d.size+1)+' – '+number((page-1)*d.size+d.items.length)+' 条';
  $('page').textContent = page+' / '+d.pages;
  $('first').disabled = $('prev').disabled = page===1;
  $('last').disabled = $('next').disabled = page===d.pages;
}
function render(d) {
  model = d;
  page = d.page;
  $('start').value = d.start;
  $('end').value = d.end;
  for (const id of ['start','end']) {
    $(id).min = d.days[0];
    $(id).max = d.days[d.days.length-1];
  }
  const language = $('lang').value;
  $('lang').replaceChildren(new Option('全部语言',''),...d.languages.map(l=>new Option(l.toUpperCase(),l)));
  $('lang').value = language;
  $('stamp').textContent = '北京时间 '+d.generated+' 更新 · 每小时刷新'+(d.live?' · 含今日未完结数据':'');
  $('stamp').title = '所选结束日最早采集时间 '+d.asof;
  controls();
  metrics(d);
  $('chart').innerHTML = trendTable(d);
  table(d);
  $('content').hidden = false;
  warning('');
}
function lock(code) {
  blocked = true;
  model = null;
  document.body.replaceChildren();
  const panel = document.createElement('div');
  panel.className = 'wrap intro';
  panel.textContent = code===403?'当前账号无权访问此报表。':code===401?'登录已过期。':'权限暂时无法核验。';
  const back = document.createElement('a');
  back.href = base;
  back.textContent = code===401?'重新登录':'重新检查';
  panel.append(' ',back);
  document.body.append(panel);
}
async function fetchData(params, signal) {
  const res = await fetch(base+'data',{method:'POST',credentials:'same-origin',cache:'no-store',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(params),signal});
  if ([401,403,503].includes(res.status)) {
    lock(res.status);
    throw Error('无访问权限');
  }
  if (!res.ok) throw Error(res.status===400?'请检查日期范围和编号格式。':'读取失败，请稍后再试。');
  return await res.json();
}
async function load(scroll=false, auto=false) {
  clearTimeout(wait);
  if (blocked) return;
  if (request) request.abort();
  const ctl = request = new AbortController();
  const params = {view,page,dir,preset,sort:$('ordering').value};
  if (view==='day' && !params.sort && dir==='asc') params.sort = 'date';
  for (const id of [...fields,'start','end']) if ($(id).value.trim()) params[id] = $(id).value.trim();
  if (model && (!params.start || !params.end || params.end<params.start || params.start<model.days[0] || params.end>model.days.at(-1))) {
    $('content').hidden = true;
    $('progress').hidden = true;
    warning('请选择本月已更新的日期，开始日期应早于或等于结束日期。');
    return;
  }
  $('progress').hidden = auto;
  controls();
  try {
    const d = await fetchData(params,ctl.signal);
    if (request!==ctl || blocked) return;
    render(d);
    lastCheck = Date.now();
    if (scroll) document.querySelector('.board').scrollIntoView({block:'start'});
  } catch (e) {
    if (ctl.signal.aborted || blocked) return;
    $('content').hidden = true;
    warning(e instanceof TypeError?'网络异常，请重新查询。':e.message);
  } finally {
    if (request===ctl && !blocked) $('progress').hidden = true;
  }
}
function run(delay=0) {
  page = 1;
  clearTimeout(wait);
  request?.abort();
  if (delay) wait = setTimeout(()=>load(),delay);
  else load();
}
async function details(row) {
  detailRequest?.abort();
  const ctl = detailRequest = new AbortController();
  $('detailName').textContent = row.name;
  $('detailMeta').textContent = '正在读取本月分日数据…';
  $('detailRows').replaceChildren();
  $('dialog').showModal();
  try {
    const d = await fetchData({mid:row.mid,start:model.days[0],end:model.days.at(-1)},ctl.signal);
    if (blocked || ctl.signal.aborted) return;
    const [sp,iaa,iap] = d.totals;
    $('detailMeta').textContent = d.start+' 至 '+d.end+'　消耗 '+usd(sp)+'　D0 收入 '+usd(iaa+iap)+'　D0 ROAS '+roas(sp,iaa+iap);
    $('detailRows').innerHTML = trendTable(d);
  } catch(e) {
    if (!blocked && !ctl.signal.aborted) $('detailMeta').textContent = '读取失败，请重试。';
  }
}
for (const id of fields) {
  const el = $(id);
  if (el.tagName==='SELECT') el.onchange = ()=>run();
  else {
    el.addEventListener('input',e=>{ if (!e.isComposing) run(380); });
    el.oncompositionend = ()=>run(380);
    el.onkeydown = e=>{ if (e.key==='Enter'&&!e.isComposing) run(); };
  }
}
for (const id of ['start','end']) $(id).onchange = ()=>{preset=''; run();};
for (const btn of document.querySelectorAll('[data-p]')) btn.onclick = ()=>{choose(btn.dataset.p); run();};
for (const btn of document.querySelectorAll('[data-v]')) btn.onclick = ()=>{
  view = btn.dataset.v; dir = 'desc'; $('ordering').value = ''; run();
};
$('go').onclick = ()=>run();
$('share').onclick = ()=>copy(location.origin+base);
$('reset').onclick = ()=>{
  for (const id of [...fields,'ordering','start','end']) $(id).value = '';
  dir = 'desc'; view = 'total'; choose('yesterday');
  $('chart').hidden = true;
  $('trend').setAttribute('aria-expanded','false');
  $('trend').textContent = '每日汇总 ▾';
  run();
};
$('trend').onclick = ()=>{
  const open = $('chart').hidden;
  $('chart').hidden = !open;
  $('trend').setAttribute('aria-expanded',String(open));
  $('trend').textContent = open?'收起每日汇总 ▴':'每日汇总 ▾';
};
$('items').onclick = e=>{
  const btn = e.target.closest('button');
  if (btn?.dataset.asset) useAsset(model.items[Number(btn.dataset.i)],btn.dataset.asset);
  if (btn?.dataset.copy) copy(btn.dataset.copy);
  if (btn?.dataset.details) details(model.items[Number(btn.dataset.details)]);
};
$('close').onclick = ()=>$('dialog').close();
$('dialog').onclose = ()=>detailRequest?.abort();
$('ordering').onchange = ()=>{dir = 'desc';run();};
$('direction').onclick = ()=>{dir = dir==='desc'?'asc':'desc'; run();};
$('cols').onclick = e=>{
  const btn = e.target.closest('button');
  if (!btn) return;
  const key = btn.dataset.order;
  dir = btn.getAttribute('aria-pressed')==='true' && dir==='desc'?'asc':'desc';
  $('ordering').value = key==='date'?'':key;
  run();
};
for (const id of ['first','prev','next','last']) $(id).onclick = ()=>{
  page = {first:1,prev:page-1,next:page+1,last:model.pages}[id];
  load(true);
};
const series = new URLSearchParams(location.search).get('series');
if (/^\d{1,20}$/.test(series)) $('series').value = series;
if (location.hash || location.search) history.replaceState(null,'',base);
window.addEventListener('pagehide',()=>{if (!blocked) document.body.hidden = true;});
window.addEventListener('pageshow',e=>{if (e.persisted) location.reload();});
function recheck() {
  if (!blocked && !document.hidden && Date.now()-lastCheck>60000 && $('progress').hidden) load(false,true);
}
document.addEventListener('visibilitychange',recheck);
setInterval(recheck,90000);
load();
