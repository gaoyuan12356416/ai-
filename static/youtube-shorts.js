(() => {
  'use strict';
  const id = key => document.getElementById(key), base = '/api/youtube-auto-publish';
  const escape = s => String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const opts = (map, selected) => Object.entries(map).map(([k,v])=>`<option value="${escape(k)}" ${String(selected)===k?'selected':''}>${escape(v)}</option>`).join('');
  const button = (action,text,k='',cls='text')=>`<button type="button" data-action="${action}" data-key="${escape(k)}" class="${cls}">${escape(text)}</button>`;
  const stamp = s => s ? new Date(s).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}) : '—';
  const split = s => s.trim().split(/[\s,，;；]+/).filter(Boolean);
  const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
  const modes = {template:'按模板选材',drama:'指定爆款剧',material:'指定素材',pool:'素材池分配',serial:'短剧连载'};
  const states = {on:'已启用',off:'已停用',pending:'待执行',skipped:'已跳过',preparing:'准备中',review:'待审封面',queued:'排队中',published:'已发布',unknown:'待核对',failed:'失败',cancelled:'已取消',scheduled:'已预约',available:'可用',reserved:'已预留',waiting:'待续发',processing:'处理中'};
  const labels = {roas:'D0 ROAS',spend:'消耗',x_views:'播放',x_likes:'点赞',x_comments:'评论',x_shares:'分享',x_revenue:'归属收入',x_visits:'落地页访问'};
  const sources = {x:'X',facebook:'Facebook',all:'X + Facebook 合计',youtube:'YouTube'};
  const autoModels = {income:'频道收入画像',rules:'模板规则'};
  const publishTypes = {auto:'自动发布',pool:'素材池发布'};
  // Keep the scheduler's existing model as the only stored source of truth.
  const publishType = cfg=>cfg.model==='pool'?'pool':'auto';
  const selection = cfg=>cfg.model==='pool'?'池内按频道画像匹配':autoModels[cfg.model]||autoModels.income;
  const runModes = {...modes,profile_pool:'素材池发布 · 频道画像'};
  const poolHint='只从本模板素材池按频道画像选材。画像数据不足时按模板排序，没有符合条件的素材时跳过该频道。已预约的连载优先续发。';
  const poolTiming='每天到排期时间再选材，制作和上传需要时间，实际公开可能稍晚。';
  const covers = {auto:'YouTube 自动选帧',review:'AI 封面 · 人工审核'};
  const writers = {general:'通用 AI 文案',no:'模板文案'};
  const tag = s=>`<span class="tag ${escape(s)}">${escape(states[s]||s||'—')}</span>`;
  const template = key=>templates.find(t=>String(t.id)===String(key));
  const profileLink = ch=>'https://ai.yingliangads.com/yt?af_adset_id='+encodeURIComponent(ch.channel_id);
  const dialog = id('dialog'), body = id('dialog-body');
  let templates=[],runs=[],channels=[],auth={},dirty=false,locked=false,seq=0,channelSeq=0;
  const runFilter = id('run-filter');
  const manualPending=new Map(),manualNotes=new Map();
  const table = (head,rows,zero='暂无记录',cls='') => rows.length?
    `<div class="scroll ${cls}"><table><thead><tr>${head.map(x=>`<th>${escape(x)}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${row.map((x,i)=>`<td data-name="${escape(head[i])}">${x}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:
    `<div class="zero">${escape(zero)}</div>`;
  function message(text='',error=false) {
    const node = id('notice');
    node.hidden = !text;
    node.className = 'note-box '+(error?'note-error':'note-blue');
    node.textContent = text;
  }
  function status(text='',busy=false) {
    const node = id('dialog-status');
    node.hidden = !text;
    node.classList.toggle('busy',busy);
    node.textContent = text;
    if(text) node.scrollIntoView({block:'nearest'});
  }
  function toast(msg) {
    document.querySelectorAll('.shorts .toast').forEach(node=>node.remove());
    const node=document.createElement('div');
    node.className='toast'; node.role='status';node.textContent=msg;
    (dialog.open?dialog:document.body).append(node);
    setTimeout(()=>node.remove(),3200);
  }
  async function api(route,data) {
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),45000);
    try {
      const response=await fetch(route.startsWith('/api/')?route:base+'/shorts'+route,
        {credentials:'same-origin',cache:'no-store',signal:controller.signal,keepalive:route.endsWith('/publish-now'),
        ...(data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{})});
      const result=await response.json();
      if (!response.ok) throw Object.assign(new Error(result.message||(response.status===401?'请先登录后台':response.status===403?'没有发布权限':'请求未完成，请刷新记录核对')), {code:result.error,known:true,httpStatus:response.status});
      return result;
    } catch(err) {
      if (err.known) throw err;
      throw new Error(data?'请求结果待核对，请先刷新记录，避免重复提交。':'读取失败，请稍后再试。');
    } finally { clearTimeout(timer); }
  }
  function publishTime(value) {
    const d=new Date(value+(value.length===16?':00':'')+'+08:00');
    if(!(d.getTime()>Date.now()))throw new Error('请指定未来的公开时间。');
    return d.toISOString().replace('.000Z','Z');
  }
  function ask(title,text,label,reschedule=false) {
    const node=id('confirm');
    id('confirm-title').textContent=title;id('confirm-text').textContent=text;id('proceed').textContent=label;
    let input,answer=true;
    if(reschedule){
      id('confirm-text').insertAdjacentHTML('beforeend','<label style="margin-top:14px">新的公开时间（北京时间）<input type="datetime-local" id="retry-at" required></label>');
      input=id('retry-at');
      input.oninput=()=>input.setCustomValidity('');
    }
    node.returnValue=''; node.showModal();
    return new Promise(resolve=>{
      id('proceed').onclick=()=>{
        if(input){
          if(!input.reportValidity())return;
          try{answer=publishTime(input.value);}
          catch(err){input.setCustomValidity(err.message);input.reportValidity();return;}
        }
        node.close('yes');
      };
      id('cancel').onclick=()=>node.close('no');
      node.onclose=()=>resolve(node.returnValue==='yes'&&answer);
    });
  }
  function modal(title,html) {
    ++seq; id('dialog-title').textContent=title;body.innerHTML=html;status();
    if(!dialog.open) dialog.showModal();
    dialog.scrollTop=0;
  }
  function report(err) {
    if(dialog.open) status(err.message);
    else if (!id('editor').hidden && id('save-error')) {
      id('save-error').textContent=err.message;id('save-error').hidden=false;
      id('save-error').scrollIntoView({block:'nearest'});
    } else message(err.message,true);
  }
  function schedule(cfg) {
    const s=cfg.schedule;
    return s.mode==='random'?`每日随机 ${s.daily_count} 条`:s.times.join(' · ');
  }
  const paths={
    rows:'M4 5h16v5H4zM4 14h16v5H4z',
    layers:'M12 3 2 8l10 5 10-5-10-5Zm-10 9 10 5 10-5M2 16l10 5 10-5',
    screen:'M4 4h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V6q0-2 2-2ZM8 21h8M10 8l5 3-5 3z',
    history:'M3 12a9 9 0 1 1 2.6 6.4M3 4v7h6M12 7v5l3 2',
    link:'M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l2-2',
    chart:'M4 20V9M12 20V4M20 20v-7',external:'M7 17 19 5M7 5h12v12',
    refresh:'M3 11a9 9 0 0 1 15-6l3 3m0-6v6h-6M21 13a9 9 0 0 1-15 6l-3-3m0 6v-6h6',
    play:'M6 4v16l14-8z',pause:'M8 5v14m8-14v14',right:'m9 6 6 6-6 6',down:'m5 9 7 7 7-7',
    search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5',
    plus:'M12 5v14M5 12h14',close:'m6 6 12 12M6 18 18 6',
    clock:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 6v6l4 2',
    info:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 11v5m0-9v.2',
    calendar:'M3 7q0-2 2-2h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2ZM7 3v4m10-4v4M3 10h18m-13 5h2m4 0h2',
    checklist:'M8 5H5q-2 0-2 2v12q0 2 2 2h14q2 0 2-2V7q0-2-2-2h-3M8 3h8v4H8zM8 14l3 3 5-6',
    edit:'m15 5 4 4m-16 12 5-1L21 7l-4-4L4 16l-1 5ZM13 21h8',
    copy:'M10 9h9q2 0 2 2v8q0 2-2 2h-9q-2 0-2-2v-8q0-2 2-2ZM4 15Q2 15 2 13V5q0-2 2-2h9q2 0 2 2',
    stock:'m3 7 9-5 9 5v10l-9 5-9-5V7l9 5 9-5M12 22V12m-5-7 9 5',
    serial:'M2 9h20v12H2zM5 6h14M8 3h8M10 12l5 3-5 3z',
    drama:'m3 6 17-4 1 4-17 4zM4 10h17v11H4zM8 5l3 3m3-5 3 3M9 15h7',
    material:'M3 5h13v14H3zM16 10l6-3v10l-6-3Z',filter:'M3 6h4m4 0h10M3 18h10m4 0h4M9 4v4M15 16v4M3 12h18',
    file:'M5 3h9l5 5v13H5ZM14 3v6h5M9 13h6M9 17h4',
    arrow:'M4 12h16m-6-6 6 6-6 6',camera:'M3 4h18v16H3zM8 4v16m8-16v16M3 9h5m8 0h5M3 15h5m8 0h5',
    eye:'M2 12Q12 -3 22 12Q12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z',
    spark:'m10 4 2.5 6.5L19 13l-6.5 2.5L10 22l-2.5-6.5L1 13l6.5-2.5ZM19 2v6m-3-3h6'
  };
  const icon=name=>`<svg aria-hidden="true" class="s-icon" viewBox="0 0 24 24"><path d="${paths[name]||paths.layers}"/></svg>`;
  const action=(name,label,key,symbol,cls='')=>`<button type="button" class="${cls}" data-action="${name}" data-key="${escape(key)}">${icon(symbol)}${escape(label)}</button>`;
  const countPerDay=c=>c.schedule.mode==='random'?c.schedule.daily_count:c.schedule.times.length;
  const workload=t=>t.config.channel_ids.length*countPerDay(t.config);
  const classify=c=>!c.eligible?'blocked':c.language?'ready':'language';
  const categories={ready:'可参与发布',language:'待设语种',blocked:'暂不可用'};
  const attention=r=>['failed','review','unknown'].includes(r.status);
  let channelState='loading',runState='loading',runSeq=0,byChannel=new Map();
  const busyChannels=()=>channelState!=='ready';
  function mapped(t,k) {
    const ch=byChannel.get(String(k));
    const expected=t.config.channel_map?.[k];
    return ch&&(!expected||expected===ch.channel_id)?ch:null;
  }
  let publishedToday=null;
  function overview(){
    const active=templates.filter(t=>t.enabled),off=templates.length-active.length;
    const used=new Set(active.flatMap(t=>t.config.channel_ids));
    const alerts=runs.filter(attention);
    const cards=[
      ['layers','已启用模板',active.length,' / '+templates.length,`${off} 个已停用`,'status-filter'],
      ['calendar','每日计划',active.reduce((num,t)=>num+workload(t),0),' 条',`覆盖 ${used.size} 个频道`,'active-plans'],
      ['play','今日已发布',publishedToday??'—',' 条','按北京时间统计',''],
      ['checklist','待处理批次',runState==='ready'?alerts.length:'—','',runState==='ready'?'近 100 批 · 待审 / 失败 / 待核对':runState==='loading'?'正在读取记录':'读取失败，点击重试','issues']
    ];
    id('totals').innerHTML=cards.map(([sym,label,value,unit,sub,a])=>{
      const node=a?'button':'div';
      return `<${node} ${a?'data-action="'+a+'"':''} class="measure"><i>${icon(sym)}</i><span>${label}${a?icon('right'):''}</span><strong>${value}<em>${unit}</em></strong><small>${sub}</small></${node}>`;
    }).join('');
  }
  function renderHealth(){
    const stats=id('channel-stats');
    if(busyChannels()||!channels.length){
      stats.textContent=channelState==='error'?'频道核验失败，请重新核验':channelState==='ready'?'还没有频道':'正在核验频道授权…';
      return;
    }
    stats.innerHTML=`<span>共 ${channels.length} 个频道</span>`+Object.keys(categories).map(key=>
      `<button data-action="open-links" data-key="${key}"><i class="${key}"></i>${categories[key]} <b>${channels.filter(c=>classify(c)===key).length}</b>${icon('right')}</button>`).join('');
  }
  function matchedChannels(t){
    const ids=t.config.channel_ids,items=ids.map(k=>mapped(t,k)).filter(Boolean);
    const langs=[...new Set(items.map(ch=>ch.language_label||ch.language).filter(Boolean))];
    const name=items[0]?.name||items[0]?.channel_id||(!busyChannels()?'频道不可用':'读取中…');
    const missing=ids.length-items.filter(ch=>classify(ch)==='ready').length;
    const detail=[ids.length>1?`${ids.length} 个频道`:'',langs.length>2?`${langs.length} 种语言`:langs.join(' / ')].filter(Boolean).join(' · ');
    return `<button data-action="channels" data-key="${escape(t.id)}" class="text template-channels">
      <span title="${escape(name)}">${escape(name)}</span>${ids.length>1?`<b>+${ids.length-1}</b>`:''}${icon('right')}</button>
      <small>${escape(detail)}${busyChannels()? (channelState==='error'?' 核验失败':' 核验中'):missing?`<span class="attention"> ${missing} 个需处理</span>`:''}</small>`;
  }
  function showChannels(t){
    modal(`关联频道 · ${t.name}`,`<p class="hint">按模板保存的频道身份核对，复制链接后请在对应频道的主页设置。</p>`+
      table(['频道','语种','当前状态','主页链接'],t.config.channel_ids.map(k=>{
        const c=mapped(t,k);
        if(!c)return ['频道 #'+escape(k),'—',busyChannels()?'尚未核验':'频道已移除或身份变化','—'];
        return [`<b>${escape(c.name)}</b><small>${escape(c.channel_id)}</small>`,escape(c.language_label||c.language||'未设置'),
         availability(c),button('link','复制链接',c.id)];
      }),'暂无频道','channel-list'));
  }
  function ruleName(c,level){
    const r=c[level+'_rule']||{};
    return escape((r.sort_by?.startsWith('x_')?sources[r.effect_channel]+' ':'')+(labels[r.sort_by]||'D0 ROAS')+(r.sort_direction==='asc'?' ↑':' ↓'));
  }
  function planTime(c){
    const s=c.schedule;
    return s.mode==='fixed'?`${s.times.slice(0,2).map(escape).join(' · ')}${s.times.length>2?' 等 '+s.times.length+' 个时间点':''}`:`随机 ${s.daily_count} 次`;
  }
  function poolCount(t){
    const available=t.inventory_available,total=t.inventory_total;
    if(available==null||total==null)return '库存待查询';
    return `可用 ${Number(available)} 条 · 共 ${Number(total)} 条`;
  }
  function lastRun(t){
    const progress=manualPending.get(String(t.id));
    if(progress)return `<span class="tag pending" role="status">${progress}</span>`;
    if(runState!=='ready')return runState==='error'?button('reload-overview','读取失败，重试',''):'读取中…';
    const r=runs.find(row=>String(row.template_id)===String(t.id));
    if(!r)return `<small>${runs.length>=100?'近 100 批无记录':'暂无记录'}</small>`;
    return `<button class="text last-result" data-action="detail" data-key="${escape(r.id)}">${tag(r.status)} ${icon('right')}</button>
      <small>${stamp(r.created_at)}</small>`;
  }
  function templateRow(t){
    const c=t.config,k=t.id,pool=c.model==='pool';
    const notice=manualNotes.get(String(k))||t.notice;
    const more=[['execute','发布预演','eye'],['drama','指定爆款剧'],['material','指定素材'],['serial','短剧连载'],['copy','复制模板'],['records','运行记录','history']];
    const next=t.enabled?(t.next_plan_at?stamp(t.next_plan_at):'待刷新'):'—';
    return `<tbody class="template-row" data-template="${escape(k)}">
      <tr class="entry">
        <th scope="row"><div class="template-name"><button type="button" class="text expand-row" data-action="expand" aria-expanded="false" aria-controls="info-${escape(k)}" aria-label="展开 ${escape(t.name)} 的详情">${icon('right')}</button>
          <div><strong>${escape(t.name)}</strong><small>#${escape(k)} · v${escape(t.version)}${t.owner_name?' · '+escape(t.owner_name):''}</small></div>
        </div></th>
        <td class="switch-state" data-name="状态">${tag(t.enabled?'on':'off')}</td>
        <td data-name="频道" data-channel-summary>${matchedChannels(t)}</td>
        <td data-name="发布类型"><strong>${publishTypes[publishType(c)]}</strong><small>${escape(selection(c))}</small></td>
        <td data-name="素材池"><button class="stock-open ${pool?'add-material':'text'}" data-action="stock" data-key="${escape(k)}">${icon(pool?'plus':'stock')}${pool?'添加素材':'手动分配'}</button>
          <small data-stock-count class="${pool&&t.inventory_available===0?'attention':''}">${poolCount(t)}</small></td>
        <td data-name="每日排期"><strong title="${escape(schedule(c))}">${planTime(c)}</strong><small>每频道 ${countPerDay(c)} 条</small></td>
        <td data-name="下次计划" class="next-plan">${next}</td>
        <td data-name="最近运行" data-recent>${lastRun(t)}</td>
        <td data-name="操作"><div class="main-ops">
          <button type="button" class="primary" data-action="publish-now" data-key="${escape(k)}" ${manualPending.has(String(k))?'disabled':''}
            title="立即按当前模板发布一批，每个频道最多 1 条，自动排期不变">${icon('play')}手动发布</button>${button('edit','编辑',k,'')}
          ${button('toggle',t.enabled?'停用':'启用',k,t.enabled?'pause':'enable')}
          <details class="more"><summary>更多${icon('down')}</summary>
            <div>${more.map(([a,l,s])=>action(a,l,k,s||a,'text')).join('')}</div>
          </details>
        </div></td>
      </tr>
      <tr class="feedback" ${notice?'':'hidden'}><td colspan="9">${icon('info')}<span data-notice role="status">${escape(notice)}</span></td></tr>
      <tr class="facts" id="info-${escape(k)}" hidden><td colspan="9"><div class="extra">
        <span>剧目排序 <b>${ruleName(c,'drama')}</b></span><span>素材排序 <b>${ruleName(c,'material')}</b></span>
        <span>同剧冷却 <b>${(c.cooldown_days??7)===0?'不限制':Number(c.cooldown_days??7)+' 天'}</b></span>
        <span>${escape(schedule(c))} · 北京时间</span><span>${escape(writers[c.ai_copy])}</span>
        <span>${escape(covers[c.cover_mode])}</span><button type="button" class="text" data-action="guide">180 秒剧码引导</button>
        <span>${stamp(t.updated_at)} 更新</span></div></td></tr>
    </tbody>`;
  }
  function setExpanded(row,open){
    row.querySelector('.facts').hidden=!open;
    const control=row.querySelector('[data-action=expand]');
    control.setAttribute('aria-expanded',String(open));
    control.setAttribute('aria-label',(open?'收起':'展开')+' '+row.querySelector('.template-name strong').textContent+' 的详情');
  }
  function setDensity(compact){
    id('density').setAttribute('aria-pressed',String(compact));
    id('list').classList.toggle('compact',compact);
    for(const row of id('list').querySelectorAll('[data-template]'))setExpanded(row,!compact);
  }
  function empty(sym,title,detail='',control=''){
    return `<div class="empty-state"><i>${icon(sym)}</i><div><b>${escape(title)}</b>${detail?`<small>${escape(detail)}</small>`:''}</div>${control}</div>`;
  }
  function renderList(){
    const q=id('search').value.trim().toLowerCase(),flag=id('enabled').value;
    const filtered=templates.filter(t=>{
      if(flag&&t.enabled!==(flag==='on'))return false;
      return !q||`${t.name} #${t.id}`.toLowerCase().includes(q)||t.config.channel_ids.some(k=>{
        const c=mapped(t,k);
        return [c?.name,c?.channel_id,k].some(v=>String(v||'').toLowerCase().includes(q));
      });
    });
    overview();
    id('count').textContent=q||flag?`${filtered.length} / ${templates.length}`:templates.length;
    const headings=['模板 / 创建人','状态','频道','发布类型','素材池','每日排期','下次计划','最近运行','操作'];
    id('list').innerHTML=(flag||q?`<div class="active-filter"><small>${filtered.length} 个匹配模板</small>${button('reset','清除筛选')}</div>`:'')+
      (filtered.length?`<table class="template-table" aria-label="发布模板，北京时间">
        <thead><tr>${headings.map(label=>`<th scope="col">${label}</th>`).join('')}</tr></thead>
        ${filtered.map(templateRow).join('')}</table>`:templates.length?empty('search','没有符合筛选条件的模板','试试其他关键词或清除筛选。'):
       empty('layers','创建第一个发布模板','选择频道和选材规则，设置发布时间。新模板默认停用。',action('new','创建模板','','plus','primary')));
    setDensity(id('density').getAttribute('aria-pressed')==='true');
    const saved=runFilter.value;
    runFilter.innerHTML='<option value="">全部模板</option>'+opts(Object.fromEntries(templates.map(t=>[t.id,t.name])),saved);
  }
  async function loadTemplates(){
    const data=await api('/templates');
    publishedToday=data.published_today??null;templates=data.items;renderList();
    for(const t of templates)if(t.pending_publish)publishNow(t,t.pending_publish);
  }
  function recent(){
    for(const cell of id('list').querySelectorAll('[data-recent]')){
      const item=template(cell.closest('[data-template]').dataset.template);
      if(item)cell.innerHTML=lastRun(item);
    }
  }
  function renderRuns(){
    if(runState!=='ready')return;
    const status=id('run-status').value,mode=id('run-mode').value;
    const matches=runs.filter(r=>
      (!runFilter.value||String(r.template_id)===runFilter.value)&&
      (!mode||mode===r.mode)&&(!status||(status==='attention'?attention(r):status===r.status)));
    id('history').innerHTML=matches.length?table(['批次 / 模板','选材方式','创建时间','状态','任务统计','操作'],matches.map(r=>[
      `<b>${escape(r.template_name)}</b><small>#${escape(r.id)} · v${escape(r.version)}</small>`,escape(runModes[r.mode]),stamp(r.created_at),tag(r.status),
      `<div class="run-counts"><span>共 ${Number(r.total||0)}</span><span>已发布 ${Number(r.published||0)}</span><span>跳过 ${Number(r.skipped||0)}</span><span>失败 ${Number(r.failed||0)}</span></div>`,button('detail','查看批次',r.id)])):
      empty('history',runs.length?'没有符合筛选条件的运行记录':'暂无运行记录',runs.length?'可重置筛选查看最近批次。':'正式执行后可在此查看每个批次的进度。');
  }
  async function refreshRuns(){
    const n=++runSeq;
    runState='loading';overview();recent();
    id('history').textContent='正在读取批次…';
    try{
      const data=await api('/runs');
      if(n!==runSeq)return;
      runs=data.items;runState='ready';renderRuns();
    }catch(err){
      if(n!==runSeq)return;
      runState='error';id('history').textContent=err.message;
    }
    overview();recent();
  }
  // The illustration is local. No tracking link is visited and no code is requested.
  function skyline(key){
    return `<svg class="art" aria-hidden="true" viewBox="0 0 400 186" preserveAspectRatio="xMidYMid slice">
      <defs>
        <linearGradient id="${key}-sky" x1="20%" y1="0%" x2="39%" y2="100%">
          <stop stop-color="#19235e"/><stop offset=".33" stop-color="#6149bc"/><stop offset=".58" stop-color="#df75b0"/><stop offset=".76" stop-color="#ffb27a"/><stop offset="1" stop-color="#8b64cd"/>
        </linearGradient>
        <radialGradient id="${key}-light"><stop stop-color="#fff8bb"/><stop offset=".4" stop-color="#ffad74" stop-opacity=".86"/><stop offset="1" stop-color="#fa7379" stop-opacity="0"/></radialGradient>
        <linearGradient id="${key}-fade"><stop stop-color="#151c50" stop-opacity=".93"/><stop offset="1" stop-color="#19235e" stop-opacity="0"/></linearGradient>
        <path id="${key}-pine" d="M0 0l-4 14 2-1-5 9 4-1-6 12 8-2v6h2v-6l8 2-6-12 4 1-5-9 2 1  -4-14Z"/>
      </defs>
      <path fill="url(#${key}-sky)" d="M0 0h400v186H0z"/>
      <circle cx="295" cy="102" r="116" fill="url(#${key}-light)"/>
      <g fill="#fff"><path opacity=".34" d="M147 62l135-9-66 10zM325 68l75-11v8zM179 97l96-4-28 4zM319 94l60-5-32 6z"/>
        <path d="M228 30l1 4 4 1-4 1-1 4-1-4-4-1 4-1zM350 21l1 3 3 1-3 1-1 3-1-3-3-1 3-1z"/>
        ${Array.from({length:39},(_,i)=>`<circle cx="${i*97%400}" cy="${i*i*11%75}" r="${i%3*.31+.4}" opacity=".7"/>`).join('')}
      </g>
      <circle cx="296" cy="99" r="26" fill="#fff4be"/>
      <path fill="#9b6299" d="M0 94l122-18 33 19 10-3 29 16 22-4 14-6 29 17 34 6 35-14 9 1 31-23 32 16v85H0Z"/>
      <path fill="#584785" d="M0 71l47-7 7 8 60 24 42-5 47 22 9-3 77 24 52-15 45-23 14-1v91H0Z"/>
      <path fill="#38346b" d="M0 69l50 16 30 29 29-8 15 6 9-4 49 13 7 7 68 14 40 3 103-38v79H0Z"/>
      <path fill="#1a214e" d="M0 103l69 8 147 49 36-1 20-7 58-10 70-25v69H0Z"/>
      <g fill="#111a43">${Array.from({length:34},(_,i)=>{
        const x=i*13,h=(i*17%33+10)*(x>345?1.5:.8);
        return `<use href="#${key}-pine" transform="translate(${x} ${170-Math.abs(248-x)*.28-h}) scale(${h/31})"/>`;
      }).join('')}</g>
      <path fill="#111a43" d="M0 96l250 74 150-47v63H0Z"/>
      <path fill="url(#${key}-fade)" d="M0 0h292v186H0z"/>
    </svg>`;
  }
  const guideSteps=[
    ['记住追剧码','正片最后 10 秒叠加提醒。标题开头、说明首行和片尾使用同一个码。'],
    ['进入频道主页','点击当前 Shorts 的发布者头像，进入该频道。'],
    ['打开首条链接','将此频道的专属链接设为个人资料中的第一条链接。'],
    ['输入四位码','观众在中间页输入视频里的剧码，搜索对应短剧。']
  ];
  function showGuide(){
    modal('追剧码引导示意',`<div class="guide-demo">
      <div class="phone" aria-live="polite">${skyline('yt-scene')}<div id="scene"></div></div>
      <div><div class="guide-steps">${guideSteps.map(([title,detail],i)=>`
        <button type="button" data-action="guide-step" data-key="${i}"><b>${i+1}</b><span>${title}<small>${detail}</small></span></button>`).join('')}</div>
      <p class="hint">正片最多 170 秒，接 9.8 秒频道引导，总长不超过 180 秒。DEMO 仅作示例，发布时按频道资料和语种制作。</p></div></div>`);
    guideStep(0);
  }
  function guideStep(step){
    const code='<b class="sample">DEMO</b>';
    const avatar='<i class="avatar">'+icon('play')+'</i>';
    const scenes=[
      `<strong>记住这个剧码</strong>${code}`,
      `<div class="sample-profile">${avatar} @DramaWave</div><strong>点我的头像</strong>`,
      `${avatar}<strong>DramaWave</strong><div class="sample-link">${icon('link')} 在这里继续追剧 ${icon('right')}</div>`,
      `<strong>输入剧码搜索</strong>${code}<div class="sample-link">${icon('search')}搜索短剧</div>`
    ];
    id('scene').innerHTML=scenes[step];
    body.querySelectorAll('[data-action=guide-step]').forEach((btn,i)=>btn.setAttribute('aria-pressed',String(step===i)));
  }
  async function showTab(view,filter='') {
    for(const tab of document.querySelectorAll('[data-view]')){
      const active=tab.dataset.view===view;
      id(tab.dataset.view).hidden=!active;
      if(active)tab.setAttribute('aria-current','page');else tab.removeAttribute('aria-current');
    }
    window.scrollTo(0,0);
    if(view==='runs'){
      if(filter){runFilter.value=filter;id('run-mode').value='';id('run-status').value='';}
      await refreshRuns();
    }
    if(view==='links') {
      id('directory').innerHTML=picker(false);
      id('directory').querySelector('[data-available]').value=filter;
      pickerSetup(id('directory'),null,[],()=>{},false);
    }
  }
  function availability(c){
    if(busyChannels())return channelState==='error'?'未能核验':'正在核验…';
    return classify(c)==='ready'?tag('available'):`<span class="attention">${escape(c.eligible?'请先设置语种':c.reason||'暂不可用')}</span>`;
  }
  function syncChannels(){
    renderHealth();
    if(id('search').value.trim())renderList();
    else document.querySelectorAll('[data-channel-summary]').forEach(node=>{
      const t=template(node.closest('[data-template]').dataset.template);
      if(t)node.innerHTML=matchedChannels(t);
    });
    document.querySelectorAll('.pick').forEach(node=>node.refresh?.());
  }
  async function loadChannels(force=false) {
    const n=++channelSeq;
    channelState='loading';syncChannels();
    try{
      for(let i=0;i<60;i++){
        const result=await api('/channels'+(!i&&force?'?refresh=1':''));
        if(n!==channelSeq)return;
        if(result.error)throw new Error(result.error);
        channels=result.channels||[];
        byChannel=new Map(channels.map(c=>[String(c.id),c]));
        if(!result.checking){channelState='ready';syncChannels();return;}
        if(!i)syncChannels();
        await delay(2000);
        if(n!==channelSeq)return;
      }
      throw new Error('频道授权仍在核验，请稍后刷新。');
    }catch(err){
      if(n!==channelSeq)return;
      channelState='error';syncChannels();throw err;
    }
  }
  function showPlans(){
    const active=templates.filter(t=>t.enabled);
    modal('每日计划 · 北京时间',active.length?
      `<p class="hint">计划按启用模板计算。实际发布条数以频道核验、选材和执行结果为准。</p>`+
      table(['模板','发布类型','频道数','每频道排期','每日计划'],active.map(t=>[escape(t.name),publishTypes[publishType(t.config)],t.config.channel_ids.length,escape(schedule(t.config)),workload(t)+' 条'])):
      empty('calendar','暂无自动排期','启用模板后，这里会列出每个模板的发布时间和计划条数。'));
  }
  function picker(edit=true) {
    return `<div class="pick">
      <div class="row filters"><input data-query type="search" aria-label="搜索频道" placeholder="频道名称或 ID"><select data-language aria-label="筛选语种"></select>
        <select data-available aria-label="筛选授权"><option value="">全部频道</option><option value="yes">可参与</option><option value="language">待设语种</option><option value="blocked">暂不可用</option><option value="no">全部异常</option>${edit?'<option value="chosen">已选择</option>':''}</select>
        ${edit?'<button type="button" data-select="add">全选可用</button><button type="button" data-select="remove">取消当前筛选</button>':''}
        <small data-size></small>
      </div><div data-pick-table></div></div>`;
  }
  function pickerSetup(host,scope,initial,changed,edit=true) {
    const node=host.querySelector('.pick'),chosen=new Set(initial.map(String));
    const q=k=>node.querySelector('[data-'+k+']');
    const ok=r=>!busyChannels()&&classify(r)==='ready';
    let visible=[];
    node.refresh=()=>{
      let all=channels.filter(c=>!scope||scope.includes(String(c.id)));
      const langs=Object.fromEntries(all.filter(c=>c.language).map(c=>[c.language,c.language_label||c.language]));
      q('language').innerHTML=opts({'':'全部语种',...langs},q('language').value);
      const query=q('query').value.trim().toLowerCase(),lang=q('language').value,filter=q('available').value;
      const missing=[...chosen].filter(k=>!all.some(c=>String(c.id)===k));
      if(channels.length)all=all.concat(missing.map(k=>({id:k,name:`频道 #${k}`,reason:'已从列表移除'})));
      visible=all.filter(c=>(!query||`${c.name} ${c.channel_id} ${c.id}`.toLowerCase().includes(query))&&(!lang||c.language===lang)&&
        (!filter|| (filter==='chosen'?chosen.has(String(c.id)):filter==='yes'?ok(c):filter==='no'?!ok(c):classify(c)===filter)));
      q('size').textContent=`${edit?'已选 '+chosen.size+' 个 · ':''}显示 ${visible.length} 个`;
      q('pick-table').innerHTML=table(['频道','语种','发布状态','主页链接'],visible.map(c=>{
        const checked=chosen.has(String(c.id));
        return [`<label class="check">${edit?`<input type="checkbox" data-mark="${escape(c.id)}" ${checked?'checked':''} ${!checked&&!ok(c)?'disabled':''}>`:''}<strong>${escape(c.name||c.channel_id)}</strong></label><small>${escape(c.channel_id)}</small>`,
          escape(c.language_label||c.language||'未设置'),
          availability(c),
          c.channel_id?`${edit?'':`<small>${escape(profileLink(c))}</small>`}${button('link','复制链接',c.id)}`:'—'];
      }),channels.length?'无匹配频道':channelState==='ready'?'尚无频道':channelState==='error'?'频道核验失败':'正在读取频道…',edit?'pick-list':'');
    };
    node.oninput=ev=>{if(ev.target.matches('[data-query],select'))node.refresh();};
    node.onchange=ev=>{
      const k=ev.target.dataset.mark;
      if(!k)return;
      if(ev.target.checked)chosen.add(k);else chosen.delete(k);
      if(q('available').value==='chosen'){node.refresh();changed();return;}
      q('size').textContent=`已选 ${chosen.size} 个 · 显示 ${visible.length} 个`;
      changed();
    };
    node.onclick=ev=>{
      const btn=ev.target.closest('[data-select]');
      if(!btn)return;
      visible.forEach(c=>{if(btn.dataset.select==='add'){if(ok(c))chosen.add(String(c.id));}else chosen.delete(String(c.id));});
      node.refresh();changed();
    };
    node.refresh();
    return ()=>[...chosen];
  }
  const types=['其他','翻译剧非首发','本土首发','本土对投','本土二轮采买','本土自制','翻译剧首发','首发本土动态漫','二轮本土动态漫','首发翻译动态漫','二轮翻译动态漫','翻译剧自制','漫剧自制','AI 本土真人剧自制','AI 本土真人剧首发','二轮本土 AI 真人剧','翻译 AI 真人剧首发','二轮翻译 AI 真人剧','AI 本土解说剧自制','AI 本土解说剧首发','AI 本土解说剧二轮','AI 翻译解说剧首发','AI 翻译解说剧二轮'];
  function rules(level,c) {
    const drama=level==='drama',r=c[level+'_rule']||{};
    const range=(key,label,unit='',max=1e15)=>{
      const inputs=['min','max'].map((s,i)=>{
        const k=key+'_'+s+(key==='duration'?'_seconds':'');
        return `<input type="number" min="0" max="${max}" step="any" name="${level}_${k}" data-rule="${k}" aria-label="${drama?'剧目':'素材'}${label}${i?'上限':'下限'}" value="${escape(r[k])}" placeholder="${i?'上限不限':'下限不限'}">`;
      });
      return `<div data-field="${key}"><small>${label}${unit?'（'+unit+'）':''}</small><div class="range">${inputs.join('<span>至</span>')}</div></div>`;
    };
    const social=Object.keys(labels).filter(k=>k.startsWith('x_'));
    const visible=social.some(k=>r.sort_by===k||r[k+'_min']!=null||r[k+'_max']!=null);
    return `<div class="rule" data-level="${level}"><h3>${drama?'① 筛选剧目':'② 筛选素材'}</h3>
      <div class="grid"><label>排序指标<select data-rule="sort_by" name="${level}_sort_by">${opts(labels,r.sort_by||'roas')}</select></label>
        <label>方向<select data-rule="sort_direction" name="${level}_sort_direction">${opts({desc:'从高到低',asc:'从低到高'},r.sort_direction)}</select></label></div>
      ${drama?'':range('duration','原素材时长','秒',3600)}
      ${range('spend','消耗','USD')}${range('roas','D0 ROAS','%')}
      <label>社媒指标来源<select data-rule="effect_channel" name="${level}_effect_channel">${opts(sources,r.effect_channel||'x')}</select></label>
      <details ${visible?'open':''}><summary>社媒表现筛选</summary><div>${social.map(k=>range(k,labels[k],k==='x_revenue'?'USD':'次')).join('')}</div></details></div>`;
  }
  function syncMetrics(node) {
    const yt=node.querySelector('[data-rule=effect_channel]').value==='youtube';
    const sort=node.querySelector('[data-rule=sort_by]');
    for(const option of sort.options) {
      const k=option.value,hide=k.startsWith('x_')&&(yt?!['x_revenue','x_visits'].includes(k):k==='x_visits');
      option.hidden=option.disabled=hide;
      const target=node.querySelector(`[data-field="${k}"]`);
      target.hidden=hide;
      target.querySelectorAll('input').forEach(el=>el.disabled=hide);
    }
    if(sort.selectedIndex<0||sort.selectedOptions[0]?.disabled)sort.value='roas';
  }
  function parsePool(value){
    const raw=split(value),ids=[...new Set(raw)],invalid=ids.filter(v=>!/^[1-9][0-9]{0,18}$/.test(v));
    const error=invalid.length?`有 ${invalid.length} 个 ID 格式错误，请检查 ${invalid.slice(0,3).join('、').slice(0,60)}`:
      ids.length>1000?'每次最多添加 1000 个 ID，请分批添加。':'';
    const note=ids.length?`待提交 ${ids.length} 个 ID${raw.length>ids.length?' · 已去重 '+(raw.length-ids.length)+' 个':''}，池内已有的素材会自动跳过。`:'';
    return {ids,error,note};
  }
  function typePicker(cfg){
    const choice=(key,symbol,hint)=>`<label class="publish-choice">
      <input type="radio" name="publish_type" value="${key}" aria-labelledby="type-${key}" aria-describedby="hint-${key}" ${publishType(cfg)===key?'checked':''}>
      <span><strong id="type-${key}">${icon(symbol)}${publishTypes[key]}</strong>
        <small id="hint-${key}">${hint}</small></span></label>`;
    return `<fieldset class="span publish-types"><legend>发布类型</legend><div>
      ${choice('auto','calendar','从素材库按频道画像或模板规则选材，按排期发布。')}
      ${choice('pool','stock','启用后，到点仅从本模板素材池按频道画像选材并发布。')}
    </div></fieldset>`;
  }
  function openEditor(t,copy=false) {
    const edit=t&&!copy,c=t?.config||{},s=c.schedule||{},area=id('editor');
    dirty=false;id('home').hidden=true;area.hidden=false;message();
    const number=(key,label,defaultValue,min,max)=>`<label>${label}<input type="number" name="${key}" min="${min}" max="${max}" step="1" required value="${escape(c[key]??defaultValue)}"></label>`;
    const selected=(c.drama_rule?.resource_type_v2||[]).map(String);
    const typeSet={...types,100:'小说'};
    for(const k of selected)if(!typeSet[k])typeSet[k]='其他类型';
    area.innerHTML=`<div class="row apart"><div class="row">${button('back','← 返回列表')}<h2>${edit?'编辑模板':copy?'复制模板':'创建模板'}</h2></div>${canOpen('youtubeChannelList')?'<a href="/youtube-channels.html" target="_blank" rel="noopener">管理频道语种与封面 ↗</a>':''}</div>
      <form id="edit-form" class="split"><div class="plates">
      <section class="box"><h2>基础信息</h2><div class="grid">
        <label class="span">模板名称<input required maxlength="120" name="template_name" placeholder="例如 英语频道 · 晚间追剧" value="${escape((t?.name||'')+(copy?' 副本':''))}"></label>
        ${typePicker(c)}
        <label>选材方式<select name="model">${opts(autoModels,c.model==='rules'?'rules':'income')}</select></label>
        <div class="pool-method" hidden><span>选材方式</span><strong>${icon('stock')}按频道画像匹配</strong></div>
        <label>封面方式<select name="cover_mode">${opts(covers,c.cover_mode||'auto')}</select></label>
      </div>
      <p class="hint" id="cover-note"></p>
      <div class="study film"><div class="row apart"><strong>180s 追剧码引导</strong>${action('guide','查看示意','','eye','text')}</div>
        <div class="track"><i></i><i></i><i></i></div>
        <div class="row apart"><span>正片最多 170 秒 · 最后 10 秒叠加剧码</span><span>主页引导 9.8 秒</span></div>
      </div><small>竖屏或正方形素材，成片总长不超过 180 秒。支持 DramaWave 投放和社媒专用素材。</small></section>
      <section class="box"><h2>选择 YouTube 频道</h2><p class="hint">请将每个频道对应的链接放到频道个人资料的首位，观众在主页链接内输入四位码。未设置语种或授权异常的频道会跳过。</p>${picker()}</section>
      <section class="box"><h2>两层筛选与排序</h2><div class="grid">
        ${number('metric_window_days','指标窗口（完整天）',7,1,30)}
        <label>剧目可投放时间（相对天数）<input name="drama_launch_window_days" value="${escape(c.drama_launch_window_days??30)}" required list="launch-values"></label>
        <datalist id="launch-values"><option value="-1~0">未来 24 小时</option><option value="7">最近 7 天</option><option value="0">已上线全部剧目</option></datalist>
        ${number('material_window_days','素材入库窗口（天）',30,0,3650)}${number('cooldown_days','同频道同剧冷却（天）',7,0,3650)}</div>
        <p class="hint">上线窗口填 -1~0 可选未来 24 小时上线的剧，公开时间不得早于上线。入库和冷却填 0 表示不限。Shorts 跨频道按素材 ID 排重。</p>
        <details><summary>剧目类型 · <span id="type-count"></span></summary><div class="type-grid">${Object.entries(typeSet).map(([k,v])=>`<label class="check"><input type="checkbox" name="resource" value="${escape(k)}" ${selected.includes(k)?'checked':''}>${escape(v)} · ${escape(k)}</label>`).join('')}</div></details>
        <div class="grid rule-grid" style="margin-top:16px">${rules('drama',c)}${rules('material',c)}</div>
        <small class="hint">YouTube 的落地页访问与视频播放分开统计。筛选留空表示不限。</small>
      </section>
      <section class="box"><h2>发布时间</h2><div class="grid">
        <label>排期方式（北京时间）<select name="schedule">${opts({fixed:'固定时间',random:'每天随机'},s.mode||'fixed')}</select></label>
        <label>每频道每日条数<input type="number" name="daily_count" min="1" max="24" required value="${escape(s.daily_count||1)}"></label>
        <div class="span" id="times"><div class="row apart"><strong>每日时间点</strong>${button('add-time','＋ 添加时间点')}</div><div class="row" id="slots"></div></div>
      </div><p id="pool-timing" hidden class="hint">${poolTiming}</p></section>
      <section class="box"><h2>发布文案</h2><div class="grid">
        <label class="span">文案来源<select name="ai_copy">${opts(writers,c.ai_copy||'general')}</select></label>
        <label class="span">标题模板<input name="title_template" value="${escape(c.title_template||'{name}')}" required></label>
        <label class="span">说明模板<textarea rows="4" name="caption_template" required>${escape((c.caption_template||'{desc}').replace(/[#＃]shorts(?![\p{L}\p{N}_])/giu,'').trim()||'{desc}')}</textarea></label>
        <div class="span row"><small>插入变量</small>${['name','desc','code','url'].map(k=>button('macro','{'+k+'}',k)).join('')}</div>
      </div><p class="hint">标题自动加【四位码】前缀，说明首行自动加 🔍 【四位码】。自动补充同语种的互动问题、主页搜码步骤、话题标签和后台 Tags。优先匹配当地 YouTube 热搜，无合适热词时按剧情选词。AI 暂不可用时使用模板正文。</p></section></div>
      <aside class="box summary"><h2>保存摘要</h2><dl id="summary"></dl><p id="save-error" class="warn" hidden></p>
        <button type="submit" class="primary">${edit?'保存新版本':'保存草稿'}</button>
        <small id="save-hint" class="hint" aria-live="polite"></small></aside></form>`;
    const form=id('edit-form'), e=form.elements;
    const sections=[...form.querySelectorAll('.plates > section')];
    const nav=document.createElement('nav');
    nav.className='section-nav';
    nav.setAttribute('aria-label','编辑步骤');
    sections.forEach((section,i)=>{
      const title=section.querySelector('h2'),num=String(i+1).padStart(2,'0');
      section.id='section-'+i;
      nav.insertAdjacentHTML('beforeend',button('jump',num+'  '+['基本信息','频道','选材','排期','文案'][i],i,''));
      title.insertAdjacentHTML('afterbegin',`<span>${num}</span>`);
    });
    form.querySelector('.summary h2').after(nav);
    const slots=()=>Array.from(id('slots').querySelectorAll('input'),x=>x.value);
    const channelsSelected=pickerSetup(area,null,c.channel_ids||[],changed);
    const addTime=v=>id('slots').insertAdjacentHTML('beforeend',`<div class="row" style="margin-top:10px"><input type="time" aria-label="每日时间点" style="width:124px" value="${escape(v)}" required>${button('drop-time','移除')}</div>`);
    for(const v of s.times?.length?s.times:['18:00'])addTime(v);
    function summary(){
      const fixed=e.schedule.value==='fixed',n=channelsSelected().length,count=fixed?slots().length:Number(e.daily_count.value);
      id('times').hidden=!fixed;
      const pool=e.publish_type.value==='pool';
      e.model.parentElement.hidden=e.model.disabled=pool;
      form.querySelector('.pool-method').hidden=id('pool-timing').hidden=!pool;
      const saveHint=edit&&t.enabled?
        '模板已启用，保存后按新配置选材。已创建的任务不变。':
        (edit?'保存后仍为停用状态。':'新模板默认停用。')+(pool?'启用后才会到点从池内选材。':'可先预演再启用。');
      id('save-hint').textContent=saveHint+(pool?(copy?'副本不复制库存。':'')+'保存后在列表点击「添加素材」。':'');
      id('cover-note').textContent=e.cover_mode.value==='auto'?'默认由 YouTube 自动选帧，无需制作或审核封面。':'AI 封面需要先设置频道的封面要求并人工审核，Shorts 的实际展示由 YouTube 决定。';
      id('slots').querySelectorAll('input').forEach(input=>input.disabled=!fixed);
      e.daily_count.disabled=e.daily_count.parentElement.hidden=fixed;
      const types=form.querySelectorAll('[name=resource]:checked').length;
      id('type-count').textContent=types?'已选 '+types+' 类':'不限';
      id('summary').innerHTML=[['模板版本',edit?'v'+t.version:'新草稿'],['频道数量',n+' 个'],['每日计划',count*n+' 条'],['发布类型',publishTypes[e.publish_type.value]],['选材方式',pool?'按频道画像匹配':autoModels[e.model.value]],['剧目排序',labels[e.drama_sort_by.value]],['素材排序',labels[e.material_sort_by.value]],['视频制作','180s 追剧码'],['封面',covers[e.cover_mode.value]],['文案',writers[e.ai_copy.value]]]
        .map(([k,v])=>`<div><dt>${k}</dt><dd>${escape(v)}</dd></div>`).join('');
    }
    function changed(){dirty=true;id('save-error').hidden=true;summary();}
    form.querySelectorAll('[data-level]').forEach(syncMetrics);
    let focused=e.caption_template;
    form.onfocusin=ev=>{if([e.title_template,e.caption_template].includes(ev.target))focused=ev.target;};
    form.oninput=ev=>{
      if(ev.target.closest('.pick'))return;
      if(ev.target.dataset.rule==='effect_channel')syncMetrics(ev.target.closest('[data-level]'));
      changed();
    };
    form.onclick=ev=>{
      const k=ev.target.dataset.action;
      if(k==='add-time'&&slots().length<24)addTime('');else if(k==='drop-time')ev.target.parentElement.remove();
      else if(k==='macro'){
        focused.setRangeText('{'+ev.target.dataset.key+'}',focused.selectionStart,focused.selectionEnd,'end');focused.focus();
      }else return;
      changed();
    };
    form.onsubmit=async ev=>{
      ev.preventDefault();const submit=form.querySelector('[type=submit]');
      if(submit.disabled)return;
      try{
        const cfg={channel_ids:channelsSelected(),schedule:{mode:e.schedule.value,times:e.schedule.value==='fixed'?slots():[],daily_count:Number(e.daily_count.value)}};
        if(!cfg.channel_ids.length)throw new Error('请选择至少一个频道。');
        if(e.schedule.value==='fixed'&&(!slots().length||new Set(slots()).size!==slots().length))throw new Error('至少选择一个时间点，且不能重复。');
        cfg.model=e.publish_type.value==='pool'?'pool':e.model.value;
        for(const k of ['cover_mode','ai_copy','title_template','caption_template','drama_launch_window_days'])cfg[k]=e[k].value.trim();
        for(const k of ['metric_window_days','material_window_days','cooldown_days'])cfg[k]=Number(e[k].value);
        for(const node of form.querySelectorAll('[data-level]')){
          const rule={};
          node.querySelectorAll('[data-rule]:not(:disabled)').forEach(x=>{if(x.value!=='')rule[x.dataset.rule]=x.type==='number'?Number(x.value):x.value;});
          cfg[node.dataset.level+'_rule']=rule;
        }
        cfg.drama_rule.resource_type_v2=new FormData(form).getAll('resource');
        const data={name:e.template_name.value.trim(),config:cfg,version:edit?t.version:0};
        locked=form.inert=submit.disabled=true;
        const result=await api('/templates'+(edit?'/'+t.id:''),data);
        dirty=false;leave();id('search').value=id('enabled').value='';
        templates=[result.template,...templates.filter(x=>x.id!==result.template.id)];renderList();
        toast(cfg.model==='pool'?'模板已保存，点击「添加素材」可分批补充库存。':edit?'已保存新版本':'草稿已保存，可在「更多」中选择「发布预演」。');
      }catch(err){report(err);}finally{locked=form.inert=submit.disabled=false;}
    };
    summary();window.scrollTo(0,0);
  }
  function leave() {id('editor').hidden=true;id('editor').replaceChildren();id('home').hidden=false;dirty=false;window.scrollTo(0,0);}
  function metricsHtml(r){
    const format=o=>Object.entries(labels).filter(([k])=>o?.[k]!=null).map(([k,title])=>
      title+' '+escape(o[k])+(k==='roas'?'%':['spend','x_revenue'].includes(k)?' USD':'')).join(' · ');
    const metrics=[['剧目',format(r.drama_metrics)],['素材',format(r.material_metrics)],['画像分',escape(r.profile_score)]];
    const detail=metrics.filter(([,v])=>v!=null&&v!=='').map(([k,v])=>'<small>'+k+' · '+v+'</small>').join('');
    return detail?'<details><summary>选材指标</summary>'+detail+'</details>':'';
  }
  function rowsHtml(batch) {
    const timing=batch.rows.some(r=>r.pool_trigger_at)?'公开 / 选材时间':'公开时间';
    return table(['频道 / 语种','剧目 / 素材',timing,'追剧码','发布文案','状态 / 操作'],batch.rows.map(r=>{
      const title=r.drama_name||r.content_id;
      const episode=r.episode?`第 ${r.episode} 集 · `:'';
      const copy=r.title||r.description;
      const actions=[];
      if(r.video_id)actions.push(`<a target="_blank" rel="noopener" href="https://www.youtube.com/shorts/${encodeURIComponent(r.video_id)}">查看视频 ↗</a>`);
      if(canOpen('youtubeAutoPublish')&&r.task_id&&(r.has_task??!['pending','reserved'].includes(r.status)))actions.push(`<a target="_blank" rel="noopener" href="/youtube-publish.html?task_id=${encodeURIComponent(r.task_id)}">${r.status==='review'?'审核封面':'查看任务'} ↗</a>`);
      if(r.task_id&&r.can_retry)actions.push(button('retry','重试准备',r.task_id));
      if(r.task_id&&r.can_release)actions.push(button('release','结束本次预留',r.task_id));
      const reason=r.reason||r.error_message||r.error_code||(r.status==='failed'?(r.has_task?'请打开原任务核对失败原因。':'准备失败，请核对素材和频道。'):'');
      const release=r.scheduled_at?stamp(r.scheduled_at):r.status==='reserved'?'待排期':r.status==='published'?'已发布':
        ['skipped','cancelled','failed'].includes(r.status)?'—':'尽快公开';
      return [`<b>${escape(r.channel_name||r.channel_id)}</b><small>${escape(r.language)}</small>`,
        title?`<b>${escape(title)}</b><small>${escape(r.content_id)}</small><small>${escape(episode)}素材 ${escape(r.material_id)} ${escape(r.material_name)}${r.source_duration_seconds?' · '+escape(r.source_duration_seconds)+'s':''}</small>${metricsHtml(r)}`:'—',
        release+(r.pool_trigger_at?`<small>计划选材 ${stamp(r.pool_trigger_at)}</small>`:''),
        `<span class="code">${escape(r.code||'—')}</span>`,
        copy?`<strong>${escape(r.title)}</strong><pre>${escape(r.description)}</pre>${r.tags?.length?`<small>后台 Tags · ${escape(r.tags.join(' · '))}</small>`:''}`:'—',
        `${tag(r.status)}<small>${escape(reason)}</small><div class="row">${actions.join('')}</div>`];
    }),'无匹配素材');
  }
  function displayRun(batch) {
    modal(`批次 #${batch.id} · ${batch.template_name}`,`<div class="row apart"><div class="row">${tag(batch.status)}
      <strong>${escape(runModes[batch.mode])} · v${escape(batch.version)}</strong><small>${stamp(batch.created_at)} 创建（北京时间）</small></div>
      ${button('detail','刷新批次',batch.id,'')}</div>
      <section class="results" data-run="${escape(batch.id)}"><h3>已创建 ${batch.total-batch.skipped} 条任务 · 跳过 ${batch.skipped} 条 · 已发布 ${batch.published} 条 · 失败 ${batch.failed} 条</h3>${rowsHtml(batch)}</section>
      <p class="hint">「待核对」需先通过任务核实 YouTube 回执。仅未进入发布流程的失败项可以在这里重试。</p>`);
    body.querySelector('[data-run]').rows=batch.rows;
  }
  async function runDetail(key) {
    const n=seq;
    const batch=await api('/runs/'+key);
    if(n===seq)displayRun(batch);
  }
  async function request(route,payload) {
    let response=await api(route,payload);
    while(response.pending){
      await delay(2000);
      response=await api('/requests/'+encodeURIComponent(response.request_id));
    }
    return response;
  }
  async function submitBatch(t,data){
    const batch=await request(`/templates/${t.id}/run`,data);
    displayRun(batch);
    loadTemplates().catch(()=>message('批次已创建，模板列表刷新失败，请刷新列表。',true));
    refreshRuns();
  }
  function updateManual(key){
    const t=template(key),row=id('list').querySelector(`[data-template="${key}"]`);
    if(!t||!row)return;
    row.querySelector('[data-action=publish-now]').disabled=manualPending.has(key);
    row.querySelector('[data-recent]').innerHTML=lastRun(t);
    const note=manualNotes.get(key)||t.notice;
    row.querySelector('.feedback').hidden=!note;
    row.querySelector('[data-notice]').textContent=note||'';
  }
  async function publishNow(t,requestId=''){
    const key=String(t.id);
    if(manualPending.has(key))return;
    manualNotes.delete(key);
    manualPending.set(key,requestId?'后台处理中':'提交中…');
    updateManual(key);
    try{
      // Only observe the accepted request. Never submit a second write when polling fails.
      if(!requestId){
        const accepted=await api(`/templates/${key}/publish-now`,{
          version:t.version,operation_id:crypto.randomUUID()
        });
        requestId=accepted.request_id;
        if(!requestId)throw new Error('缺少请求编号');
        manualPending.set(key,'后台处理中');
        updateManual(key);
      }
      let result;
      for(let i=0;i<90;i++){
        await delay(i<10?2000:5000);
        result=await api('/requests/'+encodeURIComponent(requestId));
        if(!result.pending)break;
      }
      if(result.pending){
        manualNotes.set(key,'任务仍在后台处理，请刷新列表或查看运行记录。');
      }else if(!result.id&&result.status==='skipped'){
        manualNotes.set(key,`未创建任务 · 跳过 ${result.skipped} 个频道 · ${result.reason}`);
      }else if(result.id){
        manualNotes.set(key,`批次 #${result.id} · 已创建 ${result.total-result.skipped} 条任务，跳过 ${result.skipped} 个频道`);
        refreshRuns();
        // Refresh counts without changing the current tab, editor, open dialog or filters.
        const latest=await api('/templates').catch(()=>null);
        const item=latest?.items.find(v=>String(v.id)===key),current=template(key);
        if(item&&current&&current.version===item.version){
          Object.assign(current,{notice:item.notice,inventory_total:item.inventory_total,inventory_available:item.inventory_available});
          const stock=id('list').querySelector(`[data-template="${key}"] [data-stock-count]`);
          if(stock){
            stock.textContent=poolCount(current);
            stock.classList.toggle('attention',current.config.model==='pool'&&current.inventory_available===0);
          }
        }
      }else throw new Error('未取得批次信息');
    }catch(err){
      const unknown=!err.known||err.httpStatus>=500||err.code==='not_found';
      const reason=unknown?'提交结果待核对，请查看运行记录，避免重复发布。':
        ['preview_changed','reservation_conflict'].includes(err.code)?'素材或排期已变化，本次未创建任务。请刷新列表核对。':err.message;
      manualNotes.set(key,reason);
      if(unknown)refreshRuns();
    }finally{
      manualPending.delete(key);
      updateManual(key);
    }
  }
  function openExecution(t,mode='template') {
    const c=t.config,profilePool=c.model==='pool',choices={...modes};
    if(profilePool){
      choices.template=runModes.profile_pool;
      delete choices.pool;
      if(mode==='pool')mode='template';
    }
    const hints={
      template:profilePool?poolHint+' 每个频道本次至多分配 1 条。':'按模板筛选。每个频道本次至多分配 1 条。',
      drama:'输入剧目 ID 或资源 ID。按所选剧目匹配素材，每个频道至多分配 1 条。',
      material:'单条素材只分配给一个语种匹配的频道。若需指定频道，请仅勾选该频道。',
      pool:'按素材入库顺序分配，每个频道至多 1 条。',
      serial:(profilePool?'所有分集都需要在该模板的素材池中。':'')+'请按集序输入同一部剧的素材 ID，最多 500 集。整部剧绑定一个频道，首集公开后才按模板排期续发。请保持模板启用。'
    };
    const symbols={template:'layers',drama:'drama',material:'material',pool:'stock',serial:'serial'};
    modal(`发布预演 · ${t.name}`,`<form id="execute-form"><fieldset>
      <div class="grid">
        <div class="span mode-buttons${profilePool?' pool-modes':''}">${Object.entries(choices).map(([key,name])=>`<button type="button" data-mode="${key}">${icon(symbols[key])}${name}</button>`).join('')}</div>
        <label class="mode-select">选材方式<select name="mode">${opts(choices,mode)}</select></label>
        <label class="when-select">公开时间（北京时间）<select name="when"><option value="now">准备完成后尽快公开</option><option value="at">指定时间</option></select></label>
        <label class="span" hidden>指定时间<input type="datetime-local" name="publish_at"></label>
        <div class="span study"><span id="mode-hint"></span> ${button('stock','管理素材池',t.id)}</div>
        <label data-only="drama">剧目 ID<textarea name="content_ids" placeholder="支持空格、逗号或换行分隔"></textarea></label>
        <label data-only="drama">资源 ID<textarea name="resource_ids" placeholder="支持空格、逗号或换行分隔"></textarea></label>
        <label data-only="material" class="span">素材 ID<input name="material_id" inputmode="numeric" placeholder="单个素材 ID"></label>
        <label data-only="serial">剧目 ID<input name="content_id" placeholder="输入一部剧的剧目 ID"></label>
        <label data-only="serial">素材 ID（按集序）<textarea name="material_ids" placeholder="支持空格、逗号或换行分隔"></textarea></label>
      </div>
      <details id="pick-scope"><summary>本次参与频道 · <b id="selected"></b></summary>${picker()}</details>
      <p class="hint">${escape(covers[c.cover_mode])} · 频道主页引导 · 成片 ≤ 180 秒。全频道按素材去重。预演不占用素材和追剧码。</p>
      <div class="row apart preview-controls"><span>${t.enabled?'手动执行独立于自动排期。':'自动排期已停用，手动确认执行仍会发布。'}</span>
        <button class="primary" type="submit">${icon('eye')}开始预演</button></div></fieldset></form>
      <section class="results" id="preview" hidden></section>`);
    const form=id('execute-form'),e=form.elements,fields=form.querySelector('fieldset'),preview=id('preview');
    const picked=pickerSetup(form,c.channel_ids.map(String),c.channel_ids,reset);
    function reset(){
      preview.hidden=true;preview.replaceChildren();status();
      id('selected').textContent=picked().length+' / '+c.channel_ids.length;
      const at=e.when.value==='at',key=e.mode.value;
      form.querySelectorAll('[data-mode]').forEach(btn=>btn.setAttribute('aria-pressed',String(btn.dataset.mode===key)));
      id('mode-hint').textContent=hints[key];
      form.querySelector('[data-action=stock]').hidden=key!=='pool'&&!(profilePool&&key==='template');
      e.publish_at.required=at;e.publish_at.parentElement.hidden=!at;
      form.querySelectorAll('[data-only]').forEach(node=>{
        node.hidden=node.dataset.only!==key;
        node.querySelector('input,textarea').required=!node.hidden&&key!=='drama';
      });
    }
    form.querySelectorAll('[data-mode]').forEach(btn=>btn.onclick=()=>{e.mode.value=btn.dataset.mode;reset();});
    reset();
    form.oninput=ev=>{if(!ev.target.closest('.pick'))reset();};
    form.onsubmit=async ev=>{
      ev.preventDefault();
      if(locked)return;
      reset();
      const b={version:t.version,mode:e.mode.value,channel_ids:picked(),publish_at:''};
      try {
        if(!b.channel_ids.length)throw new Error('请选择参与频道。');
        if(e.when.value==='at')b.publish_at=publishTime(e.publish_at.value);
        if(b.mode==='drama'){
          b.content_ids=split(e.content_ids.value);b.resource_ids=split(e.resource_ids.value);
          if(!(b.content_ids.length+b.resource_ids.length))throw new Error('请填写剧目或资源 ID。');
        }
        if(b.mode==='material')b.material_id=e.material_id.value.trim();
        if(b.mode==='serial'){b.content_id=e.content_id.value.trim();b.material_ids=split(e.material_ids.value);}
        locked=fields.disabled=true;
        status('正在匹配素材并核验竖屏或正方形画幅，请勿重复操作…',true);
        const result=await request(`/templates/${t.id}/preview`,b);
        status();
        const pending=result.rows.filter(r=>r.status==='pending').length,reserved=result.rows.filter(r=>r.status==='reserved').length;
        const ai=c.ai_copy==='general'?'AI 于正式任务生成，当前显示备用文案。':'';
        preview.innerHTML=`<h3>预演结果 · 可执行 ${pending} 条 · 预留 ${reserved} 条 · 跳过 ${result.skipped} 条</h3>
          ${result.mode==='profile_pool'?`<p class="hint">${runModes.profile_pool} · 仅反映当前库存和画像，排期到点后重新匹配。</p>`:''}
          <p class="hint">${ai}DEMO 仅为占位，正式执行会分配四位码，并自动添加到标题开头、说明首行和片尾。</p>
          ${rowsHtml(result)}<div class="row end">${pending?'<button id="run-now" type="button" class="primary">确认发布</button>':'没有可执行的素材，请调整后重新预演。'}</div>`;
        preview.hidden=false;
        preview.scrollIntoView({block:'nearest'});
        if(!pending)return;
        const submit=id('run-now'),data={...b,operation_id:crypto.randomUUID(),preview_hash:result.preview_hash};
        submit.onclick=async()=>{
          if(locked||!(await ask('确认正式执行',`「${t.name}」将创建 ${pending} 条真实发布任务${reserved?'，并预留后续 '+reserved+' 集':''}。\n${b.publish_at?'预约公开（北京时间）'+stamp(b.publish_at):'准备完成后尽快公开'}。\n${c.cover_mode==='review'?'需要人工审核封面。':'YouTube 自动选帧，无需人工审核。'}请先确认主页已设置对应频道的追剧链接。`,'正式执行')))return;
          locked=fields.disabled=submit.disabled=true;
          status('正在复核预演结果并提交任务，请勿重复操作…',true);
          try{
            await submitBatch(t,data);
          }catch(err){
            if(err.known)reset();
            report(err);
          }finally{locked=fields.disabled=submit.disabled=false;}
        };
      }catch(err){report(err);}finally{locked=fields.disabled=false;}
    };
  }
  async function inventory(t) {
    const pool=t.config.model==='pool';
    modal(`${pool?'添加素材':'手动素材池'} · ${t.name} #${t.id}`,`<div class="study pool-overview">
      <div class="row apart"><strong>${icon('stock')}${pool?runModes.profile_pool:'手动分配'}</strong>
      ${pool?`<span>${tag(t.enabled?'on':'off')} 北京时间 · ${escape(schedule(t.config))}</span>`:''}</div>
      <p>${pool?poolHint+' '+(t.enabled?poolTiming:'模板已停用。启用后才会到点从池内选材。'):'当前发布类型为「自动发布」，这里的素材仅供手动分配。要到点从池内选材，请改为「素材池发布」并启用模板。'}</p>
      ${pool?'':button('edit-pool','前往编辑，切换为素材池发布',t.id)}
    </div>
    <form id="add-stock">
      <label for="stock-ids">批量添加素材 ID</label>
      <textarea id="stock-ids" name="material_ids" rows="4" required autofocus spellcheck="false"
        aria-describedby="stock-tip stock-feedback" aria-keyshortcuts="Control+Enter Meta+Enter"
        placeholder="粘贴素材 ID，用换行、空格或逗号分隔"></textarea>
      <small class="pool-feedback" id="stock-feedback" aria-live="polite"></small>
      <div class="row apart">
        <small id="stock-tip">每批最多 1000 个 ID，自动去重。按 Ctrl + Enter 可快速加入。</small>
        <button type="submit" class="primary" disabled>${icon('plus')}加入素材池</button>
      </div>
    </form>
    <section class="results" id="stock-list" hidden>
      <div class="row apart"><h3 id="stock-count"></h3><div class="row">
        ${button('pool',pool?'按画像预演':'预演分配',t.id,'')}
        <button type="button" id="stock-remove" disabled>移除选中</button></div></div>
      <small>仅可移除可用素材。可用数量不代表匹配数量，分配时会检查语种、画幅和跨频道排重。</small>
      <div class="filters"><input type="search" id="stock-search" aria-label="查找池内素材" placeholder="素材 ID 或分配频道">
        <select id="stock-filter" aria-label="素材可用状态"><option value="">全部状态</option><option value="available">仅可用</option><option value="used">不可用</option></select>
        <small id="stock-shown"></small>
      </div>
      <div id="stock-table"></div>
    </section>`);
    const n=seq,form=id('add-stock'),route=`/templates/${t.id}/inventory`;
    const input=form.elements.material_ids,add=form.querySelector('[type=submit]'),preview=id('stock-list').querySelector('[data-action=pool]');
    const feedback=id('stock-feedback');
    const remove=id('stock-remove'),list=id('stock-table'),search=id('stock-search'),filter=id('stock-filter');
    let rows=[],available=0,ready=false,batch=[];
    preview.disabled=true;
    input.focus({preventScroll:true});
    function syncActions(){
      add.disabled=locked||!ready||!batch.length;
      preview.disabled=locked||!available||!!input.value.trim();
    }
    function updateSelection(){
      const selected=list.querySelectorAll('input:checked').length;
      remove.textContent=selected?`移除选中（${selected}）`:'移除选中';
      remove.disabled=locked||!selected;
    }
    function renderStock(){
      const q=search.value.trim().toLowerCase();
      const shown=rows.filter(r=>(!filter.value||(r.status==='available')===(filter.value==='available'))&&
        (!q||String(r.material_id).includes(q)||r.channel_name?.toLowerCase().includes(q)));
      id('stock-shown').textContent=`显示 ${shown.length} 条`;
      list.innerHTML=table(['素材 ID','状态','分配频道'],shown.map(r=>[
        r.status==='available'?`<label class="check"><input type="checkbox" value="${escape(r.material_id)}">${escape(r.material_id)}</label>`:escape(r.material_id),
        tag(r.status),escape(r.channel_name||'—')]),rows.length?'没有符合条件的素材。':'素材池为空，请先添加素材。','inventory');
      updateSelection();
    }
    function applyStock(result){
      rows=result.items;
      available=rows.filter(r=>r.status==='available').length;
      t.inventory_total=rows.length;t.inventory_available=available;
      const counter=id('list').querySelector(`[data-template="${t.id}"] [data-stock-count]`);
      if(counter){
        counter.textContent=poolCount(t);
        counter.classList.toggle('attention',pool&&available===0);
      }
      id('stock-list').hidden=false;
      id('stock-count').textContent=`库存 ${rows.length} 条 · 可用 ${available} 条`;
      renderStock();
    }
    async function update(data){
      if(locked)return;
      locked=add.disabled=input.disabled=preview.disabled=remove.disabled=true;
      const adding=data.action!=='remove';
      if(adding){
        feedback.classList.remove('invalid','success');
        feedback.textContent='正在加入素材池…';
      }
      try{
        const result=await api(route,data);
        if(n!==seq)return;
        status();
        if(!adding){
          toast(`已移除 ${result.removed} 条，已占用的素材会保留。`);
          if(!input.value.trim())feedback.textContent='';
        }else{
          batch=[];
          input.value=search.value=filter.value='';
          feedback.classList.add('success');
          feedback.textContent=`本次新增 ${result.added} 条，跳过已有 ${data.material_ids.length-result.added} 条。可继续粘贴下一批。`;
        }
        applyStock(result);
      }catch(err){
        if(adding){
          feedback.classList.add('invalid');
          feedback.textContent=err.message;
        }else report(err);
      }finally{
        locked=input.disabled=false;
        syncActions();
        updateSelection();
        if(adding&&n===seq)input.focus();
      }
    }
    search.oninput=filter.onchange=renderStock;
    list.onchange=updateSelection;
    remove.onclick=async()=>{
      if(locked)return;
      const ids=Array.from(list.querySelectorAll('input:checked'),x=>x.value);
      if(ids.length>1000){status('每次最多移除 1000 条，请分批操作。');return;}
      if(await ask('移出素材池？',`将从「${t.name}」移除选中的 ${ids.length} 条可用素材，原始素材和已创建的任务不受影响。`,'确认移除'))
        await update({action:'remove',material_ids:ids});
    };
    input.oninput=()=>{
      const {ids,error,note}=parsePool(input.value);
      batch=error?[]:ids;
      feedback.classList.remove('success');
      feedback.classList.toggle('invalid',!!error);
      feedback.textContent=error||note;
      input.setAttribute('aria-invalid',String(!!error));
      syncActions();
    };
    input.onkeydown=ev=>{
      if(ev.key==='Enter'&&(ev.ctrlKey||ev.metaKey)&&!ev.isComposing){
        ev.preventDefault();
        if(!ev.repeat&&!add.disabled)form.requestSubmit();
      }
    };
    form.onsubmit=async ev=>{
      ev.preventDefault();
      if(add.disabled||locked)return;
      await update({material_ids:batch});
    };
    status('正在读取素材池…',true);
    const result=await api(route);
    if(n!==seq)return;
    status();applyStock(result);ready=true;syncActions();
  }
  async function handle(btn){
    const a=btn.dataset.action,k=btn.dataset.key,t=template(k);
    if(locked){toast('正在处理，请勿重复操作');return;}
    if(btn.dataset.view){await showTab(btn.dataset.view);return;}
    switch(a){
      case 'density':setDensity(id('density').getAttribute('aria-pressed')!=='true');break;
      case 'expand':setExpanded(btn.closest('[data-template]'),btn.getAttribute('aria-expanded')!=='true');break;
      case 'guide':showGuide();break;
      case 'guide-step':guideStep(Number(k));break;
      case 'channels':showChannels(t);break;
      case 'active-plans':showPlans();break;
      case 'status-filter':{
        const select=id('enabled');
        select.value=select.value==='on'?'':'on';renderList();break;
      }
      case 'open-links':await showTab('links',k==='ready'?'yes':k);break;
      case 'reload-overview':await refreshRuns();break;
      case 'reset-runs':
      case 'all-runs':
      case 'issues':
        runFilter.value=id('run-mode').value='';
        id('run-status').value=a==='issues'?'attention':'';
        if(a==='reset-runs'&&runState==='ready')renderRuns();else await showTab('runs');
        break;
      case 'jump':id('section-'+k).scrollIntoView({block:'start'});break;
      case 'new':openEditor();break;
      case 'copy':
      case 'edit':openEditor(t,a==='copy');break;
      case 'back':if(!dirty||await ask('放弃编辑？','未保存的修改将丢失。','放弃修改'))leave();break;
      case 'refresh':await loadTemplates();refreshRuns();message();toast('已刷新模板');break;
      case 'refresh-channels':await loadChannels(true);message();toast('已核验频道');break;
      case 'reset':id('search').value=id('enabled').value='';renderList();break;
      case 'link':{
        const url=profileLink(channels.find(c=>String(c.id)===k));
        try{await navigator.clipboard.writeText(url);toast('已复制频道主页链接');}
        catch{window.prompt('请复制频道主页链接',url);}
        break;
      }
      case 'toggle':{
        const text=t.enabled?'停用':'启用';
        const type=publishType(t.config);
        const source=type==='pool'?`${poolCount(t)}\n${poolTiming}\n${poolHint}`:`从素材库按${selection(t.config)}选材。`;
        const review=t.config.cover_mode==='review'?'\n此模板需要人工审核封面，审核通过后才能发布。':'';
        if(!await ask(`${text}「${t.name}」`,t.enabled?'停用后停止新排期，已创建的发布任务不受影响。':`${publishTypes[type]} · ${t.config.channel_ids.length} 个频道\n北京时间 ${schedule(t.config)}\n${source}${review}\n请先确认频道主页链接。`,text))return;
        const result=await api(`/templates/${k}/${t.enabled?'disable':'enable'}`,{version:t.version});
        templates=templates.map(row=>row===t?result.template:row);renderList();toast('模板已'+text);
        break;
      }
      case 'records':await showTab('runs',k);break;
      case 'refresh-runs':await showTab('runs');break;
      case 'detail':await runDetail(k);break;
      case 'release':
      case 'retry':{
        const panel=body.querySelector('[data-run]'),run=panel.dataset.run;
        const row=panel.rows.find(r=>r.task_id===k),data={task_id:k};
        if(a==='release'){
          if(!row?.can_release||!await ask('结束本次预留？','只会取消尚未准备的预留。连载后续待发的集也会释放，不影响已创建的发布任务。','确认结束'))return;
        }else{
          if(!row?.can_retry)return;
          const expired=!!row.scheduled_at&&Date.parse(row.scheduled_at)<=Date.now();
          const answer=await ask('重试任务准备？',(expired?'原预约时间已过，请重新安排公开时间。':'')+'将保留原素材和追剧码，已进入发布流程的任务不会重复提交。','确认重试',expired);
          if(!answer)return;
          if(expired)data.publish_at=answer;
        }
        locked=true;
        try{displayRun(await api(`/runs/${run}/${a}`,data));refreshRuns();}finally{locked=false;}
        break;
      }
      case 'edit-pool':{
        if(body.querySelector('#add-stock textarea')?.value.trim()&&!await ask('离开素材池？','未加入素材池的 ID 将不会保留。','离开'))return;
        dialog.close();openEditor(t);
        const pool=id('edit-form').querySelector('[name=publish_type][value=pool]');
        pool.click();pool.focus();break;
      }
      case 'stock':await inventory(t);break;
      case 'publish-now':await publishNow(t);break;
      case 'execute':openExecution(t);break;
      case 'pool':
      case 'drama':
      case 'material':
      case 'serial':openExecution(t,a);break;
      case 'close':dialog.close();break;
    }
  }
  // Keep site navigation independent of channel and template requests.
  function fitNavigation(){
    const viewport=id('quickNav'),active=viewport.querySelector('a.active');
    if(!active||!active.getClientRects().length)return;
    const r=active.getBoundingClientRect(),v=viewport.getBoundingClientRect();
    if(r.top>=v.top&&r.bottom<=v.bottom)return;
    const group=active.closest('.nav-group')?.getBoundingClientRect();
    const target=group&&group.height<=v.height-20?group:r;
    if(target.bottom>v.bottom)viewport.scrollTop+=target.bottom-v.bottom+10;
    else if(target.top<v.top)viewport.scrollTop+=target.top-v.top-10;
  }
  function setupChrome(){
    const header=document.querySelector('.topbar'),side=document.querySelector('.sidebar');
    const measure=()=>{
      const small=matchMedia('(max-width:760px)').matches;
      const offset=(small?side.offsetHeight:0)+8;
      const pinned=header.offsetHeight+offset<window.innerHeight*.43;
      document.documentElement.style.setProperty('--bar-start',offset+'px');
      document.documentElement.style.setProperty('--bar-end',(offset+(pinned?header.offsetHeight:0)+12)+'px');
      header.classList.toggle('pinned',pinned);
    };
    const observer=new ResizeObserver(measure);
    observer.observe(header);observer.observe(id('nav-open'));
    const indicate=()=>header.classList.toggle('raised',window.scrollY>8);
    window.addEventListener('scroll',indicate,{passive:true});
    window.addEventListener('resize',()=>{
      if(innerWidth>760&&nav.classList.contains('open'))setNav(false);
      measure();fitNavigation();
    });measure();indicate();
    const nav=id('quickNav'),toggle=id('nav-open');
    function setNav(open){
      nav.classList.toggle('open',open);
      toggle.setAttribute('aria-expanded',String(open));
      toggle.textContent=open?'收起导航':'快速导航';
      if(open)fitNavigation();
    }
    toggle.onclick=()=>setNav(!nav.classList.contains('open'));
    function closeMenus(except){
      for(const el of document.querySelectorAll('.more[open]'))if(el!==except)el.open=false;
    }
    document.addEventListener('click',ev=>{
      if(!side.contains(ev.target)&&nav.classList.contains('open'))setNav(false);
      closeMenus(ev.target.closest('.more summary')?.parentElement);
    },true);
    document.addEventListener('keydown',ev=>{
      if(ev.key!=='Escape'||document.querySelector('dialog[open]'))return;
      if(nav.classList.contains('open')){setNav(false);toggle.focus();}
      const menu=document.querySelector('.more[open]');
      if(menu){closeMenus();menu.querySelector('summary').focus();}
    });
    document.addEventListener('focusin',ev=>closeMenus(ev.target.closest('.more')));
    id('list').addEventListener('toggle',ev=>{
      const menu=ev.target;
      if(!menu.matches('.more[open]'))return;
      const bounds=menu.getBoundingClientRect(),need=menu.querySelector('div').offsetHeight+12;
      menu.classList.toggle('above',innerHeight-bounds.bottom<need && bounds.top>need+header.offsetHeight);
    },true);
    window.addEventListener('beforeunload',ev=>{if(dirty||locked){ev.preventDefault();ev.returnValue=true;}});
    document.addEventListener('click',async ev=>{
      const link=ev.target.closest('a[href]');
      const control=ev.target.closest('#refreshPage,#authButton');
      if(!control&&(!link||link.target==='_blank'||ev.ctrlKey||ev.metaKey||ev.shiftKey))return;
      if(!dirty&&!locked)return;
      ev.preventDefault();ev.stopImmediatePropagation();
      if(locked){toast('正在处理，请稍后再离开');return;}
      if(!await ask('放弃编辑？','未保存的修改将丢失。','放弃并继续'))return;
      dirty=false;
      if(control)control.click();else location.assign(link.href);
    },true);
  }
  function canOpen(key){
    return !!id('quickNav').querySelector(`[data-quick-nav-key="${key}"]`);
  }
  async function start(){
    document.querySelectorAll('[data-icon]').forEach(span=>span.innerHTML=icon(span.dataset.icon));
    setupChrome();
    const navOptions={container:'#quickNav',activeKey:'youtubeShorts'};
    QuickNav.render(navOptions).catch(report);
    id('authButton').onclick=()=>UiTopbar.handleAuthAction({auth});
    dialog.oncancel=ev=>{if(locked)ev.preventDefault();};
    dialog.onclose=()=>{++seq;body.replaceChildren();status();};
    document.addEventListener('click',async ev=>{
      const btn=ev.target.closest('#home [data-action],#home [data-view],#editor [data-action],#dialog [data-action]');
      if(!btn||btn.disabled)return;
      btn.disabled=true;
      try{await handle(btn);}catch(err){report(err);}finally{btn.disabled=false;}
    });
    id('search').oninput=id('enabled').onchange=renderList;
    id('run-mode').innerHTML=opts({'':'全部方式',...runModes});
    id('run-status').innerHTML=opts({'':'全部状态',attention:'待处理（待审 / 失败 / 待核对）',...Object.fromEntries(['pending','review','scheduled','published','skipped','unknown','failed','cancelled'].map(k=>[k,states[k]]))});
    for(const element of [runFilter,id('run-mode'),id('run-status')])element.onchange=renderRuns;
    auth=await api('/api/ui/topbar');
    UiTopbar.render({auth,userCard:'#userCard',authButton:'#authButton',refreshButton:'#refreshPage'});
    id('authButton').disabled=id('refreshPage').disabled=false;
    QuickNav.render({...navOptions,auth}).then(()=>{
      fitNavigation();
      document.querySelector('.tools a[href="/youtube-channels.html"]').hidden=!canOpen('youtubeChannelList');
      document.querySelector('.tools a[href^="/social-analytics.html"]').hidden=!canOpen('socialAnalytics');
    }).catch(report);
    if(!auth.authenticated){message('请先登录后台，登录后查看发布模板。');return;}
    await loadTemplates();
    id('home').hidden=false;message();
    refreshRuns();await loadChannels();
  }
  start().catch(report);
})();
