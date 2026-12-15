(() => {
  'use strict';
  const $ = selector => document.querySelector(selector), BASE = '/api/youtube-auto-publish';
  const fields = ['title','description','comment','cover_requirements'], names = {title:'标题',description:'描述',comment:'首评',cover_requirements:'封面要求'};
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const time = value => value ? new Date(value).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',hour12:false}) + ' 北京时间' : '—';
  let auth, rows = [], editor = null, serial = 0, timer, polls = 0;
  async function api(path, options = {}) {
    const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), path.includes('pool/') || path.startsWith('/channel-list/') || path.endsWith('/profile') ? 60000 : 12000);
    try {
      const response = await fetch(path.startsWith('/api/') ? path : BASE + path, {
        credentials:'same-origin',cache:'no-store',...options,signal:controller.signal,
        headers:{Accept:'application/json',...(options.body ? {'Content-Type':'application/json'} : {})}});
      const value = await response.json();
      if (!response.ok) { const error = new Error(value.message || (response.status === 401 ? '请先登录后台' : response.status === 403 ? '暂无 YouTube 访问权限' : '请求失败，请重试')); error.status = response.status; throw error; }
      return value;
    } catch (error) { if (error.name === 'AbortError') throw new Error('请求超时，请重试；保存结果可通过重新加载核对。'); throw error; }
    finally { clearTimeout(timeout); }
  }
  function message(text, error = false) {
    $('#page-message').className = 'note-box ' + (error ? 'note-error' : 'note-blue');
    $('#page-message').textContent = text;
  }
  const pool = window.createYoutubeChannelPool({api, esc, time, updated: (channelId, value) => {
    for (const r of rows) if (r.channel_id === channelId && value.version >= (r.pool?.version || 0)) r.pool = value;
    renderRows();
  }});
  const issues = {language:'缺语种',cover:'缺封面要求',blocked:'授权不可用',checking:'核验中',unknown:'待核实',comment:'缺首评权限'};
  function channelIssues(r) {
    const result=[], fields=r.template.configured_fields;
    if (!r.language) result.push('language');
    if (!fields.includes('cover_requirements')) result.push('cover');
    if (!r.eligible) result.push(['checking','blocked'].includes(r.auth_status) ? r.auth_status : 'unknown');
    else if (fields.includes('comment') && !r.comment_eligible) result.push('comment');
    return result;
  }
  const reason = r => channelIssues(r).map(key=>issues[key]).join(' · ');
  function matchesStatus(r) {
    const key=$('#channel-status').value;
    if (!key) return true;
    if (key==='verified') return r.eligible;
    const missing=channelIssues(r);
    if (key==='ready') return !missing.length;
    if (key==='unavailable') return !!missing.length;
    return missing.includes(key);
  }

  let deleted=[], showingDeleted=false, visibleTargets=[], pending=null, saving=false;
  const marked=new Set();
  const markKey=r=>JSON.stringify([r.channel_id,r.id,r.removal_version]);
  const name=r=>r.name || r.channel_id || '未命名频道';
  function checkbox(r) {
    return `<input type="checkbox" data-mark="${esc(markKey(r))}" aria-label="选择删除 ${esc(name(r))}" ${marked.has(markKey(r))?'checked':''} ${r.channel_id?'':'disabled'}>`;
  }
  function deleteButton(r,link=false) {
    return `<button type="button" class="${link?'yg-link channel-remove':'btn btn-danger btn-sm'}" data-delete-channel="${esc(r.id)}" aria-label="删除 ${esc(name(r))}" ${r.channel_id?'':'disabled'}>删除</button>`;
  }
  function targets() {
    return [...new Map(visibleTargets.filter(r=>marked.has(markKey(r))).map(r=>[r.channel_id,r])).values()];
  }
  function updateBulk() {
    const total=targets().length, all=$('#channel-check-all');
    all.disabled=!visibleTargets.length;
    all.checked=!!total && visibleTargets.every(r=>marked.has(markKey(r)));
    all.indeterminate=!!total && !all.checked;
    $('#channel-delete').disabled=!total;
    const label=shared.active?'删除所选':'批量删除';
    $('#channel-delete').textContent=total ? `${label}（${total}）` : label;
  }
  function syncSelection(view,enabled) {
    // Keep deletion strictly scoped to the current filter and the current identities.
    visibleTargets=enabled ? view.filter(r=>r.channel_id) : [];
    const keys=new Set(visibleTargets.map(markKey));
    for (const key of marked) if (!keys.has(key)) marked.delete(key);
    $('#channel-bulk').hidden=!enabled;
    updateBulk();
  }
  const shared=window.createYoutubeGlobalPool({api,esc,time,pool,edit:openEditor,
    management:{reason,matchesStatus,checkbox,deleteButton,syncSelection}});
  function renderRows(checking=false) {
    if (shared.active) { shared.channels(rows,checking); return; }
    const query=$('#channel-search').value.trim().toLowerCase();
    const source=showingDeleted?deleted:rows;
    const visible=source.filter(r=>matchesStatus(r) && (r.name+' '+r.channel_id+' '+r.id).toLowerCase().includes(query));
    $('#channel-content h2').textContent=showingDeleted?'已删除频道':'全部频道';
    $('#show-deleted').textContent=showingDeleted?'返回频道列表':`已删除（${deleted.length}）`;
    $('#channel-count').textContent=`共 ${source.length} 个频道${query || $('#channel-status').value ? ' · 匹配 ' + visible.length + ' 个' : ''}`;
    syncSelection(visible,!showingDeleted);
    $('#channel-table').innerHTML=visible.map(r=>{
      const t=r.template, status=r.eligible?'鉴权通过':issues[r.auth_status] || '待核实';
      const url=/^https:\/\/www\.youtube\.com\/channel\/UC[A-Za-z0-9_-]{22}$/.test(r.channel_url || '') ? r.channel_url : '';
      const title=esc(r.name || '未命名频道');
      const actions=showingDeleted ? `<button type="button" class="btn btn-secondary btn-sm" data-restore-channel="${esc(r.id)}">恢复</button>`
        : `<button class="btn btn-secondary btn-sm" data-edit="${esc(r.id)}">编辑模板</button><button class="btn btn-secondary btn-sm yp-open" data-pool="${esc(r.id)}">素材池</button>${deleteButton(r)}`;
      return `<tr>
        <td><div class="yg-channel-name">${showingDeleted?'':checkbox(r)}<div>${url ? `<a class="channel-name" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${title} ↗</a>` : `<strong>${title}</strong>`}<span class="channel-meta">${esc(r.channel_id)}</span>${url&&!showingDeleted?'<button type="button" class="yg-link" data-yt-profile="'+esc(r.channel_id)+'">复制主页链接</button>':""}</div></div></td>
        <td>${esc(r.language_label || '未设置语种')}</td>
        <td><span class="badge badge-${r.eligible?'green':r.auth_status==='blocked'?'red':'amber'}">${status}</span><span class="channel-meta">${esc(r.reason)}</span><span class="channel-meta">${esc(time(r.checked_at))}</span></td>
        <td>${r.comment_eligible?'已授权':r.auth_status==='verified'?'未授权':'待核实'}</td>
        <td><div class="template-tags">${t.configured_fields.length?t.configured_fields.map(f=>`<span class="badge badge-blue">${esc(names[f])}</span>`).join(''):'<span class="channel-meta">未配置 · 保留原值</span>'}</div></td>
        <td>${esc(t.updated_by_name || t.updated_by || '—')}<span class="channel-meta">${esc(time(t.updated_at))}</span></td>
        <td>${showingDeleted?'—':shared.column(r,false)}</td><td>${showingDeleted?'—':shared.column(r,true)}</td>
        <td>${pool.summary(r.pool)}</td><td><div class="yp-actions">${actions}</div></td></tr>`;
    }).join('') || '<tr><td colspan="10" class="channel-empty">暂无匹配的频道</td></tr>';
  }
  document.addEventListener('click',async event=>{
    const target=event.target.closest('[data-yt-profile]');
    if(!target) return;
    const href='https://ai.yingliangads.com/yt?af_adset_id='+encodeURIComponent(target.dataset.ytProfile);
    try {
      await navigator.clipboard.writeText(href);
      target.textContent='已复制';
      setTimeout(()=>{target.textContent='复制主页链接';},2000);
    } catch (_) {window.prompt('请复制以下链接到频道主页',href);}
  });
  async function loadChannels(force = false, polling = false) {
    clearTimeout(timer); const current = ++serial;
    if (!polling) { polls = 0; message('正在读取频道状态…'); }
    try {
      const result = await api('/channel-list' + (force ? '?refresh=1' : ''));
      if (current !== serial) return;
      if (!Array.isArray(result.channels)) throw new Error('频道列表响应不完整，请重试');
      if (result.error) throw new Error(result.error);
      const previous = new Map(rows.map(r => [r.channel_id,r.pool]));
      rows = result.channels;
      deleted = result.deleted_channels || [];
      for (const r of rows) {
        const saved = previous.get(r.channel_id);
        if (saved && saved.version > (r.pool?.version || 0)) r.pool = saved;
      }
      renderRows(result.checking); if (!shared.active) $('#channel-content').classList.remove('hidden');
      if (result.checking && polls++ < 40) { message('正在核验频道授权，模板仍可编辑。'); timer = setTimeout(() => loadChannels(false,true),1500); }
      else if (result.checking) message('核验尚未完成，请稍后刷新频道状态。');
      else $('#page-message').classList.add('hidden');
    } catch (error) { if (current === serial) { message(error.message, true); if (error.status === 401 || error.status === 403) { rows = []; deleted = []; if (shared.active) shared.channels([],true); $('#channel-content').classList.add('hidden'); } } }
  }
  function editorMessage(text, error = false) {
    $('#template-message').className = text ? 'template-message note-box ' + (error ? 'note-error' : 'note-blue') : '';
    $('#template-message').textContent = text;
  }
  async function readTemplate(current) {
    const request = ++current.request; current.loading = true;
    $('#template-fields').disabled = true; $('#save-template').disabled = true;
    $('#reload-template').hidden = true; editorMessage('正在读取模板…');
    try {
      const result = await api('/channels/' + encodeURIComponent(current.channel.id) + '/template');
      if (editor !== current || current.request !== request) return;
      if (!result.template || result.template.channel_id !== current.channel.channel_id || fields.some(f => typeof result.template[f + '_template'] !== 'string' && !(f === 'cover_requirements' && result.template[f + '_template'] === undefined))) throw new Error('频道身份或模板已变化，请关闭后刷新列表');
      current.template = result.template;
      $('#template-production').value = current.template.production_template || '';
      const language = $('#template-language');
      language.querySelector('option[data-legacy]')?.remove();
      const saved = current.template.language || '';
      if (saved === 'zh' || saved === 'zh-cn') {
        const previous = new Option(saved === 'zh' ? '中文（原设置）' : '简体中文（原设置）', saved);
        previous.hidden = true;
        previous.dataset.legacy = 'true';
        language.add(previous);
      }
      language.value = saved;
      fields.forEach(f => { $('#template-' + f).value = current.template[f + '_template'] || ''; });
      $('#template-fields').disabled = false; $('#save-template').disabled = false;
      editorMessage(''); $('#template-title').focus();
    } catch (error) { if (editor === current) { editorMessage(error.message,true); $('#reload-template').hidden = false; } }
    finally { if (editor === current && current.request === request) current.loading = false; }
  }
  function openEditor(id) {
    const channel = rows.find(r => String(r.id) === String(id)); if (!channel) return;
    editor = {channel, request:0, saving:false, loading:false};
    $('#template-form').reset(); $('#template-channel').textContent = channel.name + ' · ' + channel.channel_id;
    $('#template-dialog').showModal(); void readTemplate(editor);
  }
  function closeEditor() { if (editor?.saving) return; editor = null; $('#template-dialog').close(); }
  async function save(event) {
    event.preventDefault(); const current = editor;
    if (!current || current.loading || current.saving || !current.template) return;
    const payload = {channel_id:current.template.channel_id,version:current.template.version,production_template:$('#template-production').value,language:$('#template-language').value};
    fields.forEach(f => { payload[f + '_template'] = $('#template-' + f).value; });
    current.saving = true; $('#save-template').disabled = true; $('#template-fields').disabled = true; $('#reload-template').disabled = true; $('#close-template').disabled = true;
    editorMessage('正在保存…');
    try {
      await api('/channels/' + encodeURIComponent(current.channel.id) + '/template', {method:'POST',body:JSON.stringify(payload)});
      current.saving = false; closeEditor();
      const toast = document.createElement('div'); toast.className = 'toast toast-success'; toast.textContent = '频道模板已保存，下次选择该频道时自动带入。'; $('#toast-root').replaceChildren(toast); setTimeout(() => toast.remove(),4500);
      void loadChannels();
    } catch (error) { editorMessage(error.message + ' 当前输入已保留。',true); $('#reload-template').hidden = false; }
    finally { current.saving = false; $('#save-template').disabled = false; $('#template-fields').disabled = false; $('#reload-template').disabled = false; $('#close-template').disabled = false; }
  }
  document.querySelectorAll('.template-macros').forEach(node => {
    for (const macro of ['name','desc','url','m_url','m_code']) {
      const button = document.createElement('button'); button.type = 'button'; button.className = 'btn btn-secondary'; button.textContent = ['m_url','m_code'].includes(macro) ? '{{' + macro + '}}' : '{' + macro + '}';
      if (macro === 'm_code') button.title = 'Mobo 口令';
      button.addEventListener('click', () => { const input = $('#' + node.dataset.target); input.setRangeText(button.textContent,input.selectionStart,input.selectionEnd,'end'); input.focus(); }); node.appendChild(button);
    }
  });
  const dialog=$('#channel-confirm'), commit=$('#channel-commit'), cancel=$('#channel-cancel');
  function confirmChannels(list,restore=false) {
    if (!list.length || dialog.open) return;
    const action=restore?'恢复':'删除';
    pending={list,restore,action};
    $('#channel-confirm-title').textContent=`确认${action} ${list.length} 个频道？`;
    $('#channel-confirm-help').textContent=restore
      ? '恢复到当前团队的频道列表。原有模板和素材会保留，发布计划需要手动重新启用。'
      : '将从当前团队的频道列表和全局素材池移除，并暂停对应的单频道素材池。已创建的任务照常处理，YouTube 频道和视频不受影响。可在频道列表的「已删除」中恢复。';
    $('#channel-confirm-list').innerHTML=list.map(r=>`<li><div><strong>${esc(name(r))}</strong><small>${esc(r.channel_id)}</small></div>
      <span class="yg-status ${reason(r)?'yg-warning':'yg-good'}">${esc(reason(r)||'可参与')}</span></li>`).join('');
    $('#channel-confirm-error').hidden=true;
    commit.className='btn '+(restore?'btn-primary':'btn-danger');
    commit.textContent='确认'+action;
    commit.disabled=false;
    dialog.showModal();
  }
  cancel.onclick=()=>dialog.close();
  dialog.oncancel=e=>{if (saving) e.preventDefault();};
  dialog.onclose=()=>{pending=null;};
  commit.onclick=async()=>{
    if (!pending || saving) return;
    const {list,restore,action}=pending;
    const error=$('#channel-confirm-error');
    const current=new Map((restore?deleted:rows).map(r=>[markKey(r),r]));
    if (list.some(r=>!current.has(markKey(r)) || reason(current.get(markKey(r)))!==reason(r))) {
      error.textContent='频道或状态已变化，请关闭后重新选择。';
      error.hidden=false;
      commit.disabled=true;
      return;
    }
    const channels=list.map(r=>({id:String(r.id),channel_id:r.channel_id,version:r.removal_version}));
    saving=commit.disabled=cancel.disabled=true;
    commit.textContent=action+'中…';
    try {
      const result=await api('/channel-list/'+(restore?'restore':'delete'),{method:'POST',body:JSON.stringify({channels})});
      const changed=new Set(result.changed);
      // Discard older polling results before drawing the updated directory.
      clearTimeout(timer); ++serial;
      if (restore) deleted=deleted.filter(r=>!changed.has(r.channel_id));
      else rows=rows.filter(r=>!changed.has(r.channel_id));
      renderRows();
      await Promise.all([loadChannels(),shared.active && shared.afterRemoval(result)]);
      const toast=document.createElement('div');
      toast.className='toast '+(result.skipped.length?'toast-error':'toast-success');
      toast.textContent=`已${action} ${changed.size} 个频道`+(result.skipped.length?`，${result.skipped.length} 个频道已变更，已跳过。`:'。');
      $('#toast-root').replaceChildren(toast);
      setTimeout(()=>toast.remove(),5000);
      dialog.close();
    } catch (err) {
      error.textContent=err.status && err.status<500 ? err.message : '操作结果待核对，请关闭后刷新频道列表。';
      error.hidden=false;
      commit.textContent='确认'+action;
    } finally { saving=cancel.disabled=false; }
  };
  $('#channel-check-all').onchange=e=>{
    marked.clear();
    if (e.target.checked) for (const r of visibleTargets) marked.add(markKey(r));
    document.querySelectorAll('[data-mark]').forEach(el=>{el.checked=marked.has(el.dataset.mark);});
    updateBulk();
  };
  $('#channel-delete').onclick=()=>confirmChannels(targets());
  document.addEventListener('change',e=>{
    const key=e.target.dataset.mark;
    if (!key) return;
    if (e.target.checked) marked.add(key); else marked.delete(key);
    updateBulk();
  });
  document.addEventListener('click',e=>{
    const button=e.target.closest('[data-delete-channel],[data-restore-channel]');
    if (!button) return;
    const {deleteChannel,restoreChannel}=button.dataset;
    const row=(restoreChannel?deleted:rows).find(r=>String(r.id)===(restoreChannel || deleteChannel));
    if (row) confirmChannels([row],!!restoreChannel);
  });
  $('#show-deleted').onclick=()=>{
    showingDeleted=!showingDeleted;
    $('#channel-search').value=$('#channel-status').value='';
    renderRows();
  };
  $('#channel-status').onchange=()=>renderRows();
  $('#channel-search').addEventListener('input',()=>renderRows());
  $('#channel-table').addEventListener('click',event => { const button = event.target.closest('[data-edit]'); if (button) openEditor(button.dataset.edit);
    const profile = event.target.closest('[data-profile]');
    if (profile) shared.profile(rows.find(row=>String(row.id)===profile.dataset.profile));
    const target = event.target.closest('[data-pool]');
    if (target) pool.open(rows.find(row => String(row.id) === target.dataset.pool), target); });
  $('#close-template').addEventListener('click',closeEditor);
  $('#template-dialog').addEventListener('cancel',event => { event.preventDefault(); closeEditor(); });
  $('#reload-template').addEventListener('click',() => { if (editor && !editor.loading && !editor.saving) void readTemplate(editor); });
  $('#template-form').addEventListener('submit',save);
  $('#refreshPage').addEventListener('click',() => loadChannels(true));
  $('#authButton').addEventListener('click',() => UiTopbar.handleAuthAction({auth,api}));
  window.addEventListener('pagehide',() => { clearTimeout(timer); ++serial; editor = null; });
  async function init() {
    try {
      auth = await api('/api/ui/topbar');
      UiTopbar.render({auth,userCard:'#userCard',authButton:'#authButton',refreshButton:'#refreshPage'});
      void Promise.resolve(QuickNav.render({container:'#quickNav',auth,activeKey:shared.active?'youtubeGlobalPool':'youtubeChannelList'})).catch(() => {});
      if (!auth.authenticated) { message('请先使用飞书登录后台。'); return; }
      if (shared.active) await shared.init();
      await loadChannels();
    } catch (error) { message(error.message,true); }
  }
  void init();
})();
