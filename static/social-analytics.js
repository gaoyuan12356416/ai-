(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  const API = '/api/social-analytics';
  const dimensions = {date:'日期',platform:'渠道',owner:'人员',drama:'剧目',channel:'账号/频道/主页',publish_template:'细分发布模板',link_type:'链接类型',language:'语言'};
  const defaultGroups = ['date','platform'];
  const filterKeys = ['platform','owner','drama','channel','link_type','language','publish_template'];
  // These are the report's fixed channels, including those with no campaigns.
  const platformOptions = [
    {value:'facebook',label:'Facebook'}, {value:'tiktok',label:'TikTok'},
    {value:'x',label:'X'}, {value:'youtube',label:'YouTube'},
    {value:'youtube_shorts',label:'YouTube Shorts'}
  ];
  const optionPageSize = 50;
  const smallFilters = ['owner','link_type','language','publish_template'];
  // A filter can have checked values outside the currently visible search results.
  const selections = Object.fromEntries(filterKeys.map(key => [key,new Set()]));
  const metrics = {
    clicks:{label:'落地页点击',hint:'链接带来的点击次数',color:'#4d7ddd'},
    views:{label:'落地页访问',hint:'落地页访问次数',color:'#829acc'},
    installs:{label:'安装数',hint:'归因安装量',color:'#54a3a0'},
    conversions:{label:'付费转化数',hint:'每日充值人数累加 · 跨日不去重',color:'#aa93cf'},
    revenue:{label:'总收入 (USD)',hint:'充值与已回传的 IAA 广告收入合计',color:'#ceac67',money:true},
    iap:{label:'充值收入 (USD)',hint:'应用内购买',color:'#467ab2',money:true},
    iaa:{label:'IAA 广告收入 (USD)',hint:'按 UTC 收益日统计',color:'#278877',money:true},
    refunds:{label:'退款 (USD)',hint:'退款金额',color:'#c39496',money:true},
    published_count:{label:'成功发布数',hint:'按确认回执去重 · 北京时间 08:00 换日',color:'#4e809e'},
    post_count:{label:'X Post 数',hint:'X 目标账号 Post',color:'#537bb7'},
    repost_count:{label:'X Repost 数',hint:'X 目标账号 Repost',color:'#7695ae'},
    install_rate:{label:'安装率',percent:true},pay_rate:{label:'付费率',percent:true},links:{label:'生成链接数',hint:'所选 UTC 日期内创建的有效链接',color:'#8a99b0'},
    cost_per_publish:{label:'单次发布成本 (USD)',hint:'接口费＋视频体积×流量刊例价，按成功发布数平均，估算值',money:true,precision:4},
    revenue_per_publish:{label:'单次发布收入 (USD)',hint:'期内总收入÷期内成功发布数，含历史帖子贡献，非逐帖生命周期收益',money:true,precision:4}
  };
  const unitMetricKeys = ['cost_per_publish','revenue_per_publish'];
  const tableMetricKeys = Object.keys(metrics).filter(key => ![...unitMetricKeys,'refunds','post_count','repost_count'].includes(key));
  const kpiKeys = ['revenue','iap','iaa','published_count','clicks','views','installs','conversions','refunds','links'];
  const chartMetricKeys = ['revenue','iap','iaa','published_count','clicks','views','installs','conversions','refunds','post_count','repost_count','links'];
  const esc = value => String(value ?? '').replace(/[&<>"']/g,c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const finite = value => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value));
  const format = (value,key) => !finite(value) ? '—' : metrics[key]?.money ? '$' + Number(value).toLocaleString('en-US',{minimumFractionDigits:metrics[key].precision || 2,maximumFractionDigits:metrics[key].precision || 2}) : metrics[key]?.percent ? Number(value).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) + '%' : Number(value).toLocaleString('en-US',{maximumFractionDigits:2});
  const utcDate = date => date.toISOString().slice(0,10);
  const stamp = value => { const date = new Date(value); return value && Number.isFinite(date.getTime()) ? date.toISOString().replace('T',' ').slice(0,19) + ' UTC' : '未提供'; };
  let auth, options = {}, report = null, applied = null, allowed = false, dirty = false, busy = false;
  let epoch = 0, serial = 0, exportSerial = 0, exporting = false;
  let reportController, exportController;
  const optionRequests = new Map();
  let entryApplied = false, entryFiltersEdited = false;
  let platformMetadata = {}, metricApplicability = {};
  const refreshControls = window.bindReportRefresh?.({api:API, allowed:() => allowed, denied, reload:async () => {
    if (busy) return null;
    const generation = epoch;
    await Promise.allSettled(optionRequests.values());
    if (generation !== epoch || !allowed) return null;
    const loaded = filterKeys.filter(key => key !== 'platform' && options[key]);
    if (loaded.length) {
      if (!await loadOptions(loaded)) return null;
      renderFilterOptions(selectedFilters());
    }
    return await loadReport(dirty || !applied ? readQuery() : new URLSearchParams(applied));
  }}) || (() => {});

  function isPublicationMetric(key) { return ['published_count','post_count','repost_count','links'].includes(key); }
  function platformLabel(value) {
    return report?.platform_metadata?.[value]?.label || report?.quality?.platforms?.[value]?.label
      || platformMetadata[value]?.label || options.platform?.find(item => item.value === value)?.label || String(value);
  }
  function appliesTo(row,key) {
    const applicability = report?.metric_applicability || report?.meta?.metric_applicability || metricApplicability;
    const supported = applicability[key] || (['post_count','repost_count'].includes(key) ? ['x'] : null);
    if (!supported) return true;
    const selected = row?.platforms || (row?.platform ? [row.platform] : report?.meta?.platforms)
      || (applied?.getAll('platform').length ? applied.getAll('platform') : options.platform?.map(item => item.value) || []);
    return selected.some(platform => supported.includes(platform));
  }
  function statusText(status) {
    return ({complete:'已有源数据',partial:'数据不完整',unavailable:'待核实',missing:'未同步',unsynced:'未同步'})[status] || String(status || '');
  }
  function rowStatus(row) {
    const status = row.data_status || (row.platform && report.quality.platforms?.[row.platform]?.state);
    return statusText(status);
  }
  function metricDisplay(row,key) {
    if (!appliesTo(row,key)) return '不适用';
    if (row.traffic_incomplete && ['clicks','views'].includes(key)) {
      const received = row['received_' + key];
      const note = finite(received) ? '当前已回传 ' + format(received) + ' 次，数据不完整' : '数据不完整';
      return `<span class="partial-badge" title="${esc(note)}" aria-label="${esc(note)}">待补齐</span>`;
    }
    if (row.traffic_incomplete && key === 'install_rate') return '<span title="点击回传不完整，暂不计算安装率">—</span>';
    return format(row[key],key);
  }

  function message(text,kind = '') {
    const node = $('#page-message'); node.textContent = text; node.className = 'analytics-message' + (kind ? ' ' + kind : ''); node.hidden = !text;
  }
  function scopeLabel(scope) { $('#scope-label').textContent = scope === 'tenant' ? '数据范围：本租户全部人员（管理员）' : '数据范围：仅本人归属数据'; }
  function enableFilters(scope) {
    if (allowed) return;
    allowed = true;
    $('#filter-fields').disabled = false;
    if (scope) scopeLabel(scope);
    // A summary can already be open while its fieldset is waiting for permission.
    for (const detail of document.querySelectorAll('#dimension-filters details[open]')) void openFilter(detail);
  }
  let shownQuery = "", retained = false;
  function clearReport() {
    shownQuery = ""; retained = false;
    window.TTLandingReport?.clear();
    window.YTLandingReport?.clear();
    report = null;
    $('#report-content').classList.add('hidden');
    for (const id of ['kpi-grid','trend-chart','conversion-chart','ranking-chart','report-head','report-body','report-period','report-updated','page-summary','page-number','quality-message','platform-quality','ranking-caption','table-description','trend-caption']) $('#' + id).replaceChildren();
    $('#quality-message').hidden = true;
    updateControls();
  }
  function denied(error) {
    ++epoch; ++serial; ++exportSerial;
    reportController?.abort(); exportController?.abort();
    allowed = false; busy = false; exporting = false; applied = null; options = {};
    for (const values of Object.values(selections)) values.clear();
    clearReport(); $('#dimension-filters').replaceChildren(); $('#filter-fields').disabled = true;
    $('#date-fields')?.setAttribute('disabled','');
    $('#scope-label').textContent = '数据权限不可用';
    message(error.message || (error.status === 401 ? '登录已失效，请重新使用飞书登录。' : '暂无数据报表权限，请联系管理员。'),'error');
    if (error.status === 401) { auth = {...auth,authenticated:false}; UiTopbar.render({auth,userCard:'#userCard',authButton:'#authButton'}); }
  }
  async function request(path,{signal,raw = false,headers = {},...init} = {}) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort(); else signal?.addEventListener('abort',abort,{once:true});
    const timeout = setTimeout(abort,60000);
    try {
      const response = await fetch(path,{credentials:'same-origin',cache:'no-store',...init,signal:controller.signal,headers:{Accept:raw ? 'text/csv' : 'application/json',...(init.body ? {'Content-Type':'application/json'} : {}),...headers}});
      if (!response.ok) {
        let payload; try { payload = await response.json(); } catch (_) { payload = {}; }
        const error = new Error(payload.message || (response.status === 401 ? '登录已失效，请重新使用飞书登录。' : response.status === 403 ? '暂无数据报表权限，请联系管理员。' : '数据读取失败，请稍后重试（' + response.status + '）。'));
        error.status = response.status; throw error;
      }
      if (raw) {
        if (!/\btext\/csv\b/i.test(response.headers.get('Content-Type') || '')) throw new Error('导出响应格式异常，请刷新后重试。');
        return await response.blob();
      }
      try { return await response.json(); } catch (_) { throw new Error('服务返回了无效数据，请稍后重试。'); }
    } catch (error) {
      if (error.name === 'AbortError' && !signal?.aborted) throw new Error('请求超时，请稍后重试。');
      throw error;
    } finally { clearTimeout(timeout); signal?.removeEventListener('abort',abort); }
  }
  function updateControls() {
    refreshControls();
    const usable = allowed && !!report && !busy && !dirty && !retained;
    $('#export-report').disabled = !usable || exporting;
    $('#export-report').innerHTML = exporting ? '正在导出…' : '<span aria-hidden="true">↓</span> 导出全部分组 CSV';
    $('#previous-page').disabled = !usable || Number(report?.pagination?.page) <= 1;
    $('#next-page').disabled = !usable || Number(report?.pagination?.page) >= Number(report?.pagination?.pages);
    $('#page-size').disabled = !usable; $('#ranking-metric').disabled = !usable;
    $('#trend-metric').disabled = !report || busy;
    $('#apply-filters').textContent = busy ? '正在查询…' : '应用筛选';
    $('#report-content').classList.toggle('is-dirty',dirty);
    $('#report-content').setAttribute('aria-busy',String(busy));
    $('#report-head').querySelectorAll('button').forEach(button => { button.disabled = !usable; });
  }
  function markDirty() {
    if (!allowed) {
      if ($('#date-fields')?.disabled === false) {
        entryFiltersEdited = true;
        if (busy) {
          try { void loadReport(entryQuery(), true); }
          catch (error) { ++serial; reportController?.abort(); busy = false; message(error.message,'error'); }
        }
      }
      return;
    }
    dirty = true;
    // Prevent a pending query/export from becoming the result of newly edited filters.
    if (busy) { ++serial; reportController?.abort(); busy = false; clearReport(); message('筛选条件已修改，请点击「应用筛选」查询。'); }
    if (exporting) { ++exportSerial; exportController?.abort(); exporting = false; }
    $('#filter-hint').textContent = '筛选尚未应用；请点击「应用筛选」更新数据。'; $('#filter-hint').className = 'dirty-hint'; updateControls();
  }
  function dateRange(days, endOffset = 1) {
    const end = new Date(); end.setUTCHours(0,0,0,0); end.setUTCDate(end.getUTCDate()-endOffset);
    const start = new Date(end); start.setUTCDate(start.getUTCDate()-days+1);
    $('#date-start').value = utcDate(start); $('#date-end').value = utcDate(end);
  }
  function selectedFilters(query = new URLSearchParams()) {
    for (const key of filterKeys) for (const value of selections[key]) query.append(key,value);
    return query;
  }
  function updateFilterCount(detail) {
    const count = selections[detail.dataset.dimension].size;
    detail.querySelector('[data-count]').textContent = count ? '已选 ' + count : '全部';
  }
  function renderFilterOptions(query = new URLSearchParams()) {
    $('#dimension-filters').innerHTML = filterKeys.map(key => `<details class="multi-filter" data-dimension="${key}"><summary><span>${dimensions[key]}</span><strong data-count>全部</strong></summary><div class="filter-popover"><input type="search" class="option-search" aria-label="搜索${dimensions[key]}选项" placeholder="${key === 'drama' ? '输入剧名或剧目 ID' : '搜索' + dimensions[key]}"><div class="filter-option-list"></div><button type="button" class="filter-clear">清除选择</button></div></details>`).join('');
    for (const detail of document.querySelectorAll('#dimension-filters .multi-filter')) {
      const key = detail.dataset.dimension, values = new Set(query.getAll(key));
      selections[key].clear();
      if (values.size) {
        // Legacy YouTube URLs used unprefixed account IDs.
        const legacy = key === 'channel' && query.getAll('platform').length === 1
          && ['youtube','youtube_shorts'].includes(query.get('platform'));
        for (const {value} of options[key]) {
          if (values.has(value) || (legacy && value.startsWith('youtube:') && values.has(value.slice(8)))) selections[key].add(value);
        }
        updateFilterCount(detail);
      }
      if (key === 'platform') fillFilterOptions(detail);
    }
  }
  function loadOptions(keys) {
    const fields = keys.join(','), generation = epoch;
    if (optionRequests.has(fields)) return optionRequests.get(fields);
    const pending = request(API + '/options',{headers:{'X-Social-Options':fields}}).then(result => {
      if (generation !== epoch) return false;
      if (!result.options || keys.some(key => !Array.isArray(result.options[key]))) throw new Error('筛选项加载失败，请重新展开重试。');
      Object.assign(options,result.options);
      platformMetadata = result.platform_metadata || {}; metricApplicability = result.metric_applicability || {};
      // Both endpoints enforce the report ACL. Do not wait for slow totals to allow edits.
      enableFilters(result.scope);
      return true;
    }).finally(() => { if (generation === epoch) optionRequests.delete(fields); });
    optionRequests.set(fields,pending);
    return pending;
  }
  async function openFilter(detail) {
    const key = detail.dataset.dimension, list = detail.querySelector('.filter-option-list'), generation = epoch;
    const search = detail.querySelector('.option-search');
    if (options[key] || (key === 'drama' && !search.value.trim())) {
      fillFilterOptions(detail);
      return;
    }
    if (list.getAttribute('aria-busy') === 'true') return;
    list.setAttribute('aria-busy','true');
    list.textContent = '正在加载筛选项…';
    try {
      if (await loadOptions(smallFilters.includes(key) ? smallFilters : [key]) && detail.isConnected && detail.open) fillFilterOptions(detail);
    } catch (error) {
      if (generation !== epoch) return;
      if (error.status === 401 || error.status === 403) denied(error);
      else list.textContent = '筛选项加载失败，请重新展开重试。';
    } finally { list.removeAttribute('aria-busy'); }
  }
  function fillFilterOptions(detail, limit = optionPageSize) {
    const list = detail.querySelector('.filter-option-list');
    const key = detail.dataset.dimension, selected = selections[key], items = options[key] || [];
    const term = detail.querySelector('.option-search').value.trim().toLowerCase();
    const searchFirst = key === 'drama' && !term;
    let matches = items;
    if (term) matches = items.filter(item => (item.label + ' ' + item.value).toLowerCase().includes(term));
    else if (searchFirst) matches = items.filter(item => selected.has(item.value));
    else if (selected.size && items.length > optionPageSize) {
      matches = items.filter(item => selected.has(item.value)).concat(items.filter(item => !selected.has(item.value)));
    }
    const hint = searchFirst ? '输入剧名或剧目 ID 搜索，可多选' : matches.length ? '' : term ? '没有匹配选项' : '暂无可选项';
    const more = matches.length > limit ? `<button type="button" class="btn btn-secondary" data-more="${limit + optionPageSize}">显示更多（剩余 ${matches.length - limit} 项）</button>` : '';
    list.innerHTML = (hint ? `<div class="filter-empty">${hint}</div>` : '') + matches.slice(0,limit).map(item => {
      const id = key === 'drama' && item.label && item.label !== item.value ? ` <small>· ${esc(item.value)}</small>` : '';
      return `<label class="filter-option"><input type="checkbox" name="${key}" value="${esc(item.value)}" ${selected.has(item.value) ? 'checked' : ''}><span>${esc(item.label || item.value)}${id}</span></label>`;
    }).join('') + more;
    if (limit === optionPageSize) list.scrollTop = 0;
  }
  function renderGroupOptions() {
    $('#group-choices').innerHTML = Object.entries(dimensions).map(([key,label]) => `<label class="group-choice"><input type="checkbox" name="group" value="${key}" ${defaultGroups.includes(key) ? 'checked' : ''}><span>${label}</span></label>`).join('');
  }
  function selectedGroups() { return Array.from(document.querySelectorAll('[name="group"]:checked'),n => n.value); }
  function updateGroupLimit() { const count = selectedGroups().length; document.querySelectorAll('[name="group"]').forEach(input => { input.disabled = !input.checked && count >= 3; }); }
  function initialDateAndSearch() {
    dateRange(7);
    const query = new URLSearchParams(entryApplied ? '' : location.search);
    for (const key of ['start','end']) {
      const value = query.get(key);
      if (/^\d{4}-\d{2}-\d{2}$/.test(value || '')) $('#date-' + key).value = value;
    }
    $('#report-search').value = (query.get('search') || '').slice(0,200);
  }
  function applyEntryQuery() {
    const query = new URLSearchParams(location.search);
    if (!query.size) return;
    const groups = (query.get('group_by') || '').split(',');
    if (groups.length && groups.length <= 3 && new Set(groups).size === groups.length && groups.every(key => Object.hasOwn(dimensions,key))) {
      document.querySelectorAll('[name="group"]').forEach(input => { input.checked = groups.includes(input.value); });
    }
    if (['20','50','100'].includes(query.get('page_size'))) $('#page-size').value = query.get('page_size');
    if (chartMetricKeys.includes(query.get('ranking_metric'))) $('#ranking-metric').value = query.get('ranking_metric');
    updateGroupLimit();
  }
  function entryQuery() {
    const query = readQuery(), original = new URLSearchParams(location.search);
    if ([...selectedGroups(),...Object.keys(metrics)].includes(original.get('sort'))) query.set('sort',original.get('sort'));
    if (['asc','desc'].includes(original.get('direction'))) query.set('direction',original.get('direction'));
    if (!entryFiltersEdited && /^[1-9]\d{0,3}$/.test(original.get('page') || '')) query.set('page',original.get('page'));
    return query;
  }
  function readQuery() {
    const start = $('#date-start').value, end = $('#date-end').value;
    if (!start || !end || start > end) throw new Error('请选择有效的日期范围，开始日期不能晚于结束日期。');
    const groups = selectedGroups(); if (!groups.length || groups.length > 3) throw new Error('请选择 1 至 3 个分组维度。');
    const query = new URLSearchParams({start,end,group_by:groups.join(','),sort:'clicks',direction:'desc',page:'1',page_size:$('#page-size').value,ranking_metric:$('#ranking-metric').value || 'clicks'});
    selectedFilters(query);
    const search = $('#report-search').value.trim(); if (search) query.set('search',search);
    return query;
  }
  function validateReport(value) {
    if (!value || !value.totals || !Array.isArray(value.rows) || !Array.isArray(value.trend) || !Array.isArray(value.ranking) || !Array.isArray(value.group_by) || !value.group_by.length || value.group_by.some(key => !Object.hasOwn(dimensions,key)) || !value.pagination || !value.meta || !value.quality) throw new Error('报表响应不完整，请刷新后重试。');
    if (![value.pagination.page,value.pagination.pages,value.pagination.total,value.pagination.page_size].every(finite)) throw new Error('分页数据无效，请刷新后重试。');
    return value;
  }
  function loadLanding(panel, channel, sitePlatform = channel) {
    if (!panel) return;
    const channels = applied.getAll('platform');
    if (channels.length && !channels.includes(channel)) { panel.clear(); return; }
    // The separate landing services accept physical platforms. The YouTube
    // code-search funnel belongs to Shorts. Never add it into report totals.
    const query = new URLSearchParams(applied);
    if (channels.length) query.set('platform', sitePlatform);
    panel.load(query, denied);
  }

  async function loadReport(query, initial = false, keepDraft = false) {
    if (!allowed && !initial) return;
    if (busy && applied?.toString() === query.toString()) return false;
    const current = ++serial, generation = epoch;
    reportController?.abort(); exportController?.abort(); ++exportSerial; exporting = false;
    reportController = new AbortController(); busy = true; dirty = keepDraft; applied = new URLSearchParams(query);
    if (!keepDraft) { $('#filter-hint').textContent = '按 UTC 自然日统计，筛选后点击「应用筛选」生效。'; $('#filter-hint').className = ''; }
    document.querySelectorAll('.multi-filter[open]').forEach(node => { node.open = false; });
    const keep = !!report && allowed && shownQuery === query.toString() && !initial;
    if (keep) {
      updateControls();
      message("正在更新，当前显示上次成功结果…");
    } else {
      clearReport(); message("正在查询报表，请稍候…");
    }
    try {
      const result = await request(API + '/report?' + query,{signal:reportController.signal});
      if (current !== serial || generation !== epoch) return;
      report = validateReport(result); busy = false;
      retained = false; shownQuery = query.toString();
      enableFilters(report.meta.scope);
      renderReport(); message('');
      loadLanding(window.TTLandingReport, 'tiktok');
      loadLanding(window.YTLandingReport, 'youtube_shorts', 'youtube');
      history.replaceState(null,'',location.pathname + '?' + applied.toString() + location.hash);
      return report.meta.warehouse_version || false;
    } catch (error) {
      if (current !== serial || generation !== epoch) return;
      busy = false;
      if (error.status === 401 || error.status === 403) denied(error);
      else if (keep && report) {
        retained = true;
        message("更新失败，保留相同筛选下的上次结果。导出已暂停，请点击刷新重试。", "error");
      } else { clearReport(); message(error.message || "数据读取失败，请重试。","error"); }
      return false;
    } finally { if (current === serial && generation === epoch) { busy = false; updateControls(); } }
  }
  function followsUpdates() {
    const start = applied?.get('start'), end = applied?.get('end');
    const now = Date.now(), today = utcDate(new Date(now));
    return (start <= today && today <= end) || (start === end && end === utcDate(new Date(now - 86400000)));
  }
  function canFollowUpdates() {
    return allowed && !document.hidden && !busy && !dirty && !exporting && !retained
      && report?.meta.warehouse_version && followsUpdates()
      && !$('#fetch-report-data')?.disabled && !document.querySelector('.multi-filter[open]');
  }
  let checkingVersion = false;
  async function followUpdates() {
    if (checkingVersion || !canFollowUpdates()) return;
    const current = serial, generation = epoch, version = report.meta.warehouse_version;
    checkingVersion = true;
    try {
      // GET only. Never start a collection when a report tab is left open.
      const result = await request(API + '/refresh?after=' + encodeURIComponent(version));
      if (generation !== epoch || current !== serial || !canFollowUpdates()) return;
      if (result.state === 'complete' && result.version > version) {
        await loadReport(new URLSearchParams(applied));
      }
    } catch (error) {
      // A failed status check must leave the displayed report intact.
      if (generation === epoch && current === serial && (error.status === 401 || error.status === 403)) denied(error);
    } finally { checkingVersion = false; }
  }
  function renderQuality() {
    const quality = report.quality, warnings = [];
    const missing = Array.isArray(quality.missing_dates) ? quality.missing_dates : [];
    const unverified = Array.isArray(quality.unverified_dates) ? quality.unverified_dates : [];
    if ((quality.complete_except_traffic ?? quality.complete) === false) warnings.push('当前合计不完整，仅包含已可用的渠道和日期；缺失数据不按零统计。');
    if (missing.length) warnings.push(`有 ${missing.length} 个日期未同步：${missing.slice(0,10).join('、')}${missing.length > 10 ? ' 等' : ''}。汇总仅包含已有日期的数据，未同步日期不会按 0 处理。`);
    if (unverified.length) warnings.push(`有 ${unverified.length} 个日期因读取失败或不可用而待核实，不能据此判断为未同步；请刷新重试。`);
    if (Number(quality.unmatched_campaigns) > 0) {
      const total = quality.unmatched_totals || {};
      warnings.push(`有 ${format(quality.unmatched_campaigns)} 个 campaign ID 待归属，未计入人员汇总${finite(total.revenue) ? '；待归属收入 ' + format(total.revenue,'revenue') : ''}。`);
    }
    if (Number(quality.excluded_campaigns) > 0) warnings.push(`另有 ${format(quality.excluded_campaigns)} 条归因记录因归属校验被排除。`);
    for (const warning of report.warnings || []) warnings.push(typeof warning === 'string' ? warning : warning.message || warning.code || '部分源数据暂不可用。');
    $('#quality-message').textContent = [...new Set(warnings)].join(' '); $('#quality-message').hidden = !warnings.length;
    const platformQuality = quality.platforms || {};
    $('#platform-quality').innerHTML = Object.entries(platformQuality).map(([key,value]) => {
      const state = ['complete','partial','unavailable'].includes(value.state) ? value.state : 'unavailable';
      const dates = Array.isArray(value.missing_dates) ? value.missing_dates : [];
      const details = [value.traffic_incomplete_dates?.length ? '点击、访问缺数 ' + value.traffic_incomplete_dates.length + ' 天' : '', dates.length ? dates.length + ' 个日期未同步' : '', value.unverified_dates?.length ? value.unverified_dates.length + ' 个日期待核实' : '', value.error ? String(value.error) : ''].filter(Boolean).join(' · ');
      const sources = Object.entries(value.sources || {}).map(([siteId,source]) => {
        const sourceDetails = [statusText(source.state), source.missing_dates?.length ? source.missing_dates.length + ' 个日期未同步' : '', source.unverified_dates?.length ? source.unverified_dates.length + ' 个日期待核实' : '', source.error || ''];
        if (key === 'tiktok' && source.unmatched_campaigns > 0) {
          sourceDetails.push('已归属 ' + format(source.attributed_totals?.revenue,'revenue'),
            '渠道待归属 ' + format(source.unmatched_totals?.revenue,'revenue'));
        }
        if (source.collector?.state && !['complete','available','ok'].includes(source.collector.state)) sourceDetails.push('归属采集待核实');
        if (['stale','expired'].includes(source.collector?.freshness)) sourceDetails.push('归属快照已过期');
        return `<span class="source-status" data-source="${esc(source.source_key || key + ':' + siteId)}">${esc(source.label || siteId)}（${esc(siteId)}）：${esc(sourceDetails.filter(Boolean).join(' · '))}</span>`;
      }).join('');
      return `<div class="platform-status ${state}" data-platform="${esc(key)}"><span class="platform-name">${esc(platformLabel(key))}</span><strong>${esc(statusText(state))}</strong>${details ? `<span class="platform-detail">${esc(details)}</span>` : ''}${sources ? `<div class="platform-sources">${sources}</div>` : ''}</div>`;
    }).join('');
  }
  function renderKpis() {
    $('#kpi-grid').innerHTML = kpiKeys.map(key => {
      const gap = report.totals.traffic_incomplete && ['clicks','views'].includes(key);
      const partial = !gap && (report.quality.complete_except_traffic ?? report.quality.complete) === false && !isPublicationMetric(key);
      return `<article class="kpi-card" style="--metric-color:${metrics[key].color}"><span class="kpi-label"><i aria-hidden="true"></i>${metrics[key].label}${partial ? '<em class="partial-badge">不完整</em>' : ''}</span><strong class="kpi-value" data-metric="${key}">${gap ? '待补齐' : format(report.totals[key],key)}</strong><span class="kpi-hint">${gap ? '仅回传部分数据，详见下方说明' : metrics[key].hint}</span></article>`;
    }).join('');
  }
  function emptyChart(title,detail = '') { return `<div class="chart-empty"><strong>${esc(title)}</strong>${detail ? `<span>${esc(detail)}</span>` : ''}</div>`; }
  function renderTrend() {
    if (!report) return;
    const key = $('#trend-metric').value, points = report.trend;
    if (!appliesTo(null,key)) {
      $('#trend-chart').innerHTML = emptyChart('该指标不适用于所选渠道','发布情况请查看「成功发布数」');
      $('#trend-caption').textContent = ''; return;
    }
    const available = points.filter(row => finite(row[key]));
    $('#trend-caption').textContent = metrics[key].label + (metrics[key].money ? ' · USD' : '') + ' · 将鼠标悬停或键盘聚焦数据点查看详情；断点表示数据暂不可用，橙色点表示当日数据不完整。';
    if (!available.length) { $('#trend-chart').innerHTML = emptyChart('暂无可展示的趋势',points.length ? '所选日期的数据暂不可用，请查看数据状态提示' : '当前筛选没有可用的日期数据'); return; }
    const width = 760,height = 260,left = 67,right = 19,top = 20,bottom = 39;
    const values = available.map(row => Number(row[key]));
    const minimum = Math.min(0,...values),maximum = Math.max(1,...values),range = maximum-minimum;
    const x = index => left + (points.length === 1 ? (width-left-right)/2 : index*(width-left-right)/(points.length-1));
    const y = value => top + (maximum-value)/range*(height-top-bottom);
    const compact = value => Math.abs(value) >= 1000000 ? (value/1000000).toFixed(1) + 'm' : Math.abs(value) >= 1000 ? (value/1000).toFixed(1) + 'k' : Number(value.toFixed(2)).toString();
    let svg = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(metrics[key].label)}按日趋势"><title>${esc(metrics[key].label)}按 UTC 日期的趋势</title><defs><linearGradient id="trend-fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#5d8bdd" stop-opacity=".18"/><stop offset="100%" stop-color="#5d8bdd" stop-opacity=".01"/></linearGradient></defs>`;
    for (let step = 0; step < 5; step++) { const value = minimum + range*step/4, position = y(value); svg += `<line x1="${left}" y1="${position}" x2="${width-right}" y2="${position}" stroke="#eaf0f8" stroke-dasharray="3 5"/><text x="${left-12}" y="${position+4}" text-anchor="end">${metrics[key].money ? '$' : ''}${compact(value)}</text>`; }
    const segments = []; let segment = [];
    points.forEach((row,index) => { if (finite(row[key])) segment.push([x(index),y(Number(row[key]))]); else if (segment.length) { segments.push(segment); segment = []; } }); if (segment.length) segments.push(segment);
    for (const part of segments) { const path = part.map(([px,py],index) => `${index ? 'L' : 'M'}${px},${py}`).join(' '); if (part.length > 1) svg += `<path d="${path} L${part.at(-1)[0]},${y(0)} L${part[0][0]},${y(0)} Z" fill="url(#trend-fill)"/><path d="${path}" stroke="#5080d7" stroke-width="2.5"/>`; }
    const labelEvery = Math.max(1,Math.ceil(points.length/6));
    points.forEach((row,index) => {
      if (index % labelEvery === 0 || index === points.length-1) svg += `<text x="${x(index)}" y="${height-12}" text-anchor="middle">${esc(String(row.date || '').slice(5))}</text>`;
      if (finite(row[key])) {
        const incomplete = !isPublicationMetric(key) && !row.traffic_only_partial && row.data_status && row.data_status !== 'complete';
        const detail = `${row.date} · ${metrics[key].label}：${format(row[key],key)}${incomplete ? ' · ' + statusText(row.data_status) : ''}`;
        svg += `<circle class="trend-dot${incomplete ? ' partial' : ''}" cx="${x(index)}" cy="${y(Number(row[key]))}" r="3.5" tabindex="0" aria-label="${esc(detail)}"><title>${esc(detail)}</title></circle>`;
      }
      else svg += `<text x="${x(index)}" y="${height-bottom-6}" text-anchor="middle"><title>${esc(row.date)} · 数据暂不可用</title>—</text>`;
    });
    $('#trend-chart').innerHTML = svg + '</svg>';
  }
  function renderConversion() {
    const stages = [{key:'clicks',label:'落地页点击',color:'#5c89dc'},{key:'installs',label:'安装',color:'#76aaa9',rate:'install_rate',rateLabel:'点击 → 安装'},{key:'conversions',label:'付费转化',color:'#a896ca',rate:'pay_rate',rateLabel:'安装 → 付费'}];
    const max = Math.max(1,...stages.map(stage => finite(report.totals[stage.key]) ? Number(report.totals[stage.key]) : 0));
    $('#conversion-chart').innerHTML = stages.map(stage => { const value = report.totals[stage.key],size = finite(value) ? Math.max(0,Number(value))/max*100 : 0; return `<div class="conversion-stage"><div class="conversion-stage-head"><span>${stage.label}</span><strong>${metricDisplay(report.totals,stage.key)}</strong></div><div class="conversion-track" aria-hidden="true"><span style="width:${size}%;background:${stage.color}"></span></div><div class="conversion-rate"><span>${stage.rateLabel || '所选日期合计'}</span><span>${stage.rate ? format(report.totals[stage.rate],stage.rate) : finite(value) ? '' : '数据暂不可用'}</span></div></div>`; }).join('');
  }
  function renderRanking() {
    const key = applied.get('ranking_metric'),rows = report.ranking.filter(row => appliesTo(row,key)).slice(0,10);
    $('#ranking-caption').textContent = report.group_by.map(group => dimensions[group]).join(' × ') + ' · 按' + metrics[key].label + '排序';
    if (!appliesTo(null,key)) { $('#ranking-chart').innerHTML = emptyChart('该指标不适用于所选渠道','发布情况请查看「成功发布数」'); return; }
    if (report.totals.traffic_incomplete && ['clicks','views','install_rate'].includes(key)) {
      $('#ranking-caption').textContent += ' · 已排除回传不完整的分组';
      if (!rows.length) { $('#ranking-chart').innerHTML = emptyChart('落地页数据待补齐','暂不按此指标排名，可切换到安装数或收入'); return; }
    }
    if (!rows.length || rows.every(row => !finite(row[key]))) { $('#ranking-chart').innerHTML = emptyChart('暂无可展示的分组排名','请调整日期或筛选条件'); return; }
    const max = Math.max(1,...rows.map(row => finite(row[key]) ? Math.abs(Number(row[key])) : 0));
    $('#ranking-chart').innerHTML = rows.map((row,index) => `<div class="ranking-row"><span class="ranking-position">${index+1}</span><div class="ranking-content"><div class="ranking-copy"><span title="${esc(row.label)}">${esc(row.label || '未标记分组')}</span><strong>${metricDisplay(row,key)}</strong></div><div class="ranking-track" aria-hidden="true"><span style="width:${finite(row[key]) ? Math.abs(Number(row[key]))/max*100 : 0}%"></span></div></div></div>`).join('');
  }
  const beijingTime = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hourCycle:'h23'
  });
  function batchStart(meta) {
    // warehouse_refresh.refresh stamps the version at collection start, before
    // reading receipts. fetched_at is the later time the verified view was built.
    const parts = /^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)\d{8}Z$/.exec(meta.warehouse_version || '');
    if (!parts) return '';
    const [,year,month,day,hour,minute] = parts;
    const start = Date.parse(year + '-' + month + '-' + day + 'T' + hour + ':' + minute + ':00Z');
    return Number.isFinite(start) ? beijingTime.format(start) : '';
  }
  function renderPublicationWindow() {
    const note = $('#publication-window');
    if (!note) return; // Previously cached markup.
    const {start,end} = report.meta;
    const first = Date.parse(start + 'T00:00:00Z'), until = Date.parse(end + 'T00:00:00Z') + 86400000;
    note.hidden = !Number.isFinite(first) || !Number.isFinite(until);
    if (note.hidden) return;
    const period = beijingTime.format(first) + (until <= Date.now() ? ' 至 ' + beijingTime.format(until) + ' 前' : ' 起');
    const batch = batchStart(report.meta);
    note.textContent = '成功发布数按 UTC 统计（北京时间 ' + period + '）'
      + (batch ? ' · 本批于 ' + batch + ' 开始采集' : '') + ' · 发布监测「今天」从北京时间 00:00 起算';
  }
  function renderTable() {
    const groups = report.group_by,displayGroups = groups.flatMap(key => key === 'drama' ? [key,'drama_english_name'] : [key]),columns = [...displayGroups,...tableMetricKeys,...unitMetricKeys];
    const sort = applied.get('sort'),direction = applied.get('direction');
    $('#table-description').textContent = '分组：' + groups.map(group => dimensions[group]).join(' × ') + ' · 点击列标题排序 · 期内生成链接 ' + format(report.totals.links) + ' 条';
    renderPublicationWindow();
    const note = $('#traffic-warning');
    if (note) {
      const gaps = Object.entries(report.meta.traffic_incomplete_dates || {});
      note.hidden = !gaps.length;
      const dates = [...new Set(gaps.flatMap(([,days]) => days))].sort();
      const period = dates.length <= 5 ? dates.join('、') : dates.slice(0,5).join('、') + ' 等 ' + dates.length + ' 天';
      note.textContent = gaps.length ? `${period}（UTC）有落地页点击和访问缺数，涉及 ${gaps.map(([key]) => platformLabel(key)).join('、')}。相关分组暂不计算安装率。悬停在“待补齐”上可查看已回传次数。` : '';
    }
    // Older cached HTML can load this script before it includes the cost note.
    let unitMetricNote = $('#unit-metric-note');
    if (!unitMetricNote) {
      unitMetricNote = document.createElement('p');
      unitMetricNote.id = 'unit-metric-note';
      unitMetricNote.className = 'unit-metric-note';
      $('#table-description').closest('.chart-heading').after(unitMetricNote);
    }
    unitMetricNote.textContent = '单次收入＝期内总收入÷期内成功发布数（含历史帖子收入）；发布数为 0 时显示 —。' + (report.meta.cost_pricing?.note || '成本按接口费与视频体积估算，缺项未计入。');
    $('#report-head').innerHTML = '<tr>' + columns.map(key => key === 'drama_english_name' ? '<th scope="col" class="plain-heading">英文剧名</th>' : `<th scope="col" class="${metrics[key] ? 'number-column' : ''}" aria-sort="${key === sort ? direction === 'asc' ? 'ascending' : 'descending' : 'none'}"><button type="button" data-sort="${key}" class="${key === sort ? 'sorted' : ''}">${dimensions[key] || metrics[key].label}<span aria-hidden="true"> ${key === sort ? direction === 'asc' ? '↑' : '↓' : '↕'}</span></button></th>`).join('') + '</tr>';
    $('#report-body').innerHTML = report.rows.length ? report.rows.map(row => '<tr>' + displayGroups.map(key => {
      if (key === 'drama_english_name') return `<td class="dimension-cell"><strong>${esc(row.drama_english_name || ({ambiguous:'英文名待核实',unavailable:'英文名暂不可用'}[row.drama_english_status]) || '暂无英文名')}</strong></td>`;
      const value = row[key],label = row[key + '_label'] || value || '未标记';
      return `<td class="dimension-cell"><strong>${esc(label)}</strong>${['drama','channel'].includes(key) ? `<small>${key === 'drama' ? '剧 ID：' : '账号/频道/主页 ID：'}${esc(value || '—')}</small>` : ''}</td>`;
    }).join('') + tableMetricKeys.map(key => `<td class="number-column">${metricDisplay(row,key)}</td>`).join('') + unitMetricKeys.map(key => `<td class="number-column unit-metric-cell" title="${esc(key === 'cost_per_publish' ? row.cost_note || '成本数据暂不可用' : metrics[key].hint)}">${metricDisplay(row,key)}${key === 'cost_per_publish' && row.published_count ? `<small>${esc(row.cost_status_label || '无法估算')}</small>` : ''}</td>`).join('') + '</tr>').join('') : `<tr><td colspan="${columns.length}" class="empty-table">当前条件下没有可归属的数据，请调整日期或筛选条件。</td></tr>`;
    const {page,pages,total} = report.pagination;
    $('#page-summary').textContent = '共 ' + format(total) + ' 组' + (report.rows.length ? ' · 本页 ' + report.rows.length + ' 组' : '');
    $('#page-number').textContent = pages > 0 ? page + ' / ' + pages : '0 / 0';
  }
  const ganttStates = {enabled:'开启',disabled:'关闭',deleted:'已删除',unknown:'历史状态未知',not_created:'尚未创建',future:'尚未发生',not_applicable:'无模板开关'};
  function ganttMoney(value, key) {
    return format(value?.[key], key) + (finite(value?.[key]) && value?.data_status === 'partial' ? '*' : '');
  }
  function ganttCell(row, day, count, income) {
    const start = Date.parse(day + 'T00:00:00Z'), end = start + 86400000;
    const segments = (row.intervals || []).map(item => ({...item,
      from:Math.max(start,Date.parse(item.start)), to:Math.min(end,Date.parse(item.end))
    })).filter(item => item.to > item.from);
    const text = segments.length ? segments.map(item => {
      const from = new Date(item.from).toISOString().slice(11,16);
      const to = item.to === end ? '24:00' : new Date(item.to).toISOString().slice(11,16);
      return from + '–' + to + ' ' + (ganttStates[item.state] || '未知');
    }).join('；') : (ganttStates[row.current_state] || '历史状态未知');
    const label = row.label + ' · ' + day + ' UTC · 成功发布 ' + (finite(count) ? count + ' 条' : '待同步')
      + (row.counts_partial ? '（已确认部分，数据待完整）' : '')
      + ' · 收入 ' + ganttMoney(income,'revenue') + ' · 每帖收入 ' + ganttMoney(income,'revenue_per_publish') + ' USD'
      + (income?.iaa_pending ? '（广告收入待回传）' : income?.data_status === 'partial' ? '（仅含已知部分）' : '')
      + (finite(count) && Number(count) === 0 ? '（当天无发布，每帖收入不适用）' : '') + ' · ' + text;
    const bars = segments.map(item => `<i class="${esc(item.state)}" style="left:${(item.from-start)/864000}%;width:${(item.to-item.from)/864000}%"></i>`).join('')
      || `<i class="${row.current_state === 'not_applicable' ? 'not_created' : 'unknown'}" style="left:0;width:100%"></i>`;
    return {label,bars};
  }
  function renderGantt() {
    let panel = $('#template-gantt');
    // A cached older HTML document may load the new script.
    if (!panel) {
      panel = document.createElement('section'); panel.id = 'template-gantt'; panel.className = 'analytics-panel template-gantt';
      panel.innerHTML = '<div class="chart-heading"><div><h2>发布模板甘特图</h2><p id="template-gantt-caption"></p></div><label class="gantt-zero-toggle"><input type="checkbox" id="gantt-hide-zero"> 仅看有发布的模板</label></div><div class="gantt-legend"><span><i class="enabled"></i>开启</span><span><i class="disabled"></i>关闭 / 已删除</span><span><i class="unknown"></i>历史状态未知</span><span></span></div><p id="template-gantt-warning" class="gantt-warning" hidden></p><div id="template-gantt-chart" class="gantt-scroll" tabindex="0" role="region" aria-label="模板开启区间、每日发布数量与收入"></div><p id="template-gantt-detail" class="gantt-detail" aria-live="polite"></p>';
      $('#kpi-grid').after(panel);
    }
    if (!$('#template-gantt-note')) {
      const note = document.createElement('p'); note.id = 'template-gantt-note'; note.className = 'gantt-detail';
      $('#template-gantt-detail').before(note);
    }
    panel.querySelector('.gantt-legend span:last-child').textContent = '每日：发布数 / 收入 / 每帖收入（USD）';
    panel.hidden = !report?.group_by.includes('publish_template');
    if (panel.hidden) return;
    const timeline = report.template_timeline;
    if (!timeline) {
      $('#template-gantt-chart').innerHTML = emptyChart('模板时间线暂不可用','请刷新后重试。');
      return;
    }
    const rows = (timeline.rows || []).filter(row => !$('#gantt-hide-zero').checked || row.counts.some(count => finite(count) && Number(count) > 0));
    $('#template-gantt-caption').textContent = `${timeline.dates[0]} — ${timeline.dates.at(-1)} · UTC · ${rows.length} 个模板 / 来源 · 沿用全部筛选条件，不受明细分页影响`;
    const warnings = [...(timeline.warnings || []),...(timeline.error ? [timeline.error] : [])];
    $('#template-gantt-warning').textContent = warnings.join(' '); $('#template-gantt-warning').hidden = !warnings.length;
    $('#template-gantt-note').textContent = timeline.note || '收入按 UTC 统计；每帖收入＝同期收入 ÷ 同期成功发布数。无发布或数据缺失显示 —，* 表示仅含已知部分。';
    $('#template-gantt-detail').textContent = '点击日期格查看启停时段、收入与每帖收入。';
    if (!rows.length) {
      $('#template-gantt-chart').innerHTML = emptyChart('当前条件下没有模板记录',$('#gantt-hide-zero').checked ? '取消“仅看有发布的模板”可查看零发布模板。' : '可调整日期或筛选条件。');
      return;
    }
    const today = utcDate(new Date());
    $('#template-gantt-chart').innerHTML = '<table class="gantt-table"><caption class="sr-only">每行一个模板或发布来源；色条表示启停区间，每格展示每日成功发布数、收入、每帖收入；左侧为所选周期合计。</caption><thead><tr><th scope="col" class="gantt-template">发布模板 / 来源<small>周期合计 · USD · 每帖收入保留 4 位小数</small></th>'
      + timeline.dates.map(day => `<th scope="col" class="${day === today ? 'gantt-today' : ''}"><span>${esc(day.slice(5))}</span><small>${['日','一','二','三','四','五','六'][new Date(day+'T00:00:00Z').getUTCDay()]}</small></th>`).join('') + '</tr></thead><tbody>'
      + rows.map(row => {
        const total = row.counts.some(finite) ? row.counts.reduce((sum,value) => sum + (finite(value) ? Number(value) : 0),0) : null;
        const duration = finite(row.enabled_hours) ? `期内开启 ${Number(row.enabled_hours).toLocaleString('zh-CN',{maximumFractionDigits:1})} 小时` : '';
        const period = row.period_metrics;
        return `<tr><th scope="row" class="gantt-template"><strong title="${esc(row.label)}">${esc(row.label)}</strong><small>${esc(platformLabel(row.platform))} · 当前${esc(ganttStates[row.current_state] || '未知')}${duration ? ' · ' + duration : ''}${row.history_status === 'partial' ? ' · 部分历史未知' : ''}</small><div class="gantt-summary"><span><small>发布${row.counts_partial ? '（部分）' : ''}</small><b class="gantt-period-count">${finite(total) ? format(total) : '—'}</b></span><span><small>收入</small><b class="gantt-period-income">${esc(ganttMoney(period,'revenue'))}</b></span><span><small>每帖收入</small><b class="gantt-period-per-post">${esc(ganttMoney(period,'revenue_per_publish'))}</b></span></div></th>`
          + timeline.dates.map((day,index) => {const count = row.counts[index],income = row.daily_metrics?.[index],cell = ganttCell(row,day,count,income); return `<td class="gantt-day ${day === today ? 'gantt-today' : ''}"><button type="button" class="gantt-cell ${Number(count) > 0 ? 'has-posts' : ''}" title="${esc(cell.label)}" aria-label="${esc(cell.label)}" data-gantt-detail="${esc(cell.label)}"><span class="gantt-band" aria-hidden="true">${cell.bars}</span><span class="gantt-count">${finite(count) ? format(count) : '—'}<em> 帖</em></span><span class="gantt-income"><em>收入 </em>${esc(ganttMoney(income,'revenue'))}</span><span class="gantt-per-post"><em>每帖 </em>${esc(ganttMoney(income,'revenue_per_publish'))}</span></button></td>`;}).join('') + '</tr>';
      }).join('') + '</tbody></table>';
  }
  function renderReport() {
    $('#report-content').classList.remove('hidden'); scopeLabel(report.meta.scope);
    const platforms = applied.getAll('platform');
    $('#report-period').textContent = (report.meta.start || applied.get('start')) + ' — ' + (report.meta.end || applied.get('end')) + ' · UTC · ' + (platforms.length ? platforms.map(platformLabel).join(' / ') : '全部渠道') + (report.quality.complete === false ? ' · 合计不完整' : '');
    if (report.meta.data_source === 'ads_ai_hourly_warehouse') {
      const batch = batchStart(report.meta), generated = Date.parse(report.meta.fetched_at);
      const timing = [batch && batch + ' 开始采集', Number.isFinite(generated) && beijingTime.format(generated) + ' 生成报表'];
      $('#report-updated').textContent = ['每小时更新', ...timing, (batch || Number.isFinite(generated)) && '北京时间',
        report.meta.snapshot_stale && '更新延迟，正在显示上次成功数据', followsUpdates() && '新数据就绪后自动刷新'
      ].filter(Boolean).join(' · ');
    } else {
      $('#report-updated').textContent = '源数据更新：' + stamp(report.meta.source_updated_at) + ' · 查询时间：' + stamp(report.meta.fetched_at);
    }
    renderQuality(); renderKpis(); renderGantt(); renderTrend(); renderConversion(); renderRanking(); renderTable(); updateControls();
  }
  async function exportCsv() {
    if (!report || !allowed || busy || dirty || exporting || retained) return;
    const current = ++exportSerial,generation = epoch,reportSerial = serial,query = new URLSearchParams(applied);
    exporting = true; exportController = new AbortController(); updateControls();
    try {
      const blob = await request(API + '/export.csv?' + query,{raw:true,signal:exportController.signal});
      if (current !== exportSerial || generation !== epoch || reportSerial !== serial || dirty) return;
      const url = URL.createObjectURL(blob),anchor = document.createElement('a');
      anchor.href = url; anchor.download = 'social-analytics_' + query.get('start') + '_' + query.get('end') + '.csv';
      document.body.appendChild(anchor); anchor.click(); anchor.remove(); setTimeout(() => URL.revokeObjectURL(url),1000);
      message('已导出当前筛选下的全部分组数据。');
    } catch (error) {
      if (current !== exportSerial || generation !== epoch) return;
      if (error.status === 401 || error.status === 403) denied(error); else if (error.name !== 'AbortError') message(error.message || '导出失败，请重试。','error');
    } finally { if (current === exportSerial) { exporting = false; updateControls(); } }
  }
  async function initialize() {
    const generation = ++epoch; ++serial; ++exportSerial;
    reportController?.abort(); exportController?.abort(); allowed = false; busy = false; exporting = false; dirty = false; entryFiltersEdited = false;
    clearReport(); options = {platform:platformOptions}; optionRequests.clear(); $('#dimension-filters').replaceChildren();
    for (const values of Object.values(selections)) values.clear();
    $('#date-fields')?.setAttribute('disabled',''); $('#filter-fields').disabled = true; message('正在核验报表权限…');
    try {
      auth = await request('/api/ui/topbar'); if (generation !== epoch) return;
      UiTopbar.render({auth,userCard:'#userCard',authButton:'#authButton'});
      void Promise.resolve(QuickNav.render({container:'#quickNav',auth,activeKey:'socialAnalytics'})).catch(() => {});
      if (generation !== epoch) return;
      if (!auth.authenticated) { denied({status:401,message:'请先使用飞书登录后台，再查看数据报表。'}); return; }
      initialDateAndSearch();
      $('#date-fields')?.removeAttribute('disabled');
      renderGroupOptions(); updateGroupLimit();
      $('#page-size').value = '50'; $('#ranking-metric').value = 'clicks';
      const entry = new URLSearchParams(location.search);
      const restore = !entryApplied;
      const requested = restore ? filterKeys.filter(key => key !== 'platform' && entry.has(key)) : [];
      if (requested.length) {
        if (!await loadOptions([...new Set([...smallFilters,...requested])]) || generation !== epoch) return;
      } else {
        // Prefetch only the small lists in parallel with the report. A transient
        // failure can be retried on open; permission loss always closes the page.
        void loadOptions(smallFilters).catch(error => {
          if (generation === epoch && (error.status === 401 || error.status === 403)) denied(error);
        });
      }
      renderFilterOptions(restore ? entry : undefined);
      if (restore) applyEntryQuery();
      entryApplied = true;
      await loadReport(restore ? entryQuery() : readQuery(), true);
    } catch (error) { if (generation !== epoch) return; if (error.status === 401 || error.status === 403) denied(error); else message(error.message || '报表初始化失败，请点击「刷新数据」重试。','error'); }
  }
  const metricOptions = chartMetricKeys.map(key => `<option value="${key}">${metrics[key].label}</option>`).join('');
  $('#trend-metric').innerHTML = metricOptions; $('#ranking-metric').innerHTML = metricOptions;
  $('#report-filters').addEventListener('submit',event => { event.preventDefault(); if (!allowed) return; try { void loadReport(readQuery()); } catch (error) { message(error.message,'error'); } });
  $('#report-filters').addEventListener('change',event => {
    if (event.target.classList.contains('option-search')) return;
    if (event.target.name === 'group') updateGroupLimit();
    const detail = event.target.closest('.multi-filter');
    if (detail) {
      const input = event.target, selected = selections[detail.dataset.dimension];
      if (input.checked) selected.add(input.value); else selected.delete(input.value);
      updateFilterCount(detail);
    }
    markDirty();
  });
  $('#report-search').addEventListener('input',markDirty);
  $('#dimension-filters').addEventListener('toggle',event => {
    const detail = event.target;
    if (!allowed || !detail.matches('details[open]')) return;
    if (detail.dataset.dimension === 'drama') detail.querySelector('.option-search').focus({preventScroll:true});
    void openFilter(detail);
  },true);
  $('#dimension-filters').addEventListener('input',event => {
    if (!event.target.classList.contains('option-search')) return;
    void openFilter(event.target.closest('.multi-filter'));
  });
  $('#dimension-filters').addEventListener('keydown',event => {
    if (event.key === 'Enter' && !event.isComposing && event.target.classList.contains('option-search')) event.preventDefault();
  });
  $('#dimension-filters').addEventListener('click',event => {
    const button = event.target.closest('button');
    if (!button) return;
    const detail = button.closest('.multi-filter');
    if (button.dataset.more) {
      fillFilterOptions(detail,Number(button.dataset.more));
      return;
    }
    if (!button.classList.contains('filter-clear')) return;
    selections[detail.dataset.dimension].clear();
    detail.querySelector('.option-search').value = '';
    updateFilterCount(detail);
    fillFilterOptions(detail);
    markDirty();
  });
  document.querySelectorAll('[data-days]').forEach(button => button.addEventListener('click',() => { dateRange(Number(button.dataset.days)); markDirty(); }));
  document.querySelectorAll('[data-range]').forEach(button => button.addEventListener('click',() => { dateRange(1,button.dataset.range === 'today' ? 0 : 1); markDirty(); }));
  $('#reset-filters').addEventListener('click',() => { dateRange(7); $('#report-search').value = ''; renderFilterOptions(); renderGroupOptions(); updateGroupLimit(); markDirty(); });
  $('#trend-metric').addEventListener('change',renderTrend);
  $('#ranking-metric').addEventListener('change',() => { if (!applied || dirty) return; const query = new URLSearchParams(applied); query.set('ranking_metric',$('#ranking-metric').value); void loadReport(query); });
  $('#page-size').addEventListener('change',() => { if (!applied || dirty) return; const query = new URLSearchParams(applied); query.set('page_size',$('#page-size').value); query.set('page','1'); void loadReport(query); });
  $('#report-head').addEventListener('click',event => { const button = event.target.closest('[data-sort]'); if (!button || !report || busy || dirty) return; const query = new URLSearchParams(applied),key = button.dataset.sort; query.set('direction',query.get('sort') === key && query.get('direction') === 'desc' ? 'asc' : 'desc'); query.set('sort',key); query.set('page','1'); void loadReport(query); });
  for (const [id,delta] of [['previous-page',-1],['next-page',1]]) $('#' + id).addEventListener('click',() => { if (!report || busy || dirty) return; const query = new URLSearchParams(applied); query.set('page',String(Number(report.pagination.page)+delta)); void loadReport(query); });
  $('#export-report').addEventListener('click',exportCsv);
  $('#report-content').addEventListener('change',event => { if (event.target.id === 'gantt-hide-zero') renderGantt(); });
  $('#report-content').addEventListener('click',event => { const cell = event.target.closest('[data-gantt-detail]'); if (cell) $('#template-gantt-detail').textContent = cell.dataset.ganttDetail; });
  $('#refreshPage').addEventListener('click',() => { if (allowed && applied) void loadReport(new URLSearchParams(applied), false, dirty); else void initialize(); });
  $('#authButton').addEventListener('click',() => { const currentAuth = auth; if (currentAuth?.authenticated) denied({status:401,message:'正在退出登录…'}); void UiTopbar.handleAuthAction({auth:currentAuth,api:request}); });
  document.addEventListener('click',event => { document.querySelectorAll('.multi-filter[open]').forEach(node => { if (!event.composedPath().includes(node)) node.open = false; }); });
  document.addEventListener('keydown',event => { if (event.key === 'Escape') document.querySelectorAll('.multi-filter[open]').forEach(node => { node.open = false; }); });
  window.addEventListener('pagehide',() => { ++epoch; ++serial; ++exportSerial; reportController?.abort(); exportController?.abort(); });
  window.setInterval(followUpdates, 60000);
  document.addEventListener('visibilitychange', followUpdates);
  void initialize();
})();
