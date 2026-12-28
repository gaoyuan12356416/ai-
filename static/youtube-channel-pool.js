(() => {
  'use strict';
  window.createYoutubeChannelPool = ({api, esc, time, updated}) => {
    const $ = id => document.getElementById('yp-' + id);
    const fmt = value => value ? new Date(value).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',
      month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}) : '—';
    const tabs = {pending:'待发布',processing:'处理中',published:'已发布',failed:'异常与历史',slots:'时点记录'};
    const button = (id, label, primary = false) => `<button type="button" class="btn btn-${primary?'primary':'secondary'} btn-sm" id="yp-${id}">${label}</button>`;
    const badge = (label, color) => `<span class="badge badge-${color}">${esc(label)}</span>`;
    const summary = p => {
      if (!p) return '暂不可用';
      const label = p.enabled ? '已启用' : p.times.length || p.pending ? '已暂停' : '未配置';
      return `<div class="yp-summary">${badge(label,p.enabled?'green':label==='已暂停'?'amber':'gray')}
        <span>待发布 ${p.pending} 条</span></div>${p.reason ? `<span class="yp-warn">${esc(p.reason)}</span>` :
        p.next_at ? `<span class="channel-meta">下次 ${esc(fmt(p.next_at))}</span>` : ''}`;
    };
    document.body.insertAdjacentHTML('beforeend', `
      <dialog class="yp-dialog" id="yp-pool" aria-labelledby="yp-title">
        <header class="yp-bar"><div><h2 id="yp-title">频道素材池</h2><p id="yp-channel"></p></div>
          <div class="yp-actions">${button('refresh','刷新') + button('close','关闭')}</div></header>
        <div id="yp-message" role="status" hidden></div>
        <fieldset id="yp-fields" disabled>
          <section class="yp-plan">
            <div class="yp-row"><strong>发布计划</strong><div id="yp-status"></div><span id="yp-next"></span></div>
            <div class="yp-row yp-editor">
              <label for="yp-times">每日公开时间<span>北京时间</span></label>
              <input class="input" id="yp-times" placeholder="例如 09:00, 18:00" autocomplete="off">
              <label for="yp-production">制作模板</label>
              <select id="yp-production" class="select input">
                <option value="channel">跟随频道</option><option value="">原片</option>
                <option value="comment_guide">评论引导水印</option>
              </select>
              ${button('save','保存设置') + button('toggle','启用计划',true)}
            </div>
            <small>多个时点用逗号分隔。按队列顺序提前准备未来 24 小时的任务，封面审核后预约公开。暂停和改时不影响已生成的任务。</small>
            <p id="yp-reason" class="yp-warn" hidden></p>
          </section>
          <nav id="yp-tabs" aria-label="素材状态"></nav>
          <section id="yp-admission">
            <div class="yp-actions">${button('choose','从素材库选择',true) + button('paste','批量添加 ID')}
            <span class="yp-spacer"></span>${button('remove','移除选中项')}</div>
            <div id="yp-entry" hidden>
              <label for="yp-ids">按顺序输入素材 ID，每行一个，最多 200 个</label>
              <textarea id="yp-ids" class="textarea" rows="4" placeholder="粘贴素材 ID"></textarea>
              <div class="yp-actions">${button('validate','校验并预览',true)}<small>同频道每部剧只能自动发布一次，语种差异会提示</small></div>
            </div>
          </section>
          <div id="yp-list"></div>
          <footer class="yp-row"><span id="yp-count"></span><span class="yp-spacer"></span>
            ${button('prev','上一页')}<span id="yp-page"></span>${button('next-page','下一页')}</footer>
        </fieldset>
      </dialog>
      <dialog class="yp-dialog yp-sub" id="yp-picker" aria-labelledby="yp-picker-title">
        <header class="yp-bar"><h2 id="yp-picker-title">从素材库选择</h2>${button('back','返回')}</header>
        <div class="yp-filters">
          <div id="yp-filter" role="group" aria-label="筛选类型">
            <button type="button" data-filter="search" aria-pressed="true">素材名称 / ID</button>
            <button type="button" data-filter="content_ids" aria-pressed="false">剧 ID</button>
            <button type="button" data-filter="resource_ids" aria-pressed="false">资源 ID</button>
          </div>
          <input id="yp-search" type="search" class="input" placeholder="搜索素材名称或 ID" aria-label="搜索素材" autocomplete="off" spellcheck="false">
          <select id="yp-user" class="select" aria-label="上传人"><option value="">全部上传人</option></select>
          ${button('reload','刷新素材')}</div>
        <div class="yp-picker-meta">
          <span id="yp-picker-note" role="status"></span>
          <div id="yp-pages" hidden>${button('earlier','上一页')}<span id="yp-number"></span>${button('later','下一页')}</div>
        </div>
        <div id="yp-library"></div>
        <footer class="yp-row"><span id="yp-selected"></span><span class="yp-spacer"></span>
          ${button('select-page','全选当前页') + button('clear','清空选择') + button('use','校验并预览',true)}</footer>
      </dialog>
      <dialog class="yp-dialog" id="yp-watch" aria-labelledby="yp-watch-title">
        <header class="yp-bar"><h2 id="yp-watch-title">视频预览</h2>${button('stop','关闭')}</header>
        <video id="yp-player" controls playsinline></video>
        <p id="yp-play-error" role="status" hidden>该素材暂时无法预览，仍可勾选。</p>
      </dialog>
      <dialog class="yp-dialog yp-sub" id="yp-confirm" aria-labelledby="yp-confirm-title">
        <header class="yp-bar"><h2 id="yp-confirm-title">确认入池顺序</h2>${button('cancel','返回')}</header>
        <div id="yp-results"></div>
        <footer class="yp-row"><span id="yp-import-error" class="yp-warn" role="alert"></span>
          <span class="yp-spacer"></span>${button('commit','确认入池',true)}</footer>
      </dialog>`);

    let context, origin, busy = false, pickerTimer, serial = 0;
    const message = (text='', error=false) => {
      if (context?.global) return context.notice(text,error);
      $('message').textContent = text;
      $('message').className = error ? 'yp-notice yp-error' : 'yp-notice';
      $('message').hidden = !text;
    };
    function lock(value) {
      busy = value;
      $('fields').disabled = value || !context?.data;
      for (const id of ['refresh','close','cancel','commit','back','use']) $(id).disabled = value;
      if (context?.global) {
        context.lock(value);
        $('commit').disabled = value || !context.preview?.items.length;
        $('use').disabled = value || !context.selected.size;
      } else if (!value && context?.data) buttons();
    }
    function buttons() {
      const c = context, p = c.data.pool;
      $('toggle').disabled = !p.enabled && (c.dirty || !p.times.length || !c.data.cover_ready);
      $('toggle').textContent = p.enabled ? '暂停计划' : '启用计划';
      $('save').disabled = !c.dirty;
      $('remove').disabled = !c.checked.size;
      $('remove').textContent = c.checked.size ? '移除选中项（' + c.checked.size + '）' : '移除选中项';
      $('commit').disabled = !c.preview?.items.length;
      $('use').disabled = !c.selected.size;
    }
    const read = async (reset=false, notice='') => {
      const c = context;
      lock(true); message('正在读取素材池…');
      try {
        const result = await api(c.url + '?' + new URLSearchParams({state:c.tab, page:c.page}));
        if (context !== c) return;
        if (result.channel_id !== c.channel.channel_id || !result.pool) throw new Error('频道身份已变化，请关闭后刷新列表');
        c.data = result;
        $('fields').hidden = false;
        if (!result.items.length && c.page > 1) { c.page--; return read(reset,notice); }
        if (reset) {
          $('times').value = result.pool.times.join(', ');
          $('production').options[0].textContent = '跟随频道 · ' + (result.channel_production ? '评论引导水印' : '原片');
          $('production').value = result.pool.production_template ?? 'channel';
          c.dirty = false;
        }
        render();
        updated(result.channel_id,result.pool);
        message(notice);
      } catch (err) {
        c.data = null;
        message(err.message + ' 请刷新素材池。', true);
      } finally { if (context === c) lock(false); }
    };
    const post = (action, extra) => api(context.url + '/' + action, {method:'POST', body:JSON.stringify({
      expected_version:context.data?.pool.version,channel_id:context.channel?.channel_id,...extra})});
    async function change(action, extra, notice) {
      if (busy) return;
      lock(true);
      try {
        await post(action, extra);
        context.checked.clear();
        await read(action === 'settings',notice);
      } catch (error) { message(error.message,true); }
      finally { lock(false); }
    }
    function row(r, index) {
      const pending = context.tab === 'pending', number = (context.page-1)*50 + index + 1;
      const facts = [r.material_id && 'ID ' + r.material_id, r.language, r.owner_name && '入池人 ' + r.owner_name,
        r.published_at ? '已公开 ' + time(r.published_at) : r.publish_at ? '预约 ' + time(r.publish_at) :
        r.slot ? '时点 ' + time(r.slot) : ''].filter(Boolean);
      const jump = r.task_id ? `<a href="/youtube-publish.html?task_id=${encodeURIComponent(r.task_id)}" target="_blank" rel="noopener">${r.label === '待审核封面' ? '审核封面' : '查看任务'} ↗</a>` : '';
      const watch = /^[A-Za-z0-9_-]{11}$/.test(r.video_id || '') ? `<a href="https://www.youtube.com/watch?v=${esc(r.video_id)}" target="_blank" rel="noopener">观看视频 ↗</a>` : '';
      return `<article class="yp-item">
        ${pending ? `<label><input type="checkbox" data-check="${r.id}" ${context.checked.has(r.id)?'checked':''}> ${number}</label>` : ''}
        <div class="yp-grow"><strong>${esc(r.name || '发布时点')}</strong><small>${esc(facts.join(' · '))}</small>
        ${r.reason || (pending && r.warning) ? `<span class="yp-warn">${esc(r.reason || r.warning)}</span>` : ''}</div>
        ${pending ? `<div class="yp-actions"><button class="btn btn-secondary btn-sm" data-up="${r.id}" ${number===1?'disabled':''}>上移</button>
        <button class="btn btn-secondary btn-sm" data-down="${r.id}" ${number===context.data.counts.pending?'disabled':''}>下移</button></div>` :
        `<div class="yp-links">${badge(r.label, context.tab==='published'?'green':context.tab==='failed'?'amber':'blue')}${jump}${watch}</div>`}
      </article>`;
    }
    function render() {
      const {data:d,tab,page} = context, p = d.pool, count = d.counts[tab];
      $('status').innerHTML = badge(p.enabled?'已启用':'已暂停', p.enabled?'green':'amber');
      $('next').textContent = '待发布 ' + p.pending + ' 条' + (p.next_at ? '  ·  下次时点 ' + fmt(p.next_at) : '');
      const reason = p.reason || (!d.cover_ready ? '请先在「编辑模板」中填写封面要求，保存后即可启用计划。' : '');
      $('reason').textContent = reason;
      $('reason').hidden = !reason;
      $('tabs').innerHTML = Object.entries(tabs).map(([key,name]) =>
        `<button data-tab="${key}" aria-pressed="${tab===key}">${name} <span>${d.counts[key]}</span></button>`).join('');
      $('admission').hidden = tab!=='pending';
      $('list').innerHTML = d.items.map(row).join('') || `<div class="yp-empty">${tab==='pending'?'暂无待发布素材，可从素材库选择或粘贴素材 ID。':'暂无记录'}</div>`;
      $('count').textContent = '共 ' + count + ' 条';
      $('prev').disabled = page===1;
      $('next-page').disabled = page*50>=count;
      $('page').textContent = page + ' / ' + Math.max(1,Math.ceil(count/50));
    }
    $('times').oninput = () => { context.dirty=true; buttons(); };
    $('production').onchange = $('times').oninput;
    $('save').onclick = () => {
      const times = $('times').value.split(/[,，\s]+/).filter(Boolean);
      if (!times.length || new Set(times).size !== times.length || times.some(t=>!/^([01]\d|2[0-3]):[0-5]\d$/.test(t))) {
        message('请填写有效且不重复的北京时间，例如 09:00, 18:00。',true); return;
      }
      void change('settings',{times:times.sort(),production_template:$('production').value},'发布设置已保存，已生成的任务保持原安排。');
    };
    $('toggle').onclick = () => context.data.pool.enabled ?
      change('pause',{},'已暂停，已生成任务请在任务页单独调整。') :
      change('enable',{},'计划已启用，将自动准备未来 24 小时的任务。');
    $('tabs').onclick = e => {
      const tab = e.target.closest('[data-tab]')?.dataset.tab;
      if (tab && !busy) { context.tab=tab;context.page=1;context.checked.clear();void read(); }
    };
    $('list').onchange = e => {
      const id = Number(e.target.dataset.check);
      if (id) { if (e.target.checked) context.checked.add(id); else context.checked.delete(id); buttons(); }
    };
    $('list').onclick = e => {
      const {up,down} = e.target.dataset;
      if (up || down) void change('move',{item_id:Number(up || down),direction:up?'up':'down'},'队列顺序已更新。');
    };
    $('remove').onclick = () => {
      if (context.checked.size && window.confirm('从待发布队列移除选中的 ' + context.checked.size + ' 条素材？'))
        void change('remove',{item_ids:[...context.checked]},'已移除选中的素材。');
    };
    $('prev').onclick = () => { context.page--; void read(); };
    $('next-page').onclick = () => { context.page++; void read(); };
    $('refresh').onclick = () => { context.checked.clear();void read(true); };
    $('paste').onclick = () => { $('entry').hidden = !$('entry').hidden; if (!$('entry').hidden) $('ids').focus(); };
    $('validate').onclick = () => preview($('ids').value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean));

    async function preview(ids) {
      if (busy) return;
      const picker = $('picker').open;
      const warn = text => { if (picker) $('picker-note').textContent = text; else message(text,true); };
      if (context.global && !ids.length) return warn('请选择或粘贴素材 ID。');
      if (!context.global && (!ids.length || ids.length > 200)) return warn('每次请选择或粘贴 1 至 200 个素材 ID。');
      lock(true);
      warn('正在校验 ' + ids.length + ' 条素材…');
      try {
        const result = {items:[], skipped:[], batches:[]}, unique = [...new Set(ids)];
        if (ids.length !== unique.length) result.skipped.push({material_id:'重复输入',reason:'合并 ' + (ids.length-unique.length) + ' 条'});
        for (let i=0; i<unique.length; i+=200) {
          const batch = await post('items/preview',{material_ids:unique.slice(i,i+200)});
          result.items.push(...batch.items);
          result.skipped.push(...batch.skipped);
          if (batch.items.length) result.batches.push({id:batch.preview_id,size:batch.items.length});
        }
        message();
        context.preview = result;
        context.fromPicker = picker;
        $('results').innerHTML = `<div class="yp-row"><strong>可入池 ${result.items.length} 条</strong><span>跳过 ${result.skipped.length} 条</span></div>
          ${result.skipped.length ? `<details open><summary>跳过原因</summary>${result.skipped.map(r =>
          `<p>${esc(r.material_id)} · ${esc(r.reason)}</p>`).join('')}</details>` : ''}
          <ol>${result.items.map(r=>`<li><strong>${esc(r.name)}</strong> · ${esc(r.material_id)}
          <small>${esc(r.language || '语种未知')} · 内容 ${esc(r.content_id)}</small>
          ${r.warning ? `<span class="yp-warn">${esc(r.warning)}</span>` : ''}</li>`).join('')}</ol>`;
        $('commit').textContent = '确认入池 ' + result.items.length + ' 条';
        $('import-error').textContent = '';
        if (picker) $('picker-note').textContent = pageNote;
        $('confirm').showModal();
      } catch (err) { warn(err.message); }
      finally { lock(false); }
    }
    $('cancel').onclick = () => $('confirm').close();
    $('commit').onclick = async () => {
      if (busy) return;
      const c = context, p = c.preview;
      lock(true);
      try {
        p.added ??= 0;
        while (p.batches.length) {
          const batch = p.batches[0];
          const saved = await post('items',{preview_id:batch.id});
          p.added += saved.replayed ? batch.size : (saved.accepted ?? batch.size);
          p.batches.shift();
        }
        $('confirm').close();
        if (c.fromPicker) { $('picker').close(); c.selected.clear(); }
        if (c.global) {
          await c.done(p.added,p.skipped.length+p.items.length-p.added);
          return;
        }
        if (!c.fromPicker) {
          $('ids').value = p.skipped.map(r=>r.material_id).join('\n');
          $('entry').hidden = !$('ids').value;
        }
        c.preview=null;c.checked.clear();c.page=1;
        await read(false,`已添加 ${p.items.length} 条素材，跳过 ${p.skipped.length} 条。`);
      } catch (err) { $('import-error').textContent = err.message + ' 已确认 ' + (p.added || 0) + ' 条，可在此重试剩余批次。'; }
      finally { lock(false); }
    };
    const safe = url => {
      try { const u = new URL(url); return u.protocol==='https:' && !u.username && !u.password ? esc(u.href) : ''; }
      catch { return ''; }
    };
    let filter = 'search', cursors = [''], nextBefore = '', pageNote = '';
    function selection() {
      const ids = context.selected;
      $('selected').textContent = '已选 ' + ids.size + (context.global ? ' 条' : ' / 200') + ' · 按勾选顺序入池';
      $('use').disabled = busy || !ids.size;
      $('clear').disabled = !ids.size;
      $('select-page').disabled = !$('library').querySelector('[data-pick]');
      $('library').querySelectorAll('[data-pick]').forEach(el => {
        el.checked = ids.has(el.dataset.pick);
        el.closest('article').classList.toggle('yp-chosen',el.checked);
      });
    }
    function card(m) {
      const url = safe(m.url), poster = safe(m.thumbnail_url), name = esc(m.name || '未命名素材');
      const id = esc(m.id), cid = m.content_id && m.content_id !== '0' ? esc(m.content_id) : '—';
      return `<article>
        <input type="checkbox" id="yp-pick-${id}" data-pick="${id}">
        <button type="button" class="yp-thumb" data-play="${url}" aria-label="预览 ${name}" ${url?'':'disabled'}>
          ${poster ? `<img loading="lazy" alt="" src="${poster}">` : ''}
          ${url ? '<span class="yp-play" aria-hidden="true"></span>' : '暂无预览'}
        </button>
        <label for="yp-pick-${id}">
          <span class="yp-info"><strong dir="auto">${name}</strong>
            <small>${[`素材 ID ${id}`,esc(m.language || '未设语种'),esc(m.duration),esc(m.uploader_name || '未知上传人')].filter(Boolean).join(' · ')}</small>
          </span>
          <span class="yp-identifiers"><span>剧 ID <bdi>${cid}</bdi></span><span>资源 ID <bdi>${esc(m.resource_id || '—')}</bdi></span></span>
        </label>
      </article>`;
    }
    function resetResults() {
      $('library').replaceChildren();
      $('library').scrollTop = 0;
      $('select-page').disabled = true;
      $('earlier').disabled = cursors.length === 1;
      $('later').disabled = true;
      $('pages').hidden = cursors.length === 1;
      $('number').textContent = '第 ' + cursors.length + ' 页';
      nextBefore = '';
      pageNote = '';
    }
    async function library(force=false, attempt=0) {
      const gen = ++serial;
      clearTimeout(pickerTimer);
      const value = $('search').value.trim();
      const q = new URLSearchParams({picker:'1',uploader_id:$('user').value});
      const ids = [...new Set(value.split(/[,，\s]+/).filter(Boolean))];
      if (filter === 'search') {
        if (ids.length && value !== ids[0] && ids.every(id=>/^\d+$/.test(id))) q.set('material_ids',ids.join(','));
        else q.set('search',value);
      } else if (value) q.set(filter,ids.join(','));
      if (cursors.length > 1) q.set('before',cursors[cursors.length-1]);
      if (force) q.set('refresh','1');
      if (!attempt) {
        resetResults();
        $('picker-note').textContent = '正在查询素材…';
      }
      try {
        const d = await api('/material-cards?' + q);
        if (gen!==serial || !$('picker').open) return;
        const users = [...(d.uploaders || [])], current = q.get('uploader_id');
        if (current && !users.some(u=>String(u.id)===current)) users.push({id:current,name:'用户 '+current});
        $('user').innerHTML = '<option value="">全部上传人</option>'+users.map(u=>`<option value="${esc(u.id)}">${esc(u.name)}</option>`).join('');
        $('user').value = current;
        const waiting = d.cache?.refreshing && attempt<36;
        const count = d.items.length;
        pageNote = d.message || d.cache?.error || (d.cache?.refreshing ?
          (waiting ? '正在更新素材…' : '素材仍在更新，请稍后刷新。') :
          (count ? `本页 ${count} 条素材` : d.next_before ? '本页无可显示素材，请翻到下一页。' : '未找到匹配的素材，请调整筛选条件。'));
        if (!busy) $('picker-note').textContent = pageNote;
        if (!attempt || !$('library').childElementCount || !waiting) {
          nextBefore = d.next_before || '';
          $('later').disabled = !nextBefore;
          $('pages').hidden = !nextBefore && cursors.length === 1;
          $('library').innerHTML = d.items.map(card).join('');
          selection();
        }
        if (waiting) pickerTimer = setTimeout(()=>library(false,attempt+1),d.items.length ? 2500 : 1100);
      } catch (err) { if (gen===serial) $('picker-note').textContent=err.message; }
    }
    function firstPage() {
      cursors = [''];
      void library();
    }
    function openPicker() {
      $('picker').showModal();
      $('search').focus();
      selection();
      firstPage();
    }
    $('choose').onclick = openPicker;
    $('back').onclick = () => $('picker').close();
    $('picker').onclose = () => { ++serial;clearTimeout(pickerTimer);$('library').replaceChildren(); };
    $('library').onchange = e => {
      const id = e.target.dataset.pick;
      if (!id) return;
      if (!e.target.checked) context.selected.delete(id);
      else if (context.global || context.selected.size<200) context.selected.add(id);
      else $('picker-note').textContent='一次最多选择 200 条素材。';
      selection();
    };
    $('library').addEventListener('error', e => { if (e.target.matches('img')) e.target.remove(); },true);
    $('library').onclick = e => {
      const play = e.target.closest('[data-play]');
      if (!play) {
        if (e.target.matches('article')) e.target.querySelector('[data-pick]').click();
        return;
      }
      $('watch-title').textContent = play.closest('article').querySelector('strong').textContent;
      $('play-error').hidden = true;
      $('player').src = play.dataset.play;
      $('watch').showModal();
      $('player').play().catch(()=>{ /* Native controls remain available. */ });
    };
    $('player').onerror = () => { $('play-error').hidden = false; };
    $('stop').onclick = () => $('watch').close();
    $('watch').onclose = () => { $('player').removeAttribute('src'); $('player').load(); };
    $('filter').onclick = e => {
      const mode = e.target.dataset.filter;
      if (!mode || mode === filter) return;
      filter = mode;
      for (const button of $('filter').children) button.setAttribute('aria-pressed',button.dataset.filter===mode);
      $('search').value = '';
      $('search').placeholder = mode === 'search' ? '搜索素材名称或 ID' : `输入${e.target.textContent}，多个用逗号或空格分隔`;
      $('search').setAttribute('aria-label',mode === 'search' ? '搜索素材' : e.target.textContent);
      $('search').focus();
      firstPage();
    };
    $('search').oninput = () => {
      ++serial;
      clearTimeout(pickerTimer);
      cursors = [''];
      resetResults();
      $('picker-note').textContent = '正在查询素材…';
      pickerTimer = setTimeout(firstPage,340);
    };
    $('search').onpaste = e => {
      const text = e.clipboardData?.getData('text');
      if (!text || !/[\r\n]/.test(text)) return;
      e.preventDefault();
      $('search').setRangeText(text.replace(/[\r\n]+/g,' '),$('search').selectionStart,$('search').selectionEnd,'end');
      $('search').oninput();
    };
    $('search').onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) firstPage(); };
    $('user').onchange = firstPage;
    $('earlier').onclick = () => { if (cursors.length>1) { cursors.pop(); void library(); } };
    $('later').onclick = () => { if (nextBefore) { cursors.push(nextBefore); void library(); } };
    $('reload').onclick = () => library(true);
    $('select-page').onclick = () => {
      for (const el of $('library').querySelectorAll('[data-pick]')) {
        if (context.global || context.selected.size<200) context.selected.add(el.dataset.pick);
      }
      selection();
    };
    $('clear').onclick = () => { context.selected.clear(); selection(); };
    $('use').onclick = () => preview([...context.selected]);
    for (const id of ['pool','picker','confirm']) $(id).oncancel = e => { if (busy) e.preventDefault(); };
    $('close').onclick = () => $('pool').close();
    $('pool').onclose = () => {
      origin?.focus();
      context = null;
    };
    function open(channel, target) {
      if (!channel || $('pool').open) return;
      origin = target;
      context = {channel,url:'/channels/'+encodeURIComponent(channel.id)+'/pool',tab:'pending',page:1,
        checked:new Set(),selected:new Set(),dirty:false};
      $('channel').textContent = (channel.name || '未命名频道') + ' · ' + channel.channel_id;
      $('fields').hidden = true;
      $('entry').hidden = true;
      $('ids').value = $('search').value = $('user').value = '';
      $('pool').showModal();
      read(true).finally(()=>{ $('fields').hidden = !context?.data; });
    }
    function globalImport(options,ids) {
      if (busy || $('picker').open || $('confirm').open) return;
      context = {...options,global:true,url:'/global-pool',selected:new Set()};
      if (ids) return preview(ids);
      openPicker();
    }
    return {open,summary,globalImport};
  };
})();
