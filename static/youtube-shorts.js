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
  const models = {income:'频道收入画像',rules:'模板规则'};
  const covers = {auto:'自动封面',review:'AI 封面 · 人工审核'};
  const writers = {general:'通用 AI 文案',no:'模板文案'};
  const tag = s=>`<span class="tag ${escape(s)}">${escape(states[s]||s||'—')}</span>`;
  const template = key=>templates.find(t=>String(t.id)===String(key));
  const profileLink = ch=>'https://ai.yingliangads.com/yt?af_adset_id='+encodeURIComponent(ch.channel_id);
  const dialog = id('dialog'), body = id('dialog-body');
  let templates=[],runs=[],channels=[],auth={},dirty=false,locked=false,seq=0,channelSeq=0,activeTab='templates';
  const runFilter = id('run-filter');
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
        {credentials:'same-origin',cache:'no-store',signal:controller.signal,
        ...(data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{})});
      const result=await response.json();
      if (!response.ok) throw Object.assign(new Error(result.message||(response.status===401?'请先登录后台':response.status===403?'没有发布权限':'请求未完成，请刷新记录核对')), {code:result.error,known:true});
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
  function renderList() {
    const q=id('search').value.trim().toLowerCase(),flag=id('enabled').value;
    const filtered=templates.filter(t=>(!flag||t.enabled===(flag==='on'))&&(!q||`${t.name} #${t.id}`.toLowerCase().includes(q)));
    const enabled=templates.filter(t=>t.enabled).length;
    const icons=['M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
      'M5 3l15 9-15 9z','M7 5v14 M17 5v14','M21 12a9 9 0 1 1-9-9a9 9 0 0 1 9 9 M12 7v5l3 2'];
    id('totals').innerHTML=[['模板总数',templates.length],['已启用',enabled],['已停用',templates.length-enabled],
      ['计划条数 / 天',templates.reduce((n,t)=>n+(t.enabled?t.config.channel_ids.length*(t.config.schedule.mode==='random'?t.config.schedule.daily_count:t.config.schedule.times.length):0),0)]]
      .map(([label,value],i)=>`<div><span>${label}</span><strong>${value}</strong><i><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linejoin="round" stroke-width="2"><path d="${icons[i]}"/></svg></i></div>`).join('');
    id('count').textContent=`${filtered.length} 个模板 · 北京时间`;
    id('list').innerHTML=table(['模板','状态','频道','发布时间','剧目 / 素材排序','最近动态','操作'],filtered.map(t=>{
      const c=t.config;
      const sort=k=>{const r=c[k]||{};return escape((r.sort_by?.startsWith('x_')?sources[r.effect_channel]+' ':'')+(labels[r.sort_by]||'D0 ROAS')+(r.sort_direction==='asc'?' ↑':' ↓'));};
      return [`<div><strong>${escape(t.name)}</strong><small>#${escape(t.id)} · v${escape(t.version)} · ${models[c.model]}</small></div>`,
        tag(t.enabled?'on':'off'),`${c.channel_ids.length} 个`,`<div>${escape(schedule(c))}<small>${covers[c.cover_mode]}</small></div>`,
        `<div>${sort('drama_rule')}<small>${sort('material_rule')}</small></div>`,
        `<div>${escape(t.notice||'暂无记录')}<small>更新于 ${stamp(t.updated_at)}</small></div>`,
        `<div class="row ops">${button('execute','预演与执行',t.id,'primary')}${button('edit','编辑',t.id)}${button('toggle',t.enabled?'停用':'启用',t.id)}
          ${button('drama','指定爆款剧',t.id)}${button('material','指定素材',t.id)}${button('stock','库存',t.id)}
          ${button('serial','短剧连载',t.id)}${button('copy','复制模板',t.id)}${button('records','记录',t.id)}</div>`];
    }),templates.length?'没有符合条件的模板':'尚无模板。点击「创建模板」保存草稿，预演后再启用。');
    runFilter.innerHTML=opts({'':'全部模板',...Object.fromEntries(templates.map(t=>[t.id,t.name]))},runFilter.value);
  }
  async function loadTemplates() {
    const data=await api('/templates');
    templates=data.items;renderList();
  }
  function renderRuns() {
    const matches=runs.filter(r=>[['run-filter',r.template_id],['run-mode',r.mode],['run-status',r.status]].every(([field,v])=>!id(field).value||String(v)===id(field).value));
    id('history').innerHTML=table(['批次 / 模板','选材方式','创建时间','状态','任务统计','操作'],matches.map(r=>[
      `<b>#${escape(r.id)} ${escape(r.template_name)}</b><small>v${escape(r.version)}</small>`,escape(modes[r.mode]),stamp(r.created_at),tag(r.status),
      `共 ${r.total} · 已发布 ${r.published} · 跳过 ${r.skipped||0} · 失败 ${r.failed}`,button('detail','查看批次',r.id)]),'暂无匹配的运行记录');
  }
  async function showTab(view,filter='') {
    activeTab=view;
    for(const tab of document.querySelectorAll('[data-view]')){
      const active=tab.dataset.view===view;
      id(tab.dataset.view).hidden=!active;
      if(active)tab.setAttribute('aria-current','page');else tab.removeAttribute('aria-current');
    }
    if(view==='runs'){
      if(filter){runFilter.value=filter;id('run-mode').value='';id('run-status').value='';}
      id('history').textContent='正在读取批次…';
      runs=(await api('/runs')).items;renderRuns();
    }
    if(view==='links') {
      id('directory').innerHTML=picker(false);
      pickerSetup(id('directory'),null,[],()=>{},false);
    }
  }
  async function loadChannels(force=false) {
    const n=++channelSeq;
    for(let i=0;i<60;i++){
      const result=await api('/channels'+(!i&&force?'?refresh=1':''));
      if(n!==channelSeq)return;
      channels=result.channels||[];
      document.querySelectorAll('.pick').forEach(node=>node.refresh?.());
      if(result.error)throw new Error(result.error);
      if(!result.checking)return;
      await delay(2000);
    }
    throw new Error('频道授权仍在核验，请稍后刷新。');
  }
  function picker(edit=true) {
    return `<div class="pick">
      <div class="row filters"><input data-query type="search" aria-label="搜索频道" placeholder="频道名称或 ID"><select data-language aria-label="筛选语种"></select>
        <select data-available aria-label="筛选授权"><option value="">全部频道</option><option value="yes">可参与</option><option value="no">暂不可用</option>${edit?'<option value="chosen">已选择</option>':''}</select>
        ${edit?'<button type="button" data-select="add">全选可用</button><button type="button" data-select="remove">取消当前筛选</button>':''}
        <small data-size></small>
      </div><div data-pick-table></div></div>`;
  }
  function pickerSetup(host,scope,initial,changed,edit=true) {
    const node=host.querySelector('.pick'),chosen=new Set(initial.map(String));
    const q=k=>node.querySelector('[data-'+k+']');
    const ok=r=>r.eligible&&r.language;
    let visible=[];
    node.refresh=()=>{
      let all=channels.filter(c=>!scope||scope.includes(String(c.id)));
      const langs=Object.fromEntries(all.filter(c=>c.language).map(c=>[c.language,c.language_label||c.language]));
      q('language').innerHTML=opts({'':'全部语种',...langs},q('language').value);
      const query=q('query').value.trim().toLowerCase(),lang=q('language').value,filter=q('available').value;
      const missing=[...chosen].filter(k=>!all.some(c=>String(c.id)===k));
      if(channels.length)all=all.concat(missing.map(k=>({id:k,name:`频道 #${k}`,reason:'已从列表移除'})));
      visible=all.filter(c=>(!query||`${c.name} ${c.channel_id} ${c.id}`.toLowerCase().includes(query))&&(!lang||c.language===lang)&&
        (!filter|| (filter==='chosen'?chosen.has(String(c.id)):filter==='yes'?ok(c):!ok(c))));
      q('size').textContent=`${edit?'已选 '+chosen.size+' 个 · ':''}显示 ${visible.length} 个`;
      q('pick-table').innerHTML=table(['频道','语种','发布状态','主页链接'],visible.map(c=>{
        const checked=chosen.has(String(c.id));
        return [`<label class="check">${edit?`<input type="checkbox" data-mark="${escape(c.id)}" ${checked?'checked':''} ${!checked&&!ok(c)?'disabled':''}>`:''}<strong>${escape(c.name||c.channel_id)}</strong></label><small>${escape(c.channel_id)}</small>`,
          escape(c.language_label||c.language||'未设置'),
          ok(c)?tag('available'):escape(!c.eligible?c.reason||'核验中':'请先设置语种'),
          c.channel_id?`${edit?'':`<small>${escape(profileLink(c))}</small>`}${button('link','复制链接',c.id)}`:'—'];
      }),channels.length?'无匹配频道':'正在读取频道…',edit?'pick-list':'');
    };
    node.oninput=ev=>{if(ev.target.matches('[data-query],select'))node.refresh();};
    node.onchange=ev=>{
      const k=ev.target.dataset.mark;
      if(!k)return;
      if(ev.target.checked)chosen.add(k);else chosen.delete(k);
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
  function openEditor(t,copy=false) {
    const edit=t&&!copy,c=t?.config||{},s=c.schedule||{},area=id('editor');
    dirty=false;id('home').hidden=true;area.hidden=false;message();
    const number=(key,label,defaultValue,min,max)=>`<label>${label}<input type="number" name="${key}" min="${min}" max="${max}" step="1" required value="${escape(c[key]??defaultValue)}"></label>`;
    const selected=(c.drama_rule?.resource_type_v2||[]).map(String);
    const typeSet={...types,100:'小说'};
    for(const k of selected)if(!typeSet[k])typeSet[k]='其他类型';
    area.innerHTML=`<div class="row apart"><div class="row">${button('back','← 返回列表')}<h2>${edit?'编辑模板':copy?'复制模板':'创建模板'}</h2></div><a href="/youtube-channels.html" target="_blank" rel="noopener">管理频道语种与封面 ↗</a></div>
      <form id="edit-form" class="split"><div class="plates">
      <section class="box"><h2>基础信息</h2><div class="grid">
        <label class="span">模板名称<input required maxlength="120" name="template_name" placeholder="例如 英语频道 · 晚间追剧" value="${escape((t?.name||'')+(copy?' 副本':''))}"></label>
        <label>选材方式<select name="model">${opts(models,c.model||'income')}</select></label>
        <label>封面方式<select name="cover_mode">${opts(covers,c.cover_mode||'auto')}</select></label>
        <label class="span">视频制作<select name="video_template"><option>180s 剧码引导片尾 · 本频道主页</option></select></label>
      </div><div class="study"><b>原片最多 170 秒，接本人主页搜码引导</b><div class="flow"></div><div class="row apart"><span>正片 · 0–170 秒</span><span>片尾 ≤ 10 秒</span></div></div>
      <small>只选择竖屏和正方形视频，成片总时长不超过 180 秒。可选 DramaWave 投放和社媒专用素材。</small></section>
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
      </div></section>
      <section class="box"><h2>发布文案</h2><div class="grid">
        <label class="span">文案来源<select name="ai_copy">${opts(writers,c.ai_copy||'general')}</select></label>
        <label class="span">标题模板<input name="title_template" value="${escape(c.title_template||'{name}')}" required></label>
        <label class="span">说明模板<textarea rows="4" name="caption_template" required>${escape(c.caption_template||'{desc}\n#Shorts')}</textarea></label>
        <div class="span row"><small>插入变量</small>${['name','desc','code','url'].map(k=>button('macro','{'+k+'}',k)).join('')}</div>
      </div><p class="hint">标题自动加【四位码】前缀，说明首行自动加 🔍 【四位码】。AI 正式执行时按剧集语种生成，生成失败时使用模板。Shorts 说明中的网址不可点击。</p></section></div>
      <aside class="box summary"><h2>保存摘要</h2><dl id="summary"></dl><p id="save-error" class="warn" hidden></p>
        <button type="submit" class="primary">${edit?'保存新版本':'保存草稿'}</button>
        <small class="hint">${edit?'更新后保留模板启停状态。':'保存后默认停用，可先预演再启用。'}</small></aside></form>`;
    const form=id('edit-form'), e=form.elements;
    const slots=()=>Array.from(id('slots').querySelectorAll('input'),x=>x.value);
    const channelsSelected=pickerSetup(area,null,c.channel_ids||[],changed);
    const addTime=v=>id('slots').insertAdjacentHTML('beforeend',`<div class="row" style="margin-top:10px"><input type="time" aria-label="每日时间点" style="width:124px" value="${escape(v)}" required>${button('drop-time','移除')}</div>`);
    for(const v of s.times?.length?s.times:['18:00'])addTime(v);
    function summary(){
      const fixed=e.schedule.value==='fixed',n=channelsSelected().length,count=fixed?slots().length:Number(e.daily_count.value);
      id('times').hidden=!fixed;
      id('slots').querySelectorAll('input').forEach(input=>input.disabled=!fixed);
      e.daily_count.disabled=e.daily_count.parentElement.hidden=fixed;
      const types=form.querySelectorAll('[name=resource]:checked').length;
      id('type-count').textContent=types?'已选 '+types+' 类':'不限';
      id('summary').innerHTML=[['模板版本',edit?'v'+t.version:'新草稿'],['频道数量',n+' 个'],['每日计划',count*n+' 条'],['选材方式',models[e.model.value]],['剧目排序',labels[e.drama_sort_by.value]],['素材排序',labels[e.material_sort_by.value]],['视频制作','180s 追剧码'],['封面',covers[e.cover_mode.value]],['文案',writers[e.ai_copy.value]]]
        .map(([k,v])=>`<div><dt>${k}</dt><dd>${escape(v)}</dd></div>`).join('');
    }
    function changed(){dirty=true;summary();}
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
        for(const k of ['model','cover_mode','ai_copy','title_template','caption_template','drama_launch_window_days'])cfg[k]=e[k].value.trim();
        for(const k of ['metric_window_days','material_window_days','cooldown_days'])cfg[k]=Number(e[k].value);
        for(const node of form.querySelectorAll('[data-level]')){
          const rule={};
          node.querySelectorAll('[data-rule]:not(:disabled)').forEach(x=>{if(x.value!=='')rule[x.dataset.rule]=x.type==='number'?Number(x.value):x.value;});
          cfg[node.dataset.level+'_rule']=rule;
        }
        cfg.drama_rule.resource_type_v2=new FormData(form).getAll('resource');
        submit.disabled=true;
        const result=await api('/templates'+(edit?'/'+t.id:''),{name:e.template_name.value.trim(),config:cfg,version:edit?t.version:0});
        dirty=false;leave();templates=[result.template,...templates.filter(x=>x.id!==result.template.id)];renderList();toast(edit?'已保存新版本':'草稿已保存，可以开始预演');
      }catch(err){report(err);}finally{submit.disabled=false;}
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
    return table(['频道 / 语种','剧目 / 素材','公开时间','追剧码','发布文案','状态 / 操作'],batch.rows.map(r=>{
      const title=r.drama_name||r.content_id;
      const episode=r.episode?`第 ${r.episode} 集 · `:'';
      const copy=r.title||r.description;
      const actions=[];
      if(r.video_id)actions.push(`<a target="_blank" rel="noopener" href="https://www.youtube.com/shorts/${encodeURIComponent(r.video_id)}">查看视频 ↗</a>`);
      if(r.task_id&&(r.has_task??!['pending','reserved'].includes(r.status)))actions.push(`<a target="_blank" rel="noopener" href="/youtube-publish.html?task_id=${encodeURIComponent(r.task_id)}">${r.status==='review'?'审核封面':'查看任务'} ↗</a>`);
      if(r.task_id&&r.can_retry)actions.push(button('retry','重试准备',r.task_id));
      if(r.task_id&&r.can_release)actions.push(button('release','结束本次预留',r.task_id));
      const reason=r.reason||r.error_message||r.error_code||(r.status==='failed'?(r.has_task?'请打开原任务核对失败原因。':'准备失败，请核对素材和频道。'):'');
      return [`<b>${escape(r.channel_name||r.channel_id)}</b><small>${escape(r.language)}</small>`,
        title?`<b>${escape(title)}</b><small>${escape(r.content_id)}</small><small>${escape(episode)}素材 ${escape(r.material_id)} ${escape(r.material_name)}${r.source_duration_seconds?' · '+escape(r.source_duration_seconds)+'s':''}</small>${metricsHtml(r)}`:'—',
        r.scheduled_at?stamp(r.scheduled_at):r.status==='reserved'?'待排期':['skipped','cancelled','failed'].includes(r.status)?'—':'尽快公开',
        `<span class="code">${escape(r.code||'—')}</span>`,
        copy?`<strong>${escape(r.title)}</strong><pre>${escape(r.description)}</pre>`:'—',
        `${tag(r.status)}<small>${escape(reason)}</small><div class="row">${actions.join('')}</div>`];
    }),'无匹配素材');
  }
  function displayRun(batch) {
    modal(`批次 #${batch.id} · ${batch.template_name}`,`<div class="row apart"><div class="row">${tag(batch.status)}
      <strong>${escape(modes[batch.mode])} · v${escape(batch.version)}</strong><small>${stamp(batch.created_at)} 创建（北京时间）</small></div>
      ${button('detail','刷新批次',batch.id,'')}</div>
      <section class="results" data-run="${escape(batch.id)}"><h3>共 ${batch.total} 条 · 已发布 ${batch.published} · 跳过 ${batch.skipped} · 失败 ${batch.failed}</h3>${rowsHtml(batch)}</section>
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
  function openExecution(t,mode='template') {
    const c=t.config;
    const hints={
      template:'按模板筛选。每个频道本次至多分配 1 条。',
      drama:'输入剧目 ID 或资源 ID。按所选剧目匹配素材，每个频道至多分配 1 条。',
      material:'单条素材只分配给一个语种匹配的频道。若需指定频道，请仅勾选该频道。',
      pool:'按素材入库顺序分配，每个频道至多 1 条。',
      serial:'请按集序输入同一部剧的素材 ID，最多 500 集。整部剧绑定一个频道，首集公开后才按模板排期续发。请保持模板启用。'
    };
    modal(`预演与执行 · ${t.name}`,`<form id="execute-form"><fieldset>
      <div class="grid">
        <label>选材方式<select name="mode">${opts(modes,mode)}</select></label>
        <label>公开时间（北京时间）<select name="when"><option value="now">准备完成后尽快公开</option><option value="at">指定时间</option></select></label>
        <label class="span" hidden>指定时间<input type="datetime-local" name="publish_at"></label>
        <div class="span study"><span id="mode-hint"></span> ${button('stock','管理库存',t.id)}</div>
        <label data-only="drama">剧目 ID<textarea name="content_ids" placeholder="支持空格、逗号或换行分隔"></textarea></label>
        <label data-only="drama">资源 ID<textarea name="resource_ids" placeholder="支持空格、逗号或换行分隔"></textarea></label>
        <label data-only="material" class="span">素材 ID<input name="material_id" inputmode="numeric" placeholder="单个素材 ID"></label>
        <label data-only="serial">剧目 ID<input name="content_id" placeholder="输入一部剧的剧目 ID"></label>
        <label data-only="serial">素材 ID（按集序）<textarea name="material_ids" placeholder="支持空格、逗号或换行分隔"></textarea></label>
      </div>
      <details id="pick-scope"><summary>本次参与频道 · <b id="selected"></b></summary>${picker()}</details>
      <p class="hint">${escape(covers[c.cover_mode])} · 本人主页引导 · 成片 ≤ 180 秒。全频道按素材去重。预演不占用素材和追剧码。</p>
      <button class="primary" type="submit">开始预演</button></fieldset></form>
      <section class="results" id="preview" hidden></section>`);
    const form=id('execute-form'),e=form.elements,fields=form.querySelector('fieldset'),preview=id('preview');
    const picked=pickerSetup(form,c.channel_ids,c.channel_ids,reset);
    function reset(){
      preview.hidden=true;preview.replaceChildren();status();
      id('selected').textContent=picked().length+' / '+c.channel_ids.length;
      const at=e.when.value==='at',key=e.mode.value;
      id('mode-hint').textContent=hints[key];
      form.querySelector('[data-action=stock]').hidden=key!=='pool';
      e.publish_at.required=at;e.publish_at.parentElement.hidden=!at;
      form.querySelectorAll('[data-only]').forEach(node=>{
        node.hidden=node.dataset.only!==key;
        node.querySelector('input,textarea').required=!node.hidden&&key!=='drama';
      });
    }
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
          <p class="hint">${ai}DEMO 仅为占位，正式执行会分配四位码，并自动添加到标题开头、说明首行和片尾。</p>
          ${rowsHtml(result)}<div class="row end">${pending?'<button id="run-now" type="button" class="primary">确认执行</button>':'没有可执行的素材，请调整后重新预演。'}</div>`;
        preview.hidden=false;
        preview.scrollIntoView({block:'nearest'});
        if(!pending)return;
        const submit=id('run-now'),data={...b,operation_id:crypto.randomUUID(),preview_hash:result.preview_hash};
        submit.onclick=async()=>{
          if(locked||!(await ask('确认正式执行',`「${t.name}」将创建 ${pending} 条真实发布任务${reserved?'，并预留后续 '+reserved+' 集':''}。\n${c.cover_mode==='review'?'需要人工审核封面。':'自动封面，无需人工审核。'}请先确认主页已设置对应频道的追剧链接。`,'正式执行')))return;
          locked=fields.disabled=submit.disabled=true;
          status('正在复核预演结果并提交任务，请勿重复操作…',true);
          try{
            const batch=await request(`/templates/${t.id}/run`,data);
            displayRun(batch);loadTemplates().catch(report);
          }catch(err){
            if(err.known)reset();
            report(err);
          }finally{locked=fields.disabled=submit.disabled=false;}
        };
      }catch(err){report(err);}finally{locked=fields.disabled=false;}
    };
  }
  async function inventory(t) {
    modal(`素材库存 · ${t.name}`,`<form id="add-stock">
      <label>添加素材 ID<textarea name="material_ids" rows="3" required placeholder="每次最多 1000 个 ID，支持空格、逗号或换行分隔"></textarea></label>
      <p class="hint">库存按模板保存，分配时按频道语种、画幅和全频道排重规则复核。</p>
      <div class="row apart"><button type="submit">加入库存</button>${button('pool','预演分配',t.id,'primary')}</div>
      </form><section class="results" id="stock-list"></section>`);
    const n=seq,form=id('add-stock'),route=`/templates/${t.id}/inventory`;
    async function refresh(data) {
      const result=await api(route,data);
      if(n!==seq)return;
      status();
      const rows=result.items,available=rows.filter(r=>r.status==='available').length;
      id('stock-list').innerHTML=`<h3>库存 ${rows.length} 条 · 可用 ${available} 条</h3>`+table(['素材 ID','状态','分配频道'],rows.map(r=>[escape(r.material_id),tag(r.status),escape(r.channel_name||'—')]),'库存为空，请先加入素材。','inventory');
      form.querySelector('[data-action=pool]').disabled=!available;
    }
    form.onsubmit=async ev=>{
      ev.preventDefault();
      if(locked)return;
      try{
        locked=true;
        await refresh({material_ids:split(form.elements.material_ids.value)});form.reset();
      }catch(err){report(err);}finally{locked=false;}
    };
    status('正在读取库存…',true);
    await refresh();
  }
  async function handle(btn){
    const a=btn.dataset.action,k=btn.dataset.key,t=template(k);
    if(locked){toast('正在处理，请勿重复操作');return;}
    if(btn.dataset.view){await showTab(btn.dataset.view);return;}
    switch(a){
      case 'new':openEditor();break;
      case 'copy':
      case 'edit':openEditor(t,a==='copy');break;
      case 'back':if(!dirty||await ask('放弃编辑？','未保存的修改将丢失。','放弃修改'))leave();break;
      case 'refresh':await loadTemplates();message();toast('已刷新模板');break;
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
        if(!await ask(`${text}「${t.name}」`,t.enabled?'停用后停止新排期，已创建的发布任务不受影响。':`按北京时间自动发布，计划覆盖 ${t.config.channel_ids.length} 个频道。\n${schedule(t.config)}\n请先确认频道主页链接。`,text))return;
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
        try{displayRun(await api(`/runs/${run}/${a}`,data));}finally{locked=false;}
        break;
      }
      case 'stock':await inventory(t);break;
      case 'execute':openExecution(t);break;
      case 'pool':
      case 'drama':
      case 'material':
      case 'serial':openExecution(t,a);break;
      case 'close':dialog.close();break;
    }
  }
  async function start(){
    id('authButton').onclick=()=>UiTopbar.handleAuthAction({auth});
    id('nav-open').onclick=()=>id('nav-open').setAttribute('aria-expanded',id('quickNav').classList.toggle('open'));
    window.addEventListener('beforeunload',ev=>{if(dirty||locked){ev.preventDefault();ev.returnValue=true;}});
    dialog.oncancel=ev=>{if(locked)ev.preventDefault();};
    dialog.onclose=()=>{++seq;body.replaceChildren();status();};
    document.addEventListener('click',async ev=>{
      const btn=ev.target.closest('#home [data-action],#home [data-view],#editor [data-action],#dialog [data-action]');
      if(!btn||btn.disabled)return;
      btn.disabled=true;
      try{await handle(btn);}catch(err){report(err);}finally{btn.disabled=false;}
    });
    id('search').oninput=id('enabled').onchange=renderList;
    id('run-mode').innerHTML=opts({'':'全部方式',...modes});
    id('run-status').innerHTML=opts({'':'全部状态',...Object.fromEntries(['pending','review','scheduled','published','skipped','unknown','failed','cancelled'].map(k=>[k,states[k]]))});
    for(const element of [runFilter,id('run-mode'),id('run-status')])element.onchange=renderRuns;
    auth=await api('/api/ui/topbar');
    UiTopbar.render({auth,userCard:'#userCard',authButton:'#authButton',refreshButton:'#refreshPage'});
    QuickNav.render({container:'#quickNav',activeKey:'youtubeShorts',auth}).catch(report);
    if(!auth.authenticated){message('请先登录后台，登录后查看发布模板。');return;}
    await loadTemplates();
    id('home').hidden=false;message();
    await loadChannels();
  }
  start().catch(report);
})();
