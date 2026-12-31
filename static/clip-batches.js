(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const BASE = '/api/clip-batches';
  const api = (path, body) => request(BASE + path, body);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[c]);
  const badge = (text, tone = '') => `<span class="badge ${tone}">${esc(text)}</span>`;
  const note = text => text ? `<div class="error">${esc(text)}</div>` : '';
  const empty = (title, detail = '') => `<div class="empty"><strong>${esc(title)}</strong>${esc(detail)}</div>`;
  const link = id => '#task/' + encodeURIComponent(id);
  const urlFor = id => '/batches/' + encodeURIComponent(id);
  const catalogNames = {dramawave: 'DramaWave', moboreels: 'MoboReels', netshort: '麦芽 NetShort'};
  const boardNames = {trending:'趋势榜', recommended:'推荐榜', new:'新剧榜'};
  const rankBadges = ranks => Object.entries(ranks || {}).filter(([key])=>boardNames[key])
    .map(([key,pos])=>badge(boardNames[key]+' 第 '+pos+' 名','blue')).join(' ');
  const modeNames = {independent: '独立剪辑', variant: '裂变剪辑', mixed: '混合剪辑'};
  const styleNames = {story_recap:'剧情解说', dw_recut: '每日二剪', hook: '爆点引流（历史批次）', long: '连贯剧情', dw_romance: '亲密戏前置', dw_highlight: '剧情高光前置 · 开头 3–5 秒'};
  const styleName = t => t.style === 'story_recap' && t.voice_rate
    ? '剧情解说 · 旁白 ' + t.voice_rate + '× · 画面原速' : styleNames[t.style];
  const isHighlight = t => t?.style === 'dw_highlight';
  const social = t => t?.style === 'dw_romance' || isHighlight(t);
  const statuses = {
    running: ['制作中', 'blue'], pending: ['等待中', ''], ready: ['已完成', 'green'],
    partial: ['部分完成', 'amber'], failed: ['失败', 'red'], review: ['待审核', 'amber']
  };
  const receipts = {
    review: ['待审核', 'amber'], pending: ['入库处理中', 'blue'], stored: ['已入库', 'green'],
    rejected: ['自动复核未通过', 'amber'], unknown: ['回执待核对', 'amber'], failed: ['入库失败', 'red']
  };
  const state = {
    auth: null, options: null, view: '', batchId: '', items: [], batch: null, seq: 0,
    edit: null, order: null, preview: null, selected: new Set(), busy: false,
    pending: [], expanded: new Map(), optionsError: ''
  };

  async function request(path, body) {
    const write = body !== undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), path.startsWith(BASE + '/netshort/') ? 350000 : path === BASE + '/preview' ? 320000 : path === BASE + '/recut-preview' ? 160000 : 60000);
    try {
      const res = await fetch(path, {
        method: write ? 'POST' : 'GET', credentials: 'same-origin', cache: 'no-store',
        headers: write ? {'Content-Type': 'application/json'} : {Accept: 'application/json'},
        signal: controller.signal, body: write ? JSON.stringify(body) : undefined
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data) {
        const err = new Error(data?.message || data?.error || `请求未完成（HTTP ${res.status}）`);
        err.status = res.status;
        throw err;
      }
      return data;
    } catch (e) {
      if (e.name === 'AbortError') throw new Error('请求超时，请检查网络或稍后再试');
      throw e;
    } finally {
      clearTimeout(timer);
    }
  }

  function message(id, text) {
    $(id).textContent = text || '';
    $(id).hidden = !text;
  }
  let toastTimer;
  function toast(text) {
    message('toast', text);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => message('toast', ''), 3800);
  }
  function choices(list) {
    return list.map(([id, name]) => `<option value="${esc(id)}">${esc(name)}</option>`).join('');
  }
  function language(code) {
    return state.options?.languages.find(l => l.id === code)?.name || code || '语言未知';
  }
  function timeRange(t) {
    if (isHighlight(t) || t.style === 'story_recap') {
      if (t.min_seconds == null) return t.max_seconds == null ? '时长不限' : '最长 '+t.max_seconds+' 秒';
      if (t.max_seconds == null) return '最短 '+t.min_seconds+' 秒';
    }
    if (isHighlight(t) && t.min_seconds===t.max_seconds && t.min_seconds%60) return t.min_seconds+' 秒';
    if (t?.edit_mode === 'parent_v1') return '原片顺剪 · 跟随母片，最长 '+Math.floor(t.max_seconds/60)+' 分'+(t.max_seconds%60 ? (t.max_seconds%60)+' 秒':'钟');
    if ((social(t) || t?.style === "dw_recut") && t.min_seconds % 60 === 0 && t.max_seconds % 60 === 0) {
      return (t.min_seconds === t.max_seconds ? t.min_seconds / 60 : `${t.min_seconds/60}–${t.max_seconds/60}`) + ' 分钟';
    }
    return t.max_seconds == null ? `正文超过 ${t.min_seconds} 秒` : `${t.min_seconds}–${t.max_seconds} 秒`;
  }
  function rules(t, showTime = true) {
    if (!t) return '';
    const values = [
      '产品 ' + (t.product_name || t.product_id), '剧库 ' + catalogNames[t.catalog], t.free_only ? '仅免费集' : '全部可用集',
      styleName(t), modeNames[t.mode], showTime && timeRange(t), t.intake === 'review' ? '人工审核' : '自动入库'
    ];
    return '<div class="config">' + values.filter(Boolean).map(v => `<span>${esc(v)}</span>`).join('') + '</div>';
  }
  function status(b) {
    return b.unavailable ? badge('数据暂不可用', 'amber') : badge(...(statuses[b.status] || ['待核对', 'amber']));
  }
  function meter(done, total, extra) {
    return `<div class="stack"><div class="progress-label"><span>已剪辑 <strong>${esc(done)} / ${esc(total)}</strong></span>
      <span class="meta">${esc(extra)}</span></div><progress aria-label="剪辑进度" max="${Number(total) || 1}" value="${Number(done) || 0}"></progress></div>`;
  }
  function mediaUrl(url) {
    if (!url) return '';
    try {
      const u = new URL(url, location.origin);
      return u.protocol === 'https:' || u.origin === location.origin ? esc(u.href) : '';
    } catch (_) { return ''; }
  }

  function materialLimit(id) {
    const input = $(id);
    if (!input.value && !input.validity.badInput) return null;
    const n = input.valueAsNumber;
    if (!Number.isSafeInteger(n) || n < 1) throw new Error('单次剪辑素材上限请填写正整数，或留空不限制。');
    return n;
  }
  const limitBadge = t => t.max_materials ? badge('单次最多 '+t.max_materials+' 条','blue') : '';
  const library = {
    scope: '', favorites: false, attention: false, stars: new Set(), expanded: new Set(), page: 1,
    search: '', status: '', saved: '', taskScope: '', returnTo: ''
  };
  const pageSize = 25;
  const starIcon = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linejoin="round" stroke-width="1.8" aria-hidden="true"><path d="m12 2 3 6.4 7 1-5 5 1.1 7-6.1-3.3-6.1 3.3 1.1-7-5-5 7-1Z"/></svg>';
  const scheduled = t => !!(t.enabled && (t.daily || (t.recut?.scheduled ?? t.style === 'dw_recut')));
  const templateStyle = t => t.daily ? '原计划' : isHighlight(t) ? '剧情高光前置' : styleNames[t.style] || t.style;
  const autoRomance = t => t.recut?.source === 'romance_catalog';
  const intakeName = t => autoRomance(t) ? '自动复核' : t.intake === 'review' ? '人工审核' : '自动入库';
  const languageText = t => autoRomance(t) ?
    (t.languages?.length ? t.languages.map(language).join('、') : recapBindings(t.recut).length ? '按账号语言选剧' : '全部支持语言') : t.recut?.source === 'paid_top' ? '跟随频道语言' :
    t.languages?.length ? t.languages.map(language).join('、') : '全部语言';
  const templateTasks = id => '#tasks/' + encodeURIComponent(id);

  const needsAttention = t => t.enabled == null || t.execution?.attention || t.schedule_today?.due ||
    (scheduled(t) && !t.schedule_today?.next_at) || (!t.execution && t.latest?.error);

  function templateActions(t, button) {
    const latest = t.latest_id || t.latest?.batch;
    const recent = latest ? `<a href="${link(latest)}">最近批次</a>` : '';
    if (t.daily) return (recent || `<a href="${templateTasks(t.id)}">制作记录</a>`) + button('copy','另存为自动模板');
    if (autoRomance(t)) return t.can_edit ? button('edit','编辑') + button('copy','复制') + button('delete','删除') : recent;
    const copy = button('copy','复制');
    if (t.can_edit === false) return copy + recent;
    const remove = button('delete','删除');
    if (t.style === 'story_recap') return button('edit','编辑计划') + copy + remove +
      (t.enabled ? button('selectRecap','预览选剧','primary') : '');
    if (t.style === 'dw_recut') return button('edit','编辑计划') + copy + remove + recent;
    return button('edit','编辑') + copy + remove + (t.enabled ? button('order','发起剪辑','primary') : '');
  }

  function executionCells(t) {
    const run = t.execution, plan = t.schedule_today;
    const muted = text => `<span class="run-muted">${esc(text)}</span>`;
    const stamp = (at, hint='') => `<time datetime="${esc(at.replace(' ','T'))}+08:00" title="${esc(at)} 北京时间">
      ${esc(at.slice(0,10))}<small>${esc(at.slice(11))}${hint?' · '+hint:''}</small></time>`;
    const last = run?.at ? stamp(run.at) : muted(run?'时间未知':'暂无记录');
    const next = t.enabled == null ? badge('待核对','amber') : !t.enabled ? muted('已停用') :
      !scheduled(t) ? muted(autoRomance(t)?'定时关闭':'仅手动') : !plan?.next_at ? badge('待核对','amber') :
      stamp(plan.next_at,plan.due?'待调度':plan.retry?'重试':plan.estimated?'预计':'');
    let outcome = muted('未执行');
    if (run) {
      const tone = run.status==='failed' ? 'red' : run.attention ? 'amber' :
        run.status==='ready' ? 'green' : run.status==='review' ? 'amber' : 'blue';
      const description = [run.label,run.detail,run.stage].filter(Boolean).join(' · ');
      const content = badge(run.label,tone)+(run.detail?`<small>${esc(run.detail)}</small>`:'');
      outcome = run.batch ? `<a href="${link(run.batch)}" title="${esc(description)} · 查看该批次">${content}</a>` :
        `<div title="${esc(description)}">${content}</div>`;
    }
    return `<div class="run-cells">
      <div class="run-last" data-label="上次执行">${last}</div>
      <div class="run-result" data-label="执行结果">${outcome}</div>
      <div class="run-next ${plan?.due?'amber':''}" data-label="下次执行">${next}</div>
    </div>`;
  }

  function templateDetails(t, button) {
    if (autoRomance(t)) return `
      <dt>自动选剧</dt><dd>${recapBindings(t.recut).length?'按所选平台的账号语言选剧':'按模板语言选剧'}，7 天内去重</dd>
      <dt>制作目标</dt><dd>每次 ${esc(t.max_materials??t.recut.daily)} 条，每剧最多 ${esc(t.recut.copies??t.default_count??1)} 条</dd>
      <dt>剪辑规则</dt><dd>亲密动作前置 · ${esc(timeRange(t))} · 不用普通亲吻补量 · 成片复核通过后自动入库</dd>
      ${autoDetails(t,button)}`;
    if (t.style === 'dw_recut') return recutDetails(t);
    if (t.style === 'story_recap') return `
      <dt>自动选剧</dt><dd>${boardLabel(t)} · 每次 ${Math.min(t.recut.daily,t.max_materials??Infinity)} 部</dd>
      <dt>剪辑规则</dt><dd>${esc(styleName(t))} · 跟随剧集语言，按剧情选声 · ${esc(timeRange(t))} · 每剧 1 条</dd>
      ${autoDetails(t,button)}`;
    const byBoard=t.recut?.scheduled && t.recut.kind==='boards';
    const byId=t.recut?.scheduled && t.recut.source==='catalog' && !byBoard;
    return `${t.boards?.length ? `<dt>${byId?'手动发起默认榜单':'选剧'}</dt><dd>${esc(t.boards.map(k=>boardNames[k]).join('、'))} · 每剧 ${esc(t.board_count)} 条${byBoard?' · 定时每次最多 '+esc(t.recut.daily)+' 部':''}</dd>` : ''}
      <dt>制作数量</dt><dd>${t.daily ? '按当日推荐榜，每部剧 2–3 条' : isHighlight(t) ? `每剧默认 ${esc(t.default_count)} 条，发起时可逐剧指定 · ${t.distribution === 'each' ? '资源按语言分配' : '按资源总量分配'}` : social(t) ? `默认 ${esc(t.default_count)} 条，发起时可改时长和条数` : (t.distribution === 'each' ? '每种语言各做指定数量' : '按资源总量分配')}</dd>
      <dt>剪辑规则</dt><dd>${esc(styleName(t))} · ${esc(modeNames[t.mode])}${t.variants > 1 ? `（每套 ${esc(t.variants)} 版）` : ''} · ${esc(timeRange(t))}</dd>
      ${t.daily ? `<dt>独立计划</dt><dd>${esc(t.schedule)}</dd>` : autoDetails(t,button)}`;
  }

  function templateCard(t, index) {
    const button = (action, label, cls = '') =>
      `<button type="button" data-action="${action}" data-index="${index}" class="${cls}">${label}</button>`;
    const starred = library.stars.has(t.id), open = library.expanded.has(t.id);
    const readOnly = t.daily || t.can_edit === false;
    const active = t.enabled == null ? badge('待核对','amber') : readOnly ? badge(t.enabled?'已启用':'已停用', t.enabled?'green':'') :
      `<button type="button" role="switch" aria-checked="${t.enabled}" aria-label="${esc(t.name)} 启用状态"
        title="${t.enabled?'停用':'启用'}此模板" data-index="${index}" data-action="toggle">${t.enabled?'已启用':'已停用'}</button>`;
    const timed = scheduled(t);
    const when = timed ? (t.daily ? t.schedule : planSummary(t)).replace(/（北京(时间)?）$/,'') :
      t.enabled == null ? '' : (t.daily || t.style === 'dw_recut' || autoRomance(t) || !t.enabled) ? '定时关闭' : '手动发起';
    const duration = t.edit_mode === 'parent_v1' ? '跟随母片' : timeRange(t);
    const lang = languageText(t);
    const destinations = [...new Set(recapBindings(t.recut).map(x=>platformNames[x.channel]))].join('、');
    const shortId = t.id.replace(/^tpl_/,'').slice(0,8);
    const product = [t.product_name,t.product_id].filter(Boolean).join(' · ');
    return `<article class="card ${t.daily || t.style === 'dw_recut' ? 'daily' : ''}" data-index="${index}">
      <div class="template-grid">
        <div class="identity">
          <button type="button" class="star" data-star aria-pressed="${starred}" aria-label="${starred?'取消常用':'设为常用'} · ${esc(t.name)}" title="${starred?'取消常用':'设为常用并置顶'}">${starIcon}</button>
          <button type="button" class="disclosure" aria-controls="config-${index}" aria-expanded="${open}" title="${esc(t.name)} · ${open?'收起':'展开'}详情">
            <span class="template-name">${esc(t.name)}</span>
            <span class="template-meta"><span title="${esc(t.id)}">${t.daily?'原计划':'v'+esc(t.version)+' · #'+esc(shortId)}</span>
              ${readOnly ? badge('只读') : ''}${limitBadge(t)}<span class="compact-owner">${esc(t.owner)}</span></span>
          </button>
        </div>
        <div class="catalog-cell" data-catalog="${esc(t.catalog)}"><strong>${esc(catalogNames[t.catalog] || t.catalog)}</strong><small title="${esc(product)}"><span class="product-label">${esc(t.product_name || t.product_id)}</span><span class="compact-style">${esc(templateStyle(t))}</span></small></div>
        <div class="rule-cell"><span>${esc(templateStyle(t))}</span><small>${esc(duration)}</small></div>
        <div class="intake-cell"><span title="${esc(lang)}">${t.languages?.length>2 && t.recut?.source!=='paid_top' ? esc(language(t.languages[0]))+'等 '+t.languages.length+' 种' : esc(lang)}</span>
          <small>${intakeName(t)}${destinations ? ' · '+esc(destinations) : ''}</small></div>
        <div class="status-cell">${active}<small class="${timed?'blue':''}" title="${esc(timed ? (t.schedule_today?.next_at ? '下次 '+t.schedule_today.next_at+'（北京）' : when+'（北京）') : when)}">${esc(when)}</small></div>
        ${executionCells(t)}
        <div class="owner-cell"><span>${esc(t.owner || '—')}</span><small title="${esc(t.updated_at)}">${esc(t.updated_at?.slice(0,16) || '—')}</small></div>
        <footer>${templateActions(t,button)}</footer>
      </div>
      <div class="template-details" id="config-${index}" ${open?'':'hidden'}>
        <dl>
          <dt>入库产品</dt><dd>${esc(product)} · ${intakeName(t)}</dd>
          <dt>语言范围</dt><dd>${esc(lang)} · ${t.free_only?'仅免费集':'全部可用集'}</dd>
          ${templateDetails(t,button)}
          ${t.execution ? `<dt>执行结果</dt><dd>${[...new Set([t.execution.label,t.execution.detail,t.execution.stage].filter(Boolean))].map(esc).join(' · ')}</dd>` : ''}
        </dl>
        <div class="detail-meta"><span>模板 ID <code>${esc(t.id)}</code></span>
          <span>${[t.owner,t.updated_at].filter(Boolean).map(esc).join(' · ')}</span>
          <a href="${templateTasks(t.id)}">制作记录</a>
          ${t.execution?.batch && !t.daily && t.style!=='dw_recut' ? '<a href="'+link(t.execution.batch)+'">最近批次</a>' : ''}</div>
      </div></article>`;
  }

  function batchCard(b) {
    const progress = b.unavailable ? '进度 —' : b.total == null ? '目标待确认' :
      meter(b.finished, b.total, `入库 ${b.stored ?? '—'}`);
    const alerts = [['待审核', b.review], ['待核对', b.unknown], ['入库失败', b.intake_failed], ['复核跳过', b.rejected], ['剪辑失败', b.failed], ['缺口', b.shortage]];
    return `<a href="${link(b.id)}" class="batch">
      <div class="stack"><h3>${esc(b.name)}</h3><small>${[b.created_at, b.owner].filter(Boolean).map(esc).join(' · ')}</small></div>
      ${progress}<div class="stack"><div class="tags">${status(b)}${b.daily ? badge('每日自动') : ''}</div>
      <small>${esc(b.stage)}${b.automation?.stage ? " · "+esc(b.automation.stage) : ""}</small>${alerts.some(([,n])=>n) ? `<small class="amber">${alerts.filter(([,n])=>n).map(([s,n])=>s+' '+esc(n)).join(' · ')}</small>` : ''}</div>
      <span class="blue">查看详情 ›</span></a>`;
  }

  function matches(query, fields) {
    return !query || fields.some(v => String(v ?? '').toLowerCase().includes(query));
  }
  function filterOptions(id, title, key, label) {
    const select = $(id), value = select.value;
    const values = new Map(state.items.filter(t=>key(t)).map(t=>[String(key(t)), label(t)]));
    select.innerHTML = choices([['', title], ...[...values].sort((a,b)=>a[1].localeCompare(b[1],'zh-CN'))]);
    select.value = values.has(value) ? value : '';
  }

  function prepareLibrary() {
    filterOptions('styleFilter','全部类型', t=>t.daily?'daily':t.style, templateStyle);
    filterOptions('productFilter','全部产品', t=>t.product_id, t=>(t.product_name || '产品')+' · '+t.product_id);
    filterOptions('ownerFilter','全部创建人', t=>t.owner, t=>t.owner);
    const catalogs = Object.keys(catalogNames).filter(k=>state.items.some(t=>t.catalog===k));
    if (!catalogs.includes(library.scope)) library.scope = '';
    $('catalogs').innerHTML = ['',...catalogs].map(key=>`<button type="button" data-scope="${key}">
      ${catalogNames[key] || '全部'} <span>${key?state.items.filter(t=>t.catalog===key).length:state.items.length}</span></button>`).join('');
  }

  function templateMatches(t, terms) {
    if (library.attention && !needsAttention(t)) return false;
    if ((library.scope && library.scope!==t.catalog) || (library.favorites && !library.stars.has(t.id))) return false;
    if ($('styleFilter').value && $('styleFilter').value!==(t.daily?'daily':t.style)) return false;
    if ($('productFilter').value && $('productFilter').value!==String(t.product_id)) return false;
    if ($('ownerFilter').value && $('ownerFilter').value!==t.owner) return false;
    switch ($('filter').value) {
      case 'on': if (!t.enabled) return false; break;
      case 'off': if (t.enabled!==false) return false; break;
      case 'daily': if (!scheduled(t)) return false; break;
      case 'manual': if (!t.enabled || scheduled(t) || t.daily || autoRomance(t) || t.style==='dw_recut') return false; break;
      case 'readonly': if (!t.daily && t.can_edit!==false) return false; break;
      case 'edit': if (t.daily || t.can_edit===false) return false; break;
    }
    if (!terms.length) return true;
    const fields = [t.name, t.owner, t.id, t.id.replace(/^tpl_/,'#'), 'v'+t.version, t.product_name, t.product_id, t.updated_at, catalogNames[t.catalog],
      templateStyle(t), styleName(t), modeNames[t.mode], languageText(t), intakeName(t), (t.languages||[]).join(' '),
      t.free_only?'仅免费集':'全部可用集', (t.boards||[]).map(k=>boardNames[k]).join(' '), recapDestination(t),
      t.daily?t.schedule:planSummary(t), t.execution?.label, t.execution?.detail].join(' ').toLowerCase();
    return terms.every(term=>fields.includes(term));
  }

  function showTemplates() {
    const terms = $('search').value.toLowerCase().split(/\s+/).filter(Boolean);
    const filters = ['filter','styleFilter','productFilter','ownerFilter'].filter(id=>$(id).value);
    $('toggleFilters').textContent = filters.length ? '筛选 '+filters.length : '筛选';
    $('resetFilters').hidden = !terms.length && !filters.length && !library.scope && !library.favorites && !library.attention;
    $('attentionOnly').querySelector('span').textContent = state.items.filter(needsAttention).length;
    $('attentionOnly').setAttribute('aria-pressed', String(library.attention));
    const sort = $('templateSort').value;
    // Keep the API index for actions, including after filters, sorting and pagination.
    const selected = state.items.map((t,index)=>({t,index})).filter(({t})=>templateMatches(t,terms));
    selected.sort(({t:a},{t:b})=>{
      const pin = Number(library.stars.has(b.id))-Number(library.stars.has(a.id));
      const by = sort==='lastRun' ? (b.execution?.at || '').localeCompare(a.execution?.at || '') :
        sort==='nextRun' ? (a.schedule_today?.next_at || '9999').localeCompare(b.schedule_today?.next_at || '9999') :
        sort==='updated' ? 0 : String(a[sort]??'').localeCompare(String(b[sort]??''),'zh-CN',{numeric:true});
      return pin || by || (b.updated_at || '').localeCompare(a.updated_at || '');
    });
    for (const b of $('catalogs').children) b.setAttribute('aria-pressed',String(b.dataset.scope===library.scope));
    $('favorites').setAttribute('aria-pressed', String(library.favorites));
    $('favorites').querySelector('span').textContent = state.items.filter(t=>library.stars.has(t.id)).length;
    const count = selected.length, pages = Math.max(1,Math.ceil(count/pageSize));
    const savedIndex = library.saved ? selected.findIndex(({t})=>t.id===library.saved) : -1;
    const saved = library.saved && state.items.find(t=>t.id===library.saved);
    $('savedOutside').hidden = !saved || savedIndex>=0;
    if (saved && savedIndex<0) $('savedOutside').querySelector('span').textContent = '「'+saved.name+'」已保存，当前筛选未包含此模板。';
    const focusIndex = library.returnTo ? selected.findIndex(({t})=>t.id===library.returnTo) : savedIndex;
    library.returnTo = '';
    if (focusIndex>=0) library.page = Math.floor(focusIndex/pageSize)+1;
    library.page = Math.max(1, Math.min(library.page,pages));
    const start = (library.page-1)*pageSize;
    $('resultCount').textContent = count===state.items.length ? `共 ${count} 个模板` : `${count} / ${state.items.length} 个模板`;
    $('templatePages').hidden = pages<=1;
    $('templatePages').querySelector('span').textContent = `第 ${library.page} / ${pages} 页`;
    $('prevPage').disabled = library.page===1;
    $('nextPage').disabled = library.page===pages;
    if (!count) {
      $('entries').innerHTML = !state.items.length ? empty('还没有剪辑模板','新建模板，保存后即可发起剪辑。') :
        library.favorites && !state.items.some(t=>library.stars.has(t.id)) ? empty('还没有常用模板','点击模板名称左侧的星标，即可置顶常用模板。') :
        empty('没有符合条件的模板','请调整关键词，或重置筛选。');
      return;
    }
    $('entries').innerHTML = `<div class="template-grid library-head" aria-hidden="true">
      <span>模板名称</span><span>剧库 / 产品</span><span>类型 / 时长</span><span>语言 / 入库</span>
      <span>状态 / 执行</span><span>上次执行</span><span>执行结果</span><span>下次执行</span><span>创建人 / 更新</span><span>操作</span></div>` +
      selected.slice(start,start+pageSize).map(({t,index})=>templateCard(t,index)).join('');
    if (focusIndex>=0) {
      const row = $('entries').querySelector(`article[data-index="${selected[focusIndex].index}"]`);
      if (savedIndex>=0) row.classList.add('saved');
      row.scrollIntoView({block:'nearest'});
      library.saved = '';
    }
  }

  function showList() {
    if (state.view==='templates') return showTemplates();
    const filter = $('filter').value, word = $('search').value.trim().toLowerCase();
    const scoped = library.taskScope;
    const entries = state.items.filter(b=>(!scoped || (b.template?.id || b.template_id)===scoped));
    $('taskScope').hidden = !scoped;
    if (scoped) $('taskScope').querySelector('span').textContent = ['制作记录',entries[0]?.name,scoped.replace(/^tpl_/,'#').slice(0,9)].filter(Boolean).join(' · ');
    const visible = entries.filter(b=>(!filter || (filter==='daily' ? b.daily || b.template?.recut : b.status===filter)) &&
      matches(word,[b.name, b.owner, b.id, b.product_name, b.created_at]));
    $('resultCount').textContent = `共 ${visible.length} 个批次`;
    $('entries').innerHTML = visible.map(batchCard).join('') || (filter || word ? empty('没有符合条件的结果', '换个关键词或筛选条件试试。')
      : scoped ? empty('该模板暂无制作记录') : empty('还没有制作任务', '选择一个剪辑任务模板，填入 ID 和制作条数。'));
  }

  function batchSummary(b) {
    const stats = [
      ['目标条数', b.total], ['已剪辑', b.finished, 'blue'], ['独立剪法', b.scripts],
      ['已入库', b.stored, 'green'], ['待审核', b.review], ['入库处理中', b.pending_intake],
      ['回执待核对', b.unknown, 'amber'], ['入库失败', b.intake_failed, 'red'],
      ['剪辑失败', b.failed, 'red'], ['缺口', b.shortage, 'amber']
    ];
    return `<section class="summary">
      <div class="bar"><h2>${esc(b.name)}</h2>${b.daily ? badge('每日自动 · 只读') : ''}${status(b)}</div>
      ${cutProgress(b)}
      <div>${rules(b.template)}<div class="meta">${[b.created_at, b.owner, '批次 '+b.id].filter(Boolean).map(esc).join(' · ')}</div></div>
      ${b.template?.boards?.length ? '<div class="meta">按榜单选剧 · '+esc(b.template.boards.map(k=>boardNames[k]).join('、'))+'</div>' : ''}
      <div class="stats">${stats.map(([label,n,tone]) => `<div class="stat"><small>${label}</small><strong class="${n && tone || ''}">${b.unavailable ? '—' : esc(n ?? '—')}</strong></div>`).join('')}</div>
      <p>${esc(b.stage)}</p>
      ${b.daily && !b.unavailable && (b.rejected || b.no_video) ? `<small>退回 ${esc(b.rejected)} 个候选版本，另有 ${esc(b.no_video)} 个版本缺少片源。按版本统计，不计入剪辑失败。</small>` : ''}
      ${b.unknown ? '<small class="amber">回执待核对的成片将核实原入库结果，避免重复上传。</small>' : ''}
      ${note(b.error)}
    </section>`;
  }
  function outputHtml(o, i, k, scriptNumber) {
    const canReview = !state.batch.daily && o.intake === 'review';
    const preview = mediaUrl(o.url), download = mediaUrl(o.download_url);
    const check = canReview ? `<input type="checkbox" data-check="${esc(o.id)}" ${state.selected.has(o.id) ? 'checked' : ''}>` : '';
    const stateText = o.status === 'ready' ? badge('已剪辑', 'green') : o.status === 'failed' ? badge('剪辑失败', 'red') : badge('制作中', 'blue');
    return `<div class="output">
      <div class="stack"><label class="${canReview ? 'check' : ''}">${check}成片 ${k+1}</label>
      <small>剪法 ${scriptNumber}${o.duration_ms > 0 ? ' · ' + Math.round(o.duration_ms / 1000) + ' 秒' : ''}</small>
      ${o.narrator ? '<small>旁白 · '+esc(language(o.language))+' · '+(o.narrator==='female'?'女声':'男声')+'</small>' : ''}</div>
      <div class="stack"><div class="tags">${stateText}</div>${note(o.error)}</div>
      <div class="stack"><div class="tags">${receipts[o.intake] ? badge(...receipts[o.intake]) : '—'}</div>
        ${o.material_id ? `<small>素材 ID ${esc(o.material_id)}</small>` : ''}${note(o.intake_error)}</div>
      <div class="actions">
        ${state.batch.template?.catalog==='netshort' && o.intake==='stored' ? `<button type="button" class="primary" data-ns="${i},${k}">社媒准备</button>` : ''}
        ${preview ? `<button type="button" data-play="${i},${k}">预览</button>` : ''}
        ${download ? `<a href="${download}" download target="_blank" rel="noopener noreferrer" class="button">下载</a>` : ''}
        ${!state.batch.daily && o.intake === 'failed' ? `<button type="button" data-retry-output="${i},${k}">重试入库</button>` : ''}
      </div>
      ${o.segments ? `<details class="output-info" data-key="o:${esc(o.id)}" ${state.expanded.get('o:'+o.id) ? 'open' : ''}><summary>来源片段</summary><p>${esc(o.segments)}</p></details>` : ''}
    </div>`;
  }
  function targetHtml(t, i) {
    const outputs = t.outputs || [];
    const scripts = new Map([...new Set(outputs.map(o=>o.script))].map((key, n)=>[key,n+1]));
    const resource = t.input_id && t.input_id !== t.content_id ? ' · 资源 ID ' + esc(t.input_id) : '';
    const open = state.expanded.get('t:'+t.id) ?? state.batch.targets.length === 1;
    const alerts = outputs.filter(o => o.intake === 'review').length;
    return `<details class="target" data-key="t:${esc(t.id)}" ${open ? 'open' : ''}>
      <summary>
        <div class="stack"><strong>${esc(t.title || t.content_id)}</strong>
        ${t.ranks ? '<div class="tags">'+rankBadges(t.ranks)+'</div>' : ''}
        <small>${esc(language(t.language))} · 剧 ID ${esc(t.content_id || '—')}${resource}</small></div>
        ${meter(t.finished, t.count, t.progress == null ? '' : `阶段进度约 ${t.progress}%`)}
        <div class="stack"><span>${esc(t.stage)}</span>
          ${alerts ? `<small class="amber">待审核 ${alerts} 条</small>` : ''}${note(t.error)}</div>
      </summary>
      <section class="target-body">
        ${!state.batch.daily && t.can_retry ? `<div class="bar"><button type="button" data-retry-target="${i}">重试该剧失败项</button></div>` : ''}
        ${outputs.map((o,k)=>outputHtml(o,i,k,scripts.get(o.script))).join('') || '<small>暂无成片结果</small>'}
      </section>
    </details>`;
  }
  function visibleTargets() {
    const word = $('targetSearch').value.trim().toLowerCase(), filter = $('targetFilter').value;
    return state.batch.targets.map((t, i) => ({t, i})).filter(({t}) => {
      const outputs = t.outputs || [];
      if (!matches(word, [t.title, t.content_id, t.input_id, t.language, language(t.language), ...outputs.map(o=>o.material_id)])) return false;
      if (filter === 'review') return outputs.some(o=>o.intake==='review');
      if (filter === 'error') return t.error || t.can_retry || outputs.some(o=>o.status==='failed' || ['failed','unknown'].includes(o.intake));
      return filter !== 'finished' || t.finished;
    });
  }
  function reviewable() {
    return visibleTargets().flatMap(({t})=>(t.outputs || []).filter(o=>o.intake==='review').map(o=>o.id));
  }
  function showChecks() {
    const ids = reviewable();
    const count = ids.filter(id => state.selected.has(id)).length;
    $('reviewBar').hidden = !!state.batch.daily || !ids.length;
    $('checkAll').checked = !!ids.length && count === ids.length;
    $('checkAll').indeterminate = !!count && count < ids.length;
    $('approve').textContent = `确认入库（${count}）`;
    $('approve').disabled = state.busy || !count;
    document.querySelectorAll('#targets [data-check]').forEach(input => {
      input.checked = state.selected.has(input.dataset.check);
    });
  }

  function showTargets() {
    if (!state.batch) return;
    const list = visibleTargets();
    $('targetControls').hidden = !state.batch.targets.length;
    $('targetCount').textContent = `共 ${list.length} 个剧目版本`;
    $('targets').innerHTML = list.map(({t,i})=>targetHtml(t,i)).join('') ||
      empty(state.batch.unavailable ? '任务明细暂不可用' : state.batch.targets.length ? '没有匹配的剧目' : '暂无剧目明细');
    $('expand').disabled = !list.length;
    $('expand').textContent = document.querySelector('.target:not([open])') ? '全部展开' : '全部收起';
    showChecks();
  }
  function showBatch(b) {
    state.batch = b;
    b.targets ||= [];
    $('summary').innerHTML = batchSummary(b);
    showTargets();
  }

  async function loadData() {
    state.loading = true;
    const seq = ++state.seq, templates = state.view === 'templates';
    const path = templates ? '/templates' : state.batchId ? urlFor(state.batchId) : '/batches';
    try {
      const data = await api(path);
      if (seq !== state.seq) return;
      if (state.batchId) showBatch(data);
      else {
        state.items = data.items || [];
        if (templates) prepareLibrary();
        showList();
      }
      const time = new Date().toLocaleTimeString('zh-CN', {hour12:false, timeZone:'Asia/Shanghai'});
      $('updated').textContent = templates ? `北京时间 · 每分钟刷新 · ${time} 更新` : `每 5 秒刷新 · ${time} 更新`;
      message('notice', data.warning || (templates && state.optionsError));
    } catch (err) {
      if (seq !== state.seq) return;
      if (err.status === 401 || err.status === 403) {
        $('workspace').hidden = true;
        message('gate', err.status === 401 ? '登录已失效，请刷新后重新登录。' : err.message);
        return;
      }
      message('notice', '刷新失败，' + err.message);
      if (!state.batch && !state.items.length) $(state.batchId ? 'summary' : 'entries').innerHTML = empty('未取得数据', '请稍后刷新。');
    } finally {
      if (seq === state.seq) state.loading = false;
    }
  }
  function activeKey() { return state.view === 'templates' ? 'clipTemplates' : 'clipBatches'; }
  function route() {
    const hash = location.hash.slice(1);
    const isTemplates = !hash || hash === 'templates';
    if (state.view === 'templates') {
      library.search = $('search').value;
      library.status = $('filter').value;
      library.returnTo = hash.startsWith('tasks/') ? hash.slice(6) : '';
    }
    const back = document.querySelector('#detail .back');
    back.href = hash.startsWith('task/') && library.taskScope ? templateTasks(library.taskScope) : '#tasks';
    library.taskScope = hash.startsWith('tasks/') ? hash.slice(6) : '';
    library.saved = '';
    state.view = isTemplates ? 'templates' : 'tasks';
    state.batchId = hash.startsWith('task/') ? decodeURIComponent(hash.slice(5)) : '';
    state.items = [];
    state.batch = null;
    state.expanded.clear();
    state.selected.clear();
    $('toggleNav').setAttribute('aria-expanded','false');
    $('quickNav').classList.remove('open');
    window.QuickNav.setActive('#quickNav', activeKey());
    $('templatesTab').removeAttribute('aria-current');
    $('tasksTab').removeAttribute('aria-current');
    $(state.view+'Tab').setAttribute('aria-current','page');
    $('targetSearch').value = $('targetFilter').value = '';
    $('search').value = isTemplates ? library.search : '';
    $('search').placeholder = isTemplates ? '搜模板、ID、语言' : '搜索批次、模板名、日期或创建人';
    $('search').title = isTemplates ? '可用空格分隔多个关键词，如「英语 高光」' : '';
    $('filter').innerHTML = choices([['', '全部状态'], ...(isTemplates ?
      [['on','已启用'], ['off','已停用'], ['daily','定时中'], ['manual','手动发起'], ['edit','可编辑'], ['readonly','只读']] :
      [['daily','每日自动'], ...Object.entries(statuses).map(([k,v])=>[k,v[0]])])]);
    if (isTemplates) $('filter').value = library.status;
    $('list').classList.toggle('library',isTemplates);
    $('libraryHeader').hidden = $('libraryFilters').hidden = $('templateSort').hidden = !isTemplates;
    $('templatePages').hidden = $('taskScope').hidden = $('savedOutside').hidden = $('resetFilters').hidden = true;
    $('entries').className = isTemplates ? 'templates' : 'batches';
    $('resultCount').textContent = '';
    $('live').hidden = false;
    $('attentionOnly').hidden = !isTemplates;
    $('updated').textContent = '正在读取…';
    $('create').hidden = $('newRecap').hidden = $('createRecut').hidden = !isTemplates;
    $('returnTemplates').hidden = isTemplates;
    $('list').hidden = !!state.batchId;
    $('detail').hidden = !state.batchId;
    $('targetControls').hidden = true;
    $('targets').replaceChildren();
    $(state.batchId ? 'summary' : 'entries').innerHTML = empty('正在读取…');
    message('notice','');
    window.scrollTo(0,0);
    loadData();
  }

  function refreshMode(useDefault = true) {
    const independent = $('mode').value === 'independent';
    $('variants').disabled = independent;
    $('variants').min = 1;
    if (independent) $('variants').value = 1;
    else if (useDefault) $('variants').value = $('mode').value === 'variant' ? 5 : 2;
    $('modeHint').textContent = independent ? '每条使用不同选段。可用剪法不足时显示缺口。' :
      '同一剪法可生成多个画面版本。制作条数为最终成片数，包含所有版本。';
  }
  function duration(t) {
    const longer = $('style').value === 'long';
    const highlight = $('style').value === 'dw_highlight';
    const isSocial = social({style: $('style').value});
    $('countField').hidden = !isSocial;
    $('defaultCount').disabled = !isSocial;
    $('defaultCount').value = t?.default_count ?? (highlight ? 1 : 5);
    const romance = $('style').value === 'dw_romance';
    $('mode').disabled = romance;
    if (romance) {
      $('mode').value = 'independent';
      $('intake').value = 'review';
      if (!t && !$('languages').querySelector('[aria-pressed=true]')) {
        $('languages').querySelectorAll('[data-lang]').forEach(b =>
          b.setAttribute('aria-pressed', String(b.dataset.lang === 'en')));
        languageHint();
      }
      refreshMode();
    }
    $('highlightDuration').hidden = !highlight;
    for (const key of ['minSeconds','maxSeconds']) {
      const input=$(key);
      input.min = highlight ? 1 : longer ? 600 : 60;
      input.required = !highlight;
      input.placeholder = highlight ? '不限' : '';
      if (highlight) input.removeAttribute('max');
      else input.max = longer ? 1200 : 1800;
    }
    $('minSeconds').value = t?.min_seconds ?? (highlight ? '' : 600);
    $('maxSeconds').value = t?.max_seconds ?? (highlight ? '' : longer ? 1200 : 1800);
  }
  function optionalSeconds(minField,maxField) {
    const values = [minField,maxField].map(key => {
      const el=$(key);
      if (el.validity.badInput || (el.value && (!Number.isSafeInteger(el.valueAsNumber) || el.valueAsNumber < 1)))
        throw new Error('请填写正整数秒数，或留空不限。');
      return el.value ? el.valueAsNumber : null;
    });
    const [min_seconds,max_seconds]=values;
    if (min_seconds!=null && max_seconds!=null && min_seconds>max_seconds)
      throw new Error('最短时长不能超过最长时长。');
    return {min_seconds,max_seconds};
  }
  function languageHint() {
    const count = $('languages').querySelectorAll('[aria-pressed=true]').length;
    $('languageHint').textContent = count ? `已选 ${count} 种语言` : '未指定语言，将匹配所有可用语言。';
  }
  function chartPicker(el, template) {
    const order = el.id === 'orderBoards';
    const selected = template?.boards || [];
    el.innerHTML = `<div class="row" data-switch><strong>${order?'本次选剧':'选剧方式'}</strong>
        <div role="group" class="languages" aria-label="选剧方式">
          <button type="button" data-source="manual">手动填 ID</button>
          <button type="button" data-source="boards">按榜单选剧</button>
        </div></div>
      <div class="stack" data-settings>
        <div class="row" role="group" aria-label="麦芽官网榜单，可多选">
          ${Object.entries(boardNames).map(([key,name])=>`<label class="check"><input type="checkbox"
            value="${key}" ${selected.includes(key)?'checked':''}>${name}</label>`).join('')}
          <label class="chart-quantity">每剧制作<input type="number" step="1" min="1" value="${esc(template?.board_count || 1)}">条</label>
        </div>
        <small>按英文榜单选剧，跨榜去重后按剧目编号匹配目标语言。${order?'预览后可逐剧调整。':'<span data-priority hidden>定时优先选本模板近 7 天未制作的剧。</span>手动发起可临时改选。'}</small>
      </div>`;
    const choose = useBoards => {
      el.querySelector('[data-settings]').hidden = !useBoards;
      el.querySelector('input[type=number]').disabled = !useBoards;
      for (const b of el.querySelectorAll('[data-source]'))
        b.setAttribute('aria-pressed', String((b.dataset.source==='boards')===useBoards));
      if (!order) message('editorError','');
      if (order) {
        $('orderCount').parentElement.hidden = useBoards;
        $('kind').parentElement.hidden = $('rows').parentElement.hidden = useBoards;
        resetPreview();
      }
    };
    for (const b of el.querySelectorAll('[data-source]')) b.onclick=()=>choose(b.dataset.source==='boards');
    if (order) el.oninput=resetPreview;
    else el.oninput=()=>choose(true);
    choose(selected.length > 0);
  }
  function chartValues(el) {
    if (el.hidden && el.id==='orderBoards') return null;
    if (el.querySelector('[data-settings]').hidden) return null;
    const boards = Array.from(el.querySelectorAll('input:checked'),x=>x.value);
    const count = el.querySelector('input[type=number]').valueAsNumber;
    const error=!boards.length ? '请至少选择一个麦芽官网榜单。' :
      !Number.isSafeInteger(count) || count<1 ? '每剧制作条数应为正整数。' : '';
    // A scheduled ID list may retain valid manual defaults, but never requires them.
    if (error && el.hidden) return null;
    if (error) throw new Error(error);
    return {boards,board_count:count};
  }
  function chartSummary(info) {
    if (!info) return '';
    const lines = info.snapshots.map(s=>{
      const date = s.updated ? new Date(s.updated).toLocaleString('zh-CN',{hour12:false}) : '';
      const source = s.updated ? `${s.matched}/${s.total} 部在架 · ${s.error?'沿用 ':''}${date}` : '暂无可用快照';
      return `<small>${esc(boardNames[s.board])}　${esc(source)}${s.error?' · '+esc(s.error):''}</small>`;
    }).join('');
    return `<div class="stack chart-stats"><strong>合并后 ${esc(info.unique)} 部在架 · 去重 ${esc(info.duplicates)} 次 · 跳过未入库或下架 ${esc(info.unavailable)} 项</strong>${lines}</div>`;
  }
  function selectHighlightProduct() {
    const products=state.options.products;
    const current=products.find(p=>p.id===Number($('product').value));
    const catalog=$('catalog').value;
    if(current?.catalog===catalog) return;
    const matches=products.filter(p=>p.catalog===catalog);
    $('product').value = matches.length===1 ? matches[0].id : '';
  }
  function syncProductOptions() {
    const highlight = $('style').value === 'dw_highlight';
    const romance = $('style').value === 'dw_romance';
    const products = state.options.products;
    $('highlightProductHint').hidden = !highlight;
    $('romanceProductHint').hidden = !romance;
    if (romance || highlight) {
      const current = products.find(p => p.id === Number($('product').value));
      if (current) $('catalog').value = current.catalog;
      else if (products.length === 1) {
        $('product').value = products[0].id;
        $('catalog').value = products[0].catalog;
      }
      if (romance) $('intake').value = 'review';
    }
    const ns = $('product').value === '3731';
    $('catalog').disabled = romance || (ns && !highlight);
    for (const opt of $('catalog').options) {
      opt.disabled = highlight ? !products.some(p => p.catalog===opt.value) : opt.value==='netshort';
    }
    $('nsHint').hidden = !ns || romance;
    $('templateSelection').hidden = !ns;
    // Keep the same form controls and values when switching products.
    if (ns) $('templateBoards').before($('autoSource'));
    else $('autoTiming').after($('autoSource'));
    $('episodes').disabled = ns;
    $('intake').disabled = ns || romance;
    for (const opt of $('style').options) {
      if (opt.value === 'dw_highlight') opt.disabled = !products.length;
      if (opt.value === 'dw_romance') opt.disabled = !state.options.products.length;
    }
    if (ns) {
      $('episodes').value = 'free';
      $('catalog').value = 'netshort';
      $('intake').value = romance ? 'review' : 'auto';
    }
  }
  function setProduct() {
    const p = state.options.products.find(item => item.id === Number($('product').value));
    if (p) $('catalog').value = p.catalog;
    syncProductOptions();
  }
  async function loadOptions() {
    if (state.options) return state.options;
    try {
      state.options = await api('/options');
      state.optionsError = '';
      return state.options;
    } catch (e) {
      state.optionsError = '无法获取产品和语言选项。' + e.message;
      throw e;
    }
  }
  async function editTemplate(t, copy) {
    const {products, languages} = await loadOptions();
    $('templateForm').reset();
    $('editorTitle').textContent = copy ? '复制剪辑任务模板' : t ? '编辑剪辑任务模板' : '新建剪辑任务模板';
    state.edit = t && !copy ? t : null;
    $('product').innerHTML = choices([['', products.length ? '选择成片入库产品' : '暂无可用产品'],
      ...products.map(p => [p.id, `${p.name}（${p.id}）`])]);
    $('languages').innerHTML = languages.map(l => `<button type="button" data-lang="${esc(l.id)}"
      aria-pressed="${!!t?.languages?.includes(l.id)}">${esc(l.name)}</button>`).join('');
    $('name').value = t ? t.name + (copy ? ' 副本' : '') : '';
    $('maxMaterials').value = t?.max_materials ?? '';
    if (t) {
      $('product').value = t.product_id;
      $('catalog').value = t.catalog;
      $('episodes').value = t.free_only ? 'free' : 'all';
      for (const key of ['distribution','mode','variants','style','intake']) $(key).value = t[key];
      $('enabled').checked = t.enabled;
    }
    duration(t);
    chartPicker($('templateBoards'), t);
    syncProductOptions();
    refreshMode(!t);
    languageHint();
    message('editorError', products.length ? '' : '当前账号没有可用素材产品，请核对产品权限。');
    const p=t?.recut||{};
    $('autoLimit').value=p.daily||1;
    $('autoCopies').value=p.copies||t?.default_count||1;
    $('autoRows').value=(p.rows||[]).map(v=>v.id+' '+v.count).join('\n');
    timing('auto',p,!copy&&!!p.scheduled);
    sourceFields(true,p);
    publishPicker('auto',$('product').value,copy?[]:recapBindings(p));
    $('editor').showModal();
    $('editor').scrollTop = 0;
    $('name').focus();
  }
  function templatePayload() {
    const p = state.options.products.find(item => item.id === Number($('product').value));
    if (!p) throw new Error('请选择素材产品。');
    const {targets,destination_versions}=publishValues('auto');
    if (!$('name').value.trim()) throw new Error('请输入模板名称。');
    if ($('minSeconds').valueAsNumber > $('maxSeconds').valueAsNumber) throw new Error('最短时长不能超过最长时长。');
    return {
      ...(state.edit ? {id: state.edit.id, version: state.edit.version} : {}),
      name: $('name').value.trim(), product_id: p.id, catalog: $('catalog').value, max_materials: materialLimit('maxMaterials'),
      ...(p.id===3731 ? chartValues($('templateBoards')) : {}),
      free_only: $('episodes').value === 'free', distribution: $('distribution').value,
      languages: [...$('languages').querySelectorAll('[aria-pressed=true]')].map(el=>el.dataset.lang),
      mode: $('mode').value, variants: $('variants').valueAsNumber, style: $('style').value,
      ...(social({style: $('style').value}) ? {default_count: $('defaultCount').valueAsNumber} : {}),
      ...($('style').value==='dw_highlight' ? optionalSeconds('minSeconds','maxSeconds') :
        {min_seconds: $('minSeconds').valueAsNumber, max_seconds: $('maxSeconds').valueAsNumber}),
      intake: $('intake').value, enabled: $('enabled').checked, recut:{...sourceValues(),targets}, destination_versions
    };
  }

  function resetPreview() {
    state.preview = null;
    state.resolving = null;
    $('preview').replaceChildren();
    $('resolve').classList.add('primary');
    $('submit').hidden = true;
    $('quantity').textContent = '';
    $('quantity').classList.remove('error');
    $('fitLimit').hidden = true;
    message('orderError','');
    if (state.order?.catalog === 'netshort') {
      $('rows').placeholder = $('kind').value === 'drama' ? '1808055875428081665  1' : 'N003  1';
    } else if (isHighlight(state.order) && $('kind').value !== 'resource') {
      const mobo = state.order.catalog === 'moboreels';
      const drama = mobo ? '240667419  3' : 'Znt43J3CkD  3';
      const material = mobo ? '9425671  2' : '9320574  2';
      $('rows').placeholder = ({drama, material})[$('kind').value] || drama + '\n' + material;
    } else if (social(state.order)) {
      $('rows').placeholder = state.order.catalog === 'moboreels'
        ? ($('kind').value === 'resource' ? 'XEY468  2' : '159182322  2')
        : ($('kind').value === 'drama' ? 'Znt43J3CkD' : '38296');
    } else {
      $('rows').placeholder = $('kind').value === 'drama' ? '123456  20\n123457  30' : 'XEY468  20\nXEY463  30';
    }
  }
  function openOrder(t) {
    state.order = t;
    const dw = social(t), highlight = isHighlight(t);
    const ns = t.catalog === 'netshort';
    $('highlightHint').hidden = !highlight;
    $('materialKind').hidden = $('materialKind').disabled = !highlight || ns;
    $('romanceHint').hidden = highlight;
    $('autoKind').textContent = highlight ? '自动识别剧 ID 或素材 ID' : '自动识别剧 ID 或资源 ID';
    $('orderTimeLabel').textContent = highlight ? '每条时长（秒）' : '每条时长（分钟）';
    for (const [name,v] of [['orderMin',t.min_seconds],['orderMax',t.max_seconds]]) {
      const el=$(name);
      el.min=1;
      el.step=highlight?'1':'any';
      el.placeholder=highlight?'不限':'';
      el.setAttribute('aria-label',(name==='orderMin'?'本次最短':'本次最长')+(highlight?'秒数':'分钟数'));
      if (highlight) el.removeAttribute('max');
      else el.max=30;
      el.value=highlight ? (v??'') : v/60;
    }
    $('dwOrder').hidden = !dw;
    $('autoKind').hidden = $('autoKind').disabled = !dw || (highlight && ns);
    $('kind').value = $('autoKind').disabled ? 'drama' : 'auto';
    $('orderCount').value = Math.min(t.default_count || 5, t.max_materials ?? Infinity);
    $('rowsLabel').textContent = highlight ? '剧 ID 或素材 ID 和制作条数' : dw ? '剧 ID 或资源 ID' : 'ID 和制作条数';
    $('pasteHint').textContent = highlight ?
      '每行一个 ID，空格后填该剧条数，省略则用上方默认值。可混填剧 ID 和素材 ID。素材会追溯到原剧，同一剧目版本的条数会合并。' : dw ? '每行填一个 ID。单独指定条数时，在 ID 后加空格和数字，例如 38296 3。' :
      '每行一个 ID 和对应条数，支持用空格、逗号或制表符分隔。可直接粘贴表格中的两列。';
    $('orderBoards').hidden = !ns;
    $('orderCount').parentElement.hidden = false;
    $('kind').parentElement.hidden = $('rows').parentElement.hidden = false;
    if (ns) chartPicker($('orderBoards'), t);
    $('kind').querySelector('[value=resource]').textContent = ns ? '麦芽剧目编号 · 匹配语言版本' : '资源 ID · 关联语言版本';
    if (ns) {
      $('rowsLabel').textContent = '麦芽短剧 ID 或剧目编号和条数';
      $('pasteHint').textContent = '请选择对应类型，每行填写短剧 ID 或剧目编号，空格后填条数。请粘贴原始 19 位 ID，避免表格自动取整。';
    }
    $('rows').value = '';
    $('orderConfig').innerHTML = `<strong>${esc(t.name)}</strong>${rules(t, !dw)}${limitBadge(t)}
      <small>${t.distribution === 'each' ? '每种语言各做指定数量' : '按资源总量分配'} · ${t.languages?.length ? t.languages.map(x=>esc(language(x))).join('、') : '全部语言'}</small>`;
    resetPreview();
    const publish=recapBindings(t.recut).length;
    if(publish) $('orderConfig').insertAdjacentHTML('beforeend','<strong>入库后自动发布 · '+esc(recapDestination(t))+'</strong>');
    $('submit').textContent=publish?(t.intake==='review'?'确认制作，审核入库后发布':'确认制作并自动发布'):'确认发起剪辑';
    $('order').showModal();
    $('order').scrollTop = 0;
    if ($('rows').parentElement.hidden) $('orderBoards').querySelector('input').focus();
    else $('rows').focus();
  }
  function parseRows() {
    const rows = [], warnings = [], seen = new Set(), dupes = new Set();
    $('rows').value.split(/\r?\n/).forEach((line,i) => {
      if (!line.trim()) return;
      const cols = line.trim().split(/[\s,，]+/);
      if (social(state.order) && cols.length === 1) cols.push($('orderCount').value);
      const [id, count] = cols;
      if (cols.length !== 2 || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/.test(id) ||
        !/^\d+$/.test(count) || !Number.isSafeInteger(+count) || +count <= 0) {
        warnings.push(`第 ${i+1} 行格式错误，请填写 ID 和正整数条数。`);
      } else if (seen.has(id)) {
        dupes.add(id);
        warnings.push(`第 ${i+1} 行 ID ${id} 重复，请合并数量。该 ID 暂不提交。`);
      } else {
        rows.push({id, count:+count});
        seen.add(id);
      }
    });
    const valid = rows.filter(x => !dupes.has(x.id));
    if (!valid.length) throw new Error(warnings.join('\n') || '请填写至少一行 ID 和制作条数。');
    return {rows:valid, warnings};
  }
  function readItems() {
    const items = [];
    for (const field of $('preview').querySelectorAll('[data-count]')) {
      const count = field.valueAsNumber;
      if (!Number.isSafeInteger(count) || count < 0) throw new Error('制作条数应为非负整数。');
      if (count) items.push({key:field.dataset.count, count});
    }
    if (!items.length) throw new Error('请至少分配 1 条素材。');
    return items;
  }
  function updateQuantity() {
    $('fitLimit').hidden = true;
    try {
      const items = readItems(), sum = items.reduce((a,b)=>a+b.count,0);
      const limit = state.order.max_materials;
      if (limit && sum > limit) {
        $('fitLimit').textContent = '按顺序保留前 '+limit+' 条';
        $('fitLimit').hidden = false;
        throw new Error(`合计 ${sum} 条，单次上限 ${limit} 条，请减少 ${sum-limit} 条。`);
      }
      const diff = sum - state.preview.initial;
      $('quantity').textContent = `${items.length} 个版本，共 ${sum} 条${diff ? '（调整 '+(diff>0 ? '+' : '')+diff+' 条）' : ''}`;
      $('quantity').classList.remove('error');
      $('submit').disabled = false;
    } catch (err) {
      $('quantity').textContent = err.message;
      $('quantity').classList.add('error');
      $('submit').disabled = true;
    }
  }
  async function preview() {
    resetPreview();
    const request = state.resolving = Symbol();
    const charts = chartValues($('orderBoards'));
    const {rows, warnings} = charts ? {warnings:[]} : parseRows();
    const {id: template_id, version} = state.order;
    const kind = charts ? 'boards' : $('kind').value;
    const timing = {};
    if (isHighlight(state.order)) {
      Object.assign(timing,optionalSeconds('orderMin','orderMax'));
    } else if (social(state.order)) {
      const a = $('orderMin').valueAsNumber, b = $('orderMax').valueAsNumber;
      const min = 1;
      if (!(min <= a && a <= b && b <= 30)) throw new Error(`请填写 ${min}–30 分钟内的有效时长范围。`);
      timing.min_seconds = Math.round(a*60);
      timing.max_seconds = Math.round(b*60);
    }
    $('preview').innerHTML = '<p class="meta" role="status">正在核对各语言版本和候选集数。多资源、多语言预览可能需要几分钟。</p>';
    const result = await api('/preview', {template_id, version, kind, rows, ...charts, ...timing})
      .finally(() => { if (state.resolving === request) $('preview').replaceChildren(); });
    if (state.resolving !== request) return;
    const valid = result.items.filter(t=>!t.error && t.key);
    const byLanguage = new Set();
    const body = result.items.map(t => {
      const unavailable = t.error || !t.key;
      const group = JSON.stringify([t.id,t.language]);
      const duplicate = !unavailable && byLanguage.has(group);
      if (!unavailable) byLanguage.add(group);
      const episodeCount = Array.isArray(t.episodes) ? t.episodes.length : t.episodes;
      return `<tr>
        ${charts ? `<td class="rank-column" data-label="来源榜单">${rankBadges(t.ranks)}<small>${esc(t.id)}</small></td>` :
          `<td data-label="输入 ID">${esc(t.id)}</td>`}
        <td data-label="剧名与剧 ID">${esc(t.title || '—')}<small>${esc(t.content_id)}</small>${note(t.error)}</td>
        <td data-label="语言">${t.language ? esc(language(t.language)) : '—'}${duplicate ? '<small class="amber">同语言多版本</small>' : ''}</td>
        <td data-label="候选集数">${esc(episodeCount ?? '—')}</td>
        <td data-label="制作条数">${unavailable ? '跳过' : `<input type="number" aria-label="${esc(t.content_id)} 制作条数" data-count="${esc(t.key)}" min="0" step="1" value="${esc(t.count)}">`}</td>
      </tr>`;
    }).join('');
    state.preview = valid.length && result.token ? {token:result.token, initial:valid.reduce((sum,t)=>sum+t.count,0)} : null;
    $('preview').innerHTML = `<div class="stack"><h3>核对制作数量${social(state.order) ? ' · 每条 ' + timeRange({...state.order, ...timing}) : ''}</h3>
      <small>可调整各版本条数，填 0 则跳过。${state.order.free_only ? '制作前会复核每集片源和免费范围。' : '请核对原剧和语言，制作前会复核全部可用集。'}</small>
      ${note(warnings.join('\n'))}
      ${chartSummary(result.board_summary)}
      <table><thead><tr><th>${charts?'来源榜单':'输入 ID'}</th><th>剧名与剧 ID</th><th>语言</th><th>候选集数</th><th>制作条数</th></tr></thead>
      <tbody>${body}</tbody></table></div>`;
    $('resolve').classList.remove('primary');
    $('submit').hidden = !state.preview;
    if (state.preview) updateQuantity();
    else $('quantity').textContent = '暂无可制作版本，请调整选剧条件。';
    $('preview').scrollIntoView({block:'nearest'});
  }

  // Hold the original request when the server may have accepted it. The same
  // operation ID confirms the receipt on retry, even across page refreshes.
  function pendingKey() {
    const u = state.auth.user;
    return ['clip-batch', u.tenant_key, u.user_id].join(':');
  }
  function pendingOrder(order, done = false) {
    if (order) {
      const id = order.request.operation_id;
      if (done) state.pending = state.pending.filter(v => v.request.operation_id !== id);
      else if (!state.pending.some(v => v.request.operation_id === id)) state.pending.push(order);
    }
    try {
      if (state.pending.length) sessionStorage.setItem(pendingKey(), JSON.stringify(state.pending));
      else sessionStorage.removeItem(pendingKey());
    } catch (_) { /* Keep the in-memory copy if browser storage is unavailable. */ }
    $('pending').hidden = !state.pending.length;
    const first = state.pending[0];
    if (first) {
      const count = first.request.items.reduce((n,item)=>n+item.count,0);
      $('pendingText').textContent = `有 ${state.pending.length} 笔提交待核对。重试「${first.name}」${count} 条，如果原请求已受理将返回同一批次。`;
    }
  }
  async function submit(order) {
    pendingOrder(order);
    try {
      const result = await api('/batches', order.request);
      if (!result.id) throw new Error('未取得有效批次编号');
      pendingOrder(order,true);
      $('order').close();
      $('recapOrder').close();
      location.hash = link(result.id);
      toast('剪辑任务已创建。');
    } catch (err) {
      if ([400,404,409,422].includes(err.status)) {
        pendingOrder(order,true);
        throw err;
      }
      $('order').close();
      $('recapOrder').close();
      throw new Error(err.message + '。请按原请求重试，避免重复制作。');
    }
  }
  async function submitPreview() {
    const items = readItems(), token = state.preview.token;
    return submit({name:state.order.name, request:{token, items, operation_id:crypto.randomUUID()}});
  }

  async function run(button, action) {
    if (state.busy) return;
    state.busy = true;
    const dialog = button?.closest('dialog');
    const id = dialog ? dialog.id + 'Error' : 'notice';
    const text = button.textContent;
    const locked = [...(dialog ? dialog.querySelectorAll('button:enabled, select:enabled, input:enabled, textarea:enabled') : [button])];
    for (const field of locked) field.disabled = true;
    message(id, '');
    button.textContent = '处理中…';
    try {
      await action();
    } catch (err) {
      message(dialog && !dialog.open ? 'notice' : id, err.message || '操作未完成，请稍后重试。');
    } finally {
      button.textContent = text;
      for (const field of locked) field.disabled = false;
      state.busy = false;
      if ($('order').open && state.preview) updateQuantity();
      if (state.batch) showChecks();
    }
  }

  const cutFields = {
    window:'统计天数', mature:'收入成熟天数 N', posts:'最低发帖数', paid:'最低有收入账号数',
    pages:'主选最低覆盖账号数', revenue:'最低总收入（美元）', floor:'剔除头部后每帖下限（美元）',
    multiple:'剔除头部后均收倍数', daily:'每次计划制作条数', trials:'其中最多探索条数',
    parent_days:'同一母素材间隔（天）', resource_days:'同剧资源间隔（天）',
    hook_score:'AI 开场最低分', overlap:'与历史正文重合低于（%）'
  };
  let editingCut, destinations = [], cutFetch = 0;
  function recutDetails(t) {
    const p = t.recut, last = t.latest, paid = p.source === 'paid_top';
    const plan = t.schedule_today;
    const when = planSummary(t);
    return `<dt>自动制作</dt><dd>${esc(when)} · 每次${paid?'每频道 '+(p.per_channel??1)+' 条':'最多 '+Math.min(p.daily,t.max_materials??Infinity)+' 条'} · ${esc(timeRange(t))}</dd>
      ${plan?.next_at ? `<dt>下次计划</dt><dd>${esc(plan.next_at)}${plan.remaining.length>1?`<details><summary>今天剩余 ${plan.remaining.length} 次</summary>${esc(plan.remaining.join('、'))}</details>`:''}</dd>`:''}
      <dt>选材条件</dt><dd>${paid?'近 3 天投放 D0 总收入 TOP · 同收入看 X 播放量':(p.source === 'facebook' ? 'FB' : 'X')+' 近 '+p.window+' 天 · 至少 '+p.paid+' 个有收入账号 · 主选覆盖 ≥ '+p.pages+' 个账号'}</dd>
      <dt>入库后</dt><dd>${esc(recapDestination(t))}</dd>
      ${last?.day ? `<dt>最近执行</dt><dd>${esc(last.day)}${last.scheduled_at?' '+esc(last.scheduled_at)+' · 第 '+last.slot+' 次':''} · ${esc(last.stage)} · 入选 ${last.picks} 条${last.totals?' · 已确认 '+last.totals.posts+' / '+(last.totals.requested??last.totals.channels)+' 帖':''}${note(last.error)}</dd>` : ''}`;
  }

  function cutProgress(b) {
    const a = b.automation;
    if (!a?.stage) return '';
    const destination = recapDestination(b.template);
    const t = a.totals;
    const receipts = a.deliveries.map(d=>`<small>${d.channel ? esc(platformNames[d.channel]+(d.template?' #'+d.template:''))+' · ' : ''}${esc(d.state)} · 成片 ${d.count} 条 · 匹配 ${d.matched??'—'} 条 · 已确认 ${d.published??0} 帖 · 待核对 ${d.unknown??'—'} · 任务 ${esc(d.run || d.plan || (['已跳过','提交被拒'].includes(d.state)?'未提交':'待回执'))}</small>${note(d.error)}`).join('');
    const summary = t ? `<div class="stack">
      <strong>扫描 ${t.scanned?.toLocaleString('zh-CN')??'—'} 条 · 制作完成 ${b.finished} 条 · 入库 ${b.stored} 条</strong>
      <strong>已发布 ${t.published_materials??'待核对'} 条不同成片 · 确认 ${t.posts} / ${t.requested??t.channels} 帖 · 覆盖 ${t.covered??t.posts} / ${t.channels} 个频道${t.filled!=null?' · 达标 '+t.filled+' 个频道':''}</strong>
      ${t.failed || t.unknown ? `<small>未发出 ${t.failed} 帖 · 结果待核对 ${t.unknown} 帖</small>` : ''}
      ${receipts ? `<details><summary>查看 ${a.deliveries.length} 次投稿回执</summary><div class="stack">${receipts}</div></details>` : ''}
      </div>` : receipts;
    return `<div class="stack"><strong>${esc(destination)} · ${esc(a.stage)}</strong>
      ${b.template.recut_time ? `<small>计划时间 ${esc(b.template.recut_day)} ${esc(b.template.recut_time)}（北京）· 第 ${b.template.recut_slot} 次</small>` : ''}
      ${note(a.error)}${summary}
      ${b.template.recut?.source==='catalog' && a.selection?.source && !a.selection?.channels && !a.selection?.board ? `<small>已选 ${a.selection.picks?.length??0} 部 · ${(a.selection.picks||[]).map(p=>esc(p.title)).join('、')}</small>` : a.selection?.board ? `<small>${boardLabel(b.template)} · ${esc(a.selection.board.day)} · ${a.selection.picks.map(p=>esc(p.title)).join('、')}</small>` : a.selection?.channels ? channelResult(a.selection,false) : a.selection?.picks?.length ? `<small>母素材 ${a.selection.picks.map(v=>esc(v.mid)).join('、')} · 统计 ${esc(a.selection.start)} 至 ${esc(a.selection.end)}</small>` : ''}</div>`;
  }

  function channelResult(a, preview) {
    const picked = new Map(a.picks.map(row=>[row.mid,row]));
    const reasons = Object.entries(a.reasons).map(([key,n])=>esc(key)+' '+n+' 个').join(' · ');
    const n=a.per_channel??1, total=a.requested??n*a.channels.length, assigned=a.placements??a.matched;
    const details = a.channels.map(ch=>{
      const matches=ch.selections??(ch.mid?[ch]:[]);
      const items=matches.map(choice=>{
        const item=picked.get(choice.mid);
        return item ? `<div>${choice.rank?'第 '+choice.rank+' 名 · ':''}素材 ${esc(choice.mid)} · ${esc(item.title)} · 投放 $${esc(item.revenue)} · X 播放 ${esc(item.views??'无数据')}</div>` : '';
      }).join('');
      return `<div class="output-info">${badge(matches.length+' / '+n+' 条', matches.length===n?'blue':'')} @${esc(ch.name)} · ${esc(language(ch.language))}${ch.fallback?' · 无画像，按语言等条件筛选':''}${items}${ch.reason?'<small>'+esc(ch.reason)+'</small>':''}</div>`;
    }).join('');
    return `<strong>${preview?'试算':'计划'}匹配 ${a.matched} / ${a.channels.length} 个频道 · 每频道 ${n} 条 · 计划制作 ${a.picks.length} 条</strong>
      <small>分配 ${assigned} / ${total} 帖 · 足额 ${a.filled??a.matched} 个频道${assigned<total?' · 缺 '+(total-assigned)+' 帖':''}</small>
      ${a.materials!=null?`<small>扫描 ${a.materials} 条 · 达到投放门槛 ${a.paid_count} 条${a.catalog_count!=null?' · 剧目与语言可用 '+a.catalog_count+' 条 · 匹配至少一个频道 '+a.matched_materials+' 条':''}</small>`:''}
      <small>${esc(a.start)} 至 ${esc(a.end)}（北京时间） · 投放收入按 D0 汇总 · 消耗及 ROAS 按模板近 ${a.metric_days} 天核对</small>
      ${a.rejected?.length?`<small>内容检查未通过 ${a.rejected.length} 条，已按同一份投放排名顺延。母片 ${a.rejected.map(v=>esc(v.mid)).join('、')}</small>`:''}
      ${reasons?`<small>${reasons}</small>`:''}
      ${a.profile_stale?'<small>画像同步有延迟，使用最近一次可用画像。</small>':''}
      ${a.view_error?'<small>X 播放数据暂不可用，同收入按素材 ID 排序。</small>':''}
      <details><summary>查看频道明细（${a.channels.length}）</summary><div class="stack">${details}</div></details>
      ${preview?'<small>仅试算一次，不制作或发帖。每轮按当时可用素材重新筛选，继续执行防重复和发布条件。</small>':''}`;
  }
  function paidCut() { return $('cutSource').value === 'paid_top'; }
  function refreshCutMode() {
    const paid = paidCut();
    for (const id of ['cutRules','cutLegacy','cutLangField']) $(id).hidden = paid;
    $('cutRules').disabled = $('cutLang').disabled = paid;
    $('cutPaid').disabled = $('cutPaid').hidden = $('cutAutoLang').hidden = !paid;
    $('cutLane').disabled = paid;
    $('cutMin').disabled = $('cutMin').parentElement.hidden = $('cutHighlightNote').hidden = paid;
    $('cutParentLength').hidden = $('cutParentNote').hidden = !paid;
    $('cutMax').max = paid ? '20' : '30';
    $('cutMax').min = paid ? '1' : '10';
    if (paid && Number($('cutMax').value)>20) $('cutMax').value = 20;
    for (const key of ['daily','trials','hook_score','overlap']) {
      $('cut_'+key).disabled = paid;
      $('cut_'+key).parentElement.hidden = paid;
    }
    $('cutControl').querySelector('legend').textContent = paid ? '防重复' : '数量与防重复';
    cutHint();
  }

  function dailyRuns() {
    return $('cutScheduleMode').value === 'random' ? Number($('cutRuns').value) : $('cutTiming').querySelectorAll('[data-times] input').length;
  }
  function validRuns(n) {
    return Number.isInteger(n) && n >= 1 && n <= 1440;
  }
  function cutHint() {
    const dest = destinations.find(t=>t.id === $('cutDest').value);
    const per=Number($('cutPerChannel').value);
    const runs=dailyRuns();
    $('cutPostGoal').textContent = !Number.isSafeInteger(per)||per<1 ? '请填写正整数' :
      !validRuns(runs) ? '请检查每天执行次数' :
      dest?.accounts!=null ? dest.accounts+' 个频道 × '+per+' 条 × '+runs+' 次，目标 '+(BigInt(dest.accounts)*BigInt(per)*BigInt(runs)).toLocaleString('zh-CN')+' 帖' : '选择发布模板后计算';
    $('cutHint').textContent = !$('cutLane').value ? '可在下方勾选多个模板，全部留空则仅入库。' : !dest ?
      '选择一个发布模板。仅提交本批次已确认入库的成片。' :
      [dest.minimum || dest.maximum ? '模板时长 '+(dest.minimum || 0)+' 至 '+(dest.maximum || '不限')+' 秒，制作时自动取交集' : '',
        ...(dest.limits || []), dest.limits?.length ? '新片没有历史业绩，可能无法达到以上条件。' : '', '按爆款素材发布单独触发，不改变原模板定时。账号、语言、去重和素材条件仍生效，未匹配时不发帖。'].filter(Boolean).join(' · ');
    if (paidCut() && dest) {
      $('cutHint').textContent = [dest.accounts+' 个目标频道','每条成片最多发给 '+dest.capacity+' 个频道',
        '母素材按近 3 天投放收入筛选',...(dest.limits || []).map(t=>t.replace(/^收入 /,'投放 D0 收入 ')),
        '原片顺剪不设时长下限，上限同时受频道和模板限制'+(dest.maximum?'（模板最长 '+dest.maximum+' 秒）':'')+'。普通发布的时长及定时不变。'].join(' · ');
    }
    $('cutSave').textContent = $('cutEnabled').checked ? '保存并开启自动执行' : '保存（定时关闭）';
  }
  async function loadDestinations(selected='') {
    const gen = ++cutFetch, lane = $('cutLane').value, target = $('cutDest');
    destinations = [];
    target.innerHTML = choices([['',lane ? '读取中…' : '无']]);
    target.disabled = !lane;
    target.required = !!lane;
    message('recutError','');
    cutHint();
    if (!lane) return;
    try {
      const result = await api('/publish-targets/'+lane);
      if (gen !== cutFetch) return;
      destinations = result.items;
      target.innerHTML = choices([['',destinations.length ? '选择一个模板' : '无可用模板'],
        ...destinations.map(t=>[t.id, t.name+' · #'+t.id+(lane==='x'?' · '+t.accounts+' 个频道':'')+(t.active?'':'（原定时关闭）')])]);
      target.value = selected;
      if (selected && !target.value) message('recutError','原模板已不可用，请重新选择。');
      cutHint();
    } catch(e) {
      if (gen !== cutFetch) return;
      target.innerHTML = choices([['','读取失败，请重新选择平台']]);
      message('recutError',e.message);
    }
  }
  async function editCut(t,copy) {
    const opts = await loadOptions(), p = {...opts.recut_defaults,...t?.recut};
    editingCut = copy ? null : t;
    $('cutName').value = (t?.name || 'DramaWave · 每日优质素材二剪')+(copy ? ' 副本' : '');
    $('cutLang').innerHTML = choices(opts.languages.map(l=>[l.id,l.name]));
    $('cutLang').value = t?.languages[0] || 'en';
    $('cutMin').value = (t?.min_seconds || 600)/60;
    $('cutMax').value = (t?.max_seconds || 1200)/60;
    $('cutPerChannel').value = p.per_channel??1;
    $('cutMaxMaterials').value = t?.max_materials ?? '';
    $('cutSource').value = t ? p.source : 'paid_top';
    timing('cut',p,!copy && !!t?.enabled && (p.scheduled??true));
    const field = key=>{
      const [low,high] = opts.recut_limits[key];
      return `<label class="field">${cutFields[key]}<input type="number" required id="cut_${key}" min="${low}" max="${high}" step="${['floor','multiple','revenue'].includes(key)?'any':'1'}" value="${p[key]}"></label>`;
    };
    const keys = Object.keys(cutFields);
    $('cutRules').innerHTML = '<legend>选材阈值</legend>'+keys.slice(0,8).map(field).join('');
    $('cutControl').innerHTML = '<legend>数量与防重复</legend>'+keys.slice(8).map(field).join('');
    $('cutEstimate').replaceChildren();
    const targets=copy?[]:recapBindings(p);
    const first=targets[0];
    $('cutLane').value=paidCut()?'x':first?.channel||'';
    publishPicker('cut',3214,targets.slice(1));
    refreshCutMode();
    $('recut').showModal();
    $('recut').scrollTop = 0;
    await loadDestinations(first?.template||'');
  }
  function cutPayload(preview=false) {
    const paid = paidCut();
    if (paid && !$('cutDest').value) throw new Error('请先选择目标 X 画像模板');
    preview = preview && !paid;
    if (!validRuns(dailyRuns())) throw new Error('每天执行次数请填写 1–1440 的整数');
    const recut={...timingValues('cut'),source:$('cutSource').value};
    const {targets,destination_versions}=preview?{targets:[],destination_versions:{}}:publishValues('cut');
    if (!preview && $('cutLane').value) {
      const first={channel:$('cutLane').value,template:$('cutDest').value};
      if (targets.some(x=>targetKey(x)===targetKey(first))) throw new Error('请勿重复选择首个发布模板。');
      targets.unshift(first);
      destination_versions[targetKey(first)]=destinations.find(v=>v.id===first.template)?.version;
    }
    recut.targets=targets;
    if (paid) Object.assign(recut,targets[0]);
    for (const key of Object.keys(cutFields)) recut[key] = Number($('cut_'+key).value);
    if (paid) {
      recut.window = 3;
      recut.per_channel=Number($('cutPerChannel').value);
      if (!Number.isSafeInteger(recut.per_channel) || recut.per_channel<1) throw new Error('每频道发布条数请填写正整数');
    }
    return {id:editingCut?.id,version:editingCut?.version,name:$('cutName').value,style:'dw_recut',
      product_id:3214,catalog:'dramawave',mode:'independent',intake:'auto',variants:1,
      max_materials:materialLimit('cutMaxMaterials'),
      free_only:false,distribution:'total',languages:paid?[]:[$('cutLang').value],recut,
      min_seconds:paid?0:Number($('cutMin').value)*60,max_seconds:Number($('cutMax').value)*60,
      enabled:$('cutEnabled').checked,destination_versions,
      destination_version:paid?destination_versions[targetKey(recut)]:undefined};
  }
  function bindCuts() {
    $('createRecut').onclick = e=>run(e.currentTarget,()=>editCut(null,false));
    $('cutSource').onchange = ()=>{
      if (paidCut() && $('cutLane').value !== 'x') {
        $('cutLane').value = 'x';
        loadDestinations();
      }
      refreshCutMode();
    };
    $('cutLane').onchange = ()=>loadDestinations();
    $('cutDest').onchange = cutHint;
    $('cutPerChannel').oninput = cutHint;
    $('recutForm').oninput = ()=>{
      $('cutEstimate').replaceChildren();
      if (/^(每天执行次数|每频道发布条数)/.test($('recutError').textContent)) message('recutError','');
    };
    $('cutPreview').onclick = e=>run(e.currentTarget,async()=>{
      const body = cutPayload(true);
      const a=await api('/recut-preview',body);
      if (!$('recut').open || JSON.stringify(body)!==JSON.stringify(cutPayload(true))) return;
      if (a.channels) {
        $('cutEstimate').innerHTML = channelResult(a,true);
        $('cutEstimate').scrollIntoView({block:'center'});
        return;
      }
      $('cutEstimate').innerHTML = `<strong>预计入选 ${a.picks.length} 条 · 仅试算，不制作、不发布</strong>
        <small>${esc(a.start)} 至 ${esc(a.end)} · ${a.posts} 帖 · 均收 ${a.average} 美元 · 主选 ${a.main} 部 · 探索 ${a.trials} 部 · 缺数据 ${a.missing} 帖</small>
        ${a.picks.map(v=>`<div>${badge(v.trial?'探索':'主选','blue')} ${esc(v.mid)} · ${esc(v.title)} · 收入 ${v.revenue} 美元 · 覆盖 ${v.pages} 个账号</div>`).join('')}
        <small>实际制作时会再核对原剧可用性与开场质量，条数不足时不降低阈值。</small>`;
      $('recut').scrollTop=$('recut').scrollHeight;
    });
    $('recutForm').onsubmit = e=>{
      e.preventDefault();
      run($('cutSave'),async()=>{
        const saved=await api('/templates',cutPayload());
        $('recut').close();
        await savedTemplate(saved);
        toast(saved.enabled?'每日计划已开启。':'模板已保存，定时关闭。');
      });
    };
  }

  let recapEdit, previewRecap;
  const platformNames = {fb:'Facebook', x:'X', tt:'TikTok'};
  const recapBindings = (p={}) => p.targets || (p.channel ? [{channel:p.channel,template:p.template}] : []);
  const targetKey = x => x.channel+':'+x.template;
  const destName = (t,x) => (t.destinations?.[targetKey(x)] || t.destinations?.[x.channel] || t.destination)?.name || '#'+x.template;
  const week = ['一','二','三','四','五','六','日'];
  function planSummary(t) {
    const p=t.recut||{};
    if (!scheduled(t)) return '关闭';
    const days=p.weekdays?.length && p.weekdays.length<7 ? '周'+p.weekdays.map(d=>week[d-1]).join('、') : '每天';
    const when=p.schedule_mode==='random'?'随机 '+p.runs_per_day+' 次':(p.times||[p.time]).join('、');
    return days+' '+when+'（北京）';
  }
  function autoDetails(t,button) {
    const p=t.recut, next=t.schedule_today?.next_at, last=t.latest;
    const source=p?.source==='catalog' && p.scheduled && p.kind!=='boards' ?
      (p.kind==='rank' ? (t.catalog==='moboreels'?'Mobo 推荐榜':'DramaWave 付费 TOP100')+' · 最多 '+p.daily+' 部' :
       '指定 '+(p.rows||[]).length+' 个 ID') : '';
    return `<dt>自动执行</dt><dd><span>${esc(planSummary(t))}</span> ${t.can_edit!==false?button('plan','设置','link'):''}</dd>
      ${source?'<dt>自动选剧</dt><dd>'+esc(source)+'</dd>':''}
      ${next?'<dt>下次执行</dt><dd>'+esc(next)+(t.schedule_today.remaining.length>1?
        '<details><summary>今天剩余 '+t.schedule_today.remaining.length+' 次</summary>'+esc(t.schedule_today.remaining.join('、'))+'</details>':'')+'</dd>':''}
      <dt>入库后</dt><dd>${esc(recapDestination(t))}</dd>
      ${last?.stage?'<dt>最近执行</dt><dd>'+esc(last.day+' · '+last.stage)+note(last.error)+'</dd>':''}`;
  }

  // An occurrence is owned by the server. Clocks on this page are Beijing time.
  function timing(prefix,p={},on=false) {
    const box=$(prefix+'Timing'), cut=prefix==='cut';
    const toggle=cut?'cutEnabled':prefix+'Schedule';
    box.innerHTML=`${cut?'':'<legend>执行计划</legend>'}
      <label class="check full"><input type="checkbox" id="${toggle}">开启自动执行</label>
      <div class="full grid" data-frequency>
        <div class="field full"><div class="bar"><span>执行日（北京时间）</span>
          <button type="button" class="link" data-all>每天</button></div>
          <div class="chart-picker"><div class="row">${week.map((day,i)=>`<label class="check" style="white-space:nowrap;flex:none"><input type="checkbox" value="${i+1}" data-day ${!p.weekdays || p.weekdays.includes(i+1)?'checked':''}>周${day}</label>`).join('')}</div></div>
        </div>
        <label class="field">执行频次<select id="${prefix}ScheduleMode">
          <option value="fixed">指定时间，可添加多个</option><option value="random">每天随机多次</option></select></label>
        <label class="field">每天执行次数<input id="${prefix}Runs" type="number" min="1" max="1440" step="1" required inputmode="numeric"></label>
        <div class="field full" data-clocks><span>执行时间</span>
          <div class="row" style="flex-wrap:wrap" data-times></div>
          <div><button type="button" class="link" data-plus>＋ 添加时间</button></div></div>
        <small class="full" id="${prefix}RandomHint">按北京时间均分执行日，每段随机执行一次。当天只安排剩余次数。</small>
      </div>
      <small class="full" id="${prefix}Next" aria-live="polite"></small>`;
    const check=$(toggle),mode=$(prefix+'ScheduleMode'),runs=$(prefix+'Runs'),times=box.querySelector('[data-times]');
    const addTime=value=>{
      const row=document.createElement('div');
      row.className='row';
      row.innerHTML=`<input type="time" aria-label="执行时间" style="width:132px" required>
        <button type="button" class="link" aria-label="移除时间">移除</button>`;
      const field=row.querySelector('input');
      field.value=value;
      if (!times.children.length) {
        field.id=prefix+'Time';
        row.querySelector('button').remove();
      } else row.querySelector('button').onclick=()=>{row.remove();refresh();};
      times.appendChild(row);
    };
    const refresh=()=>{
      const random=mode.value==='random', off=!check.checked;
      box.querySelector('[data-frequency]').hidden=off;
      box.querySelector('[data-clocks]').hidden=random;
      for (const el of times.querySelectorAll('input')) el.disabled=off||random;
      runs.disabled=off||!random;
      runs.parentElement.hidden=!random;
      $(prefix+'RandomHint').hidden=!random;
      const n=random?Number(runs.value):times.children.length;
      $(prefix+'Next').textContent=off ? (cut?'定时已关闭。':'不会定时发起剪辑，手动制作仍按下方设置处理。') :
        '每个执行日制作 '+n+' 次，按任务完成和入库进度交给关联的发布模板。';
      if (prefix==='romance') {
        const qty=$('romanceTotal').valueAsNumber;
        $(prefix+'Next').textContent=off ? '定时已关闭，保留自动选剧和复核设置。' :
          '每个执行日运行 '+n+' 次'+(qty>0?'，共计划制作 '+(qty*n)+' 条':'')+'。未找到合格片段时允许少发。';
      }
      if (cut) cutHint();
      if (prefix==='auto') sourceFields();
    };
    check.checked=on;
    mode.value=p.schedule_mode||'fixed';
    runs.value=p.schedule_mode==='random'?p.runs_per_day:1;
    for (const v of p.times||[p.time||'11:30']) addTime(v);
    box.querySelector('[data-all]').onclick=()=>box.querySelectorAll('[data-day]').forEach(d=>d.checked=true);
    box.querySelector('[data-plus]').onclick=()=>{
      const last=times.lastElementChild.querySelector('input').value||'11:30';
      addTime(String((Number(last.slice(0,2))+1)%24).padStart(2,'0')+last.slice(2));
      refresh();
    };
    box.oninput=box.onchange=refresh;
    if(prefix==='romance') $('romanceTotal').oninput=refresh;
    refresh();
  }
  function timingValues(prefix) {
    const box=$(prefix+'Timing');
    const scheduled=$(prefix==='cut'?'cutEnabled':prefix+'Schedule').checked;
    const weekdays=[...box.querySelectorAll('[data-day]:checked')].map(d=>Number(d.value));
    if (scheduled&&!weekdays.length) throw new Error('请选择执行日。');
    const mode=$(prefix+'ScheduleMode').value;
    const times=[...box.querySelectorAll('[data-times] input')].map(el=>el.value).filter(Boolean).sort();
    if (scheduled && mode==='fixed' && new Set(times).size!==times.length) throw new Error('同一天的执行时间请勿重复。');
    const time=times[0]||'11:30';
    return {scheduled,weekdays:weekdays.length?weekdays:[1,2,3,4,5,6,7],schedule_mode:mode,
      time,times:times.length?times:[time],runs_per_day:mode==='random'?(Number($(prefix+'Runs').value)||1):times.length||1};
  }

  function sourceFields(reset=false,p={}) {
    const kind=$('autoKindSelect'), ns=$('product').value==='3731', on=$('autoSchedule').checked;
    const highlight=$('style').value==='dw_highlight';
    if (reset || !kind.options.length) {
      const label=$('catalog').value==='moboreels'?'Mobo 当日推荐剧':'DramaWave 当日付费 TOP100';
      kind.innerHTML=choices([ns?['boards','麦芽官网榜单']:['rank',label],
        ['drama','指定剧 ID'],['resource',ns?'指定剧目编号':'指定资源 ID'],...(highlight&&!ns?[['material','指定素材 ID']]:[])]);
      if (p.kind && [...kind.options].some(o=>o.value===p.kind)) kind.value=p.kind;
    }
    const listed=['boards','rank'].includes(kind.value);
    const charts=$('templateBoards');
    const settings=charts.querySelector('[data-settings]');
    const useBoards=ns && on && kind.value==='boards';
    charts.hidden=!ns || (on && !useBoards);
    charts.querySelector('[data-switch]').hidden=on;
    charts.querySelector('[data-priority]').hidden=!useBoards;
    settings.hidden=!useBoards && !charts.querySelector('[data-source="boards"][aria-pressed="true"]');
    charts.querySelector('input[type=number]').disabled=charts.hidden || settings.hidden;
    kind.parentElement.classList.toggle('full',!ns);
    $('autoSource').hidden=$('autoSource').disabled=!on;
    $('autoRows').parentElement.hidden=listed;
    $('autoRows').required=!listed;
    $('autoLimit').disabled=$('autoLimit').parentElement.hidden=!listed;
    $('autoCopies').parentElement.hidden=$('autoCopies').disabled=kind.value==='boards';
    $('autoSourceHint').hidden=useBoards;
    $('autoSourceHint').textContent=listed ? '按所选剧库和语种匹配。优先近 7 天本模板未制作的剧，每次均受单次剪辑上限约束。' :
      '定时执行使用这份清单。手动发起时可另外选剧。';
  }
  function sourceValues() {
    const p=timingValues('auto'), kind=$('autoKindSelect').value;
    const rows=[],copies=Number($('autoCopies').value)||1;
    if (!['rank','boards'].includes(kind)) {
      for(const line of $('autoRows').value.split(/\r?\n/).filter(v=>v.trim())){
        const [id,n,extra]=line.trim().split(/[\s,，]+/);
        if(extra||!Number.isSafeInteger(Number(n??copies))||Number(n??copies)<1) throw new Error('每行填一个 ID 和正整数条数。');
        rows.push({id,count:Number(n??copies)});
      }
    }
    return {...p,kind,rows,copies,daily:Number($('autoLimit').value)||1,
      keep:!!state.edit?.recut||p.scheduled};
  }
  const isMoboRecap = () => $('rcProduct').value === '3642';
  const boardLabel = t => autoRomance(t) ? '亲密戏自动选剧' : t.catalog === 'moboreels' ? 'MoboReels 社媒推荐榜' : 'DramaWave 各语种付费 TOP100';
  const recapDestination = t => recapBindings(t.recut).map(x=>
    platformNames[x.channel]+' · '+destName(t,x)).join('、') || '仅入库';

  let romanceEdit;
  function romanceProduct(){
    return state.options.products.find(p=>p.id===Number($('romanceProduct').value));
  }
  function setRomanceProduct(initial=false){
    const product=romanceProduct(), episodes=$('romanceEpisodes');
    const original=product?.id===romanceEdit.product_id;
    const fixed=state.options.romance_free_only.includes(product?.id);
    episodes.disabled=fixed||!product;
    if (fixed||!product) episodes.value='free';
    else if (original) episodes.value=romanceEdit.free_only?'free':'all';
    // Each product has its own publish templates, even when two products share a catalog.
    const saved=initial&&original&&romanceEdit.id ? recapBindings(romanceEdit.recut) : [];
    publishPicker('romance',product?.id,saved);
    const hint=!product?'原产品已不可用，请选择有权限的素材产品。':
      !initial?'切换产品后请重新选择发布模板，留空则仅入库。已开始的批次不会改投。':'';
    message('romanceSwitchHint',hint);
  }
  function romanceLanguageHint(){
    const count=$('romanceLanguages').querySelectorAll('[aria-pressed=true]').length;
    const publish=$('romancePublish').querySelector('input:checked');
    $('romanceLocale').textContent=(count?'已选 '+count+' 种语言。':'')+
      (publish?'按所选平台账号语言自动选剧，优先匹配共同语种。':'仅入库时按所选语言自动选剧，留空匹配所有支持的语言。');
  }
  function romanceNotice(){
    const changed=[...$('romancePublish').querySelectorAll('[data-prior]:checked')];
    $('romanceChanges').hidden=!changed.length;
    $('romanceChanges').textContent=changed.map(el=>platformNames[el.dataset.target]+' #'+el.value+
      ' 从 v'+el.dataset.prior+' 更新到 v'+el.dataset.version).join('、')+
      (changed.length?'。保存会使用新版账号范围和规则。':'');
    const intakeOnly=romanceEdit.id && !$('romancePublish').querySelector('input:checked') &&
      (romanceProduct()?.id!==romanceEdit.product_id || recapBindings(romanceEdit.recut).length);
    $('romanceSave').textContent=changed.length?'保存并更新关联':intakeOnly?'保存并仅入库':'保存模板';
    romanceLanguageHint();
  }
  async function editRomance(t,copy=false,plan=false){
    const opts=await loadOptions(), p=t.recut;
    romanceEdit=copy ? {...t,id:null,version:null,destinations:null,destination:null} : t;
    $('romanceForm').reset();
    $('romanceTitle').textContent=copy?'复制剪辑任务模板':'编辑剪辑任务模板';
    $('romanceName').value=t.name+(copy?' 副本':'');
    $('romanceProduct').innerHTML=choices([['','请选择素材产品'],...opts.products.map(v=>
      [v.id,v.name+' · '+catalogNames[v.catalog]+'（'+v.id+'）'])]);
    $('romanceProduct').value=opts.products.some(v=>v.id===t.product_id)?t.product_id:'';
    $('romanceTotal').value=t.max_materials??p.daily;
    $('romanceCopies').value=p.copies??t.default_count??1;
    $('romanceMin').value=t.min_seconds;
    $('romanceMax').value=t.max_seconds;
    $('romanceEnabled').checked=t.enabled;
    $('romanceLanguages').innerHTML=opts.languages.filter(l=>opts.romance_languages?.includes(l.id))
      .map(l=>`<button type="button" data-lang="${esc(l.id)}" aria-pressed="${!!t.languages?.includes(l.id)}">${esc(l.name)}</button>`).join('');
    message('romanceEditorError','');
    timing('romance',p,!copy&&p.scheduled);
    setRomanceProduct(true);
    $('romanceEditor').showModal();
    $('romanceEditor').scrollTop=0;
    if(plan) $('romanceTiming').scrollIntoView({block:'center'});
    else $('romanceName').focus();
  }
  function romancePayload(){
    const t=romanceEdit,total=materialLimit('romanceTotal'),copies=materialLimit('romanceCopies');
    const product=romanceProduct();
    if (!product) throw new Error('请选择素材产品。');
    const name=$('romanceName').value.trim(),low=$('romanceMin').valueAsNumber,high=$('romanceMax').valueAsNumber;
    if (!name) throw new Error('请输入模板名称。');
    if (!total||!copies) throw new Error('请填写每次制作条数和每剧最多条数。');
    if (low>high) throw new Error('最短时长不能超过最长时长。');
    const {targets,destination_versions}=publishValues('romance');
    return {
      ...(t.id?{id:t.id,version:t.version}:{}), name,product_id:product.id,catalog:product.catalog,
      style:t.style,mode:t.mode,intake:t.intake,distribution:t.distribution,variants:t.variants,
      free_only:$('romanceEpisodes').value==='free',enabled:$('romanceEnabled').checked,
      min_seconds:low,max_seconds:high,default_count:copies,max_materials:total,
      languages:[...$('romanceLanguages').querySelectorAll('[aria-pressed=true]')].map(el=>el.dataset.lang),
      recut:{...timingValues('romance'),source:t.recut.source,daily:total,copies,targets},destination_versions
    };
  }

  function publishPicker(prefix,product,selected=[]) {
    const panel=$(prefix+'Publish');
    panel.dataset.product=String(product||'');
    const lanes=[3214,1479].includes(Number(product))?['fb','x','tt']:['fb','x'];
    const extra=prefix==='cut';
    panel.innerHTML=`<legend>${extra?'追加发布模板':'成片入库后'} · 可多选</legend>
      <div class="chart-picker stack full">
        <div class="row" id="${prefix}Lanes">${lanes.map(lane=>`<label class="check">
          <input type="checkbox" id="${prefix}Lane-${lane}" value="${lane}" ${product?'':'disabled'}>${platformNames[lane]}</label>`).join('')}</div>
        <div class="bar"><small role="status" id="${prefix}PublishHint"></small>
          <button type="button" class="link" id="${prefix}Clear">清空选择</button></div>
      </div>
      <div class="stack full" id="${prefix}DestFields">${lanes.map(lane=>`<div class="stack" id="${prefix}Field-${lane}" hidden></div>`).join('')}</div>
      <small class="full">${extra?'首个模板按上方设置执行，追加模板按各自的账号和规则选用同一批成片。':
        prefix==='romance'?'可选一个或多个平台，清空后仅入库。新目标从下次制作生效，旧批次不会改投。':
        '手动和定时制作都按此设置执行，人工审核的成片在确认入库后交接。'}每个模板单独提交，仍受账号、语种、时长和频控限制。</small>`;
    const picked=()=>[...panel.querySelectorAll('[data-target]:checked')];
    function hint(){
      if (prefix==='romance') romanceNotice();
      const count=picked().length, open=panel.querySelectorAll('#'+prefix+'Lanes input:checked').length;
      $(prefix+'Clear').hidden=$(prefix+'DestFields').hidden=!open;
      $(prefix+'PublishHint').textContent=!product?'先选择成片入库产品':!open?
        (extra?'未追加发布模板':'仅入库 · 不自动发布'):count?'已选 '+count+' 个模板，入库后自动发布':'可在同一平台勾选多个模板。';
    }
    async function show(input,saved=[]) {
      const lane=input.value, field=$(prefix+'Field-'+lane);
      field.hidden=!input.checked;
      field.replaceChildren();
      hint();
      if(!input.checked) return;
      const list=document.createElement('div');
      list.className='stack';
      list.textContent='正在读取 '+platformNames[lane]+' 模板…';
      field.appendChild(list);
      try {
        const {items}=await api('/product-targets/'+product+'/'+lane);
        if(!list.isConnected)return;
        const missing=saved.filter(x=>!items.some(v=>v.id===x.template));
        list.innerHTML=`<strong>${platformNames[lane]} · ${items.length} 个可用模板</strong>
          ${!items.length?'<small>当前产品没有可用的模板，请取消勾选或先创建发布模板。</small>':''}
          ${missing.map(x=>`<label class="check error"><input type="checkbox" data-target="${lane}" value="${esc(x.template)}" checked>原关联 #${esc(x.template)} 已不可用，请取消勾选</label>`).join('')}
          <div class="stack" style="max-height:240px;overflow:auto">${items.map(v=>{
            const found=saved.find(x=>x.template===v.id);
            const prior=prefix==='romance' && found && (romanceEdit.destinations?.[targetKey(found)] ||
              romanceEdit.destinations?.[lane] || romanceEdit.destination)?.version;
            const changed=prior && prior!==v.version;
            const text=[(v.minimum||0)+'–'+(v.maximum||'不限')+' 秒',...(v.limits||[]),
              prefix==='romance' && lane!=='tt' ? (v.capacity?'每条最多 '+v.capacity+' 个'+(lane==='fb'?'主页':'账号'):'按模板的发布范围执行'):'',
              changed?'原关联 v'+prior+'，保存后采用 v'+v.version:'',
              v.active?'':'自身定时关闭，关联后仍发起单次发布'].filter(Boolean).join(' · ');
            return `<label class="check" style="align-items:flex-start;padding:6px 4px">
              <input type="checkbox" data-target="${lane}" value="${esc(v.id)}" data-version="${esc(v.version)}"
                ${changed?'data-prior="'+esc(prior)+'"':''}
                id="${prefix}Dest-${lane}-${esc(v.id)}" ${found?'checked':''}>
              <span style="min-width:0;overflow-wrap:anywhere">${esc(v.name)} · #${esc(v.id)} · v${esc(v.version)}
              <small style="display:block">${esc(text)}</small></span></label>`;
          }).join('')}</div>`;
        hint();
      } catch(err) {
        if(list.isConnected) {list.className='error';list.textContent=err.message+'，请重新勾选此平台重试。';}
      }
    }
    $(prefix+'Lanes').onchange=e=>show(e.target);
    $(prefix+'DestFields').onchange=hint;
    $(prefix+'Clear').onclick=()=>publishPicker(prefix,product,[]);
    for (const lane of lanes) {
      const matches=selected.filter(x=>x.channel===lane);
      if (matches.length) {
        const el=$(prefix+'Lane-'+lane);
        el.checked=true;
        show(el,matches);
      }
    }
    hint();
  }
  function publishValues(prefix) {
    const destination_versions={}, targets=[];
    for (const {value:channel} of $(prefix+'Lanes').querySelectorAll('input:checked')) {
      const checked=$(prefix+'Field-'+channel).querySelectorAll('[data-target]:checked');
      if (!checked.length) throw new Error('请勾选 '+platformNames[channel]+' 发布模板或取消选择该平台。');
      for (const el of checked) {
        if(!el.dataset.version) throw new Error('请取消不可用的发布模板。');
        const target={channel,template:el.value};
        targets.push(target);
        destination_versions[targetKey(target)]=Number(el.dataset.version);
      }
    }
    return {targets,destination_versions};
  }
  function recapProduct(p={}) {
    $('rcSource').textContent=(isMoboRecap()?'当天推荐资源去重，优先使用上榜版本。':'按当天各语种付费名次匹配对应语言版本。')+
      '优先近 7 天本模板未制作的剧。每剧 1 条，手动和定时制作均受单次上限约束。';
    message('recapError','');
    publishPicker('rc',Number($('rcProduct').value),recapBindings(p));
  }

  async function editRecap(t,copy=false) {
    const {products}=await loadOptions();
    const options=products.filter(p=>[3214,3642].includes(p.id));
    if (!options.length) throw new Error('没有可用的 MoboReels 或 DramaWave 社媒产品权限。');
    recapEdit=copy?null:t;
    const p=t?.recut||{};
    $('recapTitle').textContent=(recapEdit?'编辑':'新建')+'剧情解说';
    $('rcName').value=t?t.name+(copy?' · 副本':''):'';
    $('rcProduct').innerHTML=options.map(o=>`<option value="${o.id}">${boardLabel(o)}</option>`).join('');
    $('rcProduct').value=String(t?.product_id||options[0].id);
    $('rcLimit').value=p.daily||1;
    $('rcMaxMaterials').value=t?.max_materials??'';
    $('rcMin').value=t?.min_seconds??'';
    $('rcMax').value=t?.max_seconds??'';
    $('rcEnabled').checked=t?.enabled??true;
    timing('rc',p,!copy&&!!p.scheduled);
    $('recap').showModal();
    $('recap').scrollTop=0;
    recapProduct(copy?{}:p);
  }

  function recapCount() {
    const n=$('rqList').querySelectorAll('input:checked').length;
    const limit=previewRecap?.t.max_materials;
    $('rqCount').textContent='已选 '+n+' 部 · 共 '+n+' 条'+(limit?' · 单次最多 '+limit+' 条':'');
    for (const el of $('rqList').querySelectorAll('input')) el.disabled=!!limit && n>=limit && !el.checked;
    $('rqStart').disabled=!n || (!!limit && n>limit);
  }

  async function selectRecap(t) {
    const dialog=$('recapOrder');
    previewRecap=null;
    $('rqTitle').textContent=boardLabel(t);
    $('rqMeta').textContent='正在核对榜单、语言版本与可用免费集…';
    $('rqList').replaceChildren();
    $('rqFind').value='';
    $('rqStart').textContent=recapBindings(t.recut).length?'确认制作并自动发布':'确认制作并入库';
    message('recapOrderError','');
    recapCount();
    dialog.showModal();
    dialog.scrollTop=0;
    try {
      const res=await api('/preview',{template_id:t.id,version:t.version});
      if (!dialog.open) return;
      previewRecap={t,res};
      const s=res.board_summary;
      $('rqMeta').innerHTML=`<strong>${esc(s.day)} · 榜内 ${s.total} 部 · 可选 ${s.available} 部</strong>
        <small>默认选 ${s.selected} 部，优先近 7 天未制作的剧。勾选可改选，每剧 1 条。</small>
        <small>入库后 · ${esc(recapDestination(t))}</small>`;
      $('rqList').innerHTML=res.items.map((v,i)=>`<label class="check">
        <input type="checkbox" data-i="${i}" ${v.count?'checked':''}>
        <span>${v.rank?badge('第 '+v.rank+' 名','blue'):''} ${esc(v.title)}
        <small>${esc(language(v.language))} · ${esc(v.content_id)} · 免费 ${v.episodes} 集${v.recent?' · 近期已选':''}</small></span>
        </label>`).join('')||empty('暂无可用的免费剧目','请在榜单或片源更新后再试。');
      recapCount();
    } catch(e) {
      $('rqMeta').textContent='选剧未完成';
      message('recapOrderError',e.message);
    }
  }

  function bindRecap() {
    $('newRecap').onclick=e=>run(e.currentTarget,()=>editRecap(null));
    $('rcProduct').onchange=()=>recapProduct();
    $('recapForm').onsubmit=e=>{
      e.preventDefault();
      run($('rcSave'),async()=>{
        const {destination_versions,targets}=publishValues('rc');
        const t=await api('/templates',{id:recapEdit?.id, version:recapEdit?.version, name:$('rcName').value.trim(),
          style:'story_recap', catalog:isMoboRecap()?'moboreels':'dramawave', product_id:Number($('rcProduct').value),
          free_only:true,distribution:'total',mode:'independent',languages:[],intake:'auto',enabled:$('rcEnabled').checked,
          ...optionalSeconds('rcMin','rcMax'),
          max_materials:materialLimit('rcMaxMaterials'),destination_versions,
          recut:{daily:Number($('rcLimit').value),...timingValues('rc'),targets}});
        $('recap').close();
        await savedTemplate(t);
        toast('解说模板已保存。入库后 · '+recapDestination(t));
      });
    };
    $('rqFind').oninput=()=>{
      const term=$('rqFind').value.trim().toLowerCase();
      for(const label of $('rqList').querySelectorAll('label')) label.hidden=!label.textContent.toLowerCase().includes(term);
    };
    $('rqList').onchange=recapCount;
    for (const id of ['rqDefault','rqClear']) $(id).onclick=()=>{
      $('rqList').querySelectorAll('input').forEach(v=>v.checked=id==='rqDefault'&&!!previewRecap.res.items[v.dataset.i].count);
      recapCount();
    };
    $('rqStart').onclick=()=>run($('rqStart'),async()=>{
      const {t,res}=previewRecap;
      const items=[...$('rqList').querySelectorAll('input:checked')].map(v=>({key:res.items[v.dataset.i].key,count:1}));
      if (!items.length) throw new Error('请勾选至少一部剧。');
      await submit({name:t.name,request:{token:res.token,operation_id:crypto.randomUUID(),items}});
    });
  }

  function savedTemplate(t, expand = true) {
    library.saved = t.id;
    if (expand) library.expanded.add(t.id);
    return loadData();
  }

  function bindLibrary() {
    $('favorites').innerHTML = starIcon+'常用 <span>0</span>';
    const storageKey = state.auth.user.user_id && pendingKey()+':stars';
    try {
      const ids = storageKey && JSON.parse(localStorage.getItem(storageKey));
      if (Array.isArray(ids)) library.stars = new Set(ids);
    } catch (_) { /* The list works with in-memory stars in private browsing. */ }

    function filterList() {
      if (state.view==='templates') {
        library.page = 1;
        library.saved = '';
      }
      showList();
    }
    function reset(locate) {
      library.scope = '';
      library.favorites = false;
      library.attention = false;
      for (const id of ['search','filter','styleFilter','productFilter','ownerFilter']) $(id).value = '';
      if (locate) showList();
      else filterList();
    }
    $('filter').onchange = $('search').oninput = filterList;
    for (const id of ['styleFilter','productFilter','ownerFilter','templateSort']) $(id).onchange = filterList;
    $('catalogs').onclick = e=>{
      const b = e.target.closest('[data-scope]');
      if (!b) return;
      library.scope = b.dataset.scope;
      filterList();
    };
    $('favorites').onclick = ()=>{
      library.favorites = !library.favorites;
      filterList();
    };
    $('attentionOnly').onclick = ()=>{
      library.attention = !library.attention;
      filterList();
    };
    $('resetFilters').onclick = ()=>reset(false);
    $('toggleFilters').onclick = e=>{
      const toggle = e.currentTarget;
      toggle.setAttribute('aria-expanded',String(toggle.getAttribute('aria-expanded')!=='true'));
    };
    $('savedOutside').querySelector('button').onclick = ()=>reset(true);
    function turnPage(step) {
      library.page += step;
      showTemplates();
      $('listToolbar').scrollIntoView({block:'start'});
    }
    $('prevPage').onclick = ()=>turnPage(-1);
    $('nextPage').onclick = ()=>turnPage(1);
    $('entries').addEventListener('click',e=>{
      const toggle = e.target.closest('[data-star],.disclosure');
      if (!toggle) return;
      const card = toggle.closest('article'), id = state.items[+card.dataset.index].id;
      if (toggle.matches('[data-star]')) {
        if (library.stars.has(id)) library.stars.delete(id);
        else library.stars.add(id);
        try {
          if (storageKey) localStorage.setItem(storageKey,JSON.stringify([...library.stars]));
          if (library.stars.has(id)) toast('已加入常用，置顶显示。');
        } catch (_) { toast('浏览器无法保存，星标仅本次有效。'); }
        showTemplates();
        $('entries').querySelector('article[data-index="'+card.dataset.index+'"] .star')?.focus({preventScroll:true});
        return;
      }
      const open = !library.expanded.has(id);
      if (open) library.expanded.add(id);
      else library.expanded.delete(id);
      toggle.setAttribute('aria-expanded',String(open));
      toggle.title = state.items[+card.dataset.index].name+' · '+(open?'收起':'展开')+'详情';
      $(toggle.getAttribute('aria-controls')).hidden = !open;
    });
  }

  function bindTemplates() {
    bindRecap();
    bindCuts();
    $('create').onclick = e => run(e.currentTarget, ()=>editTemplate(null, false));
    let deleting;
    $('confirmDelete').onclick = e=>run(e.currentTarget,async()=>{
      const {id, version} = deleting;
      try {
        await api('/templates/delete',{id, version});
      } catch (err) {
        if (state.view==='templates') await loadData();
        if (err.status===409 || err.status===404 || !state.items.some(t=>t.id===id)) $('deleteTemplate').close();
        throw err;
      }
      $('deleteTemplate').close();
      library.expanded.delete(id);
      if (library.stars.delete(id)) {
        try { localStorage.setItem(pendingKey()+':stars', JSON.stringify([...library.stars])); }
        catch (_) { /* Deleted IDs are ignored on the next load. */ }
      }
      if (state.view==='templates') {
        state.items = state.items.filter(t=>t.id!==id);
        prepareLibrary();
        showTemplates();
        await loadData();
      }
      toast('模板已删除，历史批次已保留。');
    });
    $('entries').onclick = e => {
      const button = e.target.closest('button[data-action]');
      if (!button) return;
      const t = state.items[+button.dataset.index];
      if (!t || (t.daily && button.dataset.action!=='copy')) return;
      const action = button.dataset.action;
      if (action==='delete') {
        if (state.busy || t.can_edit===false) return;
        deleting = t;
        $('deleteName').textContent = t.name;
        $('deleteIdentity').textContent = [t.owner,'版本 '+t.version,t.id].filter(Boolean).join(' · ');
        $('deletePublish').hidden = !recapBindings(t.recut).length;
        message('deleteTemplateError','');
        $('deleteTemplate').showModal();
        return;
      }
      if (action==='toggle') return run(button, async ()=>{
        const {id,version} = t;
        try {
          const saved = await api('/templates/toggle',{id,version,enabled:!t.enabled});
          if (state.view==='templates') await savedTemplate(saved, false);
          toast(t.enabled ? (recapBindings(t.recut).length ? '已停用，已提交的剪辑继续制作，未交接的成片停止自动发布。' :
            '模板已停用，已提交的剪辑继续制作。') :
            scheduled(saved) ? '模板已启用，按原计划执行。' : '模板已启用，可手动发起。');
        } catch (err) {
          if (state.view==='templates') await loadData();
          toast(err.message);
          throw err;
        }
      });
      if (autoRomance(t) && ['edit','copy','plan'].includes(action))
        return run(button,()=>editRomance(t,action==='copy',action==='plan'));
      if (action==='plan') return run(button,async()=>{
        const recap=t.style==='story_recap';
        if(recap) await editRecap(t);
        else await editTemplate(t,false);
        $(recap?'rcTiming':'autoTiming').scrollIntoView({block:'center'});
      });
      if (action === 'order') return openOrder(t);
      if (t.style === 'story_recap') return run(button, () => action === 'selectRecap' ?
        selectRecap(t) : editRecap(t, action === 'copy'));
      run(button, async () => {
        if (t.style === 'dw_recut') await editCut(t, action === 'copy');
        else if(t.daily) await editTemplate({...t,max_seconds:1200,enabled:true,recut:{kind:'rank',time:'08:25',daily:1,copies:2}},true);
        else await editTemplate(t, action === 'copy');
      });
    };
    $('romanceProduct').onchange=()=>setRomanceProduct();
    $('romanceLanguages').onclick=e=>{
      const btn=e.target.closest('[data-lang]');
      if(btn) btn.setAttribute('aria-pressed',String(btn.getAttribute('aria-pressed')!=='true'));
      romanceLanguageHint();
    };
    $('romanceAll').onclick=()=>{
      $('romanceLanguages').querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed','false'));
      romanceLanguageHint();
    };
    $('romanceForm').onsubmit=e=>{
      e.preventDefault();
      run($('romanceSave'),async()=>{
        const saved=await api('/templates',romancePayload());
        $('romanceEditor').close();
        await savedTemplate(saved);
        toast('模板已保存。');
      }).finally(romanceNotice);
    };
    $('autoKindSelect').onchange=()=>sourceFields();
    $('templateForm').addEventListener('change',e=>{
      if (!['product','style','catalog'].includes(e.target.id)) return;
      const product=$('product').value;
      const same=$('autoPublish').dataset.product===product;
      if(!same) {publishPicker('auto',product);$('autoRows').value='';}
      const kind=$('autoKindSelect').value;
      sourceFields(true,same?{kind}:{});
    });
    $('product').onchange = setProduct;
    $('catalog').onchange = () => {
      if ($('style').value === 'dw_highlight') selectHighlightProduct();
      syncProductOptions();
    };
    $('mode').onchange = refreshMode;
    $('style').onchange = () => { duration(); syncProductOptions(); };
    $('languages').onclick = e => {
      const btn = e.target.closest('button[data-lang]');
      if (btn) btn.setAttribute('aria-pressed', String(btn.getAttribute('aria-pressed') !== 'true'));
      languageHint();
    };
    $('allLanguages').onclick = () => {
      $('languages').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', 'false'));
      languageHint();
    };
    $('templateForm').onsubmit = e => {
      e.preventDefault();
      run($('save'), async () => {
        const saved = await api('/templates', templatePayload());
        $('editor').close();
        await savedTemplate(saved);
        toast('模板已保存。');
      });
    };
    $('rows').oninput = $('kind').onchange = resetPreview;
    for (const key of ['orderMin','orderMax','orderCount']) $(key).oninput = resetPreview;
    $('preview').oninput = updateQuantity;
    $('fitLimit').onclick = ()=>{
      let left = state.order.max_materials;
      for (const field of $('preview').querySelectorAll('[data-count]')) {
        const count = Math.min(left, field.valueAsNumber);
        field.value = count;
        left -= count;
      }
      updateQuantity();
    };
    $('resolve').onclick = () => run($('resolve'), preview);
    $('submit').onclick = () => run($('submit'), submitPreview);
    $('recover').onclick = () => run($('recover'), ()=>submit(state.pending[0]));
  }

  function play(t, o) {
    $('playerTitle').textContent = t.title || t.content_id;
    $('sourceInfo').textContent = [language(t.language), '剧 ID '+t.content_id,
      o.material_id ? '素材 ID '+o.material_id : ''].filter(Boolean).join(' · ') + (o.segments ? '\n'+o.segments : '');
    message('playerError','');
    $('video').src = o.url;
    $('player').showModal();
  }
  async function changeBatch(action, data) {
    const id = state.batchId;
    const result = await api(urlFor(id) + '/' + action, data);
    if (id !== state.batchId) return;
    if (action === 'approve') state.selected.clear();
    await loadData();
    toast((action === 'approve' ? '已提交入库 ' : '已提交重试 ') + result.count + ' 项。');
  }
  const ns = {lane:'x',task:'',items:[],drafts:[],busy:false};
  const nsSelected = () => ns.items.find(v=>v.id===$('nsDestination').value && (ns.lane!=='fb'||v.group_id===$('nsGroup').value));
  const nsDraft = dest => ns.drafts.find(d=>d.target.external===dest?.external);
  function nsStatus() {
    const dest=nsSelected(), d=nsDraft(dest), linked=d?.channel===$('nsChannel').value && d?.link;
    $('nsSave').disabled=!dest || ns.busy;
    $('nsMakeLink').disabled=!dest || ns.busy || !$('nsChannel').value || !!linked;
    $('nsVersion').textContent=d ? '已保存 · '+d.updated+' · 版本 '+d.version : '未保存';
    $('nsPrepare').disabled=!dest || ns.busy || !$('nsChannel').value;
    $('nsPrepare').textContent=linked?'换个角度，复用短链':'AI 文案 + 专属短链';
    $('nsAI').textContent=linked?'只改文案':'仅生成文案';
    $('nsLinkStatus').textContent=linked?'已绑定本账号的麦芽短链 · '+linked.id:
      $('nsChannel').value?'尚未建链，生成后自动放入正文或视频简介和可用的首评。':'暂无授权渠道，可以先保存文案。';
    $('nsLinkUrl').hidden=!linked;
    $('nsLinkUrl').textContent=linked?linked.url:'';
    if(linked) $('nsLinkUrl').href=linked.url;
    else $('nsLinkUrl').removeAttribute('href');
    $('nsPreview').hidden=!d || d.channel!==$('nsChannel').value;
    const labels={body:'正文',title:'标题',description:'简介',comment:'首评'};
    const fields=Object.keys(labels).filter(k=>d?.payload?.copy[k] && (linked || k==='title'));
    $('nsCopyButtons').innerHTML=fields.map(k=>'<button type="button" data-nscopy="'+k+'">复制'+labels[k]+'</button>').join('');
    $('nsFullText').textContent=d ? Object.values(d.payload.copy).filter(Boolean).join('\n\n').replaceAll('{{netshort_url}}','【待建链】') : '';
    $('nsDraftList').innerHTML=ns.drafts.map((row,i)=>'<button type="button" data-draft="'+i+'">'+esc(row.target.name)+(row.link?' · 已建链':' · 草稿')+'</button>').join('');
  }
  function nsFill() {
    const dest=nsSelected(), d=nsDraft(dest), yt=ns.lane==='youtube';
    $('nsFields').hidden=!dest;
    $('nsHeadline').hidden=!yt;
    $('nsFirstBox').hidden=!yt || !dest?.comment;
    $('nsCopyLabel').textContent=yt?'视频简介':'发布正文';
    $('nsCopyHint').textContent=(yt?'生成三个标题、剧情简介和首评，短链放在简介和可用首评的开头。':
      '短链置顶，接着是追剧引导、两句剧情和'+(ns.lane==='x'?'两个':'三个')+'话题标签。')+' 建链使用当前选定账号。';
    const titles=yt?d?.titles||[]:[];
    $('nsAlternatives').hidden=!titles.length;
    $('nsTitleOptions').innerHTML=titles.map((v,i)=>'<button type="button" data-nstitle="'+i+
      '" style="white-space:normal;text-align:left;height:auto;overflow-wrap:anywhere;padding:10px;">'+esc(v.title)+
      '<br><small>'+esc(v.zh)+'</small></button>').join('');
    $('nsVideoTitle').value=d?.fields.title||'';
    $('nsCopy').value=d?.fields[yt?'description':'body']||'';
    $('nsFirst').value=d?.fields.comment||'';
    $('nsPlanned').value=d?.planned||'';
    $('nsChannel').value=d?.channel||ns.channels?.[0]||'';
    $('nsReason').textContent=(dest?.reason||'')+(dest?.maximum?' · 最长 '+Math.floor(dest.maximum/60)+' 分钟':'')+
      (yt&&!dest?.comment?' · 暂无首评权限，追剧链接放在简介。':'');
    $('nsCoverBox').hidden=!yt||!ns.media?.cover?.startsWith('https://');
    if(!$('nsCoverBox').hidden) $('nsCover').src=ns.media.cover;
    else $('nsCover').removeAttribute('src');
    nsStatus();
  }
  function nsGroup() {
    const filtered=ns.items.filter(v=>ns.lane!=='fb'||v.group_id===$('nsGroup').value);
    $('nsDestination').innerHTML=choices(filtered.map(v=>[v.id,v.name+' · '+v.external]));
    nsFill();
  }
  async function nsRun(action) {
    if(ns.busy) return;
    ns.busy=true;
    message('nsSocialError','');
    $('nsFields').disabled=true;
    $('nsSave').disabled=true;
    $('nsSocial').querySelectorAll('button').forEach(b=>b.disabled=true);
    try { await action(); }
    catch(e) { if(!ns.items.length) $('nsMatch').textContent='本平台暂不可用，其他平台可以继续。'; message('nsSocialError',e.message||'请稍后重试'); }
    finally {
      ns.busy=false;
      $('nsFields').disabled=false;
      $('nsSocial').querySelectorAll('button').forEach(b=>b.disabled=false);
      nsStatus();
    }
  }
  function nsOptions(lane) {
    return nsRun(async()=>{
      Object.assign(ns,{lane,items:[],drafts:[],channels:[]});
      $('nsFields').hidden=true;
      $('nsDraftList').replaceChildren();
      $('nsMatch').textContent='正在核对正式入库回执和同语种候选…';
      for (const b of $('nsTabs').querySelectorAll('[data-lane]')) {
        b.classList.toggle('primary',b.dataset.lane===lane);
        b.setAttribute('aria-pressed',String(b.dataset.lane===lane));
      }
      const info=await api('/netshort/options',{task:ns.task,lane});
      Object.assign(ns,info);
      const fb=lane==='fb';
      $('nsGroupBox').hidden=!fb;
      $('nsTargetName').textContent=fb?'Facebook 主页':lane==='x'?'X 账号':'YouTube 频道';
      const groups=new Map(ns.items.map(v=>[v.group_id,v.group_name]));
      $('nsGroup').innerHTML=fb?choices([...groups].map(([k,name])=>[k,name+' · '+k])):'';
      $('nsChannel').innerHTML=choices(ns.channels.map(c=>[c,c]));
      $('nsMatch').textContent=ns.items.length ?
        (fb?groups.size+' 个主页组 · '+new Set(ns.items.map(v=>v.external)).size+' 个不同主页':ns.items.length+' 个候选')+' · '+ns.media.language+
        (info.labels?.length?' · '+info.labels.join(' / '):'') :
        info.checking?'频道授权核验中，请稍后刷新候选。':'未匹配到可用对象，请检查语种、时长和授权。';
      nsGroup();
    });
  }
  function nsEdit(action) {
    return nsRun(async()=>{
      const dest=nsSelected(), d=nsDraft(dest);
      if(!dest) throw new Error('请选择可用账号。');
      const fields=ns.lane==='youtube'?{title:$('nsVideoTitle').value,description:$('nsCopy').value,comment:$('nsFirst').value}:{body:$('nsCopy').value};
      const args={lane:ns.lane,task:ns.task,target:dest.id,external:dest.external,group_id:dest.group_id||'',
        channel:$('nsChannel').value,planned:$('nsPlanned').value};
      const steps=action==='prepare'?['generate','link']:[action];
      let saved=d;
      for (const step of steps) {
        if(action==='prepare' && step==='link' && saved.link) break;
        $('nsVersion').textContent=step==='generate'?'AI 正在结合成片生成文案…':step==='link'?'正在匹配专属短链…':'正在保存草稿…';
        try {
          saved=await api('/netshort/'+step,{...args,version:saved?.version||0,
            fields:action==='prepare' && step==='link'?saved.fields:fields});
        } catch(err) {
          if(action==='prepare' && step==='link') throw new Error('文案已保存。'+err.message);
          throw err;
        }
        ns.drafts=[saved,...ns.drafts.filter(x=>x.key!==saved.key)];
        nsFill();
        $('nsPreview').open=true;
      }
    });
  }
  function bindNetShort() {
    $('nsTabs').onclick=e=>{ if(e.target.dataset.lane) nsOptions(e.target.dataset.lane); };
    $('nsReload').onclick=()=>nsOptions(ns.lane);
    $('nsGroup').onchange=nsGroup;
    $('nsDestination').onchange=nsFill;
    $('nsChannel').onchange=nsStatus;
    $('nsAI').onclick=()=>nsEdit('generate');
    $('nsPrepare').onclick=()=>nsEdit('prepare');
    $('nsTitleOptions').onclick=e=>{
      const button=e.target.closest('[data-nstitle]');
      const choice=button && nsDraft(nsSelected())?.titles?.[button.dataset.nstitle];
      if(choice && !ns.busy) {
        $('nsVideoTitle').value=choice.title;
        $('nsVersion').textContent='已选新标题，请保存草稿';
        $('nsVideoTitle').focus();
      }
    };
    $('nsCopyButtons').onclick=async e=>{
      const k=e.target.dataset.nscopy, draft=nsDraft(nsSelected());
      if(!k || ns.busy || !draft?.payload.copy[k]) return;
      try {
        await navigator.clipboard.writeText(draft.payload.copy[k]);
        e.target.textContent='已复制';
      } catch { message('nsSocialError','浏览器没有剪贴板权限，请从完整草稿中选择文字复制。'); }
    };
    $('nsSave').onclick=()=>nsEdit('save');
    $('nsMakeLink').onclick=()=>nsEdit('link');

    $('nsDraftList').onclick=e=>{
      const row=ns.drafts[e.target.dataset.draft];
      if(!row||ns.busy) return;
      if(!ns.items.some(a=>a.external===row.target.external && a.group_id===row.target.group_id)) {
        message('nsSocialError','该草稿的目标已不在候选范围，未重新分配。');return;
      }
      if(ns.lane==='fb') { $('nsGroup').value=row.target.group_id; nsGroup(); }
      $('nsDestination').value=row.target.id;nsFill();
    };
  }

  function bindTasks() {
    bindNetShort();
    $('targetSearch').oninput = $('targetFilter').onchange = showTargets;
    $('expand').onclick = () => {
      const expand = !!document.querySelector('.target:not([open])');
      document.querySelectorAll('.target').forEach(el => { el.open = expand; });
      $('expand').textContent = expand ? '全部收起' : '全部展开';
    };
    $('targets').addEventListener('toggle', e => {
      const el = e.target;
      if (el.dataset.key && el.isConnected) {
        state.expanded.set(el.dataset.key, el.open);
        $('expand').textContent = document.querySelector('.target:not([open])') ? '全部展开' : '全部收起';
      }
    }, true);
    $('targets').onchange = e => {
      const id = e.target.dataset.check;
      if (!id) return;
      if (e.target.checked) state.selected.add(id);
      else state.selected.delete(id);
      showChecks();
    };
    $('checkAll').onchange = e => {
      reviewable().forEach(id => e.target.checked ? state.selected.add(id) : state.selected.delete(id));
      showChecks();
    };
    $('approve').onclick = e => {
      const ids = reviewable().filter(id=>state.selected.has(id));
      if (!ids.length || state.batch.daily) return;
      run(e.currentTarget, ()=>changeBatch('approve',{ids}));
    };
    $('targets').onclick = e => {
      const btn = e.target.closest('button');
      if (!btn) return;
      const d = btn.dataset;
      if (d.ns) {
        if(ns.busy) {toast('上一条素材正在处理，请稍后再打开。');return;}
        const [i,k]=d.ns.split(','),t=state.batch.targets[i],o=t.outputs[k];
        ns.task=o.id;
        $('nsStory').textContent=t.title+' · '+t.language+' · 素材 '+o.material_id;
        $('nsSocial').showModal();
        nsOptions('x');
      } else if (d.play || d.retryOutput) {
        const [i,k] = (d.play || d.retryOutput).split(',');
        const t = state.batch.targets[i], o = t.outputs[k];
        if (d.play) play(t,o);
        else if (!state.batch.daily) run(btn, ()=>changeBatch('retry',{ids:[o.id]}));
      } else if (d.retryTarget && !state.batch.daily) {
        const target_id = state.batch.targets[d.retryTarget].id;
        run(btn, ()=>changeBatch('retry',{target_id}));
      }
    };
    $('player').onclose = () => {
      $('video').pause();
      $('video').removeAttribute('src');
      $('video').load();
    };
    $('video').onerror = () => {
      if ($('player').open) message('playerError','预览载入失败，请刷新任务后重试或下载成片。');
    };
  }

  async function init() {
    try { state.auth = await request('/api/ui/topbar'); }
    catch (e) {
      state.auth = {authenticated:false};
      message('gate', '未能取得登录状态，请刷新页面。' + e.message);
    }
    const auth = state.auth;
    window.UiTopbar.render({auth, userCard:'#userCard', authButton:'#authButton', refreshButton:'#refreshPage'});
    $('authButton').onclick = () => window.UiTopbar.handleAuthAction({auth});
    $('toggleNav').onclick = () => $('toggleNav').setAttribute('aria-expanded',String($('quickNav').classList.toggle('open')));
    window.QuickNav.render({container:'#quickNav', auth,
      activeKey: !location.hash || location.hash === '#templates' ? 'clipTemplates' : 'clipBatches'})
      .then(()=>window.QuickNav.setActive('#quickNav',activeKey()));
    if (!auth.authenticated) {
      if (!$('gate').textContent.includes('未能')) message('gate', '请先使用飞书登录，再查看剪辑模板与制作任务。');
      return;
    }
    if (!auth.user?.is_admin && !auth.user?.permissions?.video_editing) {
      message('gate','当前账号暂无视频剪辑权限，请联系管理员。');
      return;
    }
    $('gate').hidden = true;
    $('workspace').hidden = false;
    bindTemplates();
    bindTasks();
    try {
      const saved = JSON.parse(sessionStorage.getItem(pendingKey()) || 'null');
      if (Array.isArray(saved)) {
        state.pending = saved.filter(o=>o?.request?.operation_id && Array.isArray(o.request.items));
        pendingOrder();
      }
    } catch (_) { /* No recoverable draft in this session. */ }
    document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
    document.querySelectorAll('dialog').forEach(d=>d.oncancel=e=>{if(state.busy||ns.busy)e.preventDefault();});
    bindLibrary();
    $('refreshData').onclick = () => run($('refreshData'),loadData);
    window.addEventListener('hashchange', route);
    route();
    loadOptions().then(()=>{
      if (state.batch) showTargets();
      else if (state.items.length) showList();
    }).catch(e=>{if (state.view === 'templates') message('notice',state.optionsError);});
    function poll() {
      if (!state.busy && !document.hidden && !$('workspace').hidden && state.view === 'tasks' && !state.loading) loadData();
    }
    setInterval(poll,5000);
    setInterval(()=>{
      if (state.view==='templates' && !state.busy && !state.loading && !document.hidden &&
          !$('workspace').hidden && !document.querySelector('dialog[open]')) loadData();
    },60000);
    document.addEventListener('visibilitychange', poll);
  }
  init();
})();
