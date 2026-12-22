(() => {
  'use strict';
  window.createYoutubeGlobalPool = ({api,esc,time,pool,edit,management}) => {
    const {reason:unavailable,matchesStatus,checkbox,deleteButton,syncSelection}=management;
    const active = new URLSearchParams(location.search).get('pool')==='global';
    const $ = id => document.getElementById('yg-'+id);
    const btn = (id,name,primary=false) => `<button type="button" id="yg-${id}" class="btn btn-${primary?'primary':'secondary'} btn-sm">${name}</button>`;
    const tabs = {pending:'待分配',unmatched:'暂未匹配',assigned:'已分配',review:'待审核',scheduled:'已预约',published:'已发布',failed:'异常',removed:'已移除',all:'全部'};
    const pct = n => n==null?'—':(Number(n)/100).toFixed(2)+'%';
    const money = n => n==null?'':'$'+(n/100).toFixed(2);
    const bars = list => list.map(n=>`<span class="yg-meter"><span>${esc(n.name)}</span><b>${pct(n.share_bp)}</b><progress max="10000" value="${Number(n.share_bp)}"></progress></span>`).join('');
    function column(row,theme) {
      const p = row.profile;
      if (!p?.available) return `<span class="channel-meta">${theme?'—':'暂无画像'}</span>`;
      return `<button class="yg-profile-link ${theme?'yg-green':''}" data-profile="${esc(row.id)}">
        <small>${theme?esc(p.direction)+' · 受众内':'占频道收入'}</small>
        ${bars(theme?p.themes:p.audiences)}<em>查看完整画像 ↗</em></button>`;
    }
    let profileRequest = 0;
    async function profile(row) {
      if (!row) return;
      const number = ++profileRequest;
      if (!$('profile')) {
        document.body.insertAdjacentHTML('beforeend',`<dialog id="yg-profile" class="yg-dialog" aria-labelledby="yg-title">
          <header><h2 id="yg-title"></h2>${btn('close','关闭')}</header><div id="yg-detail"></div></dialog>`);
        $('close').onclick = ()=>$('profile').close();
      }
      $('title').textContent = (row.name || row.channel_id)+' · 收入画像';
      $('detail').textContent = '正在读取…';
      $('profile').showModal();
      try {
        const d = await api('/channels/'+encodeURIComponent(row.id)+'/profile');
        if (number!==profileRequest) return;
        if (d.channel_id!==row.channel_id) throw Error('频道已变化，请刷新页面');
        const p=d.profile, m=d.meta;
        $('detail').innerHTML = `<p>根据 YouTube 推广归因收入统计。多题材剧目的收入按题材均分。</p>
          <p>${esc(m.start || '—')} 至 ${esc(m.end || '—')} · UTC　${money(p.revenue_cents)}　更新于 ${esc(time(m.updated_at))}</p>
          ${(p.audiences||[]).map(a=>`<section><h3>${esc(a.name)} · 占频道 ${pct(a.share_bp)}</h3>
            ${a.children.map(t=>`<details><summary>${esc(t.name)}　受众内 ${pct(t.share_bp)} · 频道 ${pct(t.channel_share_bp)}　${t.dramas.length} 部</summary>
            ${t.dramas.map(r=>`<div class="yg-line"><span>${esc(r.name)} · ${esc(r.language)} <small>${esc(r.content_id)}</small></span><b>${money(r.allocated_cents)}</b></div>`).join('')}
            </details>`).join('')}</section>`).join('') || '<p>暂无画像，可参与同语种新频道分配。</p>'}`;
      } catch(err) { if (number===profileRequest) $('detail').textContent=err.message; }
    }

    let rows=[], directoryReady=false, data, editVersion, selected=new Set(), dirty=false, tab='pending', page=1, serial=0, busy=false;
    let queueLanguage=null, publishedPeriod='all';
    function notice(text='',error=false) {
      $('notice').textContent=text;
      $('notice').hidden=!text;
      $('notice').className='note-box '+(error?'note-error':'note-blue');
    }
    function lock(value) {
      busy=value;
      $('controls').disabled=value || !data;
      $('tools').disabled=value || !data;
    }
    let deleting=false;
    function filterRows() {
      const keyword=$('find').value.trim().toLowerCase(), lang=$('lang').value;
      return rows.filter(r=>(!keyword || (r.name+' '+r.channel_id+' '+r.id).toLowerCase().includes(keyword))
        && matchesStatus(r)
        && (!lang || (lang==='none'?!r.language:r.language===lang))
        && (!$('selected').checked || selected.has(r.channel_id)));
    }
    // Only the channel list supplies live identities. Saved settings and daily
    // plans can outlive a removed channel, including while the list refreshes.
    function selectedRows() {
      return rows.filter(r=>selected.has(r.channel_id));
    }
    function renderCount(shown) {
      const chosen=selectedRows();
      const ready=chosen.filter(r=>!unavailable(r)).length;
      $('count').textContent=directoryReady
        ? `${deleting?'计划已选':'已选'} ${chosen.length} 个 · 可参与 ${ready} 个 · 显示 ${shown} / ${rows.length} 个频道`
        : '正在读取频道列表…';
    }
    function channelRow(r) {
      const reason=unavailable(r), p=r.profile;
      const themes=p?.available ? p.themes.slice(0,2).map(t=>t.name).join(' / ') : '';
      return `<tr>
        <td><label class="yg-channel-name">${deleting ? checkbox(r) : `<input type="checkbox" data-channel="${esc(r.channel_id)}" ${selected.has(r.channel_id)?'checked':''}>`}
          <span><strong>${esc(r.name || '未命名频道')}</strong><small>${esc(r.channel_id)}</small></span></label></td>
        <td>${esc(r.language_label || '未设置语种')}</td>
        <td><span class="yg-status ${reason?'yg-warning':'yg-good'}">${esc(reason||'可参与')}</span></td>
        <td>${p?.available?esc(p.direction):'<span class="yg-muted">暂无画像</span>'}</td>
        <td>${esc(themes||'—')}</td>
        <td><div class="yg-row-actions">
          <button type="button" class="yg-link" data-profile="${esc(r.id)}">查看画像</button>
          <button type="button" class="yg-link" data-template="${esc(r.id)}">编辑模板</button>
          ${deleteButton(r,true)}
        </div></td></tr>`;
    }
    function renderChannels() {
      if (!data) return;
      const view=filterRows();
      renderCount(view.length);
      syncSelection(view,deleting);
      $('participation').hidden=deleting;
      $('rules').hidden=deleting;
      $('remove-help').hidden=!deleting;
      $('manage').textContent=deleting?'退出批量删除':'批量删除';
      $('selection').classList.toggle('yg-deleting',deleting);
      $('column').textContent=deleting?'选择要删除的频道':'频道';
      const empty=!directoryReady?'正在读取频道列表…':rows.length?'暂无匹配的频道':'频道列表中暂无频道';
      $('channels').innerHTML=view.map(channelRow).join('') || `<tr><td class="yg-no-channels" colspan="6">${empty}</td></tr>`;
      updateControls();
    }
    function renderPlans() {
      if (!data) return;
      $('plans').innerHTML=rows.filter(r=>data.plans[r.channel_id]).map(r=>`<div class="yg-plan-row"><strong>${esc(r.name||r.channel_id)}</strong>
        ${Object.entries(data.plans[r.channel_id]).map(([d,times])=>`<div><small>${esc(d)}</small>${esc(times.join('　')||'等待生成')}</div>`).join('')}</div>`).join('') || '<p>选好频道并保存后显示两天的发布计划。</p>';
    }
    function channels(list,checking=false) {
      rows=[...new Map(list.filter(r=>r.channel_id).map(r=>[r.channel_id,r])).values()];
      const wasReady=directoryReady;
      directoryReady=rows.length>0 || !checking;
      if (!wasReady && directoryReady && !selectedRows().length) $('selection').open=true;
      const prev=$('lang').value;
      const langs=new Map(rows.filter(r=>r.language).map(r=>[r.language,r.language_label]));
      $('lang').innerHTML='<option value="">全部语种</option><option value="none">未设置语种</option>'+
        [...langs].map(([code,label])=>`<option value="${esc(code)}">${esc(label)}</option>`).join('');
      if (prev==='none' || langs.has(prev)) $('lang').value=prev;
      renderChannels();
      renderPlans();
    }
    function updateControls() {
      const p=data.pool, fixed=$('mode').value==='fixed';
      $('fixed').hidden=!fixed;
      $('random').hidden=fixed;
      $('save').disabled=!dirty || !directoryReady;
      $('toggle').disabled=!p.enabled && (dirty || !selectedRows().length);
      $('toggle').textContent=p.enabled?'暂停计划':'启用计划';
      $('state').className='badge badge-'+(p.enabled?'green':'amber');
      $('state').textContent=(p.enabled?'已启用':'已暂停')+(dirty?' · 设置未保存':'');
    }
    function englishTitle(r) {
      return r.english_title || ({loading:'读取中…',ambiguous:'英文名待核实',unavailable:'暂时无法读取'}[r.english_title_status] || '暂无英文名');
    }
    function item(r,index) {
      const canMove=step=>{
        // A visible neighbour in a language view may not be adjacent in the global queue.
        if (queueLanguage!==null) return false;
        if (tab==='all' && !r.pinned) return true;
        const other=data.items[index+step];
        return other ? other.pinned===r.pinned : step<0 ? page>1 : page*50<data.counts[tab];
      };
      const jump = r.task_id ? `<a class="yg-link" href="/youtube-publish.html?task_id=${encodeURIComponent(r.task_id)}" target="_blank" rel="noopener">${r.group==='review'?'审核封面':'查看任务'} ↗</a>`:'';
      const video = /^[A-Za-z0-9_-]{11}$/.test(r.video_id||'') ? `<a class="yg-link" href="https://www.youtube.com/watch?v=${esc(r.video_id)}" target="_blank" rel="noopener">查看视频 ↗</a>`:'';
      return `<article class="yg-entry${r.pinned?' yg-pinned':''}">
        <div>${r.pinned?'<span class="yg-pin-mark">已置顶</span>':''}<strong>${esc(r.name)}</strong><small>素材 ${esc(r.material_id)} · 内容 ${esc(r.content_id)} · ${esc(r.language||'未设语种')}</small>
        <small>入池人 ${esc(r.owner_name)}　${esc(time(r.created_at))}</small></div>
        <div class="yg-english"><span>英文剧名</span><bdi class="${r.english_title?'':'yg-muted'}" data-english="${r.id}">${esc(englishTitle(r))}</bdi></div>
        <div><strong>${esc(r.channel_name||r.channel_id||'尚未分配')}</strong><small>${esc(r.assignment)}</small>
        ${r.reason?`<span class="yg-warning">${esc(r.reason)}</span>`:''}</div>
        <div><span class="badge badge-${r.group==='published'?'green':r.reason?'amber':'blue'}">${esc(r.label)}</span>
        <small>${r.published_at?'公开 '+esc(time(r.published_at)):r.publish_at?'计划 '+esc(time(r.publish_at)):''}</small></div>
        <div class="yp-actions">${jump}${video}${r.can_requeue?`<button type="button" class="yg-link" data-requeue="${r.id}">重新校验并入池</button>`:''}${r.queued?`<button type="button" class="yg-link yg-pin" data-pin="${r.id}" aria-pressed="${Boolean(r.pinned)}">${r.pinned?'取消置顶':'置顶'}</button>
        <button class="yg-link" data-up="${r.id}" ${canMove(-1)?'':'disabled'}>上移</button>
        <button class="yg-link" data-down="${r.id}" ${canMove(1)?'':'disabled'}>下移</button><button class="yg-link yg-warning" data-remove="${r.id}">移除</button>`:''}</div>
        </article>`;
    }
    function renderLanguages() {
      const languages=data.language_counts || [];
      const recent=publishedPeriod==='7d';
      const published=recent?'近7天发布':'累计发布';
      const name=key=>key==='published' && recent ? published : tabs[key];
      $('tabs').innerHTML=Object.keys(tabs).map(key=>`<button type="button" data-tab="${key}" aria-pressed="${tab===key}">${name(key)}<b>${data.counts[key]}</b></button>`).join('');
      $('summary').hidden=!languages.length;
      $('published').textContent=published;
      for (const button of $('range').querySelectorAll('button')) {
        button.setAttribute('aria-pressed',String(button.dataset.period===publishedPeriod));
      }
      $('window').hidden=!recent;
      $('totals').innerHTML=languages.map(({language,language_label,counts})=>{
        const chosen=language===queueLanguage;
        const cells=['pending','unmatched','scheduled','published'].map(key=>{
          const n=counts[key];
          return `<td><button type="button" data-code="${esc(language)}" data-group="${key}"
            class="${key==='pending' && !n?'yg-zero':''}" aria-pressed="${chosen && tab===key}"
            aria-label="${esc(language_label)} ${key==='published'?published:name(key)} ${n} 条">${n}</button></td>`;
        });
        return `<tr class="${chosen?'yg-selected':''}"><th scope="row">${esc(language_label)}</th>${cells.join('')}</tr>`;
      }).join('');
      const all=`<button type="button" aria-pressed="${queueLanguage===null}">全部语言<b>${data.counts[tab]}</b></button>`;
      $('languages').hidden=!languages.length && queueLanguage===null;
      $('languages').innerHTML=all+languages.map(r=>`<button type="button" data-code="${esc(r.language)}"
        aria-pressed="${queueLanguage===r.language}">${esc(r.language_label)}<b>${r.counts[tab]}</b></button>`).join('');
      const label=queueLanguage===null?'全部语言':languages.find(r=>r.language===queueLanguage)?.language_label || queueLanguage || '未设语种';
      $('result').textContent=`${label} · ${tab==='published'?published:name(tab)}　共 ${data.filtered_count ?? data.counts[tab]} 条`;
      $('move-note').hidden=queueLanguage===null || !data.items.some(r=>r.queued);
    }
    function render(reset) {
      const p=data.pool;
      if (reset || !dirty) {
        dirty=false;
        editVersion=p.version;
        selected=new Set(p.channels);
        $('mode').value=p.mode;
        $('times').value=p.times.join(', ');
        $('daily').value=p.daily_count;
      }
      const meta=data.profile_meta;
      $('asof').textContent=meta.end?'画像统计至 '+meta.end+'（UTC） · 更新于 '+time(meta.updated_at):'收入画像正在准备';
      renderLanguages();
      $('head').hidden=!data.items.length;
      $('list').innerHTML=data.items.map(item).join('') || `<div class="yg-empty">${data.counts.all?'暂无「'+tabs[tab]+'」素材':'还没有素材，可从素材库选择视频或批量粘贴素材 ID。'}</div>`;
      const pages=Math.max(1,Math.ceil((data.filtered_count ?? data.counts[tab])/50));
      $('prev').disabled=page<=1;
      $('next').disabled=page>=pages;
      $('page').textContent=page+' / '+pages;
      renderChannels();
      renderPlans();
    }
    async function fillTitles(token,url) {
      // Late responses may update only the same queue item's label. Keep the
      // displayed order, version and unsaved schedule edits intact.
      const waiting=new Map(data.items.filter(r=>r.english_title_status==='loading')
        .map(r=>[r.id,$('list').querySelector(`[data-english="${r.id}"]`)]));
      if (!waiting.size) return;
      for (const delay of [600,1200,2400,4000,6000,12000]) {
        await new Promise(resolve=>setTimeout(resolve,delay));
        if (token!==serial) return;
        let result;
        try { result=await api(url); } catch { break; }
        if (token!==serial) return;
        for (const r of result.items) {
          const cell=waiting.get(r.id);
          if (!cell || r.english_title_status==='loading') continue;
          cell.textContent=englishTitle(r);
          cell.classList.toggle('yg-muted',!r.english_title);
          waiting.delete(r.id);
        }
        if (!waiting.size) return;
      }
      for (const cell of waiting.values()) cell.textContent='暂时无法读取';
    }
    async function read(reset=false,text='',{state=tab,number=page,language=queueLanguage,period=publishedPeriod}={}) {
      const token=++serial;
      const query=new URLSearchParams({state,page:number});
      if (language!==null) query.set('language',language);
      if (period!=='all') query.set('published_period',period);
      const url='/global-pool?'+query;
      lock(true);
      try {
        const result=await api(url);
        if (token!==serial) return;
        if (!result.items.length && number>1) {
          const last=Math.max(1,Math.ceil((result.filtered_count ?? result.counts[state])/50));
          return await read(reset,text,{state,number:Math.min(number-1,last),language,period});
        }
        // Commit the selection with its matching response, including after a failed refresh.
        data=result; tab=state; page=number; queueLanguage=language; publishedPeriod=period;
        render(reset); notice(text);
        void fillTitles(token,url);
      } catch(err) { notice(err.message,true); }
      finally { if (token===serial) lock(false); }
    }
    async function change(action,body={},text='') {
      if (busy) return;
      lock(true);
      try {
        await api('/global-pool/'+action,{method:'POST',body:JSON.stringify({...body,expected_version:action==='settings'?editVersion:data.pool.version})});
        if (dirty && action!=='settings' && action!=='items' && editVersion===data.pool.version) editVersion++;
        if (body.direction==='pin') page=1;
        await read(action==='settings',text);
        if (body.direction==='pin') $('tabs').scrollIntoView({block:'nearest'});
      } catch(err) { notice(err.message,true); }
      finally { lock(false); }
    }
    async function init() {
      const root=document.querySelector('#global-pool');
      document.title='YouTube 全局素材池 · AI自动后台';
      document.querySelector('.topbar h1').textContent='YouTube 全局素材池';
      document.querySelector('.topbar p').textContent='每条素材分给一个频道，同一频道每部剧只自动发布一次。';
      document.querySelector('.sidebar-note strong').textContent='YouTube 全局素材池';
      root.hidden=false;
      root.innerHTML=`<div id="yg-notice" role="status" hidden></div>
        <section class="panel"><fieldset id="yg-controls" disabled>
          <div class="yg-line"><div class="yp-actions"><h2>自动分配</h2><span id="yg-state"></span></div>
            <div class="yp-actions"><a class="btn btn-secondary btn-sm" href="/youtube-channels.html">频道列表</a>${btn('save','保存设置')+btn('toggle','启用计划',true)}</div></div>
          <div class="yg-schedule">
            <label>排期方式<select class="select" id="yg-mode"><option value="fixed">统一固定时点</option><option value="random">各频道全天随机</option></select></label>
            <label id="yg-fixed">每日公开时间（北京时间）<input id="yg-times" class="input" placeholder="例如 09:00, 18:00"></label>
            <label id="yg-random" hidden>每频道每日条数（1–24）<input class="input" type="number" min="1" max="24" id="yg-daily"></label>
            <div><small>按北京时间提前准备未来 24 小时的任务，审核封面后预约公开。</small>
            <small>随机模式下各频道独立排期，同一天至少间隔 60 分钟。当天随机时点及已安排任务保持不变。</small></div>
          </div>
          <details id="yg-selection"><summary>参与频道　<span id="yg-count"></span></summary>
            <p id="yg-rules">只匹配同语种频道。先看受众和题材，再给无画像频道、历史收入较低的频道补位。频道配置不全时自动跳过。</p>
            <p id="yg-remove-help" hidden>请勾选要删除的频道。仅删除当前筛选结果中勾选的频道，原来的参与勾选不会带入。</p>
            <div class="yg-filters"><input id="yg-find" class="input" placeholder="搜索频道名称或 ID" aria-label="搜索频道名称或 ID">
            <select class="select" aria-label="频道语种" id="yg-lang"></select><label><input id="yg-selected" type="checkbox"> 仅已选</label>
            <div class="yp-actions" id="yg-participation">${btn('all','全选筛选结果')+btn('ready','选中可参与频道')+btn('clear','清空选择')}</div>
            <button type="button" class="btn btn-danger btn-sm" id="yg-manage">批量删除</button></div>
            <div class="yg-channel-scroll" role="region" aria-label="参与频道列表" tabindex="0">
              <table class="yg-channel-table" aria-label="参与频道">
                <thead><tr><th scope="col" id="yg-column">频道</th><th scope="col">语种</th><th scope="col">参与状态</th>
                  <th scope="col">受众方向</th><th scope="col">偏好题材</th><th scope="col">操作</th></tr></thead>
                <tbody id="yg-channels"></tbody>
              </table>
            </div>
          </details>
          <details><summary>各频道发布时点 · 北京时间</summary><p>两个池各按自己的排期执行。相同时点优先安排单频道池，保留已有任务。</p>
          <div id="yg-plans"></div></details>
          <small id="yg-asof"></small>
        </fieldset></section>
        <section class="panel"><fieldset id="yg-tools" disabled>
          <div class="yg-line"><h2>素材队列</h2><div class="yp-actions">${btn('refresh','刷新队列')+btn('paste','批量添加 ID')+btn('choose','从素材库选择',true)}</div></div>
          <small>置顶素材优先安排到符合条件的最早空档。已分配和已预约的任务保持不变。</small>
          <div id="yg-pastebox" hidden><textarea id="yg-ids" class="textarea" rows="4" placeholder="粘贴素材 ID，支持换行或逗号分隔" aria-label="素材 ID"></textarea>
          <div class="yp-actions">${btn('preview','校验并预览',true)}<small>按输入顺序入池，大批量自动拆分，统一确认。</small></div></div>
          <section id="yg-summary" aria-label="各语言素材统计" hidden>
            <div class="yg-line">
              <h3>各语言素材统计</h3>
              <div id="yg-range" role="group" aria-label="已发布统计范围">
                <span>已发布</span><button type="button" data-period="all">累计</button><button type="button" data-period="7d">近 7 天</button>
              </div>
            </div>
            <small id="yg-window" hidden>按后台确认公开的时间统计，含北京时间今天和前 6 天。</small>
            <div class="yg-summary-scroll">
              <table aria-label="各语言素材条数">
                <thead><tr><th scope="col">素材语言</th><th scope="col" aria-sort="ascending">待分配 ↑</th><th scope="col">暂未匹配</th><th scope="col">已预约</th><th scope="col" id="yg-published"></th></tr></thead>
                <tbody id="yg-totals"></tbody>
              </table>
            </div>
          </section>
          <nav id="yg-tabs" aria-label="全局素材状态"></nav>
          <nav id="yg-languages" aria-label="当前状态下的素材语言" hidden></nav>
          <div class="yg-result-line"><strong id="yg-result" role="status"></strong>
            <span id="yg-move-note" hidden>切回「全部语言」可上下移动素材，置顶对全局队列生效。</span></div>
          <div id="yg-head" hidden><span>素材信息</span><span>英文剧名</span><span>分配频道</span><span>发布状态</span><span>操作</span></div>
          <div id="yg-list"></div>
          <footer class="yp-actions">${btn('prev','上一页')}<span id="yg-page"></span>${btn('next','下一页')}</footer>
        </fieldset></section>`;
      const options = {notice,lock,done:async(n,skipped)=>{
        $('pastebox').hidden=true; $('ids').value='';
        await read(false,`已添加 ${n} 条素材，跳过 ${skipped} 条。`,{state:'pending',number:1,language:null});
      }};
      $('choose').onclick=()=>pool.globalImport(options);
      $('paste').onclick=()=>{ $('pastebox').hidden=!$('pastebox').hidden; $('ids').focus(); };
      $('preview').onclick=()=>pool.globalImport(options,$('ids').value.split(/[\s,，;；]+/).filter(Boolean));
      for (const id of ['mode','times','daily']) $(id).oninput=()=>{dirty=true;updateControls();};
      const status=document.getElementById('channel-status');
      $('lang').after(status);
      syncSelection([],false);
      $('manage').before(document.getElementById('channel-bulk'));
      $('manage').onclick=()=>{deleting=!deleting;renderChannels();};
      $('find').oninput=$('lang').onchange=$('selected').onchange=status.onchange=renderChannels;
      $('channels').onchange=e=>{
        const key=e.target.dataset.channel;
        if (!key) return;
        if (e.target.checked) selected.add(key); else selected.delete(key);
        dirty=true;
        if ($('selected').checked) renderChannels();
        else { renderCount($('channels').rows.length); updateControls(); }
      };
      $('channels').onclick=e=>{
        const {template,profile:id}=e.target.dataset;
        if (template) edit(template);
        if (id) void profile(rows.find(r=>String(r.id)===id));
      };
      for (const id of ['all','ready','clear']) $(id).onclick=()=>{
        if (id==='clear') selected.clear();
        else for (const r of filterRows()) if (id==='all'||!unavailable(r)) selected.add(r.channel_id);
        dirty=true; renderChannels();
      };
      $('save').onclick=()=>change('settings',{channels:selectedRows().map(r=>r.channel_id),mode:$('mode').value,
          times:$('times').value.split(/[\s,，;；]+/).filter(Boolean),daily_count:Number($('daily').value)},'已保存。新设置用于尚未分配的素材。');
      $('toggle').onclick=()=>data.pool.enabled?change('pause',{},'已暂停。已有审核和预约任务继续保留。'):change('enable',{},'已启用。系统将按已保存的排期自动分配。');
      $('tabs').onclick=e=>{
        const key=e.target.closest('[data-tab]')?.dataset.tab;
        if (key) void read(false,'',{state:key,number:1});
      };
      $('totals').onclick=async e=>{
        const cell=e.target.closest('button');
        if (!cell) return;
        await read(false,'',{state:cell.dataset.group,language:cell.dataset.code,number:1});
        $('result').scrollIntoView({block:'nearest'});
      };
      $('languages').onclick=e=>{
        const button=e.target.closest('button');
        if (button) void read(false,'',{language:button.dataset.code ?? null,number:1});
      };
      $('range').onclick=e=>{
        const period=e.target.closest('button')?.dataset.period;
        if (period && period!==publishedPeriod) void read(false,'',{period,number:tab==='published'?1:page});
      };
      $('list').onclick=e=>{
        const {remove,up,down,pin,requeue}=e.target.dataset;
        if (requeue) {
          const row=data.items.find(r=>r.id===Number(requeue) && r.can_requeue);
          if (row && window.confirm(`重新校验素材 ${row.material_id} 并排到队尾？会保留原入池人，按当前规则重新分配频道和时间。`)) {
            void change('items',{retry_item_id:row.id},`素材 ${row.material_id} 已重新入池，按当前计划分配。`);
          }
          return;
        }
        if (pin) {
          const pinned=e.target.getAttribute('aria-pressed')==='true';
          void change('move',{item_id:Number(pin),direction:pinned?'unpin':'pin'},
            pinned?'已取消置顶，恢复普通排队。':'已置顶，匹配到可用频道后优先安排。');
        }
        if (remove && window.confirm('确定从全局池移除这条素材？')) void change('remove',{item_ids:[Number(remove)]},'已移除。');
        if (up||down) void change('move',{item_id:Number(up||down),direction:up?'up':'down'},'已更新队列顺序。');
      };
      $('prev').onclick=()=>read(false,'',{number:page-1});
      $('next').onclick=()=>read(false,'',{number:page+1});
      $('refresh').onclick=()=>read();
      await read(true);
      $('selection').open=!data?.pool.channels.length;
    }
    async function afterRemoval(result) {
      for (const ch of result.changed) selected.delete(ch);
      // Keep unsaved schedule edits. Do not absorb an intervening editor's version.
      if (editVersion===result.previous_pool_version) editVersion=result.pool.version;
      data.pool=result.pool;
      if (!result.skipped.length) deleting=false;
      await read();
    }
    return {init,channels,profile,column,active,afterRemoval};
  };
})();
