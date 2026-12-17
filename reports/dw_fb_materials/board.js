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
let previewRequest;
function stopPreview() {
  previewRequest?.abort();
  previewRequest = null;
  const video = $('playerStage')?.querySelector('video');
  if (video) {
    video.pause();
    video.removeAttribute('src');
    video.load();
    video.remove();
  }
}
async function openPreview(row) {
  stopPreview();
  const ctl = previewRequest = new AbortController();
  const dialog = $('viewer'), status = $('playerStatus'), retry = $('retryPreview');
  const note = $('playerNote');
  $('playerName').textContent = row.name;
  note.textContent = [row.series?'资源 '+row.series:'',row.same?'广告 '+row.ref[0]:'同名广告参考 · '+row.ref[0]].filter(Boolean).join(' · ');
  note.className = row.same?'':'gold';
  $('playerQuality').textContent = '';
  status.hidden = false;
  $('playerMessage').textContent = '正在读取视频…';
  retry.hidden = true;
  retry.onclick = ()=>openPreview(row);
  if (!dialog.open) dialog.showModal();

  function fail(message) {
    if (ctl.signal.aborted) return;
    stopPreview();
    status.hidden = false;
    $('playerMessage').textContent = message;
    retry.hidden = false;
  }
  try {
    const res = await fetch(base+'preview',{method:'POST',cache:'no-store',credentials:'same-origin',
      headers:{'Content-Type':'application/json'},signal:ctl.signal,
      body:JSON.stringify({mid:row.mid,ad:row.ref[0],video:row.ref[2]||''})});
    if (ctl.signal.aborted) return;
    if (res.status===401 || res.status===403) return lock(res.status);
    if (!res.ok) return fail([400,404,409,429].includes(res.status)?await res.text():'暂时无法读取视频，请稍后重试。');
    const data = await res.json();
    if (ctl.signal.aborted) return;
    if (!/^[0-9a-f]{32}$/.test(data.id)) return fail('视频预览信息无效，请重试。');
    const video = document.createElement('video');
    video.controls = video.playsInline = video.autoplay = true;
    video.defaultMuted = video.muted = true;
    video.setAttribute('controlslist','nodownload');
    video.setAttribute('aria-label',row.name);
    video.oncontextmenu = e=>e.preventDefault();
    video.onloadedmetadata = ()=>{
      if (ctl.signal.aborted) return;
      status.hidden = true;
      $('playerQuality').textContent = (data.quality==='HD'?'高清':'标清')+' · '+video.videoWidth+' × '+video.videoHeight;
    };
    video.onerror = ()=>fail('视频加载中断，请重试或打开 Facebook 广告预览。');
    $('playerStage').append(video);
    video.src = base+'preview?id='+data.id;
  } catch {
    fail('预览连接失败，请重试。');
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
  let html = '<div class="links">';
  if (/^[1-9][0-9]{4,22}$/.test(ad)) {
    html += '<button class="primary play" data-preview="'+i+'" aria-haspopup="dialog"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2.75v10.5L13 8z" fill="currentColor" stroke="none"/></svg>在线预览</button>';
  }
  if (preview) html += anchor(preview,'广告预览'+arrow,'');
  if (watch) html += anchor(watch,verified?'看视频':'试开视频','good');
  if (post && (!preview || !watch)) html += anchor(post,'试开原帖','');
  if (primary) html += '<button class="icon" aria-label="复制 Facebook 链接" title="复制 Facebook 链接" data-copy="'+h(primary)+'">'+copySvg+'</button>';
  html += '</div>';
  const notes = [];
  if (!primary) notes.push('Facebook 链接待补');
  if (!item.same) notes.push('同名广告参考');
  if (watch && !verified) notes.push('视频页待核对');
  if (!watch && preview) notes.push('优先看预览');
  if (notes.length) html+='<small class="gold">'+notes.join(' · ')+'</small>';
  return html;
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
    '<th>素材预览 / Facebook</th></tr>';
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
  stopPreview();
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
  if (btn?.dataset.preview!==undefined) openPreview(model.items[Number(btn.dataset.preview)]);
  if (btn?.dataset.copy) copy(btn.dataset.copy);
  if (btn?.dataset.details) details(model.items[Number(btn.dataset.details)]);
};
$('close').onclick = ()=>$('dialog').close();
$('dialog').onclose = ()=>detailRequest?.abort();
$('closePreview').onclick = ()=>$('viewer').close();
$('viewer').onclose = ()=>{
  if (!$('viewer')?.open) stopPreview();
};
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
window.addEventListener('pagehide',()=>{stopPreview(); if (!blocked) document.body.hidden = true;});
window.addEventListener('pageshow',e=>{if (e.persisted) location.reload();});
function recheck() {
  if (!blocked && !document.hidden && Date.now()-lastCheck>60000 && $('progress').hidden) load(false,true);
}
document.addEventListener('visibilitychange',recheck);
setInterval(recheck,90000);
load();
