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
  const styleNames = {story_recap:'剧情解说', dw_recut: '每日二剪', hook: '爆点引流', long: '连贯剧情', dw_romance: '亲密戏前置', dw_highlight: '剧情高光前置 3–5 秒'};
  const styleName = t => t.style === 'story_recap' && t.voice_rate
    ? '剧情解说 · 旁白 ' + t.voice_rate + '× · 画面原速' : styleNames[t.style];
  const isHighlight = t => t?.style === 'dw_highlight';
  const social = t => t?.style === 'dw_romance' || isHighlight(t);
  const highlightProducts = () => state.options.products.filter(p => p.id === 3214 || p.id === 3642);
  const statuses = {
    running: ['制作中', 'blue'], pending: ['等待中', ''], ready: ['已完成', 'green'],
    partial: ['部分完成', 'amber'], failed: ['失败', 'red'], review: ['待审核', 'amber']
  };
  const receipts = {
    review: ['待审核', 'amber'], pending: ['入库处理中', 'blue'], stored: ['已入库', 'green'],
    unknown: ['回执待核对', 'amber'], failed: ['入库失败', 'red']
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
  function templateCard(t, index) {
    const active = t.enabled == null ? badge('调度待核对', 'amber') : t.enabled ? badge('已启用', 'green') : badge('已停用');
    const version = t.daily ? '原计划 · 只读' : `版本 ${t.version}`;
    const lang = t.languages?.length ? t.languages.map(language).join('、') : '全部语言';
    const button = (action, label, cls = '') =>
      `<button type="button" data-action="${action}" data-index="${index}" class="${cls}">${label}</button>`;
    if (t.style === 'story_recap') return recapCard(t, button, active);
    if (t.style === 'dw_recut') return recutCard(t, button);
    const dailyLink = t.latest_id ? `<a href="${link(t.latest_id)}" class="button">查看最近批次</a>` : '<a href="#tasks">查看制作任务</a>';
    const actions = t.daily ? dailyLink : t.can_edit === false ? '' :
      button('edit', '编辑') + button('copy', '复制') + button('toggle', t.enabled ? '停用' : '启用') +
      (t.enabled ? button('order', '发起剪辑', 'primary') : '');
    return `<article class="card ${t.daily ? 'daily' : ''}">
      <div class="bar"><h3>${esc(t.name)}</h3>${active}</div>
      <div class="tags">${badge('产品 ' + (t.product_name || t.product_id), 'blue')}${badge('剧库 ' + catalogNames[t.catalog])}
        ${badge(t.free_only ? '仅免费集' : '全部可用集')}${badge(t.intake === 'review' ? '人工审核' : '自动入库')}${limitBadge(t)}</div>
      <dl>
        ${t.boards?.length ? `<dt>按榜单选剧</dt><dd>${esc(t.boards.map(k=>boardNames[k]).join('、'))} · 每剧 ${esc(t.board_count)} 条</dd>` : ''}
        <dt>制作数量</dt><dd>${t.daily ? '按当日推荐榜，每部剧 2–3 条' : isHighlight(t) ? `每剧默认 ${esc(t.default_count)} 条，发起时可逐剧指定` : social(t) ? `默认 ${esc(t.default_count)} 条，发起时可改时长和条数` : (t.distribution === 'each' ? '每种语言各做指定数量' : '按资源总量分配')}</dd>
        <dt>语言范围</dt><dd>${esc(lang)}</dd>
        <dt>剪辑规则</dt><dd>${esc(styleName(t))} · ${esc(modeNames[t.mode])}${t.variants > 1 ? `（每套 ${esc(t.variants)} 版）` : ''} · ${esc(timeRange(t))}</dd>
        ${t.daily ? `<dt>自动运行</dt><dd>${esc(t.schedule)}</dd>` : ''}
      </dl>
      <small>${[t.owner, version, t.updated_at].filter(Boolean).map(esc).join(' · ')}</small>
      <footer>${actions}</footer></article>`;
  }

  function batchCard(b) {
    const progress = b.unavailable ? '进度 —' : b.total == null ? '目标待确认' :
      meter(b.finished, b.total, `入库 ${b.stored ?? '—'}`);
    const alerts = [['待审核', b.review], ['待核对', b.unknown], ['入库失败', b.intake_failed], ['剪辑失败', b.failed], ['缺口', b.shortage]];
    return `<a href="${link(b.id)}" class="batch">
      <div class="stack"><h3>${esc(b.name)}</h3><small>${[b.created_at, b.owner].filter(Boolean).map(esc).join(' · ')}</small></div>
      ${progress}<div class="stack"><div class="tags">${status(b)}${b.daily ? badge('每日自动') : ''}</div>
      <small>${esc(b.stage)}${b.automation?.stage ? " · "+esc(b.automation.stage) : ""}</small>${alerts.some(([,n])=>n) ? `<small class="amber">${alerts.filter(([,n])=>n).map(([s,n])=>s+' '+esc(n)).join(' · ')}</small>` : ''}</div>
      <span class="blue">查看详情 ›</span></a>`;
  }

  function matches(query, fields) {
    return !query || fields.some(v => String(v ?? '').toLowerCase().includes(query));
  }
  function showList() {
    const isTemplates = state.view === 'templates';
    const filter = $('filter').value, word = $('search').value.trim().toLowerCase();
    const entries = state.items.map((item, index) => {
      const key = isTemplates ? (item.enabled ? 'on' : item.enabled === false ? 'off' : '') : item.status;
      if (filter && (filter === 'daily' ? !item.daily && !item.recut && !item.template?.recut : filter !== key)) return '';
      if (!matches(word, [item.name, item.owner, item.id, item.product_name, item.created_at])) return '';
      return isTemplates ? templateCard(item, index) : batchCard(item);
    }).filter(Boolean);
    $('resultCount').textContent = `共 ${entries.length} ${isTemplates ? '个模板' : '个批次'}`;
    $('entries').className = isTemplates ? 'cards' : 'batches';
    $('entries').innerHTML = entries.join('') || (filter || word ? empty('没有符合条件的结果', '换个关键词或筛选条件试试。')
      : isTemplates ? empty('还没有剪辑模板', '新建模板，保存后可以按剧 ID 或资源 ID 批量发起剪辑。')
        : empty('还没有制作任务', '选择一个剪辑任务模板，填入 ID 和制作条数。'));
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
      <small>剪法 ${scriptNumber}${o.duration_ms > 0 ? ' · ' + Math.round(o.duration_ms / 1000) + ' 秒' : ''}</small></div>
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
        showList();
      }
      const time = new Date().toLocaleTimeString('zh-CN', {hour12:false});
      $('updated').textContent = `每 5 秒刷新 · ${time} 更新`;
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
    $('search').value = $('targetSearch').value = $('targetFilter').value = '';
    $('search').placeholder = isTemplates ? '搜索模板名、产品或创建人' : '搜索批次、模板名、日期或创建人';
    $('filter').innerHTML = choices([['', '全部状态'], ['daily','每日自动'], ...(isTemplates ?
      [['on','已启用'], ['off','已停用']] : Object.entries(statuses).map(([k,v])=>[k,v[0]]))]);
    $('resultCount').textContent = '';
    $('live').hidden = isTemplates;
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
    $('distribution').disabled = highlight;
    if (highlight) {
      $('episodes').value = 'all';
      $('distribution').value = 'total';
    }
    $('countField').hidden = !isSocial;
    $('defaultCount').disabled = !isSocial;
    $('defaultCount').value = t?.default_count ?? 5;
    $('mode').disabled = isSocial;
    if (isSocial) {
      $('mode').value = 'independent';
      $('intake').value = 'review';
      if (!t) {
        if (highlight) selectHighlightProduct();
        if (!$('languages').querySelector('[aria-pressed=true]')) {
          $('languages').querySelectorAll('[data-lang]').forEach(b =>
            b.setAttribute('aria-pressed', String(highlight ? ['en','ja','ko'].includes(b.dataset.lang) : b.dataset.lang === 'en')));
        }
        languageHint();
      }
      refreshMode();
    }
    for (const key of ['minSeconds','maxSeconds']) {
      $(key).min = highlight || longer ? 600 : isSocial ? 60 : 10;
      $(key).max = isSocial ? 1800 : longer ? 1200 : 600;
    }
    $('minSeconds').value = t?.min_seconds ?? (longer || isSocial ? 600 : 60);
    $('maxSeconds').value = t?.max_seconds ?? (isSocial ? 1800 : longer ? 1200 : 180);
  }
  function languageHint() {
    const count = $('languages').querySelectorAll('[aria-pressed=true]').length;
    $('languageHint').textContent = count ? `已选 ${count} 种语言` : '未指定语言，将匹配所有可用语言。';
  }
  function chartPicker(el, template) {
    const order = el.id === 'orderBoards';
    const selected = template?.boards || [];
    el.innerHTML = `<div class="row"><strong>${order?'本次选剧':'默认选剧'}</strong>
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
        <small>可多选，同剧跨榜只算一次。按英文榜单选剧，再按剧目编号匹配目标语言。${order?'预览后可逐剧调整。':'发起时可临时更换榜单。'}</small>
      </div>`;
    const choose = useBoards => {
      el.querySelector('[data-settings]').hidden = !useBoards;
      el.querySelector('input[type=number]').disabled = !useBoards;
      for (const b of el.querySelectorAll('[data-source]'))
        b.setAttribute('aria-pressed', String((b.dataset.source==='boards')===useBoards));
      if (order) {
        $('kind').parentElement.hidden = $('rows').parentElement.hidden = useBoards;
        resetPreview();
      }
    };
    for (const b of el.querySelectorAll('[data-source]')) b.onclick=()=>choose(b.dataset.source==='boards');
    if (order) el.oninput=resetPreview;
    choose(selected.length > 0);
  }
  function chartValues(el) {
    if (el.hidden || el.querySelector('[data-settings]').hidden) return null;
    const boards = Array.from(el.querySelectorAll('input:checked'),x=>x.value);
    const count = el.querySelector('input[type=number]').valueAsNumber;
    if (!boards.length) throw new Error('请至少选择一个麦芽官网榜单。');
    if (!Number.isSafeInteger(count) || count<1) throw new Error('每剧制作条数应为正整数。');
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
    const pairs = highlightProducts();
    const match = pairs.find(p => p.catalog === $('catalog').value) ||
      (!$('product').value && pairs.length === 1 ? pairs[0] : null);
    $('product').value = match?.id ?? '';
    if (match) $('catalog').value = match.catalog;
  }
  function syncProductOptions() {
    const highlight = $('style').value === 'dw_highlight';
    const romance = $('style').value === 'dw_romance';
    const pairs = highlightProducts();
    $('highlightProductHint').hidden = !highlight;
    $('romanceProductHint').hidden = !romance;
    if (romance) {
      const products = state.options.products;
      const current = products.find(p => p.id === Number($('product').value));
      if (current) $('catalog').value = current.catalog;
      else if (products.length === 1) {
        $('product').value = products[0].id;
        $('catalog').value = products[0].catalog;
      }
      $('intake').value = 'review';
    }
    const ns = $('product').value === '3731';
    $('catalog').disabled = ns || romance;
    for (const opt of $('product').options) {
      opt.disabled = highlight && !!opt.value && !pairs.some(p => p.id === Number(opt.value));
    }
    for (const opt of $('catalog').options) {
      opt.disabled = opt.value === 'netshort' || (highlight && !pairs.some(p => p.catalog === opt.value));
    }
    $('nsHint').hidden = !ns || romance;
    $('templateBoards').hidden = !ns;
    $('templateBoards').querySelector('input[type=number]').disabled = !ns || $('templateBoards').querySelector('[data-settings]').hidden;
    $('episodes').disabled = ns || highlight;
    $('intake').disabled = ns || highlight || romance;
    for (const opt of $('style').options) {
      if (opt.value === 'dw_highlight') opt.disabled = ns || !pairs.length;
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
    $('editor').showModal();
    $('editor').scrollTop = 0;
    $('name').focus();
  }
  function templatePayload() {
    const p = state.options.products.find(item => item.id === Number($('product').value));
    if (!p) throw new Error('请选择素材产品。');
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
      min_seconds: $('minSeconds').valueAsNumber, max_seconds: $('maxSeconds').valueAsNumber,
      intake: $('intake').value, enabled: $('enabled').checked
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
    $('highlightHint').hidden = $('materialKind').hidden = !highlight;
    $('materialKind').disabled = !highlight;
    $('romanceHint').hidden = highlight;
    $('autoKind').textContent = highlight ? '自动识别剧 ID 或素材 ID' : '自动识别剧 ID 或资源 ID';
    $('orderMin').min = $('orderMax').min = highlight ? 10 : 1;
    $('dwOrder').hidden = $('autoKind').hidden = !dw;
    $('kind').value = dw ? 'auto' : 'drama';
    $('orderMin').value = t.min_seconds / 60;
    $('orderMax').value = t.max_seconds / 60;
    $('orderCount').value = Math.min(t.default_count || 5, t.max_materials ?? Infinity);
    $('rowsLabel').textContent = highlight ? '剧 ID 或素材 ID 和制作条数' : dw ? '剧 ID 或资源 ID' : 'ID 和制作条数';
    $('pasteHint').textContent = highlight ?
      '每行一个 ID，空格后填该剧条数，省略则用上方默认值。可混填剧 ID 和素材 ID。素材会追溯到原剧，同一剧目版本的条数会合并。' : dw ? '每行填一个 ID。单独指定条数时，在 ID 后加空格和数字，例如 38296 3。' :
      '每行一个 ID 和对应条数，支持用空格、逗号或制表符分隔。可直接粘贴表格中的两列。';
    const ns = t.catalog === 'netshort';
    $('orderBoards').hidden = !ns;
    $('kind').parentElement.hidden = $('rows').parentElement.hidden = false;
    if (ns) chartPicker($('orderBoards'), t);
    $('kind').querySelector('[value=resource]').textContent = ns ? '麦芽剧目编号 · 匹配语言版本' : '资源 ID · 关联语言版本';
    if (ns) {
      $('rowsLabel').textContent = '麦芽短剧 ID 或剧目编号和条数';
      $('pasteHint').textContent = '请选择对应类型，每行填写短剧 ID 或剧目编号，空格后填条数。请粘贴原始 19 位 ID，避免表格自动取整。';
    }
    $('rows').value = '';
    $('orderConfig').innerHTML = `<strong>${esc(t.name)}</strong>${rules(t, !dw)}${limitBadge(t)}
      <small>${highlight ? '按每部剧的总条数制作' : t.distribution === 'each' ? '每种语言各做指定数量' : '按资源总量分配'} · ${t.languages?.length ? t.languages.map(x=>esc(language(x))).join('、') : '全部语言'}</small>`;
    resetPreview();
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
    if (social(state.order)) {
      const a = $('orderMin').valueAsNumber, b = $('orderMax').valueAsNumber;
      const min = isHighlight(state.order) ? 10 : 1;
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
      <small>可调整各版本条数，填 0 则跳过。${isHighlight(state.order) ? '请核对原剧和语言，制作前会复核全部可用集。' : '制作前会复核每集片源和免费范围。'}</small>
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
  function recutCard(t, button) {
    const p = t.recut, last = t.latest, paid = p.source === 'paid_top';
    const plan = t.schedule_today, random = p.schedule_mode === 'random';
    const when = random ? '每天随机 '+p.runs_per_day+' 次' : '每天 '+p.time;
    return `<article class="card daily">
      <div class="bar"><h3>${esc(t.name)}</h3>${t.enabled ? badge('定时已开启','green') : badge('定时已关闭')}</div>
      <div class="tags">${badge('每日二剪','blue')}${badge('3214 · 社媒专用')}${badge(paid?'跟随频道语言':language(t.languages[0]))}${limitBadge(t)}</div>
      <dl><dt>自动制作</dt><dd>${esc(when)}（北京）· 每次${paid?'每频道 '+(p.per_channel??1)+' 条':'最多 '+Math.min(p.daily,t.max_materials??Infinity)+' 条'} · ${esc(timeRange(t))}</dd>
      ${random && plan?.next_at ? `<dt>下次计划</dt><dd>${esc(plan.next_at)}${plan.remaining.length>1?`<details><summary>今天剩余 ${plan.remaining.length} 次</summary>${esc(plan.remaining.join('、'))}</details>`:''}</dd>`:''}
      <dt>选材条件</dt><dd>${paid?'近 3 天投放 D0 总收入 TOP · 同收入看 X 播放量':(p.source === 'facebook' ? 'FB' : 'X')+' 近 '+p.window+' 天 · 至少 '+p.paid+' 个有收入账号 · 主选覆盖 ≥ '+p.pages+' 个账号'}</dd>
      <dt>爆款发布</dt><dd>${p.channel ? esc(p.channel.toUpperCase()+' · '+t.destination.name+(paid?' · '+t.destination.accounts+' 个频道':'')) : '仅制作入库，未选发布模板'}</dd>
      ${last?.day ? `<dt>最近执行</dt><dd>${esc(last.day)}${last.scheduled_at?' '+esc(last.scheduled_at)+' · 第 '+last.slot+' 次':''} · ${esc(last.stage)} · 入选 ${last.picks} 条${last.totals?' · 已确认 '+last.totals.posts+' / '+(last.totals.requested??last.totals.channels)+' 帖':''}${note(last.error)}</dd>` : ''}
      </dl><small>${esc(t.owner)} · 版本 ${t.version} · ${esc(t.updated_at)}</small>
      <footer>${t.can_edit ? button('edit','编辑计划','primary') : ''}${button('copy','复制')}
      ${t.can_edit && t.enabled ? button('toggle','关闭定时') : ''}
      ${last?.batch ? `<a href="${link(last.batch)}">查看最近批次</a>` : ''}</footer></article>`;
  }

  function cutProgress(b) {
    const a = b.automation;
    if (!a?.stage) return '';
    const destination = b.template.style === 'story_recap' ? recapDestination(b.template) :
      b.template.destination ? b.template.recut.channel.toUpperCase()+' · '+b.template.destination.name : '仅入库';
    const t = a.totals;
    const receipts = a.deliveries.map(d=>`<small>${d.channel ? esc(platformNames[d.channel])+' · ' : ''}${esc(d.state)} · 成片 ${d.count} 条 · 匹配 ${d.matched??'—'} 条 · 已确认 ${d.published??0} 帖 · 待核对 ${d.unknown??'—'} · 任务 ${esc(d.run || d.plan || (['已跳过','提交被拒'].includes(d.state)?'未提交':'待回执'))}</small>${note(d.error)}`).join('');
    const summary = t ? `<div class="stack">
      <strong>扫描 ${t.scanned?.toLocaleString('zh-CN')??'—'} 条 · 制作完成 ${b.finished} 条 · 入库 ${b.stored} 条</strong>
      <strong>已发布 ${t.published_materials??'待核对'} 条不同成片 · 确认 ${t.posts} / ${t.requested??t.channels} 帖 · 覆盖 ${t.covered??t.posts} / ${t.channels} 个频道${t.filled!=null?' · 达标 '+t.filled+' 个频道':''}</strong>
      ${t.failed || t.unknown ? `<small>未发出 ${t.failed} 帖 · 结果待核对 ${t.unknown} 帖</small>` : ''}
      ${receipts ? `<details><summary>查看 ${a.deliveries.length} 次投稿回执</summary><div class="stack">${receipts}</div></details>` : ''}
      </div>` : receipts;
    return `<div class="stack"><strong>${esc(destination)} · ${esc(a.stage)}</strong>
      ${b.template.recut_time ? `<small>计划时间 ${esc(b.template.recut_day)} ${esc(b.template.recut_time)}（北京）· 第 ${b.template.recut_slot} 次</small>` : ''}
      ${note(a.error)}${summary}
      ${a.selection?.board ? `<small>${boardLabel(b.template)} · ${esc(a.selection.board.day)} · ${a.selection.picks.map(p=>esc(p.title)).join('、')}</small>` : a.selection?.channels ? channelResult(a.selection,false) : a.selection?.picks?.length ? `<small>母素材 ${a.selection.picks.map(v=>esc(v.mid)).join('、')} · 统计 ${esc(a.selection.start)} 至 ${esc(a.selection.end)}</small>` : ''}</div>`;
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
    return $('cutScheduleMode').value === 'random' ? Number($('cutRuns').value) : 1;
  }
  function validRuns(n) {
    return Number.isInteger(n) && n >= 1 && n <= 1440;
  }
  function cutSchedule() {
    const random = $('cutScheduleMode').value === 'random';
    $('cutTime').disabled = $('cutTime').parentElement.hidden = random;
    $('cutRuns').disabled = $('cutRuns').parentElement.hidden = $('cutRandomHint').hidden = !random;
    const time = $('cutTime').value;
    const now = new Date(Date.now()+8*3600000).toISOString().slice(11,16);
    $('cutNext').textContent = !$('cutEnabled').checked ?
      '定时已关闭，保存后不会自动制作或发布。关闭计划不撤回已提交的任务。' :
      random ? '每次独立选材和制作，实际发布时间取决于制作进度和发布队列。' :
      (time > now ? '今天' : time === now ? '本分钟' : '明天')+'起按北京时间执行，每天最多一次。当天已执行的计划不会重跑。';
  }
  function cutHint() {
    const dest = destinations.find(t=>t.id === $('cutDest').value);
    const per=Number($('cutPerChannel').value);
    const runs=dailyRuns();
    $('cutPostGoal').textContent = !Number.isSafeInteger(per)||per<1 ? '请填写正整数' :
      !validRuns(runs) ? '请检查每天执行次数' :
      dest?.accounts!=null ? dest.accounts+' 个频道 × '+per+' 条 × '+runs+' 次，目标 '+(BigInt(dest.accounts)*BigInt(per)*BigInt(runs)).toLocaleString('zh-CN')+' 帖' : '选择发布模板后计算';
    $('cutHint').textContent = !$('cutLane').value ? '不提交任何发布任务。' : !dest ?
      '选择一个发布模板。仅提交本批次已确认入库的成片。' :
      [dest.minimum || dest.maximum ? '模板时长 '+(dest.minimum || 0)+' 至 '+(dest.maximum || '不限')+' 秒，制作时自动取交集' : '',
        ...(dest.limits || []), dest.limits?.length ? '新片没有历史业绩，可能无法达到以上条件。' : '', '按爆款素材发布单独触发，不改变原模板定时。账号、语言、去重和素材条件仍生效，未匹配时不发帖。'].filter(Boolean).join(' · ');
    if (paidCut() && dest) {
      $('cutHint').textContent = [dest.accounts+' 个目标频道','每条成片最多发给 '+dest.capacity+' 个频道',
        '母素材按近 3 天投放收入筛选',...(dest.limits || []).map(t=>t.replace(/^收入 /,'投放 D0 收入 ')),
        '原片顺剪不设时长下限，上限同时受频道和模板限制'+(dest.maximum?'（模板最长 '+dest.maximum+' 秒）':'')+'。普通发布的时长及定时不变。'].join(' · ');
    }
    $('cutSave').textContent = $('cutEnabled').checked ? ($('cutLane').value ? '保存并开启制作与发布' : '保存并开启制作') : '保存（定时关闭）';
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
    $('cutTime').value = p.time;
    $('cutScheduleMode').value = p.schedule_mode ?? 'fixed';
    $('cutRuns').value = p.runs_per_day ?? 1;
    $('cutPerChannel').value = p.per_channel??1;
    $('cutMaxMaterials').value = t?.max_materials ?? '';
    $('cutSource').value = t ? p.source : 'paid_top';
    $('cutEnabled').checked = !copy && !!t?.enabled;
    const field = key=>{
      const [low,high] = opts.recut_limits[key];
      return `<label class="field">${cutFields[key]}<input type="number" required id="cut_${key}" min="${low}" max="${high}" step="${['floor','multiple','revenue'].includes(key)?'any':'1'}" value="${p[key]}"></label>`;
    };
    const keys = Object.keys(cutFields);
    $('cutRules').innerHTML = '<legend>选材阈值</legend>'+keys.slice(0,8).map(field).join('');
    $('cutControl').innerHTML = '<legend>数量与防重复</legend>'+keys.slice(8).map(field).join('');
    $('cutEstimate').replaceChildren();
    $('cutLane').value = paidCut() ? 'x' : copy ? '' : p.channel;
    refreshCutMode();
    cutSchedule();
    $('recut').showModal();
    $('recut').scrollTop = 0;
    await loadDestinations(copy ? '' : p.template);
  }
  function cutPayload(preview=false) {
    const paid = paidCut();
    if (paid && !$('cutDest').value) throw new Error('请先选择目标 X 画像模板');
    preview = preview && !paid;
    if (!validRuns(dailyRuns())) throw new Error('每天执行次数请填写 1–1440 的整数');
    const recut={time:$('cutTime').value || '11:30', source:$('cutSource').value,
      schedule_mode:$('cutScheduleMode').value, runs_per_day:dailyRuns(),
      channel:preview?'':$('cutLane').value, template:preview?'':$('cutDest').value};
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
      enabled:$('cutEnabled').checked,destination_version:destinations.find(t=>t.id===recut.template)?.version};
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
    $('cutScheduleMode').onchange = ()=>{cutSchedule();cutHint();};
    $('cutRuns').oninput = cutHint;
    $('cutTime').oninput = cutSchedule;
    $('cutEnabled').onchange = ()=>{cutSchedule();cutHint();};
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
        $('search').value = $('filter').value = '';
        await loadData();
        toast(saved.enabled?'每日计划已开启。':'模板已保存，定时关闭。');
      });
    };
  }

  let recapEdit, previewRecap;
  const platformNames = {fb:'Facebook', x:'X', tt:'TikTok'};
  const recapBindings = p => p.targets || (p.channel ? [{channel:p.channel,template:p.template}] : []);
  const isMoboRecap = () => $('rcProduct').value === '3642';
  const boardLabel = t => t.catalog === 'moboreels' ? 'MoboReels 社媒推荐榜' : 'DramaWave 付费 TOP100 · 英语榜';
  const recapDestination = t => recapBindings(t.recut).map(({channel})=>
    platformNames[channel]+' · '+(t.destinations?.[channel] || t.destination).name).join('、') || '仅入库';

  function recapCard(t, button, active) {
    const p=t.recut, last=t.latest;
    return `<article class="card">
      <div class="bar"><h3>${esc(t.name)}</h3>${active}</div>
      <div class="tags">${badge('英语'+styleName(t),'blue')}${badge('免费集')}${badge('自动入库')}${limitBadge(t)}</div>
      <dl><dt>自动选剧</dt><dd>${boardLabel(t)} · 每次 ${Math.min(p.daily,t.max_materials??Infinity)} 部</dd>
        <dt>时长</dt><dd>${t.min_seconds}–${t.max_seconds} 秒 · 每剧 1 条</dd>
        <dt>定时制作</dt><dd>${p.scheduled ? '每天 '+esc(p.time)+'（北京）'+(t.enabled?'':' · 暂停') : '关闭'}</dd>
        <dt>入库后</dt><dd>${esc(recapDestination(t))}</dd>
        <dt>创建人</dt><dd>${esc(t.owner)}</dd></dl>
      ${last?.stage ? '<small>'+esc(last.day)+' · '+esc(last.stage)+note(last.error)+'</small>' : ''}
      <footer>${t.can_edit ? button('edit','编辑计划') : ''}${button('copy','复制')}
        ${last?.batch ? '<a href="'+link(last.batch)+'">最近批次</a>' : ''}
        ${t.enabled && t.can_edit ? button('selectRecap','预览选剧','primary') : ''}</footer>
      </article>`;
  }

  function selectedLanes() {
    return [...$('rcLanes').querySelectorAll('input:checked')].map(el=>el.value);
  }

  function recapHint() {
    const lanes=selectedLanes();
    $('rcClear').hidden=$('rcDestFields').hidden=!lanes.length;
    $('rcHint').textContent=lanes.length
      ? '同一成片入库后，分别按各平台模板的账号、语言和频控自动提交。'
      : '仅入库 · 不勾选平台时，只制作并入库。';
  }

  async function setRecapLane(lane, checked, saved='') {
    const box=$('rcField-'+lane);
    box.replaceChildren();
    box.hidden=!checked;
    message('recapError','');
    recapHint();
    if (!checked) return;
    box.innerHTML=`<label class="field">${platformNames[lane]} 发布模板
      <select required id="rcDest-${lane}"><option value="">读取中…</option></select></label>
      <small role="status"></small>`;
    const select=box.querySelector('select'), hint=box.querySelector('small');
    try {
      const {items}=await api((isMoboRecap()?'/mobo-publish-targets/':'/publish-targets/')+lane);
      // A product change or deselection detaches this lane's original controls.
      if (!select.isConnected) return;
      select.innerHTML=choices([['',items.length?'选择自动发布模板':'没有匹配产品的可用模板'],
        ...items.map(v=>[v.id, v.name+' · v'+v.version])]);
      select.value=saved;
      select.onchange=()=>{
        const dest=items.find(v=>v.id===select.value);
        select.dataset.version=dest?.version??'';
        hint.className='';
        hint.textContent=dest ? '时长 '+(dest.minimum||0)+'–'+(dest.maximum||'不限')+' 秒'+
          (dest.limits?.length?'，还需满足 '+dest.limits.join('、'):'')+'。'+
          (dest.active?'':'目标自身定时已关闭，关联后仍会发起单次发布。') : '';
      };
      select.onchange();
      if (!items.length || (saved && !select.value)) {
        hint.className='error';
        hint.textContent=items.length ? '原关联不可用，请重新选择或取消勾选此平台。' :
          '请先为当前产品配置 '+platformNames[lane]+' 发布模板，或取消勾选此平台。';
      }
    } catch (err) {
      select.innerHTML=choices([['','读取失败']]);
      hint.className='error';
      hint.textContent=err.message+'，可重新勾选此平台重试。';
    }
  }

  function recapProduct(p={}) {
    $('rcSource').textContent=(isMoboRecap()?'当天推荐资源去重，优先榜上的英文版本。':'按当天付费名次匹配英文剧集。')+
      '优先近 7 天本模板未制作的剧。每剧 1 条，手动和定时制作均受单次上限约束。';
    const lanes=isMoboRecap()?['fb','x']:['fb','x','tt'];
    $('rcLanes').innerHTML=lanes.map(lane=>`<label class="check"><input type="checkbox"
      value="${lane}" id="rcLane-${lane}">${platformNames[lane]}</label>`).join('');
    $('rcDestFields').innerHTML=lanes.map(lane=>`<div class="stack full" id="rcField-${lane}" hidden></div>`).join('');
    message('recapError','');
    for (const {channel,template} of recapBindings(p)) {
      $('rcLane-'+channel).checked=true;
      setRecapLane(channel,true,template);
    }
    recapHint();
  }

  async function editRecap(t,copy=false) {
    const {products}=await loadOptions();
    const options=products.filter(p=>[3214,3642].includes(p.id));
    if (!options.length) throw new Error('没有可用的 MoboReels 或 DramaWave 社媒产品权限。');
    recapEdit=copy?null:t;
    const p=t?.recut||{};
    $('recapTitle').textContent=(recapEdit?'编辑':'新建')+'英语剧情解说';
    $('rcName').value=t?t.name+(copy?' · 副本':''):'';
    $('rcProduct').innerHTML=options.map(o=>`<option value="${o.id}">${boardLabel(o)}</option>`).join('');
    $('rcProduct').value=String(t?.product_id||options[0].id);
    $('rcLimit').value=p.daily||1;
    $('rcMaxMaterials').value=t?.max_materials??'';
    $('rcMin').value=t?.min_seconds||300;
    $('rcMax').value=t?.max_seconds||320;
    $('rcEnabled').checked=t?.enabled??true;
    $('rcSchedule').checked=!copy&&!!p.scheduled;
    $('rcTime').value=p.time||'11:30';
    $('rcTime').disabled=!$('rcSchedule').checked;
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
        <small>${esc(v.content_id)} · 免费 ${v.episodes} 集${v.recent?' · 近期已选':''}</small></span>
        </label>`).join('')||empty('暂无可用英文剧目','请在榜单或片源更新后再试。');
      recapCount();
    } catch(e) {
      $('rqMeta').textContent='选剧未完成';
      message('recapOrderError',e.message);
    }
  }

  function bindRecap() {
    $('newRecap').onclick=e=>run(e.currentTarget,()=>editRecap(null));
    $('rcProduct').onchange=()=>recapProduct();
    $('rcLanes').onchange=e=>setRecapLane(e.target.value,e.target.checked);
    $('rcClear').onclick=()=>recapProduct();
    $('rcSchedule').onchange=()=>$('rcTime').disabled=!$('rcSchedule').checked;
    $('recapForm').onsubmit=e=>{
      e.preventDefault();
      run($('rcSave'),async()=>{
        const destination_versions={};
        const targets=selectedLanes().map(channel=>{
          const select=$('rcDest-'+channel);
          if (!select.value || !select.dataset.version) throw new Error('请选择 '+platformNames[channel]+' 发布模板。');
          destination_versions[channel]=Number(select.dataset.version);
          return {channel,template:select.value};
        });
        const t=await api('/templates',{id:recapEdit?.id, version:recapEdit?.version, name:$('rcName').value.trim(),
          style:'story_recap', catalog:isMoboRecap()?'moboreels':'dramawave', product_id:Number($('rcProduct').value),
          free_only:true,distribution:'total',mode:'independent',languages:['en'],intake:'auto',enabled:$('rcEnabled').checked,
          min_seconds:Number($('rcMin').value),max_seconds:Number($('rcMax').value),
          max_materials:materialLimit('rcMaxMaterials'),destination_versions,
          recut:{daily:Number($('rcLimit').value),scheduled:$('rcSchedule').checked,time:$('rcTime').value||'11:30',targets}});
        $('recap').close();
        await loadData();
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

  function bindTemplates() {
    bindRecap();
    bindCuts();
    $('create').onclick = e => run(e.currentTarget, ()=>editTemplate(null, false));
    $('entries').onclick = e => {
      const button = e.target.closest('button[data-action]');
      if (!button) return;
      const t = state.items[+button.dataset.index];
      if (!t || t.daily) return;
      const action = button.dataset.action;
      if (action === 'order') return openOrder(t);
      if (t.style === 'story_recap') return run(button, () => action === 'selectRecap' ?
        selectRecap(t) : editRecap(t, action === 'copy'));
      run(button, async () => {
        if (action === 'toggle') {
          await api('/templates', {...t, enabled: !t.enabled});
          await loadData();
          toast(t.enabled ? '模板已停用。已提交的任务继续制作。' : '模板已启用。');
        } else if (t.style === 'dw_recut') await editCut(t, action === 'copy');
        else await editTemplate(t, action === 'copy');
      });
    };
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
        await api('/templates', templatePayload());
        $('editor').close();
        $('search').value = $('filter').value = '';
        await loadData();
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
    $('filter').onchange = $('search').oninput = showList;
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
    document.addEventListener('visibilitychange', poll);
  }
  init();
})();
